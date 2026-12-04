"""Differential fuzz harness: Python run_verify vs Rust verify_csv.

Standing QA tool (R4.1). Generates seeded random CSV pairs (delimiters
, ; TAB |, Vietnamese number formats, duplicate/blank keys, dates,
NBSP/zero-width text), runs both engines, and compares the summary,
the issues list, the extra reference keys and the report bytes.
Both engines rejecting a case counts as agreement; one-sided errors
and value mismatches are divergences.

Usage: python -X utf8 qa/diff_fuzz.py [--cases 300] [--seed 20261127]
Exit code is 1 when any divergence is found; the offending inputs are
saved under qa/diff_fuzz_failures/ with a JSON record (hashes,
delimiter, mismatch kind) so the case can be replayed exactly.
When the Rust binary has not been built the harness SKIPs (exit 0),
mirroring test_rust_engine.py, so plain CI stays green.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import argparse
import hashlib
import json
import random
import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'rust-core'))
import equivalence as eq  # noqa: E402  (python_expected, rust_run, write_csv, BINARY)

VALUE_COLS = ['Điểm', 'Tên', 'Lớp', 'Số tiền', 'Ngày', 'Ghi chú']
TEXTS = ['An', 'Bình ', ' Cường', 'Đào\u00a0Hoa', 'Ký\u200bHiệu', 'a,b', 'x;y', '  ', '', 'N/A']
NUMBERS = ['10', '9.5', '0.500', '500.000', '1.234,56', '1,234.56', '-3', '007', '1e3', '12,5', '1.000.000']
DATES = ['01/02/2026', '2026-02-01', '1/2/26', '31/12/2025', '2026/12/31', '15-03-2026']


def rand_value(rnd, col):
    pool = TEXTS if col in ('Tên', 'Lớp', 'Ghi chú') else (DATES if col == 'Ngày' else NUMBERS)
    return rnd.choice(pool + TEXTS[:3])


def gen_case(rnd):
    cols = rnd.sample(VALUE_COLS, rnd.randint(2, 4))
    header = ['Mã'] + cols
    key_pool = [f'K{i:02d}' for i in range(rnd.randint(3, 12))] + ['', ' ']

    def rows(n):
        return [[rnd.choice(key_pool)] + [rand_value(rnd, c) for c in cols] for _ in range(n)]

    compare = rnd.sample(cols, rnd.randint(1, len(cols)))
    plan = {'key': 'Mã', 'ref_key': 'Mã',
            'selected_columns': ', '.join(compare),
            'allow_dates': rnd.random() < 0.5}
    return header, rows(rnd.randint(0, 30)), rows(rnd.randint(0, 30)), plan, rnd.choice([',', ';', '\t', '|'])


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cases', type=int, default=300)
    ap.add_argument('--seed', type=int, default=20261127)
    ap.add_argument('--failures-dir', default=str(ROOT / 'qa' / 'diff_fuzz_failures'))
    args = ap.parse_args()
    if not eq.BINARY.exists():
        print(f'SKIP: rust binary not built ({eq.BINARY})')
        return 0
    rnd = random.Random(args.seed)
    agree = both_err = 0
    divergences = []
    failures_dir = Path(args.failures_dir)
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        for i in range(args.cases):
            case_rnd = random.Random(rnd.random())
            header, srows, rrows, plan, delim = gen_case(case_rnd)
            sp, rp, op = base / 's.csv', base / 'r.csv', base / 'o.csv'
            eq.write_csv(sp, header, srows, delimiter=delim)
            eq.write_csv(rp, header, rrows, delimiter=delim)
            py_err = rs_err = None
            try:
                checked, py_bytes = eq.python_expected(sp, rp, plan)
            except Exception as exc:  # noqa: BLE001
                py_err = f'{type(exc).__name__}: {exc}'
            try:
                proc = eq.rust_run(sp, rp, plan, op)
                resp = json.loads(proc.stdout)
                if proc.returncode != 0 or resp.get('status') != 'ok':
                    rs_err = f"rc={proc.returncode} {resp.get('error')}"
            except Exception as exc:  # noqa: BLE001
                rs_err = f'{type(exc).__name__}: {exc}'
            if py_err and rs_err:
                both_err += 1
                continue
            kind = None
            if py_err or rs_err:
                kind = 'one-sided error'
            else:
                result = resp['result']
                rs_bytes = op.read_bytes() if op.exists() else b''
                if not (result['summary'] == checked['summary']
                        and result['issues'] == checked['issues']
                        and result['extra_ref_keys'] == checked['extra_ref_keys']
                        and rs_bytes == py_bytes):
                    kind = 'value mismatch'
            if kind is None:
                agree += 1
                continue
            failures_dir.mkdir(parents=True, exist_ok=True)
            saved_src = failures_dir / f'case_{i}_source.csv'
            saved_ref = failures_dir / f'case_{i}_reference.csv'
            shutil.copyfile(sp, saved_src)
            shutil.copyfile(rp, saved_ref)
            record = {'case': i, 'seed': args.seed, 'kind': kind, 'delimiter': delim,
                      'encoding': 'utf-8', 'plan': plan,
                      'source_sha256': sha(sp), 'reference_sha256': sha(rp),
                      'python_error': py_err, 'rust_error': rs_err,
                      'source_file': saved_src.name, 'reference_file': saved_ref.name}
            (failures_dir / f'case_{i}.json').write_text(
                json.dumps(record, ensure_ascii=False, indent=1), encoding='utf-8')
            divergences.append(record)
            print(f'DIVERGENCE case {i}: {kind} (fixtures saved in {failures_dir})')
    print(f'diff_fuzz: cases={args.cases} seed={args.seed} agree={agree} '
          f'both_error={both_err} divergences={len(divergences)}')
    return 1 if divergences else 0


if __name__ == '__main__':
    sys.exit(main())
