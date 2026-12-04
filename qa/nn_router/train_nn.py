"""Train the router MLP with numpy (training-side only):
hashed n-gram features -> 96 ReLU -> 9-way softmax, Adam, and
export the weights as JSON for the stdlib inference path.

Run: python3 -X utf8 qa/nn_router/train_nn.py
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ACTIONS, DIM, HIDDEN, featurize  # noqa: E402

HERE = Path(__file__).resolve().parent
rng = np.random.default_rng(7)


def load(name):
    rows = [json.loads(l) for l in (HERE / name).read_text(encoding='utf-8').splitlines() if l.strip()]
    X, Y = [], []
    for r in rows:
        feats = featurize(r['text'])
        X.append((list(feats.keys()), list(feats.values())))
        Y.append(ACTIONS.index(r['action']))
    return X, np.array(Y)


def forward(X, W1, b1, W2, b2):
    H = np.zeros((len(X), HIDDEN))
    for i, (idx, val) in enumerate(X):
        if idx:
            H[i] = np.array(val) @ W1[idx]
    H = np.maximum(H + b1, 0)
    Z = H @ W2 + b2
    Z -= Z.max(axis=1, keepdims=True)
    E = np.exp(Z)
    return E / E.sum(axis=1, keepdims=True), H


def accuracy(X, Y, params):
    P, _ = forward(X, *params)
    return float((P.argmax(axis=1) == Y).mean())


Xtr, Ytr = load('train.jsonl')
Xge, Yge = load('general.jsonl')
n = len(Xtr)
W1 = rng.normal(0, 0.35, (DIM, HIDDEN))
b1 = np.zeros(HIDDEN)
W2 = rng.normal(0, 0.35, (HIDDEN, len(ACTIONS)))
b2 = np.zeros(len(ACTIONS))
params = [W1, b1, W2, b2]
m = [np.zeros_like(p) for p in params]
v = [np.zeros_like(p) for p in params]
EPOCHS, BS, LR = 26, 64, 0.02
for epoch in range(EPOCHS):
    order = rng.permutation(n)
    for step, start in enumerate(range(0, n, BS), start=1):
        batch = order[start:start + BS]
        Xb = [Xtr[i] for i in batch]
        Yb = Ytr[batch]
        P, H = forward(Xb, *params)
        G = P.copy()
        G[np.arange(len(batch)), Yb] -= 1
        G /= len(batch)
        gW2 = H.T @ G
        gb2 = G.sum(axis=0)
        dH = (G @ params[2].T) * (H > 0)
        gb1 = dH.sum(axis=0)
        gW1 = np.zeros_like(params[0])
        for i, (idx, val) in enumerate(Xb):
            if idx:
                np.add.at(gW1, idx, np.outer(val, dH[i]))
        grads = [gW1, gb1, gW2, gb2]
        t = epoch * (n // BS) + step
        for j in range(4):
            m[j] = 0.9 * m[j] + 0.1 * grads[j]
            v[j] = 0.999 * v[j] + 0.001 * grads[j] ** 2
            mh = m[j] / (1 - 0.9 ** t)
            vh = v[j] / (1 - 0.999 ** t)
            params[j] -= LR * mh / (np.sqrt(vh) + 1e-8)
    if epoch % 5 == 0 or epoch == EPOCHS - 1:
        print(f'epoch {epoch}: train acc {accuracy(Xtr, Ytr, params):.3f} '
              f'held-out-family acc {accuracy(Xge, Yge, params):.3f}')

# Calibrate temperature on held-out general.jsonl (never on acceptance corpus).
Hge = np.zeros((len(Xge), HIDDEN))
for i, (idx, val) in enumerate(Xge):
    if idx:
        Hge[i] = np.array(val) @ params[0][idx]
Hge = np.maximum(Hge + params[1], 0)
Zge = Hge @ params[2] + params[3]

best_temp, best_nll = 1.0, float('inf')
for temp in (1.0, 1.1, 1.2):
    Zt = Zge / temp
    Zt = Zt - Zt.max(axis=1, keepdims=True)
    Et = np.exp(Zt)
    Pt = Et / Et.sum(axis=1, keepdims=True)
    nll = float(-np.log(np.clip(Pt[np.arange(len(Yge)), Yge], 1e-12, 1.0)).mean())
    if nll < best_nll:
        best_nll, best_temp = nll, temp
print(f'temperature calibration (held-out general.jsonl): best_temp={best_temp} nll={best_nll:.4f}')

weights = {
    'actions': ACTIONS, 'dim': DIM, 'hidden': HIDDEN, 'temperature': best_temp,
    'W1': [[round(float(x), 4) for x in row] for row in params[0]],
    'b1': [round(float(x), 4) for x in params[1]],
    'W2': [[round(float(x), 4) for x in row] for row in params[2]],
    'b2': [round(float(x), 4) for x in params[3]],
}
out = HERE.parents[1] / 'nn_weights.json'
out.write_text(json.dumps(weights), encoding='utf-8')
print('nn_weights.json', f'{out.stat().st_size / 1e6:.2f} MB')
print(f'FINAL train {accuracy(Xtr, Ytr, params):.3f} | held-out families {accuracy(Xge, Yge, params):.3f}')
