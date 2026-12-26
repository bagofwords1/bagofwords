"""Isolated SFT worker. One job over stdin, progress records over stdout."""

import json
import math
import random
import sys
import time
import zipfile
from pathlib import Path

import httpx
import tinker
from transformers import AutoTokenizer


def emit(**event):
    print(json.dumps(event, allow_nan=False), flush=True)


def encode(tokenizer, messages, window):
    """Render each action in its actual context. Never supervise observations or failed actions."""
    history = []
    ids, weights = [], []
    for message in messages:
        entry = {k: message[k] for k in ("role", "content", "tool_calls", "tool_call_id", "name") if k in message}
        entry["content"] = entry.get("content") or ""
        for call in entry.get("tool_calls") or []:
            fn = call["function"]
            if isinstance(fn["arguments"], str):
                fn["arguments"] = json.loads(fn["arguments"])
        supervise = entry["role"] == "assistant" and message.get("train", True)
        history.append(entry)
        if not supervise:
            continue

        def render(items, generate):
            text = tokenizer.apply_chat_template(
                items, tokenize=False, add_generation_prompt=generate, enable_thinking=False
            )
            return tokenizer.encode(text, add_special_tokens=False)

        prefix = render(history[:-1], True)
        full = render(history, False)
        if full[: len(prefix)] != prefix or prefix[: len(ids)] != ids or len(full) > window:
            raise ValueError("template")
        weights.extend([0] * (len(prefix) - len(ids)))
        weights.extend([1] * (len(full) - len(prefix)))
        ids = full
    if not any(weights[1:]):
        raise ValueError("target")
    return ids, weights


def loss(result, batch):
    total = count = 0
    for output, (_, weights) in zip(result.loss_fn_outputs, batch, strict=True):
        for logp, weight in zip(output["logprobs"].data, weights[1:], strict=True):
            if weight:
                total -= logp
                count += 1
    return total / count


def export(client, trainer, destination):
    checkpoint = trainer.save_weights_external("export", ttl_seconds=3600).result().path
    urls = client.create_rest_client().get_external_weights_urls(checkpoint).result().urls
    if not urls:
        raise ValueError("empty export")
    with zipfile.ZipFile(destination, "w") as archive:
        for filename, url in urls.items():
            if Path(filename).is_absolute() or ".." in Path(filename).parts or not url.startswith("https://"):
                raise ValueError("bad checkpoint")
            with httpx.stream("GET", url, timeout=90) as source, archive.open(filename, "w", force_zip64=True) as sink:
                source.raise_for_status()
                for chunk in source.iter_bytes():
                    sink.write(chunk)


def train(key, recipe, dataset, destination):
    emit(phase="encoding")
    tokenizer = AutoTokenizer.from_pretrained(
        recipe["base_model"], revision=recipe["revision"], trust_remote_code=False
    )
    groups = {"train": [], "validation": [], "test": []}
    for row in dataset:
        groups[row["split"]].append(encode(tokenizer, row["messages"], recipe["context_window"]))
    train_rows = groups["train"]
    size = recipe["batch_size"]
    epochs = recipe["epochs"]
    steps = epochs * math.ceil(len(train_rows) / size)
    rate = recipe["training_rate"] / 1_000_000
    tokens = sum(len(ids) - 1 for ids, _ in train_rows) * epochs
    validation = groups["validation"]
    validation_tokens = sum(len(ids) - 1 for ids, _ in validation)
    # Conservatively charge forward-only validation at the training rate.
    if (tokens + epochs * validation_tokens) * rate > recipe["budget_usd"]:
        emit(error="budget")
        return
    emit(phase="connecting", training_tokens=tokens, total_steps=steps)
    with tinker.ServiceClient(api_key=key) as client:
        trainer = client.create_lora_training_client(
            base_model=recipe["base_model"], rank=recipe["rank"], seed=17
        ).result()
        optimizer = tinker.AdamParams(learning_rate=recipe["learning_rate"], grad_clip_norm=1.0)
        step = billed = 0
        rng = random.Random(17)

        def data(batch):
            return [
                tinker.Datum(
                    model_input=tinker.ModelInput.from_ints(ids[:-1]),
                    loss_fn_inputs={"target_tokens": ids[1:], "weights": weights[1:]},
                )
                for ids, weights in batch
            ]

        for epoch in range(epochs):
            rng.shuffle(train_rows)
            for start in range(0, len(train_rows), size):
                batch = train_rows[start : start + size]
                started = time.monotonic()
                count = sum(len(ids) - 1 for ids, _ in batch)
                result = trainer.forward_backward(data(batch), loss_fn="cross_entropy").result()
                trainer.optim_step(optimizer).result()
                step += 1
                billed += count
                point = dict(
                    step=step,
                    total_steps=steps,
                    epoch=epoch + 1,
                    loss=loss(result, batch),
                    tokens_per_second=count / (time.monotonic() - started),
                )
                if start + size >= len(train_rows):
                    val = trainer.forward(data(validation), loss_fn="cross_entropy").result()
                    point["validation_loss"] = loss(val, validation)
                    billed += validation_tokens
                emit(phase="training", point=point, estimated_training_usd=billed * rate)
        emit(phase="saving")
        path = trainer.save_weights_for_sampler(name="adapter").result().path
        emit(phase="exporting", artifact=path)
        try:
            export(client, trainer, destination)
            emit(exported=True)
        except Exception:
            emit(exported=False)
    emit(phase="trained")


if __name__ == "__main__":
    try:
        train(**json.load(sys.stdin))
    except Exception as exc:
        emit(error=type(exc).__name__)
        sys.exit(1)
