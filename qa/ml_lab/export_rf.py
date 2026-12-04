"""Export the winning Random Forest to a stdlib-servable JSON
and verify parity between sklearn inference and a pure-Python
traversal of the exported trees (the production candidate).

Run from repo root:  python3 qa/ml_lab/export_rf.py
"""
import json
import sys
import time
from pathlib import Path

import numpy as np
from scipy import sparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qa' / 'nn_router'))
import common

ACTIONS = common.ACTIONS


def to_matrix(texts):
    rows, cols, vals = [], [], []
    for r, t in enumerate(texts):
        for c, v in common.featurize(t).items():
            rows.append(r); cols.append(c); vals.append(v)
    return sparse.csr_matrix((vals, (rows, cols)), shape=(len(texts), common.DIM))


def export_forest(clf):
    trees = []
    for est in clf.estimators_:
        t = est.tree_
        trees.append({
            'cl': t.children_left.astype(int).tolist(),
            'cr': t.children_right.astype(int).tolist(),
            'f': t.feature.astype(int).tolist(),
            'th': [float(x) for x in t.threshold],
            'v': [[float(x) for x in row] for row in t.value[:, 0, :]],
        })
    return {'actions': [ACTIONS[int(c)] for c in clf.classes_], 'dim': common.DIM, 'trees': trees}


def stdlib_predict(model, feats):
    """Pure-Python RF inference over a sparse feature dict."""
    totals = [0.0] * len(model['actions'])
    for tree in model['trees']:
        node = 0
        while tree['cl'][node] != -1:
            f = tree['f'][node]
            node = tree['cr'][node] if feats.get(f, 0.0) > tree['th'][node] else tree['cl'][node]
        leaf = tree['v'][node]
        s = sum(leaf) or 1.0
        for i, x in enumerate(leaf):
            totals[i] += x / s
    n = len(model['trees'])
    probs = [x / n for x in totals]
    best = max(range(len(probs)), key=lambda i: probs[i])
    return model['actions'][best], probs[best]


def main():
    from sklearn.ensemble import RandomForestClassifier
    train = [json.loads(l) for l in (ROOT / 'qa' / 'nn_router' / 'train.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
    general = [json.loads(l) for l in (ROOT / 'qa' / 'nn_router' / 'general.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
    X = to_matrix([r['text'] for r in train])
    y = np.array([ACTIONS.index(r['action']) for r in train])

    for label, params in [('full-depth', {'n_estimators': 300, 'max_depth': None, 'min_samples_leaf': 1}),
                          ('depth24', {'n_estimators': 300, 'max_depth': 24, 'min_samples_leaf': 2})]:
        clf = RandomForestClassifier(n_jobs=2, random_state=42, **params)
        clf.fit(X, y)
        model = export_forest(clf)
        blob = json.dumps(model)
        nodes = sum(len(t['cl']) for t in model['trees'])
        # parity on held-out + a slice of train
        texts = [r['text'] for r in general] + [r['text'] for r in train[:200]]
        Xq = to_matrix(texts)
        sk = [ACTIONS[i] for i in clf.predict(Xq)]
        mine = [stdlib_predict(model, common.featurize(t))[0] for t in texts]
        agree = sum(1 for a, b in zip(sk, mine) if a == b)
        held = sum(1 for a, r in zip(mine, general) if a == r['action'])
        t0 = time.time()
        for t in texts[:100]:
            stdlib_predict(model, common.featurize(t))
        lat = (time.time() - t0) / 100 * 1000
        print(f'{label}: json {len(blob)/1e6:.1f} MB | nodes {nodes} | parity {agree}/{len(texts)} | '
              f'heldout {held}/{len(general)} | stdlib latency {lat:.2f} ms/prompt')
        if label == 'depth24':
            (ROOT / 'qa' / 'ml_lab' / 'rf_model.json').write_text(blob, encoding='utf-8')
            print('saved qa/ml_lab/rf_model.json (depth24)')


if __name__ == '__main__':
    main()
