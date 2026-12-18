"""SageMaker container entry point for assistant-only supervised LoRA training."""

import json
import math
import os
import random
import time
from contextlib import nullcontext
from pathlib import Path


def supervised_actions(tokenizer, messages):
    """Condition on observed history, supervising only successful or selected actions."""
    history = []
    for original in messages:
        message = dict(original)
        train = message.pop("train", True)
        if message["role"] == "assistant" and train:
            if not history:
                raise ValueError("A supervised turn requires a prompt")
            prefix = tokenizer.apply_chat_template(history, tokenize=True, add_generation_prompt=True)
            complete = tokenizer.apply_chat_template(history + [message], tokenize=True, add_generation_prompt=False)
            if complete[: len(prefix)] != prefix:
                raise ValueError("Chat template does not preserve the assistant prefix")
            target = complete[len(prefix) :]
            if tokenizer.eos_token_id in target:
                target = target[: target.index(tokenizer.eos_token_id) + 1]
            if target:
                yield prefix, target
        history.append(message)


def schedule(step, total, warmup_ratio=0.1):
    """Learning-rate multiplier: linear warmup, then cosine decay to zero.

    A constant rate on a few hundred examples either overshoots at the start
    or is still taking full-size steps when the run ends.
    """
    warmup = max(1, round(total * warmup_ratio))
    if step <= warmup:
        return step / warmup
    return 0.5 * (1 + math.cos(math.pi * (step - warmup) / max(1, total - warmup)))


class Watchdog:
    """Stop a run whose loss has diverged instead of paying for the rest of it."""

    def __init__(self, threshold=5.0, patience=3):
        self.threshold, self.patience, self.strikes = threshold, patience, 0

    def check(self, loss):
        self.strikes = self.strikes + 1 if not math.isfinite(loss) or loss > self.threshold else 0
        if self.strikes >= self.patience:
            raise ValueError("Training loss diverged. Lower the learning rate or check the examples.")


class Best:
    """Keep the checkpoint with the lowest validation loss and say when to stop waiting."""

    def __init__(self, patience=3):
        self.patience, self.loss, self.step, self.stale = patience, float("inf"), 0, 0

    def update(self, loss, step):
        """Returns (improved, stop)."""
        if loss < self.loss:
            self.loss, self.step, self.stale = loss, step, 0
            return True, False
        self.stale += 1
        return False, self.stale >= self.patience


def target_modules(choice):
    # "attention" is the earlier q/v-only adapter, kept so older recipes reproduce.
    return ["q_proj", "v_proj"] if choice == "attention" else "all-linear"


