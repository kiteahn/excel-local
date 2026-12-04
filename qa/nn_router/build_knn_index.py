# -*- coding: utf-8 -*-
"""Build knn_index.json (repo root) from the committed training set.
Each example: [action_idx, [[feature, weight], ...], [word_feature, ...]].
Word features are stored separately so the production module can
build its candidate postings without re-tokenizing training texts.

Run: python3 -X utf8 qa/nn_router/build_knn_index.py
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))
from common import ACTIONS, DIM, featurize, fold  # noqa: E402
import nn_router as prod  # noqa: E402


def word_features(text):
    words = fold(text).split()
    out = set()
    for w in words:
        out.add(prod._hash('w' + w, DIM))
    for a, b in zip(words, words[1:]):
        out.add(prod._hash('b' + a + ' ' + b, DIM))
    return sorted(out)


def main():
    rows = [json.loads(l) for l in (HERE / 'train.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
    examples = []
    for r in rows:
        feats = featurize(r['text'])
        packed = [[i, round(w, 4)] for i, w in sorted(feats.items())]
        examples.append([ACTIONS.index(r['action']), packed, word_features(r['text'])])
    payload = {'actions': ACTIONS, 'dim': DIM, 'k': 7, 'stage1': 100, 'examples': examples}
    out = ROOT / 'knn_index.json'
    out.write_text(json.dumps(payload), encoding='utf-8')
    print(f'knn_index.json: {len(examples)} examples, {out.stat().st_size / 1e6:.2f} MB')


if __name__ == '__main__':
    main()
