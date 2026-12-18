"""One frozen Qwen transformer per process. Store only each task's small neural head."""

import json
import threading
import time
from collections import Counter
from functools import lru_cache

import numpy as np

from app.services.model_training import baselines

BASE_MODEL = "Qwen/Qwen2.5-0.5B-Instruct"
REVISION = "7ae557604adf67be50417f59c2c2f167def9a775"
PROVIDER = "bow_decision"
BATCH = 8
_device_lock = threading.Lock()


LIMIT = 2048
UNAVAILABLE = (
    "The Qwen head needs the decision-training extra on the backend. "
    "Draft again with engine=words to train without a transformer."
)


def available():
    """Whether this backend can run the transformer at all. The words engine never needs it."""
    from importlib.util import find_spec

    return all(find_spec(name) for name in ("torch", "transformers"))


@lru_cache(maxsize=1)
def _tokenizer():
    try:
        from transformers import AutoTokenizer
    except ImportError as exc:
        raise ValueError(UNAVAILABLE) from exc
    return AutoTokenizer.from_pretrained(BASE_MODEL, revision=REVISION, padding_side="left")


@lru_cache(maxsize=1)
def backbone():
    tokenizer = _tokenizer()
    try:
        import torch
        from transformers import AutoModel
    except ImportError as exc:
        raise ValueError(UNAVAILABLE) from exc
    device = "cuda" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else "cpu"
    model = AutoModel.from_pretrained(
        BASE_MODEL,
        revision=REVISION,
        use_safetensors=True,
        dtype=torch.float32 if device == "cpu" else torch.float16,
    )
    return tokenizer, model.requires_grad_(False).eval().to(device)


def _text(record):
    return json.dumps(record, ensure_ascii=False, sort_keys=True) + "\nDecision:"


def token_counts(records):
    """Length of each example as the encoder will see it, or None when no tokenizer is installed.

    Only the tokenizer loads here, so a draft can refuse over-long examples
    before a job starts instead of failing part-way through encoding.
    """
    try:
        tokenizer = _tokenizer()
    except (ValueError, OSError):
        return None
    return [len(ids) for ids in tokenizer([_text(r) for r in records])["input_ids"]]


def compatible(head_or_recipe):
    """A stored head or recipe this build can still run."""
    item = head_or_recipe or {}
    return item.get("engine") == baselines.ENGINE or item.get("revision") == REVISION


def encode_batch(records):
    """Last contextual state at a common end marker. Never truncate evidence silently."""
    with _device_lock:
        tokenizer, model = backbone()
        import torch

        texts = [_text(r) for r in records]
        batch = tokenizer(texts, padding=True, return_tensors="pt", return_attention_mask=True)
        if batch.input_ids.shape[1] > LIMIT:
            raise ValueError(f"An example exceeds {LIMIT} tokens. Select shorter evidence in create_data.")
        count = int(batch.attention_mask.sum())
        batch = batch.to(model.device)
        with torch.inference_mode():
            pos = (batch.attention_mask.cumsum(-1) - 1).clamp_min(0)
            hidden = model(**batch, position_ids=pos, use_cache=False).last_hidden_state[:, -1]
            return hidden.float().cpu().numpy(), count


def _forward(x, params):
    w, b, out, bias = params
    hidden = np.tanh(x @ w + b)
    logits = hidden @ out + bias
    exp = np.exp(logits - logits.max(1, keepdims=True))
    return hidden, exp / exp.sum(1, keepdims=True)


def _normalize(x, mean, scale):
    return np.clip((x - mean) / scale, -5, 5)


def probabilities(head, records):
    if head.get("engine") == baselines.ENGINE:
        return baselines.probabilities(head, records)
    if head.get("revision") != REVISION:
        raise ValueError("Incompatible checkpoint. Retrain this decision model.")
    x, _ = encode_batch(records)
    x = _normalize(x, np.array(head["mean"]), np.array(head["scale"]))
    return _forward(x, [np.asarray(p) for p in head["parameters"]])[1]


def validate_call(head, recipe, question, values):
    """A task head is bound to one question, label vocabulary and input schema."""
    if question["q"].strip() != recipe["question"].strip():
        raise ValueError("Use the exact question saved with the deployed decision model")
    if question["type"] == "predicate":
        labels = {"True", "False"}
    elif question["type"] == "choice":
        labels = {pair[0] for pair in question["choices"]}
    else:
        labels = {str(i) for i in range(question["low"], question["high"] + 1)}
    if labels != set(head["classes"]):
        raise ValueError("Use the trained labels for this question")
    for row in values:
        if row is not None and (not isinstance(row, dict) or set(row) != set(recipe["input_columns"])):
            raise ValueError("Pass a DataFrame with exactly the trained input columns")


