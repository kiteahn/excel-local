"""Score three routers on the SAME intel_eval corpus:
heuristic (baseline), NN alone, and combined (heuristic first,
NN only when the heuristic returns None, confidence-gated).

Run: python3 -X utf8 qa/nn_router/eval_nn.py [threshold]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
import ai_client  # noqa: E402
import nn_infer  # noqa: E402
from intel_eval import CASES  # noqa: E402

THRESH = float(sys.argv[1]) if len(sys.argv) > 1 else 0.55


def score(fn, label):
    per_style = {}
    misses = []
    for prompt, src, ref, expected, style in CASES:
        got = fn(prompt, src, ref)
        per_style.setdefault(style, [0, 0])
        per_style[style][1] += 1
        if got == expected:
            per_style[style][0] += 1
        else:
            misses.append((prompt, expected, got))
    total = sum(v[0] for v in per_style.values())
    n = sum(v[1] for v in per_style.values())
    print(f'{label}: {total}/{n} = {total / n:.1%}  ' +
          '  '.join(f'{s} {v[0]}/{v[1]}' for s, v in sorted(per_style.items())))
    return misses


def heur(prompt, src, ref):
    plan = ai_client._infer_smart_plan_python(prompt, src, ref)
    return plan['action'] if plan else None


def nn(prompt, src, ref):
    action, conf = nn_infer.predict(prompt)
    return None if action == 'none' else action


def combined(prompt, src, ref):
    got = heur(prompt, src, ref)
    if got is not None:
        return got
    action, conf = nn_infer.predict(prompt)
    if action != 'none' and conf >= THRESH:
        return action
    return None


score(heur, 'heuristic        ')
score(nn, 'NN alone         ')
misses = score(combined, f'combined (>={THRESH})')
print('\ncombined misses:')
for prompt, expected, got in misses:
    print(f'  expected={expected} got={got} :: {prompt}')
