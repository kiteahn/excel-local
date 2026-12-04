"""NN intent router — recovery layer (INTEL-1/INTEL-2).

A small MLP (hashed char/word n-grams over diacritic-folded text ->
96 ReLU -> 9-way softmax) trained on synthetic Vietnamese office
requests (qa/nn_router/). It runs ONLY when the deterministic
heuristic chain finds nothing, and only PROPOSES an action: the
plan is assembled by deterministic slot filling, then flows through
the usual sanitize -> validate -> preview -> approval-token path.
Pure standard library; weights live in nn_weights.json next to
this file. A missing or corrupt weights file disables the layer
silently (returns None) — the heuristics remain the floor.

Measured on qa/intel_eval.py's 57-case corpus: NN alone 93.0%
(heuristic alone 63.2%; no-diacritics style 94.7% vs 15.8%).
"""
import hashlib
import json
import math
import unicodedata
from pathlib import Path

_WEIGHTS_PATH = Path(__file__).resolve().parent / 'nn_weights.json'
_cache = None


def fold_text(text):
    """Deterministic Vietnamese folding: lowercase, đ->d, NFD,
    strip combining marks, collapse whitespace."""
    text = str(text).lower().replace('đ', 'd')
    text = unicodedata.normalize('NFD', text)
    text = ''.join(c for c in text if unicodedata.category(c) != 'Mn')
    return ' '.join(text.split())


def _hash(token, dim):
    return int(hashlib.md5(token.encode('utf-8')).hexdigest()[:8], 16) % dim


def _featurize(text, dim):
    t = fold_text(text)
    feats = {}
    padded = f'  {t}  '
    for n in (3, 4, 5):
        for i in range(len(padded) - n + 1):
            k = _hash('c' + padded[i:i + n], dim)
            feats[k] = feats.get(k, 0.0) + 1.0
    words = t.split()
    for w in words:
        k = _hash('w' + w, dim)
        feats[k] = feats.get(k, 0.0) + 1.5
    for a, b in zip(words, words[1:]):
        k = _hash('b' + a + ' ' + b, dim)
        feats[k] = feats.get(k, 0.0) + 1.2
    return {i: 1.0 + (v if v < 1 else 0.35 * (1 + math.log(v))) for i, v in feats.items()}


def _load():
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(_WEIGHTS_PATH.read_text(encoding='utf-8'))
        except Exception:
            _cache = False
    return _cache or None


def predict(text):
    """(action, confidence) or None when the layer is unavailable.
    'none' is a real class (out-of-scope request)."""
    w = _load()
    if w is None:
        return None
    feats = _featurize(text, w['dim'])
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
    best = max(range(len(logits)), key=lambda i: exps[i])
    return w['actions'][best], exps[best] / total


def mentioned_columns(prompt, columns):
    """Columns whose folded name appears in the folded prompt, in
    mention order, with ORIGINAL names restored. Columns whose
    folded form is ambiguous (two originals fold to one string)
    are excluded — never guessed (CTO condition)."""
    folded_prompt = fold_text(prompt)
    by_fold = {}
    for col in columns:
        by_fold.setdefault(fold_text(col), []).append(col)
    hits = []
    matched = set()
    for folded, originals in by_fold.items():
        if len(originals) == 1 and folded and folded in folded_prompt:
            hits.append((folded_prompt.find(folded), -len(folded), originals[0]))
            matched.add(originals[0])
    # Abbreviation matching (INTEL-3): Vietnamese users shorten
    # column names to the initials of a word suffix — 'sv' for
    # 'sinh viên' in 'Mã sinh viên'. A prompt token equal to those
    # initials counts as a mention, but only when exactly ONE
    # unmatched column claims it; otherwise it stays ambiguous.
    tokens = folded_prompt.split()
    claims = {}
    for col in columns:
        if col in matched:
            continue
        ctoks = fold_text(col).split()
        for cut in range(2, len(ctoks) + 1):
            initials = ''.join(t[0] for t in ctoks[-cut:])
            if len(initials) >= 2 and initials in tokens:
                claims.setdefault(initials, []).append((tokens.index(initials), col))
                break
    for initials, claimants in claims.items():
        if len(claimants) == 1:
            pos, col = claimants[0]
            hits.append((pos, 0, col))
    hits.sort()
    out = []
    for _, _, col in hits:
        if col not in out:
            out.append(col)
    return out


def ambiguous_mentions(prompt, columns):
    """Folded column names that DO appear in the prompt but map to
    more than one original column — the caller must not guess
    between them (CTO condition)."""
    folded_prompt = fold_text(prompt)
    by_fold = {}
    for col in columns:
        by_fold.setdefault(fold_text(col), []).append(col)
    return [f for f, originals in by_fold.items()
            if len(originals) > 1 and f and f in folded_prompt]
