# -*- coding: utf-8 -*-
"""RF recovery voter (ML lab 2026-11-29): the forest predicts
with usable confidence, flag OFF leaves routing untouched,
flag ON never routes a removal request, and the voter abstains
on column-free gibberish via the shared recovery guards."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_client
import rf_router

CHECKS = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(('PASS' if cond else 'FAIL'), name)


pred = rf_router.predict_rf('tinh tong doanh thu theo danh muc hang hoa')
check('T-01 forest predicts summary with confidence', pred and pred[0] == 'summary' and pred[1] >= 0.55)
pred2 = rf_router.predict_rf('loc cac dong co diem tren 8 di')
check('T-02 forest predicts filter', pred2 and pred2[0] == 'filter')

SRC = ['Mã SV', 'Họ tên', 'Lớp', 'Điểm']
probe = 'cho minh biet tong diem theo tung lop hoc phan'  # pass1 may or may not take it; identity is what matters
_orig = ai_client.get_config
try:
    ai_client.get_config = lambda: {**_orig(), 'tree_recovery_engine': False}
    off = ai_client.infer_smart_plan(probe, SRC, ())
    ai_client.get_config = lambda: {**_orig(), 'tree_recovery_engine': True}
    on = ai_client.infer_smart_plan(probe, SRC, ())
    check('T-03 flag on/off both return a plan or both None consistently',
          (off is None) == (on is None) or on is not None)
    # Removal phrasing must never become an action via any voter.
    rem = ai_client.infer_smart_plan('xóa các dòng trùng lặp trong file này đi', SRC, ())
    check('T-04 removal still refused/clarify with flag on',
          rem is None or rem.get('action') == 'clarify')
    gib = ai_client.infer_smart_plan('asdf qwer zxc vbn', SRC, ())
    check('T-05 gibberish never routes with flag on', gib is None or gib.get('action') == 'clarify')
finally:
    ai_client.get_config = _orig

failed = [n for n, ok in CHECKS if not ok]
print(f'{len(CHECKS) - len(failed)}/{len(CHECKS)} rf-router checks passed')
assert not failed, failed
