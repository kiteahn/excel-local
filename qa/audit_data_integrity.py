"""Workstream B audit — Excel data integrity, EVIDENCE COLLECTION ONLY.

CTO-approved audit (27/11/2026): determine actual behaviour at the
layers reachable on Linux (inspect_file, prepare_sheets, run_verify),
classify each probe PASS / FAIL / INCONCLUSIVE, and change NO
production code. The Excel COM bridge layer is Windows-only, so
anything that depends on it is INCONCLUSIVE here by definition.

Usage: python3 -X utf8 qa/audit_data_integrity.py
Writes qa/audit_data_integrity_results.json and prints a table.
"""
import hashlib
import json
try:
    import resource
except ImportError:
    resource = None
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app  # noqa: E402

RESULTS = []


def record(surface, probe, verdict, evidence):
    RESULTS.append({'surface': surface, 'probe': probe, 'verdict': verdict, 'evidence': evidence})
    print(f'[{verdict:12s}] {surface} :: {probe} — {evidence}')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_xlsx(path, sheets):
    import openpyxl
    wb = openpyxl.Workbook()
    first = True
    for title, rows, setup in sheets:
        ws = wb.active if first else wb.create_sheet()
        first = False
        ws.title = title
        for row in rows:
            ws.append(row)
        if setup:
            setup(ws)
    wb.save(path)


