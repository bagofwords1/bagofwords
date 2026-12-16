"""SageMaker container entry point for assistant-only supervised LoRA training."""

import json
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


def main():
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer

    source = Path("/opt/ml/input/data/input")
    config = json.loads((source / "recipe.json").read_text())
    rows = json.loads((source / "examples.json").read_text())
    random.seed(17)
    torch.manual_seed(17)
    tokenizer = AutoTokenizer.from_pretrained(config["base_model"], revision=config["revision"])
    tokenizer.pad_token = tokenizer.eos_token
    base = AutoModelForCausalLM.from_pretrained(
        config["base_model"],
        revision=config["revision"],
        torch_dtype=torch.bfloat16,
    ).to("cuda")
    model = get_peft_model(
        base,
        LoraConfig(
            r=config["rank"],
            lora_alpha=2 * config["rank"],
            target_modules=["q_proj", "v_proj"],
            task_type="CAUSAL_LM",
        ),
    )
    optimizer = torch.optim.AdamW((p for p in model.parameters() if p.requires_grad), lr=config["learning_rate"])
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
            input_ids=torch.tensor(inputs, device="cuda"),
            labels=torch.tensor(labels, device="cuda"),
            attention_mask=torch.tensor(masks, device="cuda"),
            use_cache=False,
        ).loss

    train = examples["train"]
    total_steps = ((len(train) + 1) // 2) * config["epochs"]
    started = time.monotonic()
    metrics = []
    step = tokens = 0
    for _epoch in range(config["epochs"]):
        random.shuffle(train)
        for index in range(0, len(train), 2):
            batch = train[index : index + 2]
            loss = loss_for(batch)
            loss.backward()
            optimizer.step()
            optimizer.zero_grad()
            step += 1
            tokens += sum(len(x) + len(y) for x, y in batch)
            if step == 1 or step % max(1, total_steps // 50) == 0 or index + 2 >= len(train):
                point = {
                    "step": step,
                    "total_steps": total_steps,
                    "loss": float(loss.detach()),
                    "tokens": tokens,
                    "tokens_per_second": tokens / (time.monotonic() - started),
                }
                if index + 2 >= len(train):
                    model.eval()
                    validation = examples["validation"]
                    with torch.no_grad():
                        point["validation_loss"] = sum(float(loss_for([row])) for row in validation) / len(validation)
                    model.train()
                metrics.append(point)
                print("BOW_METRIC " + json.dumps(point), flush=True)
    # Test prompts have never contributed gradients or validation loss.
    model.eval()
    evaluation = {}
    for variant in ("base", "adapter"):
        correct = total = generated_tokens = 0
        started_eval = time.monotonic()
        with torch.inference_mode(), model.disable_adapter() if variant == "base" else nullcontext():
            for prompt, target in examples["test"]:
                inputs = torch.tensor([prompt], device="cuda")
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
        json.dumps({"curve": metrics, "evaluation": {**evaluation["adapter"], **evaluation}})
    )


if __name__ == "__main__":
    main()
