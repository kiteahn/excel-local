# -*- coding: utf-8 -*-
"""Permanent regression wrapper for the weird-prompt battery
(CTO requirement after INTEL-4: all 41 prompts stay as regression
tests). Runs qa/weird_prompts.py cases through the public path and
asserts every destination matches its expectation."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / 'qa'))

import ai_client  # noqa: E402
from weird_prompts import CASES  # noqa: E402


def main():
    fails = []
    for prompt, src_cols, ref_cols, expected, style in CASES:
        plan = ai_client.infer_smart_plan(prompt, list(src_cols), list(ref_cols))
        got = plan['action'] if plan else None
        if expected == 'clarify':
            ok = got == 'clarify'
        elif expected == 'not-action':
            ok = got in (None, 'clarify')
        elif expected.startswith('soft:'):
            ok = got in (expected[5:], None)
        else:
            ok = got == expected
        if not ok:
            fails.append((style, expected, got, prompt))
    for style, expected, got, prompt in fails:
        print(f'FAIL [{style}] expected={expected} got={got} :: {prompt[:60]}')
    print(f'weird-prompt regression: {len(CASES) - len(fails)}/{len(CASES)} passed')
    assert not fails, f'{len(fails)} weird-prompt destinations regressed'


if __name__ == '__main__':
    main()
