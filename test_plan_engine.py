"""R2 integration tests: infer_smart_plan routed through the Rust sidecar.

The Python implementation remains the reference. Because inference is a
pure function, EVERY sidecar problem (flag on but binary missing, crash,
garbage output, schema-invalid plan) must fall back to Python with
identical results — there is no partial execution to protect against.
A routed answer of None ("no plan") is legitimate and must NOT be
confused with a routing miss.

Rust-dependent cases skip cleanly when the sidecar binary is not built.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import json
import tempfile
from pathlib import Path

import ai_client

CHECKS = []
REAL_BINARY = ai_client._rust_core_path()

SRC = ['STT', 'Mã SV', 'Họ tên', 'Lớp', 'Điểm', 'Học phí']
REF = ['Mã SV', 'Họ tên', 'Quê quán', 'Học bổng']
CASES = [
    ("Đối chiếu theo Mã SV để lấy Quê quán từ danh mục", SRC, REF),
    ("tính tổng học phí theo lớp", SRC, []),
    ("tính trung bình điểm theo khoa", ['Khoa', 'Điểm', 'Tên'], []),
    ("làm sạch cột Họ tên", SRC, []),
    ("lọc danh sách lớp trưởng", ['Họ tên', 'Chức vụ'], []),
    ("lọc điểm > 8", ['Họ tên', 'Điểm'], []),
    ("kiểm chứng theo Mã SV so sánh Điểm và Học phí", SRC, ['Mã SV', 'Điểm', 'Học phí']),
    ("hướng dẫn sử dụng", SRC, []),
    ("một câu không liên quan gì cả", SRC, REF),
    ("lọc lớp trưởng", [], []),
]


def ok(name, cond):
    assert cond, name
    CHECKS.append(name)
    print(f'  [PASS] {name}')


def reference(prompt, src, ref):
    return ai_client._infer_smart_plan_python(prompt, list(src), list(ref))


def all_match():
    # Pass-1 routing parity (INTEL boundary): the sidecar implements
    # pass 1; the NN recovery layer above it is Python-only.
    return all(ai_client.infer_smart_plan_pass1(p, list(s), list(r)) == reference(p, s, r) for p, s, r in CASES)


def make_fake(path, body):
    path.write_text('#!/usr/bin/env python3\nimport sys, json\n' + body, encoding='utf-8')
    path.chmod(0o755)
    return path


def run():
    originals = (ai_client._rust_plan_enabled, ai_client._rust_core_path)
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        # PE-01: flag OFF (default) — pure Python reference behaviour.
        ai_client._rust_plan_enabled = lambda: False
        ok('PE-01 flag OFF: infer khop ban Python tren toan bo ca mau', all_match())

        if not REAL_BINARY.exists():
            print(f'  [SKIP] Rust binary not built at {REAL_BINARY}; ON/fallback cases skipped.')
            ai_client._rust_plan_enabled, ai_client._rust_core_path = originals
            print(f'\n{len(CHECKS)} plan-engine checks passed (partial, binary missing).')
            return

        # PE-02: flag ON with the real binary — routed, identical results.
        ai_client._rust_plan_enabled = lambda: True
        ai_client._rust_core_path = lambda: REAL_BINARY
        ok('PE-02 flag ON: routing thuc su kich hoat (khong MISS) va ket qua khop Python',
           ai_client._rust_infer_plan(*CASES[0]) is not ai_client._RUST_PLAN_MISS and all_match())

        # PE-03: a routed None is an answer, not a miss.
        ok('PE-03 prompt khong co ke hoach: Rust tra None hop le, khong nham voi MISS',
           ai_client._rust_infer_plan("một câu không liên quan gì cả", SRC, REF) is None)

        # PE-04: flag ON, binary missing -> Python fallback, identical.
        ai_client._rust_core_path = lambda: base / 'no-such-binary'
        ok('PE-04 binary thieu: fallback Python, ket qua khop', all_match())

        # PE-05: engine crashes -> fallback.
        fake_exit = make_fake(base / 'fake_exit.py', "sys.exit(1)\n")
        ai_client._rust_core_path = lambda: fake_exit
        ok('PE-05 engine exit 1: fallback Python, ket qua khop', all_match())

        # PE-06: garbage stdout -> fallback.
        fake_garbage = make_fake(base / 'fake_garbage.py', "print('not json at all')\n")
        ai_client._rust_core_path = lambda: fake_garbage
        ok('PE-06 engine tra rac: fallback Python, ket qua khop', all_match())

        # PE-07: schema-invalid plan (unknown action) -> rejected, fallback.
        fake_bogus = make_fake(base / 'fake_bogus.py',
                               "req = json.load(sys.stdin)\n"
                               "print(json.dumps({'protocol_version': 1, 'request_id': req.get('request_id'), 'status': 'ok', 'result': {'plan': {'action': 'bogus', 'key': 'x'}}}))\n")
        ai_client._rust_core_path = lambda: fake_bogus
        ok('PE-07 plan sai schema (action la): tu choi, fallback Python', all_match())

        # PE-08: wrong request_id echo -> rejected, fallback.
        fake_wrongid = make_fake(base / 'fake_wrongid.py',
                                 "req = json.load(sys.stdin)\n"
                                 "print(json.dumps({'protocol_version': 1, 'request_id': 'other', 'status': 'ok', 'result': {'plan': None}}))\n")
        ai_client._rust_core_path = lambda: fake_wrongid
        ok('PE-08 request_id lech: tu choi, fallback Python',
           ai_client._rust_infer_plan(*CASES[0]) is ai_client._RUST_PLAN_MISS and all_match())

    ai_client._rust_plan_enabled, ai_client._rust_core_path = originals
    print(f'\nAll {len(CHECKS)} plan-engine checks passed.')


if __name__ == '__main__':
    run()
