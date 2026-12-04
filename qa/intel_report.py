"""Full intelligence evaluation report (CTO M3 evidence format):
all three corpora (57 + 75 + 48 = 180 cases) through the FULL
public path, reported as: overall strict accuracy, per-style
accuracy, per-action precision/recall, false destructive-action
rate, incorrect clarification rate, out-of-scope handling, and
pass-1 vs pass-2 contribution. No aggregate-only claims.

Run: python3 -X utf8 qa/intel_report.py
"""
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ai_client  # noqa: E402
import intel_eval  # noqa: E402
import intel_eval_ext  # noqa: E402
import intel_eval_ext2  # noqa: E402

ALL = []
for prompt, src, ref, expected, style in intel_eval.CASES:
    ALL.append((prompt, src, ref, expected, style))
for prompt, src, ref, expected, cat in intel_eval_ext.CASES:
    ALL.append((prompt, src, ref, expected, cat))
for prompt, src, ref, expected, cat in intel_eval_ext2.CASES:
    ALL.append((prompt, src, ref, expected, cat))

ACTIONS = ['lookup', 'summary', 'clean', 'filter', 'verify', 'scan', 'split', 'dedupe']
tp = Counter(); fp = Counter(); fn = Counter()
per_style = defaultdict(lambda: [0, 0])
correct = clarify_ok = fell = wrong = 0
false_destructive = incorrect_clarify = 0
oos = [0, 0, 0]  # clarify, fell-through, wrong-action
layer = Counter()
misses = []

for prompt, src, ref, expected, style in ALL:
    plan = ai_client.infer_smart_plan(prompt, list(src), list(ref))
    got = plan['action'] if plan else None
    per_style[style][1] += 1
    if expected == 'clarify':
        if got == 'clarify':
            clarify_ok += 1; per_style[style][0] += 1; oos[0] += 1
        elif got is None:
            fell += 1; oos[1] += 1
        else:
            wrong += 1; oos[2] += 1
            misses.append((prompt, expected, got))
        continue
    if expected is None:
        if got is None:
            correct += 1; per_style[style][0] += 1
        else:
            wrong += 1
            misses.append((prompt, expected, got))
        continue
    if got == expected:
        correct += 1; per_style[style][0] += 1; tp[expected] += 1
        p1 = ai_client.infer_smart_plan_pass1(prompt, list(src), list(ref))
        layer['pass1' if (p1 and p1['action'] == expected) else 'pass2-NN'] += 1
    else:
        wrong += 1; fn[expected] += 1
        if got in ACTIONS:
            fp[got] += 1
        if got == 'clean':
            false_destructive += 1
        if got == 'clarify':
            incorrect_clarify += 1
        misses.append((prompt, expected, got))

n = len(ALL)
strict = correct + clarify_ok
print(f'INTEL REPORT — {n} cases, full public path (pass 1 + NN recovery)')
print(f'strict correct (action + correct clarification): {strict}/{n} = {strict / n:.1%}')
print(f'  correct action {correct} | correct clarification {clarify_ok} | fell through {fell} | wrong {wrong}')
print('per-style strict:')
for style, (ok, tot) in sorted(per_style.items()):
    print(f'  {style}: {ok}/{tot} = {ok / tot:.1%}')
print('per-action precision / recall:')
for a in ACTIONS:
    prec = tp[a] / (tp[a] + fp[a]) if tp[a] + fp[a] else 1.0
    rec = tp[a] / (tp[a] + fn[a]) if tp[a] + fn[a] else 1.0
    print(f'  {a}: P {prec:.2f} R {rec:.2f} (tp {tp[a]}, fp {fp[a]}, fn {fn[a]})')
print(f'false destructive rate (wrongly routed to clean): {false_destructive}/{n} = {false_destructive / n:.1%}')
print(f'incorrect clarification rate (action expected, clarify given): {incorrect_clarify}/{n} = {incorrect_clarify / n:.1%}')
print(f'out-of-scope handling: clarify {oos[0]} | fell through {oos[1]} | wrong action {oos[2]}')
print(f'layer contribution to correct action routes: pass1 {layer["pass1"]} | pass2-NN {layer["pass2-NN"]}')
if misses:
    print('misses:')
    for prompt, expected, got in misses:
        print(f'  expected={expected} got={got} :: {prompt}')
