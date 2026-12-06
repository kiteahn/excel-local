# -*- coding: utf-8 -*-
"""kNN recovery voter (CTO direction B): determinism, abstention,
gate wiring. The voter ships behind the 'knn_recovery_engine'
config flag (default OFF); with the flag off, routing must be
byte-identical to the MLP-only baseline."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ai_client  # noqa: E402
import knn_router  # noqa: E402

STU = ['Mã SV', 'Họ tên', 'Ngày sinh', 'Lớp', 'Điểm', 'Quê quán']
CHECKS = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(('PASS' if cond else 'FAIL'), name)


# K-01: a clear training-family phrasing votes its action with
# full share and a close neighbour.
pred = knn_router.predict_knn('tách file theo lớp')
check('K-01 split vote', pred and pred[0] == 'split' and pred[1] >= 0.9 and pred[2] >= 0.7)

# K-02: determinism — same input, same output, every time.
again = knn_router.predict_knn('tách file theo lớp')
check('K-02 deterministic', again == pred)

# K-03: gibberish shares word features with almost nothing and its
# nearest neighbour is far away (low similarity -> gates abstain).
pred_g = knn_router.predict_knn('zxqw vbnm kjhg')
check('K-03 gibberish far neighbour', pred_g is None or pred_g[2] < ai_client._KNN_GATE_SIM)

# K-04: flag OFF (default) — recovery is the MLP path, unchanged.
plan_off = ai_client.infer_smart_plan('loc sv co diem tren 8 dum mik', STU, [])
check('K-04 flag off still routes', plan_off and plan_off['action'] == 'filter')

# K-05: flag ON — the same prompt reaches the same destination
# (kNN cascade must not break the accepted baseline routes).
_orig = ai_client.get_config
ai_client.get_config = lambda: {**_orig(), 'knn_recovery_engine': True}
try:
    plan_on = ai_client.infer_smart_plan('loc sv co diem tren 8 dum mik', STU, [])
    plan_on2 = ai_client.infer_smart_plan('tong hop luong theo phong ban', ['Mã NV', 'Họ tên', 'Phòng ban', 'Lương'], [])
finally:
    ai_client.get_config = _orig
check('K-05 flag on same destinations',
      plan_on and plan_on['action'] == 'filter' and plan_on2 and plan_on2['action'] == 'summary')

# K-06: with the flag ON, destructive-adjacent input still gets the
# designed refusal, never a kNN action (guards run before voters).
ai_client.get_config = lambda: {**_orig(), 'knn_recovery_engine': True}
try:
    plan_rm = ai_client.infer_smart_plan('xoa dong trung theo ma sv', STU, [])
finally:
    ai_client.get_config = _orig
check('K-06 removal refusal precedes voters', plan_rm and plan_rm['action'] == 'clarify')

failed = [n for n, ok in CHECKS if not ok]
print(f'{len(CHECKS) - len(failed)}/{len(CHECKS)} knn checks passed')
assert not failed, failed
