"""Cheap references on a frozen split, and the rule a trained model must meet to ship.

Two references are scored before any training: the majority class, and a
hashed-words logistic regression that needs no transformer. The second is also
a trainable engine of its own (``engine="words"``), so "the simple model is
enough" is something a run can act on.
"""

import math
import random
import re
import time
from collections import Counter

import numpy as np

ENGINE = "words"
MIN_HOLDOUT = 50  # A smaller test split is too noisy on its own: cross-validate as well.
MIN_GATE = 30  # Fewer evaluated cases than this cannot show a model beats anything.
FOLDS = 5
_FEATURES = 8192


def wilson(correct, total, z=1.96):
    """95% score interval for a proportion. Honest at small n, unlike mean ± error."""
    if not total:
        return [0.0, 1.0]
    p = correct / total
    spread = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    low, high = ((p + z * z / (2 * total) + sign * spread) / (1 + z * z / total) for sign in (-1, 1))
    return [max(0.0, low), min(1.0, high)]


def summary(actual, predicted):
    actual, predicted = list(actual), list(predicted)
    correct = sum(a == b for a, b in zip(actual, predicted, strict=True))
    f1 = [
        2 * sum(a == b == c for a, b in zip(actual, predicted, strict=True)) / (actual.count(c) + predicted.count(c))
        for c in set(actual) | set(predicted)
    ]
    total = len(actual)
    return {
        "correct": correct,
        "total": total,
        "accuracy": correct / total if total else 0.0,
        "macro_f1": sum(f1) / len(f1) if f1 else 0.0,
        "interval": wilson(correct, total),
    }


def primary_metric(labels):
    """Raw accuracy rewards always answering the common class once one dominates."""
    counts = list(labels.values())
    return "macro_f1" if max(counts) / sum(counts) > 0.6 else "accuracy"


def folds(rows, k=FOLDS):
    """Whole groups per fold, so one conversation never sits on both sides."""
    keys = [str(row.get("group", i)) for i, row in enumerate(rows)]
    groups = sorted(set(keys))
    if len(groups) < 2:
        return []
    random.Random(17).shuffle(groups)
    k = min(k, len(groups))
    bucket = {group: i % k for i, group in enumerate(groups)}
    return [np.array([i for i, key in enumerate(keys) if bucket[key] == f]) for f in range(k)]


def needs_cross_validation(rows):
    return sum(row["split"] == "test" for row in rows) < MIN_HOLDOUT and len(folds(rows)) >= 2


def cross_validate(rows, fit_predict):
    """Pooled out-of-fold score. ``fit_predict(train, held_out)`` returns labels for ``held_out``."""
    actual, predicted, per_fold = [], [], []
    everything = np.arange(len(rows))
    for held_out in folds(rows):
        train = np.setdiff1d(everything, held_out)
        labels = [rows[i]["label"] for i in held_out]
        guesses = list(fit_predict(train, held_out))
        actual += labels
        predicted += guesses
        per_fold.append(sum(a == b for a, b in zip(labels, guesses, strict=True)) / len(labels))
    return {**summary(actual, predicted), "folds": len(per_fold), "fold_accuracy": per_fold}


def _scales(records):
    scales = {}
    for key in records[0]:
        values = [r[key] for r in records if r.get(key) is not None]
        if values and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            scales[key] = [float(np.mean(values)), float(np.std(values)) or 1.0]
    return scales


def _encode(records, scales):
    from sklearn.feature_extraction import FeatureHasher

    def features(record):
        result = {}
        for column, value in record.items():
            if value is None:
                result[f"{column}:missing"] = 1
            elif column in scales and isinstance(value, (int, float)) and not isinstance(value, bool):
                mean, std = scales[column]
                result[column] = (value - mean) / std
            else:
                for word in set(re.findall(r"\w+", str(value).casefold())):
                    result[f"{column}:{word}"] = 1
        return result

    return FeatureHasher(n_features=_FEATURES, input_type="dict").transform(features(r) for r in records)


def _fit(records, labels, strength=1.0):
    from sklearn.linear_model import LogisticRegression

    scales = _scales(records)
    model = LogisticRegression(C=strength, max_iter=300).fit(_encode(records, scales), labels)
    used = np.flatnonzero(np.any(model.coef_ != 0, axis=0))
    # JSON numbers only, and only the hashed columns that carry weight.
    return {
        "engine": ENGINE,
        "classes": model.classes_.tolist(),
        "columns": used.tolist(),
        "coef": model.coef_[:, used].tolist(),
        "intercept": model.intercept_.tolist(),
        "scales": scales,
        "strength": strength,
    }


def probabilities(head, records):
    from sklearn.linear_model import LogisticRegression

    model = LogisticRegression()
    model.classes_ = np.asarray(head["classes"])
    coef = np.zeros((len(head["coef"]), _FEATURES))
    coef[:, head["columns"]] = np.asarray(head["coef"]).reshape(len(head["coef"]), -1)
    model.coef_, model.intercept_ = coef, np.asarray(head["intercept"])
    return model.predict_proba(_encode(records, head["scales"]))


def _predict(head, records):
    return [head["classes"][i] for i in probabilities(head, records).argmax(1)]


