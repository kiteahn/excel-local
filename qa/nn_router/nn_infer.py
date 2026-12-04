"""Stdlib-only inference for the NN router — this is the form the
model would take inside the app (no numpy, no dependencies):
sparse hashed n-grams -> hidden ReLU -> softmax, plus a confidence
score the caller can gate on.
"""
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import featurize  # noqa: E402

_W = None


def _load():
    global _W
    if _W is None:
        _W = json.loads((Path(__file__).resolve().parents[2] / 'nn_weights.json').read_text(encoding='utf-8'))
    return _W


def predict(text):
    """Returns (action, confidence). 'none' is a real class: the
    request looks out of scope for every action."""
    w = _load()
    feats = featurize(text)
    hidden = list(w['b1'])
    for idx, val in feats.items():
        row = w['W1'][idx]
        for j in range(w['hidden']):
            hidden[j] += val * row[j]
    hidden = [h if h > 0 else 0.0 for h in hidden]
    logits = list(w['b2'])
    for j, h in enumerate(hidden):
        if h:
            row = w['W2'][j]
            for k in range(len(logits)):
                logits[k] += h * row[k]
    temp = w.get('temperature') or 1.0
    logits = [x / temp for x in logits]
    top = max(logits)
    exps = [math.exp(x - top) for x in logits]
    total = sum(exps)
    probs = [e / total for e in exps]
    best = max(range(len(probs)), key=lambda i: probs[i])
    return w['actions'][best], probs[best]