def _train(x, y, train, val, classes, lr, epochs, patience=None, on_epoch=None):
    """Adam on a two-layer head. With ``val`` it stops early and returns the best checkpoint."""
    target = np.eye(classes)[y]
    rng = np.random.default_rng(17)
    width = min(32, x.shape[1] * 4)
    params = [
        rng.normal(size=(x.shape[1], width)) / np.sqrt(x.shape[1]),
        np.zeros(width),
        np.zeros((width, classes)),
        np.zeros(classes),
    ]
    m, v = [np.zeros_like(p) for p in params], [np.zeros_like(p) for p in params]
    curve, best, best_loss, best_epoch, step = [], None, float("inf"), 0, 0

    def loss(indices):
        proba = _forward(x[indices], params)[1]
        return float(-np.log(np.maximum(proba[np.arange(len(indices)), y[indices]], 1e-12)).mean())

    for epoch in range(epochs + 1):
        if epoch:
            order = rng.permutation(train)
            for start in range(0, len(order), 32):
                idx = order[start : start + 32]
                h, p = _forward(x[idx], params)
                dz = (p - target[idx]) / len(idx)
                dh = (dz @ params[2].T) * (1 - h * h)
                step += 1
                for k, grad in enumerate((x[idx].T @ dh, dh.sum(0), h.T @ dz, dz.sum(0))):
                    m[k] = 0.9 * m[k] + 0.1 * grad
                    v[k] = 0.999 * v[k] + 0.001 * grad**2
                    params[k] -= lr * (m[k] / (1 - 0.9**step)) / (np.sqrt(v[k] / (1 - 0.999**step)) + 1e-8)
        if val is None:
            continue
        validation = loss(val)
        curve.append({"step": epoch, "total_steps": epochs, "loss": loss(train), "validation_loss": validation})
        if on_epoch:
            on_epoch(curve)
        if epoch and validation < best_loss:
            best_loss, best_epoch, best = validation, epoch, [p.copy() for p in params]
        if patience and epoch - best_epoch >= patience:
            break
    return (best, best_epoch, best_loss, curve) if val is not None else (params, epochs, None, curve)


def fit(rows, recipe, progress):
    """Fit a two-layer task head. Validation picks the learning rate and the stopping epoch.

    The transformer runs once per example; every candidate and every
    cross-validation fold then trains on those cached states, which is why a
    small sweep and k-fold scoring cost seconds.
    """
    started = time.monotonic()
    classes = sorted({r["label"] for r in rows if r["split"] == "train"})
    if not 2 <= len(classes) <= 64 or any(r["label"] not in classes for r in rows):
        raise ValueError("Use 2–64 classes with every label represented in the training split")
    splits = {s: np.array([i for i, r in enumerate(rows) if r["split"] == s]) for s in ("train", "validation", "test")}
    train, val, test = splits.values()
    matrix, tokens = [], 0
    for start in range(0, len(rows), BATCH):
        batch = rows[start : start + BATCH]
        states, count = encode_batch([r["inputs"] for r in batch])
        matrix.append(states)
        tokens += count
        seconds = max(0.001, time.monotonic() - started)
        done = start + len(batch)
        progress(
            {
                "encoded": done,
                "encoding_tokens_per_second": tokens / seconds,
                "eta_seconds": seconds * (len(rows) - done) / done,
            }
        )
    raw = np.concatenate(matrix)

    def scaled(reference):
        mean = raw[reference].mean(0)
        scale = np.maximum(raw[reference].std(0), 1e-5)
        return mean, scale, _normalize(raw, mean, scale)

    mean, scale, x = scaled(train)
    y = np.array([classes.index(r["label"]) for r in rows])
    epochs = recipe.get("max_epochs") or recipe.get("epochs") or 300
    patience = recipe.get("patience")
    rates = recipe.get("learning_rates") or [recipe["learning_rate"]]
    sweep, chosen = [], None
    for lr in rates:
        params, epoch, loss, curve = _train(
            x, y, train, val, len(classes), lr, epochs, patience, lambda c: progress({"curve": list(c)})
        )
        if params is None:
            continue
        sweep.append({"learning_rate": lr, "validation_loss": loss, "epoch": epoch})
        if chosen is None or loss < chosen[2]:
            chosen = (params, epoch, loss, curve, lr)
    if chosen is None:
        raise ValueError("Invalid loss during training")
    params, best_epoch, _, curve, lr = chosen
    progress({"curve": list(curve), "sweep": sweep})
    best = {
        "revision": REVISION,
        "classes": classes,
        "epoch": best_epoch,
        "mean": mean.tolist(),
        "scale": scale.tolist(),
        "parameters": [w.tolist() for w in params],
    }
    # Measure actual warm inference including tokenization and the transformer.
    t = time.monotonic()
    scores = np.concatenate(
        [probabilities(best, [rows[i]["inputs"] for i in test[j : j + BATCH]]) for j in range(0, len(test), BATCH)]
    )
    elapsed = time.monotonic() - t
    actual = [classes[i] for i in y[test]]
    predicted = [classes[i] for i in scores.argmax(1)]
    majority = classes[Counter(y[train]).most_common(1)[0][0]]
    evaluation = {
        **baselines.summary(actual, predicted),
        "predictions": predicted,
        "base": {"correct": actual.count(majority), "total": len(test)},
        "latency_ms": 1000 * elapsed / len(test),
        "best_epoch": best_epoch,
        "learning_rate": lr,
        "sweep": sweep,
        "seconds": time.monotonic() - started,
    }
    if baselines.needs_cross_validation(rows):
        # Same hyperparameters, refit per fold on the cached states. Each fold
        # is normalized from its own training part only.
        def fold(fit_on, held_out):
            _, _, xs = scaled(fit_on)
            weights = _train(xs, y, fit_on, None, len(classes), lr, best_epoch)[0]
            return [classes[i] for i in _forward(xs[held_out], weights)[1].argmax(1)]

        evaluation["cv"] = baselines.cross_validate(rows, fold)
    for key in ("teacher", "baseline"):
        pairs = [(rows[i].get(key), rows[i]["label"]) for i in test if rows[i].get(key) is not None]
        if pairs:
            evaluation[key] = {"correct": sum(a == b for a, b in pairs), "total": len(pairs)}
    evaluation["seconds"] = time.monotonic() - started
    return best, evaluation
