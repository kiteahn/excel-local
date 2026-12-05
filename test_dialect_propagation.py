"""F1 dialect-propagation tests.

Finding (R4.2): the sidecar guessed CSV quote axes that Python had
already sniffed, so a file the preview accepted (e.g. `"An"xyz`, which
csv.Sniffer reads with doublequote=False as the cell 'Anxyz') could be
rejected by Rust at execution time. Fix: inspect_file stores the
sniffed dialect on the snapshot and _rust_verify_report passes it as
optional source_dialect/reference_dialect params; the sidecar parses
with exactly that dialect when present and keeps its previous guessing
behaviour when absent (pre-F1 requests stay compatible — the R0
equivalence harness exercises that path unchanged).

Protocol-level cases use Python's csv.reader with an explicit dialect
as the oracle and compare full verify results, not just error states.
Rust-dependent cases skip cleanly when the binary is not built.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import csv
import io
import json
import subprocess
import tempfile
from pathlib import Path

import app

CHECKS = []
BINARY = app._rust_core_path()


def ok(name, cond):
    assert cond, name
    CHECKS.append(name)
    print(f'  [PASS] {name}')


def rust_verify(src, ref, plan, out, **extra_params):
    params = {'source': str(src), 'reference': str(ref), 'key': plan['key'],
              'ref_key': plan['ref_key'],
              'compare_columns': [c.strip() for c in plan['selected_columns'].split(',')],
              'output_csv': str(out), 'allow_dates': False, 'vn_dot_thousands': True}
    params.update(extra_params)
    req = {'protocol_version': 1, 'request_id': 'dialect-test', 'action': 'verify_csv', 'params': params}
    proc = subprocess.run([str(BINARY)], input=json.dumps(req, ensure_ascii=False),
                          capture_output=True, text=True, timeout=30)
    return proc.returncode, json.loads(proc.stdout)


def python_oracle(src_bytes, dialect_kwargs, plan):
    """Parse with an explicit csv dialect and run the Python verify."""
    def snap(data):
        text = data.decode('utf-8')
        rows = list(csv.reader(io.StringIO(text, newline=''), strict=True, **dialect_kwargs))
        return {'headers': rows[0], 'data': rows[1:], 'path': 'oracle', 'hash': '',
                'header_row': 1, 'column_offset': 0, 'sheet': 'CSV',
                'metadata': {'sheets': {'CSV': {}}}}
    return app.run_verify(snap(src_bytes), snap(REF_BYTES), plan)


SRC_F1 = 'Mã,Tên,Điểm\nSV01,"An"xyz,10\nSV02,Bình,9.5\n'.encode('utf-8')
REF_BYTES = 'Mã,Tên,Điểm\nSV01,Anxyz,10\nSV02,Bình,8.5\n'.encode('utf-8')
PLAN = {'key': 'Mã', 'ref_key': 'Mã', 'selected_columns': 'Tên, Điểm', 'allow_dates': False}


def run():
    originals = (app._rust_verify_enabled, app._rust_core_path, app.WORK)
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()

        # DP-01 (no binary needed): the snapshot carries the sniffed dialect.
        f1 = base / 'f1.csv'
        f1.write_bytes(SRC_F1)
        snap = app.inspect_file(f1)
        ok('DP-01 snapshot carries sniffed dialect with doublequote=False',
           snap.get('dialect', {}).get('doublequote') is False
           and snap['dialect'].get('delimiter') == ',')

        if not BINARY.exists():
            print(f'  [SKIP] Rust binary not built at {BINARY}; protocol cases skipped.')
            app._rust_verify_enabled, app._rust_core_path, app.WORK = originals
            print(f'\n{len(CHECKS)} dialect checks passed (partial, binary missing).')
            return

        ref = base / 'ref.csv'
        ref.write_bytes(REF_BYTES)

        # DP-02: old-style request (no dialect params) on the F1 file is
        # still answered — with the legacy guessing behaviour it rejects
        # the file; compatibility means the protocol shape works, and
        # the R0 harness proves unchanged results on standard files.
        rc, resp = rust_verify(f1, ref, PLAN, base / 'o1.csv')
        ok('DP-02 pre-F1 request shape still processed (legacy behaviour)',
           rc == 1 and resp.get('status') == 'error'
           and resp['error']['code'] == 'malformed_csv')

        # DP-03: with the sniffed dialect, Rust agrees with the Python
        # oracle completely (summary + issues), i.e. 'Anxyz' matched.
        dialect = snap['dialect']
        rc, resp = rust_verify(f1, ref, PLAN, base / 'o2.csv',
                               source_dialect=dialect, reference_dialect=app.inspect_file(ref)['dialect'])
        oracle = python_oracle(SRC_F1, {'delimiter': ',', 'doublequote': False}, PLAN)
        ok('DP-03 F1 with dialect: Rust summary+issues equal Python oracle',
           rc == 0 and resp['result']['summary'] == oracle['summary']
           and resp['result']['issues'] == oracle['issues'])

        # DP-04: full app path — flag ON, execute_batch succeeds via Rust
        # and the report bytes equal the Python engine's bytes.
        src_dir = base / 'sources'
        src_dir.mkdir()
        (src_dir / 'f1.csv').write_bytes(SRC_F1)
        plan = {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'ref_value': '',
                'selected_columns': 'Tên, Điểm', 'message': 'dialect test'}
        app._rust_verify_enabled = lambda: False
        rep_py = app.execute_batch(src_dir, reference_path=ref, plan=dict(plan), output_dir=base / 'out_py')
        app._rust_verify_enabled = lambda: True
        app._rust_core_path = lambda: BINARY
        rep_rs = app.execute_batch(src_dir, reference_path=ref, plan=dict(plan), output_dir=base / 'out_rs')
        ok('DP-04 app path: F1 file verifies via Rust, bytes equal Python',
           rep_rs['succeeded'] == 1 and rep_rs['results'][0].get('engine') == 'rust'
           and Path(rep_rs['results'][0]['output']).read_bytes()
           == Path(rep_py['results'][0]['output']).read_bytes())

        # DP-05: source and reference with DIFFERENT dialects are handled
        # independently (';' + CRLF + doublequote=False source, ',' ref).
        src2 = base / 'src2.csv'
        src2.write_bytes('Mã;Tên;Điểm\r\nSV01;"An"xyz;10\r\nSV02;Bình;9.5\r\n'.encode('utf-8'))
        d_src = app.inspect_file(src2)['dialect']
        d_ref = app.inspect_file(ref)['dialect']
        rc, resp = rust_verify(src2, ref, PLAN, base / 'o3.csv',
                               source_dialect=d_src, reference_dialect=d_ref)
        ok('DP-05 per-file dialects applied independently',
           rc == 0 and resp['result']['summary']['matched_rows'] == 1
           and resp['result']['summary']['mismatch_rows'] == 1
           and d_src['delimiter'] == ';' and d_ref['delimiter'] == ',')

        # DP-06: QUOTE_NONE via explicit dialect equals the Python oracle
        # (quotes are data; a comma inside quotes still splits).
        src3 = base / 'src3.csv'
        src3_bytes = 'Mã,Tên,Điểm\nSV01,"An",10\nSV02,Bình,9.5\n'.encode('utf-8')
        src3.write_bytes(src3_bytes)
        none_dialect = {'delimiter': ',', 'quotechar': '"', 'quoting': 3,
                        'doublequote': True, 'skipinitialspace': False, 'escapechar': None}
        rc, resp = rust_verify(src3, ref, PLAN, base / 'o4.csv',
                               source_dialect=none_dialect, reference_dialect=none_dialect)
        oracle3 = python_oracle(src3_bytes, {'delimiter': ',', 'quoting': csv.QUOTE_NONE}, PLAN)
        ok('DP-06 QUOTE_NONE: Rust equals Python oracle',
           rc == 0 and resp['result']['summary'] == oracle3['summary']
           and resp['result']['issues'] == oracle3['issues'])

        # DP-07: skipinitialspace=True via explicit dialect equals oracle.
        src4 = base / 'src4.csv'
        src4_bytes = 'Mã,Tên,Điểm\nSV01, "An",10\nSV02, Bình,9.5\n'.encode('utf-8')
        src4.write_bytes(src4_bytes)
        skip_dialect = dict(none_dialect, quoting=0, skipinitialspace=True)
        rc, resp = rust_verify(src4, ref, PLAN, base / 'o5.csv',
                               source_dialect=skip_dialect, reference_dialect=skip_dialect)
        oracle4 = python_oracle(src4_bytes, {'delimiter': ',', 'skipinitialspace': True}, PLAN)
        ok('DP-07 skipinitialspace: Rust equals Python oracle',
           rc == 0 and resp['result']['summary'] == oracle4['summary']
           and resp['result']['issues'] == oracle4['issues'])

        # DP-08: unsupported dialect features are REFUSED, never silently
        # mis-parsed: escapechar set, and QUOTE_NONNUMERIC.
        rc, resp = rust_verify(f1, ref, PLAN, base / 'o6.csv',
                               source_dialect=dict(dialect, escapechar='\\'))
        ok('DP-08a escapechar refused as unsupported_dialect',
           rc == 1 and resp['error']['code'] == 'unsupported_dialect')
        rc, resp = rust_verify(f1, ref, PLAN, base / 'o7.csv',
                               source_dialect=dict(dialect, quoting=2))
        ok('DP-08b QUOTE_NONNUMERIC refused as unsupported_dialect',
           rc == 1 and resp['error']['code'] == 'unsupported_dialect')

        # DP-09: Combined Vietnamese/Excel F1 parity — UTF-8 BOM + ';' + decimal commas
        # + quoted commas/newlines crossing the 8192-char sniff boundary (source vs ',' ref).
        vn_note_src = (
            'Địa chỉ: Q1, TP.HCM ' + ('a' * 40)
            + '\r\nGhi chú: =HYPERLINK("http://x","y") ' + ('b' * 180)
            + '\r\nDòng 3'
        )
        vn_note_ref_diff = vn_note_src[:-6] + 'Dòng khác'
        vn_note_q = '"' + vn_note_src.replace('"', '""') + '"'
        vn_note_diff_q = '"' + vn_note_ref_diff.replace('"', '""') + '"'
        vn_src_lines = ['Mã;Số tiền;Ghi chú']
        vn_ref_lines = ['Mã,Số tiền,Ghi chú']
        for i in range(1, 33):
            if i == 2:
                s_amt, r_amt, r_note = '-12,5', '-12.5', vn_note_q
            elif i == 31:
                s_amt, r_amt, r_note = '0,75', '0.76', vn_note_diff_q
            elif i == 32:
                s_amt, r_amt, r_note = '-1.234,56', '-1234.50', vn_note_q
            else:
                s_amt, r_amt, r_note = '1.234,56', '1234.56', vn_note_q
            vn_src_lines.append(f'SV{i:02d};{s_amt};{vn_note_q}')
            vn_ref_lines.append(f'SV{i:02d},{r_amt},{r_note}')
        vn_src_dir = base / 'sources_vn'
        vn_src_dir.mkdir()
        vn_src = vn_src_dir / 'vn_bom_8192_semi.csv'
        vn_ref = base / 'vn_ref_comma.csv'
        vn_src_text = '\r\n'.join(vn_src_lines) + '\r\n'
        vn_src_bytes = vn_src_text.encode('utf-8-sig')
        vn_ref_bytes = ('\n'.join(vn_ref_lines) + '\n').encode('utf-8')
        vn_src.write_bytes(vn_src_bytes)
        vn_ref.write_bytes(vn_ref_bytes)

        vn_src_snap = app.inspect_file(vn_src)
        vn_ref_snap = app.inspect_file(vn_ref)
        vn_plan = {'action': 'verify', 'key': 'Mã', 'ref_key': 'Mã', 'ref_value': '',
                   'selected_columns': 'Số tiền, Ghi chú', 'message': 'vn f1 dialect parity'}
        py_vn = app.run_verify(vn_src_snap, vn_ref_snap, vn_plan)
        rc_vn, resp_vn = rust_verify(
            vn_src, vn_ref, vn_plan, base / 'o8_vn.csv',
            source_dialect=vn_src_snap['dialect'], reference_dialect=vn_ref_snap['dialect'],
        )
        app._rust_verify_enabled = lambda: False
        rep_vn_py = app.execute_batch(vn_src_dir, reference_path=vn_ref, plan=dict(vn_plan), output_dir=base / 'out_vn_py')
        app._rust_verify_enabled = lambda: True
        app._rust_core_path = lambda: BINARY
        rep_vn_rs = app.execute_batch(vn_src_dir, reference_path=vn_ref, plan=dict(vn_plan), output_dir=base / 'out_vn_rs')
        py_vn_bytes = Path(rep_vn_py['results'][0]['output']).read_bytes()
        rs_vn_bytes = Path(rep_vn_rs['results'][0]['output']).read_bytes()
        rs_vn_rows = list(csv.reader(io.StringIO(rs_vn_bytes.decode('utf-8-sig'), newline='')))
        ok('DP-09 F1 VN CSV parity (UTF-8 BOM + ";" + decimal comma + >8192 quoted multiline): Rust == Python bytes & values',
           len(vn_src_text) > 8192
           and vn_src_snap['headers'] == ['Mã', 'Số tiền', 'Ghi chú']
           and vn_src_snap['dialect']['delimiter'] == ';'
           and vn_ref_snap['dialect']['delimiter'] == ','
           and rc_vn == 0
           and resp_vn['result']['summary'] == py_vn['summary']
           and resp_vn['result']['issues'] == py_vn['issues']
           and py_vn['summary']['matched_rows'] == 30
           and py_vn['summary']['mismatch_rows'] == 2
           and py_vn['summary']['cells_mismatch'] == 3
           and rep_vn_rs['succeeded'] == 1 and rep_vn_rs['results'][0].get('engine') == 'rust'
           and rs_vn_bytes == py_vn_bytes
           and rs_vn_bytes.startswith(b'\xef\xbb\xbf')
           and rs_vn_bytes.endswith(b'\r\n')
           and rs_vn_rows == [
               ['Dòng', 'Khóa', 'Cột', 'Giá trị file gốc', 'Giá trị file đối chiếu', 'Kết quả'],
               ['32', 'SV31', 'Số tiền', '0,75', '0.76', 'Lệch'],
               ['32', 'SV31', 'Ghi chú', vn_note_src, vn_note_ref_diff, 'Lệch'],
               ['33', 'SV32', 'Số tiền', '-1.234,56', '-1234.50', 'Lệch'],
           ]
           and vn_src.read_bytes() == vn_src_bytes
           and vn_ref.read_bytes() == vn_ref_bytes)

    app._rust_verify_enabled, app._rust_core_path, app.WORK = originals
    print(f'\nAll {len(CHECKS)} dialect propagation checks passed.')


if __name__ == '__main__':
    run()
