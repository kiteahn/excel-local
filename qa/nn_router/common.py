"""Shared pieces for the NN router prototype: text folding,
featurization (hashed char/word n-grams), and the action set.

The INFERENCE side (nn_infer.py) uses only the standard library;
numpy appears only in training.
"""
import hashlib
import re
import unicodedata

ACTIONS = ['lookup', 'summary', 'clean', 'filter', 'verify', 'scan', 'split', 'dedupe', 'none']
DIM = 2048
HIDDEN = 96


def fold(text):
    """Diacritic-insensitive form: đ->d, NFD, strip combining marks,
    lowercase, collapse whitespace. Same recipe as F6 normalization."""
    text = str(text).lower().replace('đ', 'd')
    text = unicodedata.normalize('NFD', text)
    text = ''.join(c for c in text if unicodedata.category(c) != 'Mn')
    return ' '.join(text.split())


def _h(token):
    return int(hashlib.md5(token.encode('utf-8')).hexdigest()[:8], 16) % DIM


def featurize(text):
    """Sparse feature dict {index: weight} over the folded text:
    char 3/4/5-grams plus word unigrams and bigrams, log-counted."""
    t = fold(text)
    feats = {}

    def add(tok, w=1.0):
        i = _h(tok)
        feats[i] = feats.get(i, 0.0) + w

    padded = f'  {t}  '
    for n in (3, 4, 5):
        for i in range(len(padded) - n + 1):
            add('c' + padded[i:i + n])
    words = t.split()
    for w in words:
        add('w' + w, 1.5)
    for a, b in zip(words, words[1:]):
        add('b' + a + ' ' + b, 1.2)
    return {i: 1.0 + (v if v < 1 else 0.35 * (1 + __import__('math').log(v))) for i, v in feats.items()}


def mentioned_columns(prompt, columns):
    """Folded substring match of column names in the prompt,
    longest first; returns original column names in mention order."""
    t = fold(prompt)
    hits = []
    for col in columns:
        f = fold(col)
        if f and f in t:
            hits.append((t.find(f), -len(f), col))
    hits.sort()
    out = []
    for _, _, col in hits:
        if col not in out:
            out.append(col)
    return out
