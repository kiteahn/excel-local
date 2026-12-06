# -*- coding: utf-8 -*-
"""kNN recovery voter (CTO direction B) — pure Python stdlib.

A nearest-neighbour voter over the SAME hashed n-gram featurization
as the MLP router (nn_router). It memorizes surface forms from the
training set, which covers real phrasings the MLP smooths over
(prototype: held-out families 70.8% vs MLP 63.6%; base-corpus
action cases 98.0% vs 96.1%).

Retrieval is two-stage: word-feature postings accumulate a cheap
word-level score, the top `stage1` candidates are re-ranked by
exact cosine over the full feature set (measured 12.5 ms/prompt,
and the approximation scored at least as well as brute force).
Voting is similarity-weighted over the k nearest neighbours.

This module only PREDICTS (action, vote_share, top_similarity,
margin). Whether a prediction is confident enough to route is the
caller's decision (ai_client holds the locked gates), exactly like
the MLP path. Deterministic: all rankings break ties by example
id, so identical inputs always produce identical outputs.
"""
import json
import math
from pathlib import Path

_INDEX_PATH = Path(__file__).resolve().parent / 'knn_index.json'
_cache = None


def _load():
    global _cache
    if _cache is None:
        data = json.loads(_INDEX_PATH.read_text(encoding='utf-8'))
        examples = []
        postings = {}
        for ex_id, (action_idx, packed, word_feats) in enumerate(data['examples']):
            feats = {i: w for i, w in packed}
            norm = math.sqrt(sum(w * w for w in feats.values()))
            examples.append((data['actions'][action_idx], feats, norm))
            for wf in word_feats:
                postings.setdefault(wf, []).append(ex_id)
        _cache = (data, examples, postings)
    return _cache


def _word_features(text, dim):
    import nn_router
    words = nn_router.fold_text(text).split()
    out = set()
    for w in words:
        out.add(nn_router._hash('w' + w, dim))
    for a, b in zip(words, words[1:]):
        out.add(nn_router._hash('b' + a + ' ' + b, dim))
    return out


def predict_knn(text):
    """Return (action, vote_share, top_similarity, margin) or None
    when the query shares no word features with any training
    example (nothing to vote on — abstention is the caller's win)."""
    try:
        import nn_router
        data, examples, postings = _load()
    except Exception:
        return None
    dim = data['dim']
    q = nn_router._featurize(text, dim)
    if not q:
        return None
    q_norm = math.sqrt(sum(w * w for w in q.values()))
    if not q_norm:
        return None
    scores = {}
    for wf in _word_features(text, dim):
        w_q = q.get(wf, 1.0)
        for ex_id in postings.get(wf, ()):
            scores[ex_id] = scores.get(ex_id, 0.0) + w_q * examples[ex_id][1].get(wf, 0.0)
    if not scores:
        return None
    stage1 = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:data.get('stage1', 100)]
    ranked = []
    for ex_id, _ in stage1:
        action, feats, norm = examples[ex_id]
        if not norm:
            continue
        dot = sum(w * feats.get(i, 0.0) for i, w in q.items())
        ranked.append((dot / (q_norm * norm), ex_id, action))
    ranked.sort(key=lambda t: (-t[0], t[1]))
    top = ranked[:data.get('k', 7)]
    if not top:
        return None
    votes = {}
    for sim, _, action in top:
        if sim > 0:
            votes[action] = votes.get(action, 0.0) + sim
    if not votes:
        return None
    ordered = sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))
    total = sum(votes.values())
    best_action, best_votes = ordered[0]
    second = ordered[1][1] if len(ordered) > 1 else 0.0
    share = best_votes / total if total else 0.0
    margin = (best_votes - second) / total if total else 0.0
    return best_action, share, top[0][0], margin
