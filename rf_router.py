# -*- coding: utf-8 -*-
"""Random Forest recovery voter (ML lab 2026-11-29) — pure
Python stdlib inference over an exported sklearn forest
(rf_model.json, built by qa/ml_lab/train_rf.py).

Why a forest: in the model-zoo comparison (qa/ml_lab/) it was
the only candidate passing every pre-registered classifier
gate — held-out families 0.703 vs the MLP's 0.636, corpus
action-level 0.883 vs 0.792, and ZERO false-'clean'
predictions. Tree traversal needs no numeric libraries, so
inference stays stdlib-only; parity with sklearn was verified
560/560 prompts before wiring.

This module only PREDICTS (action, probability). Whether a
prediction may route is the caller's decision (ai_client
holds the gates), exactly like the MLP and kNN voters.
"""
import json
from pathlib import Path

_MODEL_PATH = Path(__file__).resolve().parent / 'rf_model.json'
_cache = None


def _load():
    global _cache
    if _cache is None:
        _cache = json.loads(_MODEL_PATH.read_text(encoding='utf-8'))
    return _cache


def predict_rf(text):
    """Return (action, probability) or None when the model is
    unavailable. Never raises to the caller."""
    try:
        import nn_router
        model = _load()
        feats = nn_router._featurize(text, model['dim'])
        totals = [0.0] * len(model['actions'])
        for tree in model['trees']:
            node = 0
            cl, cr, f, th = tree['cl'], tree['cr'], tree['f'], tree['th']
            while cl[node] != -1:
                node = cr[node] if feats.get(f[node], 0.0) > th[node] else cl[node]
            leaf = tree['v'][node]
            s = sum(leaf) or 1.0
            for i, x in enumerate(leaf):
                totals[i] += x / s
        n = len(model['trees'])
        probs = [x / n for x in totals]
        best = max(range(len(probs)), key=lambda i: probs[i])
        return model['actions'][best], probs[best]
    except Exception:
        return None
