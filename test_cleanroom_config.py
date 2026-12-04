"""Clean-room filesystem regression tests (CTO backlog P0, 2026-11-26).

The Windows CI failure investigation found code that silently depended on
directories already existing (.work/, config parent). These tests pin the
contract on a pristine filesystem: no config file, no parent directories.
They are hermetic (temp dirs only) and platform-independent; the DPAPI key
path uses the same simulated reversible cipher as test_router.py because
real DPAPI only exists on Windows.
"""
import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import base64
import tempfile
from pathlib import Path

import ai_client
import app

CHECKS = []

def ok(name, cond):
    assert cond, name
    CHECKS.append(name); print(f'  [PASS] {name}')

def run():
    original_config = ai_client.CONFIG_FILE
    original_protect = ai_client.dpapi_protect
    original_unprotect = ai_client.dpapi_unprotect
    try:
        with tempfile.TemporaryDirectory() as td:
            nested = Path(td) / 'a' / 'b' / 'config.json'

            # C-01: get_config on a config file that does not exist at all
            ai_client.CONFIG_FILE = nested
            cfg = ai_client.get_config()
            ok('C-01 get_config khong file -> tra defaults, khong loi',
               isinstance(cfg, dict) and 'provider' in cfg)

            # C-02: save_config without secrets creates the parent chain
            ai_client.save_config({'provider': 'ollama'})
            ok('C-02 save_config tu tao thu muc cha + ghi file',
               nested.exists() and 'ollama' in nested.read_text(encoding='utf-8'))

            # C-03: with a key, under a simulated DPAPI cipher, still creates
            # parents and never writes plaintext
            ai_client.dpapi_protect = lambda s: '' if not s else 'dpapi:' + base64.b64encode(s.encode('utf-8')).decode('ascii')
            ai_client.dpapi_unprotect = lambda c: base64.b64decode(c[6:].encode('ascii')).decode('utf-8') if c and c.startswith('dpapi:') else (c or '')
            nested2 = Path(td) / 'x' / 'y' / 'z' / 'config.json'
            ai_client.CONFIG_FILE = nested2
            ai_client.save_config({'openai_api_key': 'sk-cleanroom-secret'})
            raw = nested2.read_text(encoding='utf-8')
            ok('C-03 save_config co khoa: tao cha, chi ghi ciphertext',
               nested2.exists() and 'sk-cleanroom-secret' not in raw and 'dpapi:' in raw)
            ok('C-03b get_config doc lai dung khoa', ai_client.get_config()['openai_api_key'] == 'sk-cleanroom-secret')

            # C-04: refusal path (encryption unavailable -> plaintext fallback)
            # must raise and write nothing, not even an empty file
            ai_client.dpapi_protect = lambda s: s
            nested3 = Path(td) / 'nope' / 'config.json'
            ai_client.CONFIG_FILE = nested3
            try:
                ai_client.save_config({'openai_api_key': 'sk-must-not-land'})
                ok('C-04 tu choi khi DPAPI hong', False)
            except RuntimeError:
                ok('C-04 tu choi khi DPAPI hong', not nested3.exists())

        # C-05: cleanup_stale_work_dirs tolerates a missing .work directory
        original_work = app.WORK
        try:
            app.WORK = Path(tempfile.gettempdir()) / 'excel-lazy-definitely-missing-work'
            if app.WORK.exists():
                app.WORK.rmdir()
            app.cleanup_stale_work_dirs(max_age_seconds=0)
            ok('C-05 cleanup bo qua .work chua ton tai', True)
        finally:
            app.WORK = original_work
    finally:
        ai_client.CONFIG_FILE = original_config
        ai_client.dpapi_protect = original_protect
        ai_client.dpapi_unprotect = original_unprotect

    print(f'\nAll {len(CHECKS)} clean-room checks passed.')

if __name__ == '__main__':
    run()