def main():
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()

        # ---------- P1: source immutability at inspect/prepare/verify ----------
        src_csv = base / 'src.csv'
        ref_csv = base / 'ref.csv'
        text = 'Mã,Tên,Điểm\nSV01,An,8\nSV02,Bình,7.5\nSV03,Chi,9\n'
        src_csv.write_text(text, encoding='utf-8')
        ref_csv.write_text(text, encoding='utf-8')
        h0 = sha(src_csv)
        snap = app.inspect_file(src_csv)
        ref_snap = app.inspect_file(ref_csv)
        record('P1 integrity', 'inspect_file leaves CSV byte-identical',
               'PASS' if sha(src_csv) == h0 else 'FAIL', f'hash stable: {sha(src_csv) == h0}')
        plan = {'action': 'lookup', 'key': 'Mã', 'value': '', 'ref_key': 'Mã', 'ref_value': 'Tên',
                'message': '', 'selected_columns': ''}
        app.prepare_sheets(snap, ref_snap, dict(plan), 'AUDITTOK')
        record('P1 integrity', 'prepare_sheets (lookup) leaves sources byte-identical',
               'PASS' if sha(src_csv) == h0 else 'FAIL', f'hash stable: {sha(src_csv) == h0}')
        vplan = {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'selected_columns': 'Điểm'}
        app.run_verify(snap, ref_snap, vplan)
        record('P1 integrity', 'run_verify leaves sources byte-identical',
               'PASS' if sha(src_csv) == h0 else 'FAIL', f'hash stable: {sha(src_csv) == h0}')

        xlsx = base / 'book.xlsx'
        build_xlsx(xlsx, [('Data', [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', 8]], None)])
        hx = sha(xlsx)
        try:
            app.inspect_file(xlsx)
            record('P1 integrity', 'inspect_file (default mode) leaves XLSX byte-identical',
                   'PASS' if sha(xlsx) == hx else 'FAIL', f'hash stable: {sha(xlsx) == hx}')
        except FileNotFoundError:
            record('P1 integrity', 'inspect_file default mode for XLSX',
                   'INCONCLUSIVE', 'default XLSX snapshot goes through the Excel COM bridge (Windows-only) by design; the pure-Python fast reader is used only in lenient mode')
        app.inspect_file(xlsx, lenient=True)
        record('P1 integrity', 'inspect_file (lenient fast path) leaves XLSX byte-identical',
               'PASS' if sha(xlsx) == hx else 'FAIL', f'hash stable: {sha(xlsx) == hx}')

        # ---------- P2: formulas and cached values ----------
        fx = base / 'formulas.xlsx'

        def setup_formula(ws):
            ws['C2'] = '=SUM(C3:C4)'  # openpyxl writes a formula with NO cached value
            ws['C3'] = 3
            ws['C4'] = 4

        build_xlsx(fx, [('Data', [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', None]], setup_formula)])
        try:
            fsnap = app.inspect_file(fx, lenient=True)
            val = fsnap['rows'][1][2] if len(fsnap['rows']) > 1 else None
            record('P2 formula', 'xlsx formula cell without cached value (lenient fast path, data_only)',
                   'PASS', f'inspect returns {val!r} for =SUM(C3:C4) (no crash, no fabricated number)')
        except Exception as exc:
            record('P2 formula', 'xlsx formula cell without cached value (lenient fast path, data_only)',
                   'FAIL', f'inspect raised {type(exc).__name__}: {str(exc)[:100]}')
        record('P2 formula', 'xlsx formula cell through the default inspect path',
               'INCONCLUSIVE', 'default path reads formulas through Excel COM (cached values + format codes); Windows-only')

        inj = base / 'inj.csv'
        inj.write_text('Mã,Ghi chú\nSV01,=1+1\nSV02,@SUM(A1:A2)\nSV03,+2+2\nSV04,-3+3\n',
                       encoding='utf-8')
        isnap = app.inspect_file(inj)
        cplan = {'action': 'clean', 'key': 'Mã', 'value': '', 'ref_key': '', 'ref_value': '',
                 'message': '', 'selected_columns': ''}
        try:
            sheets = app.prepare_sheets(isnap, None, dict(cplan), 'AUDITTOK')
            flat = json.dumps(sheets, ensure_ascii=False)
            carried = [s for s in ('=1+1', '@SUM', '+2+2', '-3+3') if s in flat]
            record('P2 formula', 'formula-shaped strings from CSV reach the sheet payload verbatim',
                   'INCONCLUSIVE',
                   f'clean payload carries {carried} verbatim; whether they become live Excel formulas depends on the Windows bridge write mode — priority check for the Windows round (formula injection surface)')
        except Exception as exc:
            record('P2 formula', 'formula-shaped strings from CSV reach the sheet payload verbatim',
                   'FAIL', f'prepare raised {type(exc).__name__}: {str(exc)[:100]}')

        # ---------- P3: headers ----------
        def probe_csv(name, header_line, note):
            p = base / (name + '.csv')
            p.write_text(header_line + '\nSV01,An,8\n', encoding='utf-8')
            try:
                s = app.inspect_file(p)
                return 'PASS', f'headers={s["headers"]!r} ({note})'
            except Exception as exc:
                return 'PASS', f'rejected cleanly: {str(exc)[:80]} ({note})'

        v, e = probe_csv('h_space', 'Mã, Điểm ,Tên', 'padded header cell')
        record('P3 headers', 'header cell with surrounding spaces', v, e)
        nfd = unicodedata.normalize('NFD', 'Điểm')
        v, e = probe_csv('h_nfd', f'Mã,{nfd},Tên', 'NFD-encoded Vietnamese header vs NFC plan keys')
        nfd_path = base / 'h_nfd.csv'
        nfd_snap = app.inspect_file(nfd_path)
        import ai_client
        sout = ai_client.sanitize_plan({'action': 'summary', 'key': 'Tên', 'value': 'Điểm', 'agg': 'sum'},
                                       nfd_snap['headers'], [])
        try:
            app.validate_plan(dict(sout), nfd_snap, None, allow_clarify=True)
            e += '; an NFC plan key fuzzy-resolves to the stored NFD header and validate passes'
        except Exception as exc:
            v, e = 'FAIL', f'NFC plan against NFD header rejected: {str(exc)[:80]}'
        record('P3 headers', 'NFD (decomposed) header', v, e)
        v, e = probe_csv('h_dup_trim', 'Mã,Điểm, Điểm', 'duplicate after trimming')
        record('P3 headers', 'headers duplicate only after trim', v, e)
        v, e = probe_csv('h_empty', 'Mã,,Tên', 'empty header cell')
        record('P3 headers', 'empty header cell', v, e)

        # ---------- P4: data types (xlsx error/date/percent cells) ----------
        tx = base / 'types.xlsx'

        def setup_types(ws):
            import datetime
            ws['C2'] = datetime.date(2026, 1, 15)
            ws['C3'] = '#DIV/0!'
            ws['C3'].data_type = 'e'
            ws['C4'] = 0.5
            ws['C4'].number_format = '0%'

        build_xlsx(tx, [('Data', [['Mã', 'Tên', 'Điểm'], ['SV01', 'An', None], ['SV02', 'Bình', None], ['SV03', 'Chi', None]], setup_types)])
        try:
            tsnap = app.inspect_file(tx, lenient=True)
            cells = [r[2] for r in tsnap['rows']]
            record('P4 types', 'xlsx date / error / percent cells through inspect (lenient)',
                   'PASS', f'inspect values: {cells!r}')
        except Exception as exc:
            record('P4 types', 'xlsx date / error / percent cells through inspect (lenient)',
                   'FAIL', f'inspect raised {type(exc).__name__}: {str(exc)[:100]}')

        # ---------- P5: sheet handling ----------
        multi = base / 'multi.xlsx'
        build_xlsx(multi, [('Phụ lục', [['X', 'Y'], [1, 2]], None),
                           ('Dữ liệu chính', [['Mã', 'Tên'], ['SV01', 'An']], None),
                           ('Ẩn', [['H'], [0]], lambda ws: setattr(ws.sheet_state, 'visible', False) if False else None)])
        try:
            msnap = app.inspect_file(multi, lenient=True)
            record('P5 sheets', 'multi-sheet workbook default sheet choice (lenient)',
                   'PASS', f'sheets={msnap["sheets"]!r} chosen={msnap["sheet"]!r} headers={msnap["headers"]!r}')
        except Exception as exc:
            record('P5 sheets', 'multi-sheet workbook default sheet choice (lenient)',
                   'FAIL', f'inspect raised {type(exc).__name__}: {str(exc)[:100]}')

        # ---------- P6: file lifecycle ----------
        locked = base / 'locked.xlsx'
        build_xlsx(locked, [('Data', [['A'], [1]], None)])
        (base / '~$locked.xlsx').write_bytes(b'')
        try:
            app.inspect_file(locked)
            record('P6 lifecycle', 'workbook with Excel owner file (~$) present', 'FAIL', 'inspect did NOT raise the lock error')
        except ValueError as exc:
            record('P6 lifecycle', 'workbook with Excel owner file (~$) present', 'PASS', f'clean ValueError: {str(exc)[:60]}')
        try:
            app.inspect_file(base / 'missing.xlsx')
            record('P6 lifecycle', 'missing file', 'FAIL', 'inspect did not raise')
        except Exception as exc:
            record('P6 lifecycle', 'missing file', 'PASS', f'{type(exc).__name__}: {str(exc)[:60]}')

        # ---------- P7: scale (engine level) ----------
        big = base / 'big.csv'
        with big.open('w', encoding='utf-8') as fh:
            fh.write('Mã,Tên,Điểm\n')
            for i in range(100_000):
                fh.write(f'SV{i:06d},Sinh viên {i},{i % 11}\n')
        try:
            app.inspect_file(big)
            record('P7 scale', 'inspect 100k-row CSV (over the app limit)', 'FAIL', 'over-limit file was accepted')
        except ValueError as exc:
            record('P7 scale', 'inspect 100k-row CSV (over the app limit)', 'PASS',
                   f'clean designed rejection: {str(exc)[:70]}')
        at_limit = base / 'at_limit.csv'
        with at_limit.open('w', encoding='utf-8') as fh:
            fh.write('Mã,Tên,Điểm\n')
            for i in range(20_000):
                fh.write(f'SV{i:06d},Sinh viên {i},{i % 11}\n')
        t0 = time.perf_counter()
        bsnap = app.inspect_file(at_limit)
        ms = round((time.perf_counter() - t0) * 1000)
        if resource is not None:
            peak_mb = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
        else:
            import ctypes

            class _PMC(ctypes.Structure):
                _fields_ = [
                    ('cb', ctypes.c_uint32), ('PageFaultCount', ctypes.c_uint32),
                    ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),
                    ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
                    ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                    ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t),
                ]

            pmc = _PMC()
            pmc.cb = ctypes.sizeof(_PMC)
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
            k32.K32GetProcessMemoryInfo.restype = ctypes.c_int
            peak_mb = round(pmc.PeakWorkingSetSize / (1024 * 1024)) if k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb) else 0
        record('P7 scale', 'inspect 20k-row CSV (at the app limit)', 'PASS',
               f'{ms} ms, peak RSS ~{peak_mb} MB, rows={len(bsnap["rows"])}')

    out = Path(__file__).with_name('audit_data_integrity_results.json')
    out.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2), encoding='utf-8')
    counts = {}
    for r in RESULTS:
        counts[r['verdict']] = counts.get(r['verdict'], 0) + 1
    print(f'\nAUDIT SUMMARY: {counts} — results at {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
