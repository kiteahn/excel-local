"""Preserved builder for the production RF recovery model.

Trains Random Forest (100 trees, full depth, seed 42) on
qa/nn_router/train.jsonl with the shared featurization and
exports rf_model.json at the repo root for the stdlib voter
(rf_router.py). Training-side only (sklearn); the exported
model is served by pure-Python inference whose parity with
sklearn was verified 560/560 (qa/ml_lab/export_rf.py).

Chosen configuration (evidence in qa/ml_lab/results.json and
the round report): 100 trees = 8.2 MB, held-out 0.703,
corpus action-level 0.883, false-clean 0 — the only zoo model
passing every classifier-level gate bullet.
"""
import json
import sys
from pathlib import Path

import numpy as np
from scipy import sparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'qa' / 'nn_router'))
import common

ACTIONS = common.ACTIONS


def to_matrix(texts):
    rows, cols, vals = [], [], []
    for r, t in enumerate(texts):
        for c, v in common.featurize(t).items():
            rows.append(r); cols.append(c); vals.append(v)
    return sparse.csr_matrix((vals, (rows, cols)), shape=(len(texts), common.DIM))


def main():
    from sklearn.ensemble import RandomForestClassifier
    train = [json.loads(l) for l in (ROOT / 'qa' / 'nn_router' / 'train.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
    X = to_matrix([r['text'] for r in train])
    y = np.array([ACTIONS.index(r['action']) for r in train])
    clf = RandomForestClassifier(n_estimators=100, max_depth=None,
                                 min_samples_leaf=1, max_features=0.05,
                                 n_jobs=2, random_state=42)
    clf.fit(X, y)
    trees = []
    for est in clf.estimators_:
        t = est.tree_
        trees.append({'cl': t.children_left.astype(int).tolist(),
                      'cr': t.children_right.astype(int).tolist(),
                      'f': t.feature.astype(int).tolist(),
                      'th': [float(x) for x in t.threshold],
                      'v': [[float(x) for x in row] for row in t.value[:, 0, :]]})
    model = {'actions': [ACTIONS[int(c)] for c in clf.classes_],
             'dim': common.DIM, 'trees': trees,
             'meta': {'model': 'RandomForest 100 trees, full depth, max_features=0.05, seed 42',
                      'trained_on': 'qa/nn_router/train.jsonl',
                      'builder': 'qa/ml_lab/train_rf.py'}}
    out = ROOT / 'rf_model.json'
    out.write_text(json.dumps(model), encoding='utf-8')
    print(f'wrote {out} ({out.stat().st_size / 1e6:.1f} MB, {len(trees)} trees)')


if __name__ == '__main__':
    main()
