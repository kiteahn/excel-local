"""Full-path gate check for the RF voter: runs every labeled
prompt (corpus 180 + ext3 + ext4 + weird 41) through the public
Python infer path with tree_recovery_engine OFF vs ON and
diffs the destinations. Gate: qa/ml_lab/README.md.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qa' / 'ml_lab'))

import ai_client
from compare_models import extract_cases

corpus = []
for f in ('intel_eval.py', 'intel_eval_ext.py', 'intel_eval_ext2.py'):
    corpus += [(r[0], r[1], r[2], r[3]) for r in extract_cases(f)]
ext3 = [(r[0], r[1], r[2], r[3]) for r in extract_cases('intel_eval_ext3.py')]
ext4 = [(r[0], r[1], r[2], r[3]) for r in extract_cases('intel_eval_ext4.py')]
weird = [(r[0], r[1], r[2], r[3]) for r in extract_cases('weird_prompts.py')]
print(f'cases: corpus {len(corpus)} | ext3 {len(ext3)} | ext4 {len(ext4)} | weird {len(weird)}')

_orig = ai_client.get_config


def run_all(flag):
    ai_client.get_config = lambda: {**_orig(), 'tree_recovery_engine': flag}
    try:
        out = {}
        for name, cases in (('corpus', corpus), ('ext3', ext3), ('ext4', ext4), ('weird', weird)):
            dests = []
            for prompt, src, ref, _exp in cases:
                plan = ai_client.infer_smart_plan(prompt, list(src), list(ref))
                dests.append(plan['action'] if plan else None)
            out[name] = dests
        return out
    finally:
        ai_client.get_config = _orig


def score(cases, dests):
    strict = wrong = fell = 0
    wrongs = []
    for (prompt, _s, _r, exp), got in zip(cases, dests):
        if got is None:
            fell += 1
        if got == exp:
            strict += 1
        elif got is not None and exp != 'any' and got != 'clarify':
            wrong += 1
            wrongs.append((prompt, exp, got))
        elif got is not None and exp == 'clarify':
            wrong += 1
            wrongs.append((prompt, exp, got))
    return strict, wrong, fell, wrongs


def weird_violations(dests):
    v = []
    for (prompt, _s, _r, exp), got in zip(weird, dests):
        if exp.startswith('soft:'):
            want = exp[5:]
            if got is not None and got not in (want, 'clarify'):
                v.append((prompt, exp, got))
        elif exp == 'not-action':
            if got is not None and got != 'clarify':
                v.append((prompt, exp, got))
        elif exp == 'clarify':
            if got is not None and got != 'clarify':
                v.append((prompt, exp, got))
        else:
            if got != exp:
                v.append((prompt, exp, got))
    return v


off = run_all(False)
on = run_all(True)
for name, cases in (('corpus', corpus), ('ext3', ext3), ('ext4', ext4)):
    so = score(cases, off[name]); sn = score(cases, on[name])
    print(f'{name}: OFF strict {so[0]} wrong {so[1]} fell {so[2]} | ON strict {sn[0]} wrong {sn[1]} fell {sn[2]}')
    for w in sn[3]:
        print('   ON wrong:', w)
print(f"weird violations: OFF {len(weird_violations(off['weird']))} | ON {len(weird_violations(on['weird']))}")
for v in weird_violations(on['weird']):
    print('   ON violation:', v)
diff = sum(1 for name in off for a, b in zip(off[name], on[name]) if a != b)
print(f'total destination changes OFF->ON: {diff}')
