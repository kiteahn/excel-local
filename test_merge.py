"""F2b merge acceptance tests — written BEFORE the implementation,
per the CTO's mandated order (verdict 2026-11-27 23:24).

Spec: docs/F2b-merge.md. Covers: ordered append + totals, strict
schema (trim-only equivalence), token binding to the whole input
set + order + output dir, duplicate inputs allowed with warning,
snapshot consistency (mutation before/during execute), atomic
publication + report recovery state, source immutability, memory
limits, and CSV semantics (BOM, quoted newline, header-only file).

Run: python3 -X utf8 test_merge.py
"""
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app  # noqa: E402

PASS = 0


def ok(name, cond):
    global PASS
    assert cond, f'FAIL: {name}'
    PASS += 1
    print(f'PASS {name}')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def wcsv(base, name, text, encoding='utf-8'):
    p = base / name
    p.write_text(text, encoding=encoding)
    return p


A = 'Mã,Tên,Điểm\nSV01,An,8\nSV02,Bình,7\n'
B = 'Mã,Tên,Điểm\nSV03,Chi,9\n'
C = 'Mã,Tên,Điểm\nSV04,Dũng,6\nSV05,Hà,10\n'

with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    app.WORK = base / 'work'
    app.WORK.mkdir()
    fa = wcsv(base, 'a.csv', A)
    fb = wcsv(base, 'b.csv', B)
    fc = wcsv(base, 'c.csv', C)
    out = base / 'out'

    print('--- basic ordered append ---')
    preview = app.preview_merge([fa, fb, fc], output_dir=out)
    ok('G-01 preview totals: 3 files, 5 rows', preview['stats']['files'] == 3 and preview['stats']['total_rows'] == 5)
    ok('G-02 no duplicate warning for distinct files', preview['warnings'] == [])
    result = app.execute_merge(preview['manifest'], preview['approval_token'], output_dir=out)
    rows = app.load_csv(Path(result["output"]))[1:]
    ok('G-03 merged rows keep manifest order A+B+C',
       [r[0] for r in rows] == ['SV01', 'SV02', 'SV03', 'SV04', 'SV05'])
    ok('G-04 report twin exists and output_sha256 matches',
       Path(result['report']).exists() and result['output_sha256'] == sha(result['output']))
    rep = json.loads(Path(result['report']).read_text(encoding='utf-8'))
    ok('G-05 report records the full ordered manifest', [m['path'] for m in rep['inputs']] ==
       [str(fa.resolve()), str(fb.resolve()), str(fc.resolve())])

    print('--- strict schema (trim-only equivalence) ---')
    ftrim = wcsv(base, 'trim.csv', 'Mã, Tên ,Điểm\nSV09,X,1\n')
    p = app.preview_merge([fa, ftrim], output_dir=out)
    ok("G-06 ' Tên ' is the same schema as 'Tên' after trim", p['stats']['total_rows'] == 3)
    fcase = wcsv(base, 'case.csv', 'Mã,tên,Điểm\nSV09,X,1\n')
    try:
        app.preview_merge([fa, fcase], output_dir=out)
        ok("G-07 case-different header ('tên') is a DIFFERENT schema", False)
    except ValueError as exc:
        ok("G-07 case-different header ('tên') is a DIFFERENT schema", 'case.csv' in str(exc))
    fmiss = wcsv(base, 'miss.csv', 'Mã,Tên\nSV09,X\n')
    try:
        app.preview_merge([fa, fmiss], output_dir=out)
        ok('G-08 missing column rejected, file named', False)
    except ValueError as exc:
        ok('G-08 missing column rejected, file named', 'miss.csv' in str(exc))
    fbad = wcsv(base, 'bad.csv', 'Mã,,Điểm\nSV09,X,1\n')
    try:
        app.build_merge_manifest([fbad])
        ok('G-09 empty header name rejected', False)
    except ValueError:
        ok('G-09 empty header name rejected', True)
    fdup = wcsv(base, 'dup.csv', 'Mã, Mã ,Điểm\nSV09,SV09,1\n')
    try:
        app.build_merge_manifest([fdup])
        ok('G-10 duplicate header after trim rejected', False)
    except ValueError:
        ok('G-10 duplicate header after trim rejected', True)

    print('--- token binding ---')
    preview = app.preview_merge([fa, fb], output_dir=out)
    tok = preview['approval_token']
    reordered = app.preview_merge([fb, fa], output_dir=out)
    ok('G-11 reordering inputs changes the token', reordered['approval_token'] != tok)
    other_dir = app.preview_merge([fa, fb], output_dir=base / 'out2')
    ok('G-12 changing the output directory changes the token', other_dir['approval_token'] != tok)
    fb.write_text('Mã,Tên,Điểm\nSV03,Chi,99\n', encoding='utf-8')
    try:
        app.execute_merge(preview['manifest'], tok, output_dir=out)
        ok('G-13 mutating one input after preview kills execution', False)
    except ValueError:
        ok('G-13 mutating one input after preview kills execution', True)
    fb.write_text(B, encoding='utf-8')
    try:
        app.execute_merge(preview['manifest'], 'deadbeef' * 8, output_dir=out)
        ok('G-14 a fabricated token is rejected', False)
    except ValueError:
        ok('G-14 a fabricated token is rejected', True)

    print('--- duplicate inputs: allowed with warning ---')
    preview = app.preview_merge([fa, fb, fa], output_dir=out)
    ok('G-15 duplicate file produces a warning naming it',
       len(preview['warnings']) == 1 and 'a.csv' in preview['warnings'][0])
    ok('G-16 duplicate rows counted twice in totals', preview['stats']['total_rows'] == 2 + 1 + 2)
    ok('G-17 manifest keeps both duplicate entries', len(preview['manifest']) == 3)
    result = app.execute_merge(preview['manifest'], preview['approval_token'], output_dir=out)
    rows = app.load_csv(Path(result["output"]))[1:]
    ok('G-18 merged content is A+B+A in order', [r[0] for r in rows] == ['SV01', 'SV02', 'SV03', 'SV01', 'SV02'])

    print('--- snapshot consistency: mutation during execute ---')
    preview = app.preview_merge([fa, fb, fc], output_dir=out)
    before = sorted(p.name for p in out.iterdir())
    real_inspect = app.inspect_file
    state = {'n': 0}

    def mutating_inspect(path, *a, **kw):
        state['n'] += 1
        snap = real_inspect(path, *a, **kw)
        if state['n'] == 1:
            fc.write_text('Mã,Tên,Điểm\nSV04,Dũng,0\nSV05,Hà,0\n', encoding='utf-8')
        return snap

    with mock.patch.object(app, 'inspect_file', mutating_inspect):
        try:
            app.execute_merge(preview['manifest'], preview['approval_token'], output_dir=out)
            ok('G-19 a source changed mid-execute aborts the merge', False)
        except ValueError:
            ok('G-19 a source changed mid-execute aborts the merge', True)
    fc.write_text(C, encoding='utf-8')
    after = sorted(p.name for p in out.iterdir())
    ok('G-20 aborted merge leaves no output or temp file', before == after)

    print('--- atomic publication + report recovery ---')
    preview = app.preview_merge([fa, fb], output_dir=out)

    class FlakyWriter:
        """Wraps the real csv writer and fails on the second row."""
        def __init__(self, inner):
            self.inner = inner
            self.n = 0

        def writerow(self, row):
            self.n += 1
            if self.n == 2:
                raise OSError('simulated write failure')
            return self.inner.writerow(row)

        def writerows(self, rows):
            for row in rows:
                self.writerow(row)

    def flaky_writer(*a, **kw):
        return FlakyWriter(real_writer(*a, **kw))

    real_writer = app.csv.writer

    before = sorted(p.name for p in out.iterdir())
    with mock.patch.object(app.csv, 'writer', flaky_writer):
        try:
            app.execute_merge(preview['manifest'], preview['approval_token'], output_dir=out)
            ok('G-21 mid-write failure surfaces', False)
        except OSError:
            ok('G-21 mid-write failure surfaces', True)
    ok('G-22 failed write leaves the output dir untouched', sorted(p.name for p in out.iterdir()) == before)

    preview = app.preview_merge([fa, fb], output_dir=out)
    real_write_text = Path.write_text

    def flaky_write_text(self, *a, **kw):
        if 'report' in self.name and self.suffix == '.json':
            raise OSError('simulated report failure')
        return real_write_text(self, *a, **kw)

    with mock.patch.object(Path, 'write_text', flaky_write_text):
        result = app.execute_merge(preview['manifest'], preview['approval_token'], output_dir=out)
    ok('G-23 output survives a report failure (defined recovery state)',
       Path(result['output']).exists() and result.get('report_error'))
    ok('G-24 the surviving output is complete', len(app.load_csv(Path(result["output"]))[1:]) == 3)

    print('--- source immutability + limits + CSV semantics ---')
    hashes = {p: sha(p) for p in (fa, fb, fc)}
    preview = app.preview_merge([fa, fb, fc], output_dir=out)
    app.execute_merge(preview['manifest'], preview['approval_token'], output_dir=out)
    ok('G-25 sources byte-identical after a successful merge', all(sha(p) == h for p, h in hashes.items()))
    try:
        app.preview_merge([fa], output_dir=out)
        ok('G-26 a single input is rejected (merge needs >= 2)', False)
    except ValueError:
        ok('G-26 a single input is rejected (merge needs >= 2)', True)
    many = [wcsv(base, f'm{i}.csv', A) for i in range(4)]
    with mock.patch.object(app, 'MERGE_MAX_FILES', 3):
        try:
            app.preview_merge(many, output_dir=out)
            ok('G-27 file-count limit enforced before loading', False)
        except ValueError:
            ok('G-27 file-count limit enforced before loading', True)
    with mock.patch.object(app, 'MERGE_MAX_TOTAL_ROWS', 4):
        try:
            app.preview_merge([fa, fb, fc], output_dir=out)
            ok('G-28 total-row limit enforced', False)
        except ValueError:
            ok('G-28 total-row limit enforced', True)
    fhead = wcsv(base, 'head.csv', 'Mã,Tên,Điểm\n')
    preview = app.preview_merge([fa, fhead], output_dir=out)
    ok('G-29 header-only file is valid and adds 0 rows', preview['stats']['total_rows'] == 2)
    fbom = base / 'bom.csv'
    fbom.write_bytes('Mã,Tên,Điểm\nSV07,"Dòng 1\nDòng 2",5\n'.encode('utf-8-sig'))
    preview = app.preview_merge([fbom, fb], output_dir=out)
    result = app.execute_merge(preview['manifest'], preview['approval_token'], output_dir=out)
    rows = app.load_csv(Path(result["output"]))[1:]
    ok('G-30 BOM input + quoted newline survive semantically', rows[0][1] == 'Dòng 1\nDòng 2' and rows[0][0] == 'SV07')

    print('--- regression: totals beyond the single-file input cap ---')
    # The CTO-approved merge ceiling is 200.000 rows, but the app's
    # CSV loader refuses files over 20.000 rows. The merge verifier
    # must not re-read its own output through that input cap.
    big1 = base / 'big1.csv'
    big2 = base / 'big2.csv'
    for path, tag in ((big1, 'A'), (big2, 'B')):
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write('Mã,Tên,Điểm\n')
            for i in range(12_000):
                fh.write(f'{tag}{i:05d},Tên {i},{i % 10}\n')
    preview = app.preview_merge([big1, big2], output_dir=out)
    result = app.execute_merge(preview['manifest'], preview['approval_token'], output_dir=out)
    ok('G-31 merge of 24.000 rows (beyond the 20k input cap) succeeds',
       result['stats']['total_rows'] == 24_000)
    with open(Path(result['output']), encoding='utf-8-sig') as fh:
        ok('G-32 merged output really holds 24.000 data rows', sum(1 for _ in fh) - 1 == 24_000)

    print('--- F2 extension: include_source_col & multi-xlsx headless merge ---')
    p_src = app.preview_merge([fa, fb], output_dir=out, include_source_col=True)
    ok('G-33 preview adds Nguon_tep to schema and token rejects toggle mismatch',
       p_src['schema'] == ['Mã', 'Tên', 'Điểm', 'Nguon_tep']
       and p_src['sample_rows'][0][-1] == 'a.csv')
    try:
        app.execute_merge(p_src['manifest'], p_src['approval_token'], output_dir=out, include_source_col=False)
        ok('G-33b flipped include_source_col rejected', False)
    except ValueError:
        ok('G-33b flipped include_source_col rejected', True)
    r_src = app.execute_merge(p_src['manifest'], p_src['approval_token'], output_dir=out, include_source_col=True)
    src_rows = app.load_csv(Path(r_src['output']))
    ok('G-33c merged CSV carries Nguon_tep labels',
       src_rows[0] == ['Mã', 'Tên', 'Điểm', 'Nguon_tep']
       and src_rows[1][-1] == 'a.csv'
       and src_rows[-1][-1] == 'b.csv')
    f_dupcol = wcsv(base, 'dup_nguon.csv', 'Mã,Nguon_tep\nSV1,x\n')
    f_dupcol2 = wcsv(base, 'dup_nguon2.csv', 'Mã,Nguon_tep\nSV2,y\n')
    try:
        app.preview_merge([f_dupcol, f_dupcol2], output_dir=out, include_source_col=True)
        ok('G-33d conflict column Nguon_tep refused', False)
    except ValueError:
        ok('G-33d conflict column Nguon_tep refused', True)

    kho_src = Path(__file__).resolve().parent / 'examples' / 'real_like' / 'kho_hang.xlsx'
    assert kho_src.is_file(), f'Missing real_like fixture: {kho_src}'
    x1 = base / 'kho_T1.xlsx'
    x2 = base / 'kho_T2.xlsx'
    raw_kho = kho_src.read_bytes()
    x1.write_bytes(raw_kho)
    x2.write_bytes(raw_kho)
    try:
        app.preview_merge([x1, x2], output_dir=out)
        ok('G-34a default allow_xlsx=False still refuses .xlsx', False)
    except ValueError:
        ok('G-34a default allow_xlsx=False still refuses .xlsx', True)
    specs_xlsx = [
        {'path': x1, 'header_row': 3, 'source_label': 'kho_T1.xlsx'},
        {'path': x2, 'header_row': 3, 'source_label': 'kho_T2.xlsx'},
    ]
    if app.load_xlsx_fast(x1) is not None:
        px = app.preview_merge(None, output_dir=out, allow_xlsx=True, input_specs=specs_xlsx,
                               include_source_col=True, allow_com=False)
        rx = app.execute_merge(px['manifest'], px['approval_token'], output_dir=out,
                               include_source_col=True, allow_com=False)
        x_rows = app.load_csv(Path(rx['output']))[1:]
        ok('G-34 multi-xlsx merge headless succeeds with header_row=3 & Nguon_tep',
           len(x_rows) == 202 and x_rows[0][-1] == 'kho_T1.xlsx' and x_rows[-1][-1] == 'kho_T2.xlsx')
    else:
        with mock.patch.object(app, 'load_xlsx_fast', side_effect=lambda *a, **kw: {
            'sheets': ['Kho'], 'sheet': 'Kho',
            'rows': [['Banner'], ['Sub'], ['Ma', 'Ten'], ['A1', 'Mot'], ['A2', 'Hai']],
            'formats': [],
        }):
            px = app.preview_merge(None, output_dir=out, allow_xlsx=True, input_specs=specs_xlsx,
                                   include_source_col=True, allow_com=False)
            rx = app.execute_merge(px['manifest'], px['approval_token'], output_dir=out,
                                   include_source_col=True, allow_com=False)
        x_rows = app.load_csv(Path(rx['output']))[1:]
        ok('G-34 multi-xlsx merge headless succeeds with header_row=3 & Nguon_tep',
           len(x_rows) == 4 and x_rows[0][-1] == 'kho_T1.xlsx' and x_rows[-1][-1] == 'kho_T2.xlsx')

print(f'\nAll {PASS} merge acceptance checks passed.')
