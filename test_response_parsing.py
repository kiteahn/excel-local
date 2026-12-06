"""F-API-01 regression tests (CTO acceptance matrix): malformed
provider response bodies surface as a clean RuntimeError from
call_openai_plan — never as raw JSONDecodeError/KeyError/IndexError,
never quoting the provider body — while defined behaviours stay:
JSON-list content keeps its ValueError, timeout/connection errors keep
their RuntimeError, valid plans are returned unchanged, and the
converted error is NOT a ModelNotFoundError (no false fallback).

Run: python3 -X utf8 test_response_parsing.py
"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_client  # noqa: E402

PASS = 0


def ok(name, cond):
    global PASS
    assert cond, f'FAIL: {name}'
    PASS += 1
    print(f'PASS {name}')


SRC = ['Mã', 'Tên', 'Điểm']
SECRET_BODY = 'PROVIDER-SECRET-BODY-xyz'


class FakeResp:
    def __init__(self, body):
        self._b = body.encode('utf-8') if isinstance(body, str) else body

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def chat_body(content):
    return json.dumps({'choices': [{'message': {'content': content}}]})


def run(behaviour):
    original = urllib.request.urlopen

    def fake(req, timeout=None):
        if isinstance(behaviour, Exception):
            raise behaviour
        return FakeResp(behaviour)

    urllib.request.urlopen = fake
    try:
        plan = ai_client.call_openai_plan('tính tổng điểm theo tên', SRC, SRC,
                                          api_key='sk-test', model='m', base_url='https://api.example/v1')
        return ('plan', plan)
    except Exception as exc:  # noqa: BLE001
        return ('exc', exc)
    finally:
        urllib.request.urlopen = original


MALFORMED = {
    'empty body': '',
    'truncated JSON': '{"choices": [{"message": {"content": "{\\"action\\": \\"summ',
    'HTML 200': f'<html><body>{SECRET_BODY}</body></html>',
    'missing choices': '{}',
    'empty choices': '{"choices": []}',
    'non-JSON content': chat_body(f'here is your plan {SECRET_BODY}'),
    'BOM body': '﻿' + chat_body('{"action": "summary", "key": "Tên", "value": "Điểm", "agg": "sum"}'),
}
for name, body in MALFORMED.items():
    kind, out = run(body)
    ok(f'R-{name}: clean RuntimeError', kind == 'exc' and isinstance(out, RuntimeError))
    ok(f'R-{name}: not a ModelNotFoundError (no false fallback)', not isinstance(out, ai_client.ModelNotFoundError))
    ok(f'R-{name}: message leaks neither raw exception type nor provider body',
       'JSONDecodeError' not in str(out) and 'KeyError' not in str(out) and SECRET_BODY not in str(out))

kind, out = run(chat_body('[1,2,3]'))
ok('R-list content: ValueError preserved (CTO decision)', kind == 'exc' and type(out) is ValueError)
kind, out = run(TimeoutError('timed out'))
ok('R-timeout: RuntimeError as before', kind == 'exc' and isinstance(out, RuntimeError))
kind, out = run(urllib.error.URLError('Connection refused'))
ok('R-connrefused: RuntimeError as before', kind == 'exc' and isinstance(out, RuntimeError))
kind, out = run(chat_body(json.dumps({'action': 'summary', 'key': 'Tên', 'value': 'Điểm', 'agg': 'sum'})))
ok('R-valid plan: returned unchanged', kind == 'plan' and out.get('action') == 'summary' and out.get('agg') == 'sum')

print(f'\nAll {PASS} response-parsing checks passed.')
