"""F-MDL-01B acceptance tests (CTO matrix): model fallback through a
provider's configured alt_models happens ONLY when the provider
positively reports model-not-found. A bare 404, 401, 429 and 5xx must
never trigger a fallback, order must follow the configuration, and a
successful-but-unusual plan (clarify) must not trigger one either.

Run: python3 -X utf8 test_model_fallback.py
"""
import io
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
GOOD_PLAN = {'action': 'summary', 'key': 'Tên', 'value': 'Điểm', 'agg': 'sum'}


def http_error(code, body_obj_or_text):
    if isinstance(body_obj_or_text, (dict, list)):
        raw = json.dumps(body_obj_or_text).encode('utf-8')
    else:
        raw = str(body_obj_or_text).encode('utf-8')
    return urllib.error.HTTPError('https://api.example/v1/chat/completions', code, 'err', hdrs=None, fp=io.BytesIO(raw))


def call_with_http(error):
    """Run call_openai_plan against a urlopen that raises `error`."""
    original = urllib.request.urlopen

    def fake_urlopen(req, timeout=None):
        raise error

    urllib.request.urlopen = fake_urlopen
    try:
        ai_client.call_openai_plan('tính tổng điểm theo tên', SRC, SRC,
                                   api_key='sk-test', model='m-primary', base_url='https://api.example/v1')
        return None
    except Exception as exc:  # noqa: BLE001 - the test inspects the type
        return exc
    finally:
        urllib.request.urlopen = original


print('--- Error typing: positive model-not-found identification ---')
exc = call_with_http(http_error(404, {'error': {'message': 'model missing', 'code': 'model_not_found'}}))
ok('M-01 404 + structured code model_not_found -> ModelNotFoundError', isinstance(exc, ai_client.ModelNotFoundError))
exc = call_with_http(http_error(404, {'error': {'message': 'The model `llama-x` does not exist or you do not have access to it.', 'type': 'invalid_request_error'}}))
ok('M-02 404 + Groq-style message naming the model -> ModelNotFoundError', isinstance(exc, ai_client.ModelNotFoundError))
exc = call_with_http(http_error(404, {'error': {'message': 'models/gemini-x is not found for API version v1beta'}}))
ok('M-03 404 + Gemini-style message -> ModelNotFoundError', isinstance(exc, ai_client.ModelNotFoundError))
exc = call_with_http(http_error(404, 'Not Found'))
ok('M-04 bare 404 without model evidence -> RuntimeError, NOT ModelNotFoundError',
   isinstance(exc, RuntimeError) and not isinstance(exc, ai_client.ModelNotFoundError))
exc = call_with_http(http_error(404, {'error': {'message': 'resource not found'}}))
ok('M-05 404 for another resource -> no fallback typing',
   isinstance(exc, RuntimeError) and not isinstance(exc, ai_client.ModelNotFoundError))
for code in (401, 429, 500, 503):
    exc = call_with_http(http_error(code, {'error': {'message': 'The model `x` does not exist', 'code': 'model_not_found'}}))
    ok(f'M-06 HTTP {code} never typed as model-not-found even with a model message',
       isinstance(exc, RuntimeError) and not isinstance(exc, ai_client.ModelNotFoundError))

print('--- Fallback behaviour over a scripted provider call ---')
CALLS = []


def scripted(script):
    def stub(prompt, source_columns, reference_columns=(), api_key=None, model=None, base_url=None):
        CALLS.append(model)
        outcome = script[model]
        if isinstance(outcome, Exception):
            raise outcome
        return dict(outcome)
    return stub


def run_fallback(script, cand):
    CALLS.clear()
    original = ai_client.call_openai_plan
    ai_client.call_openai_plan = scripted(script)
    try:
        return ai_client._call_with_model_fallback(cand, 'p', SRC, SRC), None
    except Exception as exc:  # noqa: BLE001
        return None, exc
    finally:
        ai_client.call_openai_plan = original


CAND = {'name': 'P', 'base_url': 'https://api.example/v1', 'api_key': 'sk-test',
        'model': 'm1', 'models': ['m1', 'm2', 'm3']}
MNF = ai_client.ModelNotFoundError('model not found')

plan, exc = run_fallback({'m1': GOOD_PLAN}, CAND)
ok('M-07 primary 200 -> plan returned, exactly one call', plan is not None and CALLS == ['m1'])
plan, exc = run_fallback({'m1': MNF, 'm2': GOOD_PLAN}, CAND)
ok('M-08 primary model-not-found -> alt answers, order preserved', plan is not None and CALLS == ['m1', 'm2'])
plan, exc = run_fallback({'m1': MNF, 'm2': MNF, 'm3': MNF}, CAND)
ok('M-09 all models not found -> stops after the last, raises ModelNotFoundError',
   exc is not None and isinstance(exc, ai_client.ModelNotFoundError) and CALLS == ['m1', 'm2', 'm3'])
plan, exc = run_fallback({'m1': RuntimeError('401'), 'm2': GOOD_PLAN}, CAND)
ok('M-10 primary 401 RuntimeError -> no fallback, one call, original error',
   exc is not None and str(exc) == '401' and CALLS == ['m1'])
plan, exc = run_fallback({'m1': RuntimeError('429'), 'm2': GOOD_PLAN}, CAND)
ok('M-11 primary 429 -> no fallback (fallback is not a rate-limit retry)', exc is not None and CALLS == ['m1'])
plan, exc = run_fallback({'m1': {'action': 'clarify', 'message': '?'}}, CAND)
ok('M-12 successful clarify plan -> returned as-is, no fallback', plan is not None and plan['action'] == 'clarify' and CALLS == ['m1'])
plan, exc = run_fallback({'m1': GOOD_PLAN}, {'name': 'P', 'base_url': 'u', 'api_key': 'k', 'model': 'm1'})
ok('M-13 candidate without a models list -> single primary call', plan is not None and CALLS == ['m1'])

print('--- Candidate construction carries the ordered model list ---')
cfg = {'provider_keys': {'gemini': 'K1', 'groq': 'K2'}}
cand = ai_client.get_active_candidates(cfg, requested_provider='gemini')[0]
ok('M-14 gemini candidate models = verified catalog order', cand['models'] == ['gemini-2.5-flash', 'gemini-2.5-flash-lite'])
cand = ai_client.get_active_candidates(cfg, requested_provider='groq')[0]
ok('M-15 groq candidate models = verified catalog order, no retired llama',
   cand['models'] == ['openai/gpt-oss-120b', 'openai/gpt-oss-20b'])
cand = ai_client.get_active_candidates({}, api_key='sk-x', model='only-this')[0]
ok('M-16 explicit key/model candidate has no profile model list', 'models' not in cand and cand['model'] == 'only-this')

print(f'\nAll {PASS} model-fallback checks passed.')
