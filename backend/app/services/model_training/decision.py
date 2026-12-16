"""Small CPU decision heads with a shared, stateless feature encoder."""

import re
from collections import Counter

import numpy as np
from sklearn.feature_extraction import FeatureHasher
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, log_loss, roc_auc_score

_ENCODER = FeatureHasher(n_features=8192, input_type="dict", alternate_sign=True)


def features(record, scales):
    result = {}
    for column, value in record.items():
        if value is None:
            result[f"{column}:missing"] = 1
        elif column in scales:
            mean, std = scales[column]
            if not isinstance(value, (int, float)):
                raise ValueError(f"Expected numbers for {column}")
            result[column] = (value - mean) / std
        else:
            words = re.findall(r"\w+", str(value).casefold())
            for word in set(words):
                result[f"{column}:{word}"] = 1
    return result


def encode(records, scales):
    return _ENCODER.transform(features(record, scales) for record in records)


def fit(rows):
    splits = {name: [r for r in rows if r["split"] == name] for name in ("train", "validation", "test")}
    train = splits["train"]
    labels = [row["label"] for row in train]
    classes = set(labels)
    if not 2 <= len(classes) <= 64 or any(r["label"] not in classes for r in rows):
        raise ValueError("Use 2–64 classes with every class represented in the training split")
    scales = {}
    for key in train[0]["inputs"]:
        values = [r["inputs"][key] for r in train if r["inputs"][key] is not None]
        if values and all(isinstance(v, (float, int)) for v in values):
            scales[key] = [float(np.mean(values)), float(np.std(values)) or 1.0]
    matrices = {k: encode([r["inputs"] for r in part], scales) for k, part in splits.items()}
    targets = {k: [r["label"] for r in part] for k, part in splits.items()}
    candidates = []
    for strength in (0.1, 1.0, 10.0):
        model = LogisticRegression(C=strength, max_iter=300).fit(matrices["train"], labels)
        loss = log_loss(targets["validation"], model.predict_proba(matrices["validation"]), labels=model.classes_)
        candidates.append((loss, model))
    validation_loss, best = min(candidates, key=lambda item: item[0])
    actual = targets["test"]
    baseline = Counter(labels).most_common(1)[0][0]
    evaluation = {
        "total": len(actual),
        "correct": int(np.sum(best.predict(matrices["test"]) == actual)),
        "base": {"total": len(actual), "correct": actual.count(baseline)},
        "validation_loss": validation_loss,
        "accuracy": float(accuracy_score(actual, best.predict(matrices["test"]))),
    }
    if len(best.classes_) == 2 and len(set(actual)) == 2:
        evaluation["auc"] = float(roc_auc_score(actual, best.predict_proba(matrices["test"])[:, 1]))
    # Store only JSON numeric parameters. Never deserialize executable estimator objects.
    head = {
        "classes": best.classes_.tolist(),
        "coef": best.coef_.tolist(),
        "intercept": best.intercept_.tolist(),
        "scales": scales,
    }
    return head, evaluation


def predict(head, records):
    model = LogisticRegression()
    model.classes_ = np.asarray(head["classes"])
    model.coef_ = np.asarray(head["coef"])
    model.intercept_ = np.asarray(head["intercept"])
    probabilities = model.predict_proba(encode(records, head["scales"]))
    return [
        {
            "prediction": head["classes"][int(np.argmax(row))],
            **{f"probability_{label}": float(p) for label, p in zip(head["classes"], row, strict=True)},
        }
        for row in probabilities
    ]
