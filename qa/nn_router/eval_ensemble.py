# -*- coding: utf-8 -*-
"""Prototype: MLP vs kNN vs ensemble (agreement-gated) on the same
featurization. kNN memorizes surface forms — on template-family
data it often beats a small MLP on real phrasings. Pure numpy/
stdlib prototype; nothing here touches production.

Eval surfaces: held-out phrase families (general.jsonl) and the
57-case hand-written base corpus (NN-alone accuracy)."""
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE.parent))

from common import ACTIONS, featurize  # noqa: E402
from nn_infer import predict as mlp_predict  # noqa: E402


def vec(feats):
    return feats


def cosine(a, b):
    if len(a) > len(b):
        a, b = b, a
    dot = sum(v * b.get(k, 0.0) for k, v in a.items())
    na = sum(v * v for v in a.values()) ** 0.5
    nb = sum(v * v for v in b.values()) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


train = [json.loads(l) for l in (HERE / 'train.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
TRAIN_V = [(vec(featurize(r['text'])), r['action']) for r in train]
print(f'kNN index: {len(TRAIN_V)} training vectors')


def knn_predict(text, k=7):
    q = vec(featurize(text))
    scored = sorted(((cosine(q, v), a) for v, a in TRAIN_V), reverse=True)[:k]
    votes = Counter()
    for sim, action in scored:
        votes[action] += max(sim, 0.0)
    total = sum(votes.values()) or 1.0
    best, share = votes.most_common(1)[0]
    return best, share / total, scored[0][0]


def ensemble_predict(text):
    m_action, m_conf = mlp_predict(text)
    k_action, k_share, k_sim = knn_predict(text)
    if m_action == k_action:
        return m_action, max(m_conf, k_share), 'agree'
    # Disagreement: trust kNN only when its nearest neighbour is a
    # very close surface match; otherwise fall back to the MLP when
    # it is confident, else abstain.
    if k_sim >= 0.92:
        return k_action, k_share, 'knn-close'
    if m_conf >= 0.85:
        return m_action, m_conf, 'mlp-conf'
    return 'none', 0.0, 'abstain'


def evaluate(rows, label_of):
    stats = {}
    for name, fn in [('mlp', lambda t: mlp_predict(t)),
                     ('knn', lambda t: knn_predict(t)[:2]),
                     ('ensemble', lambda t: ensemble_predict(t)[:2])]:
        ok = 0
        for r in rows:
            action, _ = fn(r['text'])
            if action == label_of(r):
                ok += 1
        stats[name] = ok / len(rows)
    return stats


gen = [json.loads(l) for l in (HERE / 'general.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
print('held-out families:', {k: f'{v:.1%}' for k, v in evaluate(gen, lambda r: r['action']).items()})

import intel_eval  # noqa: E402
base = [{'text': p, 'action': exp} for p, _, _, exp, _ in intel_eval.CASES if exp != 'clarify']
print(f'base corpus action cases (n={len(base)}):',
      {k: f'{v:.1%}' for k, v in evaluate(base, lambda r: r['action']).items()})
