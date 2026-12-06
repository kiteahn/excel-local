"""Finding fixture: sanitize_plan leaks AttributeError on non-string
plan fields (untrusted model output).

sanitize_plan's contract is to normalize model-produced plans; for a
non-dict plan it raises ValueError by design. But a dict plan whose
key/value/ref_key fields are non-string JSON values (int, list, dict —
all plausible LLM output, parsed from free-form cloud responses at
ai_client.py's provider parsers) crashes with AttributeError from
str.strip() inside fuzzy_match_column. The Smart Router catches
Exception per engine, so the user impact is a misleading aggregate
"all engines failed" RuntimeError and a lost plan attempt instead of
a clean coercion/rejection — not an app crash, and no approval or
data impact (validate_plan still guards execution downstream).

Exit 1 while the defect reproduces; exit 0 once sanitize_plan handles
every case without AttributeError (ValueError or a sanitized plan are
both acceptable outcomes).

Usage: python3 qa/repro_sanitize_types.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ai_client  # noqa: E402

SRC = ['Mã', 'Tên', 'Điểm', 'Ngày']
REF = ['Mã', 'Tên', 'Điểm']
CASES = [
    ('key-int', {'action': 'clean', 'key': 123}),
    ('key-list', {'action': 'clean', 'key': ['Mã']}),
    ('key-dict', {'action': 'clean', 'key': {'x': 1}}),
    ('value-list-summary', {'action': 'summary', 'key': 'Tên', 'value': ['Điểm'], 'agg': 'sum'}),
    ('refkey-list', {'action': 'lookup', 'key': 'Mã', 'ref_key': ['Mã'], 'ref_value': 'Tên'}),
]


def main():
    bad = 0
    for name, plan in CASES:
        try:
            ai_client.sanitize_plan(dict(plan), SRC, REF)
            print(f'{name}: handled (sanitized)')
        except ValueError:
            print(f'{name}: handled (ValueError)')
        except AttributeError as exc:
            bad += 1
            print(f'{name}: AttributeError LEAKED: {exc}')
    print(f'repro_sanitize_types: {bad}/{len(CASES)} cases leak AttributeError')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