def _words(rows, train, held_out, strength=1.0):
    labels = [rows[i]["label"] for i in train]
    if len(set(labels)) < 2:
        return [labels[0]] * len(held_out)
    return _predict(_fit([rows[i]["inputs"] for i in train], labels, strength), [rows[i]["inputs"] for i in held_out])


def _majority(rows, train, held_out):
    return [Counter(rows[i]["label"] for i in train).most_common(1)[0][0]] * len(held_out)


def fit(rows, recipe=None, progress=lambda _: None):
    """Train the words engine with the same contract as the transformer head."""
    started = time.monotonic()
    part = {name: [i for i, r in enumerate(rows) if r["split"] == name] for name in ("train", "validation", "test")}
    labels = [rows[i]["label"] for i in part["train"]]
    if not 2 <= len(set(labels)) <= 64 or any(r["label"] not in set(labels) for r in rows):
        raise ValueError("Use 2–64 classes with every label represented in the training split")
    inputs = [rows[i]["inputs"] for i in part["train"]]
    candidates = []
    for strength in (0.1, 1.0, 10.0):
        head = _fit(inputs, labels, strength)
        held = part["validation"] or part["train"]
        proba = probabilities(head, [rows[i]["inputs"] for i in held])
        index = [head["classes"].index(rows[i]["label"]) for i in held]
        loss = float(-np.log(np.maximum(proba[np.arange(len(held)), index], 1e-12)).mean())
        candidates.append((loss, strength, head))
        progress({"sweep": [{"strength": s, "validation_loss": v} for v, s, _ in candidates]})
    loss, strength, head = min(candidates, key=lambda item: item[0])
    started_scoring = time.monotonic()
    predicted = _predict(head, [rows[i]["inputs"] for i in part["test"]])
    elapsed = time.monotonic() - started_scoring
    actual = [rows[i]["label"] for i in part["test"]]
    majority = Counter(labels).most_common(1)[0][0]
    evaluation = {
        **summary(actual, predicted),
        "predictions": predicted,
        "base": {"correct": actual.count(majority), "total": len(actual)},
        "validation_loss": loss,
        "latency_ms": 1000 * elapsed / max(1, len(actual)),
        "seconds": time.monotonic() - started,
    }
    if needs_cross_validation(rows):
        evaluation["cv"] = cross_validate(rows, lambda a, b: _words(rows, a, b, strength))
    return head, evaluation


def evaluate(rows):
    """Score both references on the frozen split, before any training."""
    train = np.array([i for i, r in enumerate(rows) if r["split"] == "train"])
    test = np.array([i for i, r in enumerate(rows) if r["split"] == "test"])
    actual = [rows[i]["label"] for i in test]
    result = {
        "majority": {"test": summary(actual, _majority(rows, train, test))},
        ENGINE: {"test": summary(actual, _words(rows, train, test))},
    }
    if needs_cross_validation(rows):
        result["majority"]["cv"] = cross_validate(rows, lambda a, b: _majority(rows, a, b))
        result[ENGINE]["cv"] = cross_validate(rows, lambda a, b: _words(rows, a, b))
    for row in result.values():
        for part in row.values():
            part.pop("fold_accuracy", None)
    return result


def verdict(recipe, metrics):
    """Whether a trained run earned deployment. Pure, so every surface agrees.

    A model must clear the floor (the majority class, or the untuned base for
    an adapter) by more than its own sampling error: three chance-level models
    on 120 cases routinely land a few points apart, and "higher" alone would
    ship the lucky one. It must also not score below the simple words model,
    which is deployable itself. Tying it passes: the cheaper engine would do
    as well, which is advice, not a defect.
    """
    scored = metrics.get("evaluation_bow") or metrics.get("evaluation") or {}
    if not scored.get("total"):
        return {"passed": False, "reason": "not_evaluated"}
    if recipe.get("model_type") == "decision":
        metric = recipe.get("primary_metric", "accuracy")
        references = metrics.get("baselines") or {}
        basis = "cv" if scored.get("cv") and references and all("cv" in r for r in references.values()) else "test"
        model = scored["cv"] if basis == "cv" else scored
        if references:
            scores = {name: row[basis][metric] for name, row in references.items()}
        else:  # Runs drafted before references were recorded carry only the majority count.
            metric = "accuracy"
            scores = {"majority": scored["base"]["correct"] / scored["base"]["total"]}
        floor = "majority"
        value = model.get(metric, model["correct"] / model["total"])
    else:
        metric, basis, model, floor = "accuracy", "test", scored, "base"
        base = scored.get("base") or {}
        if not base.get("total"):
            return {"passed": False, "reason": "not_evaluated"}
        value = scored["correct"] / scored["total"]
        scores = {"base": base["correct"] / base["total"]}
    # Half-width of the accuracy interval, applied to whichever metric is judged.
    margin = model["correct"] / model["total"] - wilson(model["correct"], model["total"])[0]
    result = {
        "metric": metric,
        "basis": basis,
        "model": value,
        "margin": margin,
        "baselines": scores,
        "total": model["total"],
    }
    best = max(scores.values())
    if model["total"] < MIN_GATE:
        return {**result, "passed": False, "reason": "too_few_cases"}
    if value - margin <= scores[floor]:
        return {**result, "passed": False, "reason": "not_above_floor"}
    if value < best:
        return {**result, "passed": False, "reason": "below_simple_baseline"}
    return {**result, "passed": True, "reason": "matches_simple_baseline" if value == best else "beats_baselines"}