def main():
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer

    source = Path(os.environ.get("BOW_TRAINING_INPUT", "/opt/ml/input/data/input"))
    config = json.loads((source / "recipe.json").read_text())
    rows = json.loads((source / "examples.json").read_text())
    random.seed(17)
    torch.manual_seed(17)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tokenizer = AutoTokenizer.from_pretrained(config["base_model"], revision=config["revision"])
    tokenizer.pad_token = tokenizer.eos_token
    base = AutoModelForCausalLM.from_pretrained(
        config["base_model"],
        revision=config["revision"],
        torch_dtype=torch.bfloat16 if device == "cuda" else torch.float32,
    ).to(device)
    model = get_peft_model(
        base,
        LoraConfig(
            r=config["rank"],
            lora_alpha=2 * config["rank"],
            lora_dropout=config.get("lora_dropout", 0.0),
            target_modules=target_modules(config.get("target_modules", "attention")),
            task_type="CAUSAL_LM",
        ),
    )
    trainable = [p for p in model.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(trainable, lr=config["learning_rate"])
    examples = {"train": [], "validation": [], "test": []}
    for row in rows:
        for prefix, target in supervised_actions(tokenizer, row["messages"]):
            if len(prefix) + len(target) > config["context_window"]:
                raise ValueError(
                    "Training turn exceeds the configured context window. Shorten it or increase the window."
                )
            examples[row["split"]].append((prefix, target))
    if not all(examples.values()):
        raise ValueError("No usable training or validation examples fit the configured context window")

    def loss_for(batch):
        width = max(len(x) + len(y) for x, y in batch)
        inputs, labels, masks = [], [], []
        for x, y in batch:
            padding = width - len(x) - len(y)
            inputs.append(x + y + [tokenizer.pad_token_id] * padding)
            labels.append([-100] * len(x) + y + [-100] * padding)
            masks.append([1] * (len(x) + len(y)) + [0] * padding)
        return model(
            input_ids=torch.tensor(inputs, device=device),
            labels=torch.tensor(labels, device=device),
            attention_mask=torch.tensor(masks, device=device),
            use_cache=False,
        ).loss

    def validation_loss():
        model.eval()
        with torch.no_grad():
            value = sum(float(loss_for([row])) for row in examples["validation"]) / len(examples["validation"])
        model.train()
        return value

    def snapshot():
        return {n: p.detach().cpu().clone() for n, p in model.named_parameters() if p.requires_grad}

    train = examples["train"]
    micro, accumulate = 2, config.get("gradient_accumulation_steps", 1)
    per_epoch = math.ceil(math.ceil(len(train) / micro) / accumulate)
    total_steps = per_epoch * config["epochs"]
    # Several validation passes per epoch: with one, a short run can only ever
    # keep its last weights, even when it started overfitting half-way.
    every = max(1, per_epoch // config.get("evals_per_epoch", 1))
    watchdog = Watchdog(config.get("loss_watchdog_threshold", 5.0), config.get("loss_watchdog_patience", 3))
    best = Best(config.get("patience") or total_steps + 1)
    kept = None
    started = time.monotonic()
    metrics = []
    step = tokens = 0
    stopped = False
    for _epoch in range(config["epochs"]):
        random.shuffle(train)
        batches = [train[i : i + micro] for i in range(0, len(train), micro)]
        for index in range(0, len(batches), accumulate):
            group = batches[index : index + accumulate]
            step += 1
            # Recipes written before the schedule existed keep their constant rate.
            scale = schedule(step, total_steps, config["warmup_ratio"]) if "warmup_ratio" in config else 1.0
            rate = config["learning_rate"] * scale
            for parameters in optimizer.param_groups:
                parameters["lr"] = rate
            seen = 0.0
            for batch in group:
                loss = loss_for(batch) / len(group)
                loss.backward()
                seen += float(loss.detach())
                tokens += sum(len(x) + len(y) for x, y in batch)
            if config.get("max_grad_norm"):
                torch.nn.utils.clip_grad_norm_(trainable, config["max_grad_norm"])
            optimizer.step()
            optimizer.zero_grad()
            watchdog.check(seen)
            last = step == total_steps
            evaluate = step % every == 0 or last
            if step == 1 or step % max(1, total_steps // 50) == 0 or evaluate:
                point = {
                    "step": step,
                    "total_steps": total_steps,
                    "loss": seen,
                    "learning_rate": rate,
                    "tokens": tokens,
                    "tokens_per_second": tokens / (time.monotonic() - started),
                }
                if evaluate:
                    point["validation_loss"] = validation_loss()
                    improved, stopped = best.update(point["validation_loss"], step)
                    if improved:
                        kept = snapshot()
                metrics.append(point)
                print("BOW_METRIC " + json.dumps(point), flush=True)
            if stopped:
                break
        if stopped:
            break
    if kept is not None and best.step != step:
        # Score and save the best checkpoint, not whatever the last step left behind.
        with torch.no_grad():
            for name, parameter in model.named_parameters():
                if name in kept:
                    parameter.copy_(kept[name].to(parameter.device, parameter.dtype))
    selection = {"best_step": best.step, "best_validation_loss": best.loss, "stopped_early": stopped, "steps": step}
    print("BOW_SELECTED " + json.dumps(selection), flush=True)
    # Test prompts have never contributed gradients or validation loss.
    model.eval()
    evaluation = {}
    for variant in ("base", "adapter"):
        correct = total = generated_tokens = 0
        started_eval = time.monotonic()
        with torch.inference_mode(), model.disable_adapter() if variant == "base" else nullcontext():
            for prompt, target in examples["test"]:
                inputs = torch.tensor([prompt], device=device)
                response = model.generate(
                    inputs,
                    attention_mask=torch.ones_like(inputs),
                    do_sample=False,
                    max_new_tokens=min(512, config["context_window"] - len(prompt)),
                    pad_token_id=tokenizer.pad_token_id,
                )
                prediction = response[0, len(prompt) :]

                def normalized(ids):
                    return " ".join(tokenizer.decode(ids, skip_special_tokens=True).split()).casefold()

                correct += int(normalized(prediction) == normalized(target))
                total += 1
                generated_tokens += len(prediction)
                values = {
                    "correct": correct,
                    "total": total,
                    "expected_total": len(examples["test"]),
                    "output_tokens": generated_tokens,
                    "generation_tokens_per_second": generated_tokens / (time.monotonic() - started_eval),
                }
                evaluation[variant] = values
                print("BOW_EVAL " + json.dumps({**evaluation.get("adapter", {}), **evaluation}), flush=True)
    output = Path(os.environ.get("SM_MODEL_DIR", "/opt/ml/model"))
    output.mkdir(exist_ok=True, parents=True)
    model.save_pretrained(output)
    (output / "metrics.json").write_text(
        json.dumps({"curve": metrics, "selection": selection, "evaluation": {**evaluation["adapter"], **evaluation}})
    )


if __name__ == "__main__":
    main()
