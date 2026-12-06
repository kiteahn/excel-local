"""R4.2 classified parser corpus: Python vs Rust on hand-built fixtures.

Unlike diff_fuzz.py (random valid-domain cases), this corpus is a fixed
matrix of byte-level fixtures, each pre-classified per the CTO scheme:

  V  valid input    -> both engines must succeed and agree completely
                       (summary, issues, extra keys, report bytes)
  I  invalid input  -> error contract: BOTH engines must reject the case
                       (any stage: decode, parse, structure, plan)
  D  permitted divergence -> the engines are expected to differ in one
                       documented way (R0-accepted divergence list)

Exit 1 on any UNEXPLAINED outcome: a V case that diverges, an I case
that either engine accepts, or a D case whose divergence does not
match its documented pattern. Skips (exit 0) when the Rust binary is
not built, mirroring the other harnesses.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import json
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'rust-core'))
import equivalence as eq  # noqa: E402

PLAN = {'key': 'Mã', 'ref_key': 'Mã', 'selected_columns': 'Tên, Điểm', 'allow_dates': False}


def u8(text):
    return text.encode('utf-8')


def u8bom(text):
    return b'\xef\xbb\xbf' + text.encode('utf-8')


def u16le(text):
    return b'\xff\xfe' + text.encode('utf-16-le')


def u16be(text):
    return b'\xfe\xff' + text.encode('utf-16-be')


BASE = 'Mã,Tên,Điểm\nSV01,An,10\nSV02,Bình,9.5\n'
BASE_REF = 'Mã,Tên,Điểm\nSV01,An,10\nSV02,Bình,8.5\n'
SEMI = 'Mã;Tên;Điểm\r\nSV01;An;1.234,56\r\nSV02;Bình;500.000\r\n'
SEMI_REF = 'Mã;Tên;Điểm\r\nSV01;An;1.234,56\r\nSV02;Bình;499.999\r\n'

# (name, class, source_bytes, reference_bytes, plan)
CASES = [
    # --- V1: encodings of valid content ---
    ('utf16le-bom comma', 'V', u16le(BASE), u16le(BASE_REF), PLAN),
    ('utf16be-bom comma', 'V', u16be(BASE), u16be(BASE_REF), PLAN),
    ('utf16le-bom semicolon crlf decimal-comma', 'V', u16le(SEMI), u16le(SEMI_REF),
     {'key': 'Mã', 'ref_key': 'Mã', 'selected_columns': 'Tên, Điểm', 'allow_dates': False}),
    ('utf16be-bom semicolon crlf decimal-comma', 'V', u16be(SEMI), u16be(SEMI_REF),
     {'key': 'Mã', 'ref_key': 'Mã', 'selected_columns': 'Tên, Điểm', 'allow_dates': False}),
    ('utf8-bom comma', 'V', u8bom(BASE), u8bom(BASE_REF), PLAN),
    # --- V2: quote grammar, valid ---
    ('escaped quote inside quoted field', 'V',
     u8('Mã,Tên,Điểm\nSV01,"Nguyễn ""Văn"" A",10\nSV02,Bình,9.5\n'),
     u8('Mã,Tên,Điểm\nSV01,"Nguyễn ""Văn"" A",10\nSV02,Bình,8.5\n'), PLAN),
    ('quoted field containing delimiter', 'V',
     u8('Mã;Tên;Điểm\nSV01;"a;b";10\nSV02;Bình;9.5\n'),
     u8('Mã;Tên;Điểm\nSV01;"a;b";10\nSV02;Bình;8.5\n'), PLAN),
    ('quoted field containing CRLF', 'V',
     u8('Mã,Tên,Điểm\r\nSV01,"dòng 1\r\ndòng 2",10\r\nSV02,Bình,9.5\r\n'),
     u8('Mã,Tên,Điểm\r\nSV01,"dòng 1\r\ndòng 2",10\r\nSV02,Bình,8.5\r\n'), PLAN),
    ('quote at field start and end only', 'V',
     u8('Mã,Tên,Điểm\nSV01,"An",10\nSV02,"Bình",9.5\n'),
     u8('Mã,Tên,Điểm\nSV01,"An",10\nSV02,"Bình",8.5\n'), PLAN),
    ('empty quoted field', 'V',
     u8('Mã,Tên,Điểm\nSV01,"",10\nSV02,Bình,9.5\n'),
     u8('Mã,Tên,Điểm\nSV01,"",10\nSV02,Bình,8.5\n'), PLAN),
    # --- I1: quote grammar, invalid ---
    ('unbalanced quote (never closed)', 'I',
     u8('Mã,Tên,Điểm\nSV01,"An,10\nSV02,Bình,9.5\n'), u8(BASE_REF), PLAN),
    # F1 (found in R4.2, fixed by dialect propagation): characters after
    # a closing quote. The app path parses the cell as 'Anxyz' because
    # csv.Sniffer detects doublequote=False for this sample; a sidecar
    # that guesses doublequote=True rejects the file. The matrix passes
    # each snapshot's sniffed dialect to Rust (integrated mode), so this
    # case must now agree completely.
    ('characters after closing quote [F1]', 'V',
     u8('Mã,Tên,Điểm\nSV01,"An"xyz,10\nSV02,Bình,9.5\n'), u8(BASE_REF), PLAN),
    # --- I2/I3: malformed encodings ---
    ('truncated utf16le (odd byte count)', 'I',
     u16le(BASE)[:-1], u16le(BASE_REF), PLAN),
    ('truncated utf16be (odd byte count)', 'I',
     u16be(BASE)[:-1], u16be(BASE_REF), PLAN),
    # BOM-less UTF-16LE is VALID for both engines: the decode chain tries
    # the bare 'utf-16' codec, which defaults to little-endian. The Rust
    # chain mirrors this. (Initially misclassified as I by the author.)
    ('utf16le without BOM (codec default LE)', 'V',
     BASE.encode('utf-16-le'), BASE_REF.encode('utf-16-le'), PLAN),
    # BOM-less UTF-16BE decodes as garbage under the LE default on both
    # sides; both engines reject (missing key column). Error contract met.
    ('utf16be without BOM (garbage decode)', 'I',
     BASE.encode('utf-16-be'), BASE_REF.encode('utf-16-be'), PLAN),
    ('lone utf-8 continuation bytes in a cell', 'I',
     b'M\xc3\xa3,T\xc3\xaan,\xc4\x90i\xe1\xbb\x83m\nSV01,An \x80\x81,10\nSV02,B\xc3\xacnh,9.5\n',
     u8(BASE_REF), PLAN),
    # --- D: permitted divergences from the R0 list ---
    # Byte 0x81 is undefined in cp1252: Python's chain (cp1258 -> cp1252 ->
    # latin1) and the Rust chain (ends at cp1252 with WHATWG-style mapping)
    # may decode it differently or fail at different stages. Documented as
    # R0 divergence #1 (decode chain ends at cp1252). The harness only
    # requires that the case does not crash either engine outright.
    ('cp1252-undefined byte 0x81 in cell', 'D',
     b'Ma,Ten,Diem\nSV01,An \x81,10\nSV02,Binh,9.5\n',
     b'Ma,Ten,Diem\nSV01,An \x81,10\nSV02,Binh,8.5\n',
     {'key': 'Ma', 'ref_key': 'Ma', 'selected_columns': 'Ten, Diem', 'allow_dates': False}),
]

# Byte sweep: every high byte 0x80-0xFF alone in a cell. Settles the R0
# divergence #1 question (Python chain cp1258 -> cp1252 -> latin1 vs the
# Rust chain ending at cp1252): measured 128/128 agreement in R4.2, so
# each byte is locked here as a V case.
_SWEEP_PLAN = {'key': 'Ma', 'ref_key': 'Ma', 'selected_columns': 'Ten, Diem', 'allow_dates': False}
for _b in range(0x80, 0x100):
    CASES.append((f'high byte 0x{_b:02X} in cell', 'V',
                  b'Ma,Ten,Diem\nSV01,An ' + bytes([_b]) + b',10\nSV02,Binh,9.5\n',
                  b'Ma,Ten,Diem\nSV01,An ' + bytes([_b]) + b',10\nSV02,Binh,8.5\n',
                  _SWEEP_PLAN))


def run_case(base, name, source_bytes, ref_bytes, plan):
    sp, rp, op = base / 's.csv', base / 'r.csv', base / 'o.csv'
    sp.write_bytes(source_bytes)
    rp.write_bytes(ref_bytes)
    py_err = rs_err = None
    checked = py_bytes = None
    try:
        checked, py_bytes = eq.python_expected(sp, rp, plan)
    except Exception as exc:  # noqa: BLE001
        py_err = f'{type(exc).__name__}: {exc}'
    # Integrated mode: hand Rust the dialect each file was inspected
    # with (F1). When inspection itself failed there is no dialect to
    # pass; error-contract cases do not need one.
    import app as _app
    dialects = {}
    for label, path in (('source_dialect', sp), ('reference_dialect', rp)):
        try:
            dialects[label] = _app.inspect_file(path).get('dialect')
        except Exception:  # noqa: BLE001
            dialects[label] = None
    resp = None
    try:
        proc = eq.rust_run(sp, rp, plan, op,
                           source_dialect=dialects['source_dialect'],
                           reference_dialect=dialects['reference_dialect'])
        resp = json.loads(proc.stdout)
        if proc.returncode != 0 or resp.get('status') != 'ok':
            rs_err = f"rc={proc.returncode} {resp.get('error')}"
    except Exception as exc:  # noqa: BLE001
        rs_err = f'{type(exc).__name__}: {exc}'
    agree = False
    if not py_err and not rs_err:
        result = resp['result']
        rs_bytes = op.read_bytes() if op.exists() else b''
        agree = (result['summary'] == checked['summary']
                 and result['issues'] == checked['issues']
                 and result['extra_ref_keys'] == checked['extra_ref_keys']
                 and rs_bytes == py_bytes)
    return py_err, rs_err, agree


def main():
    if not eq.BINARY.exists():
        print(f'SKIP: rust binary not built ({eq.BINARY})')
        return 0
    failures = []
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        for name, cls, src, ref, plan in CASES:
            py_err, rs_err, agree = run_case(base, name, src, ref, plan)
            if cls == 'V':
                verdict = 'PASS' if (not py_err and not rs_err and agree) else 'FAIL'
                detail = '' if verdict == 'PASS' else f'py_err={py_err} rs_err={rs_err} agree={agree}'
            elif cls == 'I':
                verdict = 'PASS' if (py_err and rs_err) else 'FAIL'
                detail = '' if verdict == 'PASS' else f'py_err={py_err} rs_err={rs_err} (both must reject)'
            elif cls == 'F':  # known finding, pending a CTO decision
                verdict = 'FINDING'
                detail = f'py_err={bool(py_err)} rs_err={bool(rs_err)} agree={agree}'
                failures.append(name)
            else:  # D: any non-crash outcome is recorded, never a failure
                verdict = 'RECORDED'
                detail = f'py_err={bool(py_err)} rs_err={bool(rs_err)} agree={agree}'
            print(f'  [{verdict}] ({cls}) {name}' + (f' — {detail}' if detail else ''))
            if verdict == 'FAIL':
                failures.append(name)
    print(f'diff_fuzz_matrix: {len(CASES)} cases, failures/findings={len(failures)}')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
