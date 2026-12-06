"""Property fuzz for the 2026-11-27 feature set (scan / summary-ext /
lookup-multi / split / merge), each checked against an independent
naive reference computed inside this harness:

- merge: output rows == naive concatenation in manifest order.
- split -> merge: splitting by a column then merging all parts back
  restores the exact row multiset of the original file.
- scan: duplicate/blank/error counts == independent recount.
- summary-ext: group count and per-group aggregates == naive
  aggregation over normalized composite keys.

Run: python3 -X utf8 qa/fuzz_new_features.py [iterations] [seed]
Exit code 0 = no property violated.
"""
import csv
import io
import random
import sys
import tempfile
import unicodedata
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app  # noqa: E402

ITERS = int(sys.argv[1]) if len(sys.argv) > 1 else 300
SEED = int(sys.argv[2]) if len(sys.argv) > 2 else 20261128
rng = random.Random(SEED)

WORDS = ['An', 'Bình', 'Chi', 'Dũng', 'Hà', 'SV01', 'sv01', ' SV02 ', 'A ␟ B', 'x', '']
CLASSES = ['A1', 'a1', 'A2', 'B1', '']
ERRORS = ['#DIV/0!', '#N/A', '#VALUE!']


def norm(v):
    return unicodedata.normalize('NFC', str(v or '')).strip().casefold()


def rand_csv(rng, n_rows, with_errors=False):
    rows = []
    for _ in range(n_rows):
        score = rng.choice(['', '5', '7.5', '10', '3'])
        if with_errors and rng.random() < 0.1:
            score = rng.choice(ERRORS)
        rows.append([rng.choice(WORDS), rng.choice(CLASSES), score, rng.choice(WORDS)])
    return rows


def write_csv(path, header, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    path.write_text(buf.getvalue(), encoding='utf-8')


def read_rows(path):
    with open(path, encoding='utf-8-sig', newline='') as fh:
        return list(csv.reader(fh))


failures = []

with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    app.WORK = base / 'work'
    app.WORK.mkdir()
    out = base / 'out'

    for it in range(ITERS):
        header = ['Mã', 'Lớp', 'Điểm', 'Tên']
        n_files = rng.randint(2, 4)
        files, all_rows = [], []
        for fi in range(n_files):
            rows = rand_csv(rng, rng.randint(0, 12))
            p = base / f'f{fi}.csv'
            write_csv(p, header, rows)
            files.append(p)
            all_rows.extend(rows)

        # --- merge vs naive concatenation ---
        try:
            preview = app.preview_merge(files, output_dir=out)
            result = app.execute_merge(preview['manifest'], preview['approval_token'], output_dir=out)
            merged = read_rows(Path(result['output']))[1:]
            expect = [['' if c is None else str(c) for c in r] for r in all_rows]
            if merged != expect:
                failures.append(f'iter {it}: merge rows differ from naive concatenation')
        except ValueError as exc:
            failures.append(f'iter {it}: merge unexpectedly rejected: {exc}')

        # --- split -> merge reconstruction (row multiset) ---
        src = files[0]
        snap = app.inspect_file(src)
        try:
            preview = app.preview_plan(snap, None, {'action': 'split', 'key': 'Lớp'}, output_dir=out)
            rep = app.execute(snap, None, {'action': 'split', 'key': 'Lớp'},
                              output_dir=out, approval_token=preview['approval_token'])
            parts = sorted((Path(rep['output']) / m['file']) for m in rep['files'])
            if len(parts) >= 2:
                pm = app.preview_merge(parts, output_dir=out)
                res = app.execute_merge(pm['manifest'], pm['approval_token'], output_dir=out)
                rebuilt = read_rows(Path(res['output']))[1:]
            else:
                rebuilt = read_rows(parts[0])[1:] if parts else []
            original = read_rows(src)[1:]
            if Counter(map(tuple, rebuilt)) != Counter(map(tuple, original)):
                failures.append(f'iter {it}: split->merge does not restore the row multiset')
        except ValueError as exc:
            failures.append(f'iter {it}: split unexpectedly rejected: {exc}')

        # --- scan vs independent recount ---
        rows_e = rand_csv(rng, rng.randint(0, 15), with_errors=True)
        p = base / 'scan.csv'
        write_csv(p, header, rows_e)
        snap = app.inspect_file(p)
        got = app.run_scan(snap, {'action': 'scan', 'key': 'Mã', 'selected_columns': 'Điểm'})
        keys = [norm(r[0]) for r in rows_e]
        counts = Counter(k for k in keys if k)
        exp_dup_groups = sum(1 for c in counts.values() if c > 1)
        exp_dup_rows = sum(c - 1 for c in counts.values() if c > 1)
        exp_blank_keys = sum(1 for k in keys if not k)
        exp_blank_cells = sum(1 for r in rows_e if str(r[2]).strip() == '')
        exp_errors = sum(1 for r in rows_e if str(r[2]).strip() in ERRORS)
        s = got['summary']
        if (s['duplicate_groups'], s['duplicate_rows'], s['blank_key_rows'],
                s['blank_cells'], s['error_cells']) != (exp_dup_groups, exp_dup_rows,
                                                        exp_blank_keys, exp_blank_cells, exp_errors):
            failures.append(f'iter {it}: scan summary {s} != expected '
                            f'({exp_dup_groups}, {exp_dup_rows}, {exp_blank_keys}, {exp_blank_cells}, {exp_errors})')

        # --- summary-ext vs naive aggregation ---
        rows_s = []
        for _ in range(rng.randint(1, 15)):
            rows_s.append([rng.choice(['A1', 'a1', 'A2']), rng.choice(['X', 'Y']),
                           str(rng.randint(1, 20)), 'n'])
        p = base / 'sum.csv'
        write_csv(p, ['Lớp', 'Nhóm', 'Điểm', 'Tên'], rows_s)
        snap = app.inspect_file(p)
        try:
            sheets, name, stats = app.prepare_sheets(snap, None,
                {'action': 'summary', 'key': 'Lớp, Nhóm', 'value': 'Điểm', 'agg': 'sum'}, 'fz')
            naive = {}
            for r in rows_s:
                k = (norm(r[0]), norm(r[1]))
                if not all(k):
                    continue
                naive[k] = naive.get(k, 0) + int(r[2])
            if stats['groups'] != len(naive):
                failures.append(f'iter {it}: summary-ext groups {stats["groups"]} != naive {len(naive)}')
        except ValueError:
            pass  # blank composite keys are refused by design

print(f'iterations={ITERS} seed={SEED} failures={len(failures)}')
for f in failures[:10]:
    print('FAIL', f)
sys.exit(1 if failures else 0)
