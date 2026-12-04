"""Fixture for finding candidate F-API-01: provider response parsing in
call_openai_plan leaks raw exception types (JSONDecodeError, KeyError,
IndexError) for malformed success-path bodies, instead of the clean
RuntimeError pattern used by the HTTPError/URLError paths. The router
catches Exception per candidate, so impact is LOW (misleading
aggregate diagnostics; no crash, no approval/data impact) — the same
class as F-SAN-01.

Exit 1 while the defect reproduces, 0 when every malformed body
surfaces as RuntimeError. Run: python3 -X utf8 qa/repro_response_parsing.py
"""
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ai_client  # noqa: E402

SRC = ['Mã', 'Tên', 'Điểm']


class FakeResp:
    def __init__(self, body):
        self._b = body.encode('utf-8')

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def chat_body(content):
    return json.dumps({'choices': [{'message': {'content': content}}]})


CASES = {
    'empty body': '',
    'truncated JSON': '{"choices": [{"message": {"content": "{\\"action\\": \\"summ',
    'HTML page': '<html><body>Bad Gateway</body></html>',
    'no choices key': '{}',
    'empty choices': '{"choices": []}',
    'non-JSON content': chat_body('hello, here is your plan'),
    'BOM-prefixed body': '﻿' + chat_body('{"action": "summary", "key": "Tên", "value": "Điểm", "agg": "sum"}'),
}

original = urllib.request.urlopen
leaks = 0
for name, body in CASES.items():
    def fake(req, timeout=None, _b=body):
        return FakeResp(_b)
    urllib.request.urlopen = fake
    try:
        ai_client.call_openai_plan('tính tổng điểm theo tên', SRC, SRC,
                                   api_key='sk-fixture', model='m', base_url='https://api.example/v1')
        print(f'OK   {name}: returned a plan (no exception)')
    except RuntimeError as exc:
        print(f'OK   {name}: clean RuntimeError: {str(exc)[:70]}')
    except Exception as exc:  # noqa: BLE001 - the fixture inspects the type
        leaks += 1
        print(f'LEAK {name}: raw {type(exc).__name__}: {str(exc)[:70]}')
    finally:
        urllib.request.urlopen = original

print(f'\nF-API-01 reproduces on {leaks}/{len(CASES)} malformed bodies' if leaks else '\nF-API-01 does not reproduce')
sys.exit(1 if leaks else 0)
