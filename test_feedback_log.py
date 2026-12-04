# -*- coding: utf-8 -*-
"""Direction A flywheel (CTO-approved design): opt-in gating,
mask-before-persistence, no filename, inspect/delete, retention."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ai_client  # noqa: E402

CHECKS = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(('PASS' if cond else 'FAIL'), name)


_tmp = Path(tempfile.mkdtemp()) / 'prompt-feedback.jsonl'
ai_client._FEEDBACK_PATH = _tmp
_orig_cfg = ai_client.get_config
STU = ['Mã SV', 'Họ tên', 'Điểm']

# F-01: opt-in OFF (default) — a fall-through writes nothing.
ai_client.get_config = lambda: {}
plan = ai_client.infer_smart_plan('vẽ biểu đồ tròn cho cột điểm', STU, [])
check('F-01 opt-out writes nothing', plan is not None and not _tmp.exists())

# F-02: opt-in ON — a genuine fall-through is recorded, masked.
ai_client.get_config = lambda: {'prompt_feedback_optin': True}
ai_client._record_fallthrough(
    'gửi bảng điểm cho nguyenvan@example.com hoặc 0901234567, lọc "Nguyễn Văn An" điểm 1.234,56',
    STU, [])
records = ai_client.list_feedback_records()
check('F-02 fallthrough recorded', len(records) == 1 and records[0]['kind'] == 'fallthrough')
body = _tmp.read_text(encoding='utf-8')
check('F-03 email masked', 'example.com' not in body and 'nguyenvan' not in body)
check('F-04 phone masked', '0901234567' not in body)
check('F-05 quoted name masked', 'Nguyễn Văn An' not in body and '<trích dẫn>' in body)
check('F-06 decimal value masked', '1.234,56' not in body and '<số>' in body)
check('F-07 no filename field', 'file' not in records[0] and 'filename' not in records[0])
check('F-08 columns kept as routing signal', records[0]['source_columns'] == STU)

# F-09: a confident route is never logged.
before = len(ai_client.list_feedback_records())
plan = ai_client.infer_smart_plan('lọc sinh viên có điểm trên 8', STU, [])
check('F-09 confident route not logged',
      plan and plan['action'] == 'filter' and len(ai_client.list_feedback_records()) == before)

# F-10: corrections are labeled as corrections, distinct from predictions.
ai_client.record_correction('tổng hợp điểm theo lớp', 'filter', 'summary', STU, [])
records = ai_client.list_feedback_records()
check('F-10 correction record shape',
      records[-1]['kind'] == 'correction'
      and records[-1]['predicted_action'] == 'filter'
      and records[-1]['corrected_action'] == 'summary')

# F-11: delete one record; delete-all clears the file.
check('F-11a delete one', ai_client.delete_feedback_record(0)
      and len(ai_client.list_feedback_records()) == 1)
ai_client.clear_feedback_records()
check('F-11b delete all', ai_client.list_feedback_records() == [] and not _tmp.exists())

# F-12: retention — an old record is reported by the age check.
ai_client._append_feedback({'ts': time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(time.time() - 200 * 86400)),
                            'kind': 'fallthrough', 'prompt': 'cu', 'source_columns': [], 'reference_columns': []})
ai_client._append_feedback({'ts': time.strftime('%Y-%m-%dT%H:%M:%S'),
                            'kind': 'fallthrough', 'prompt': 'moi', 'source_columns': [], 'reference_columns': []})
old = ai_client.feedback_records_older_than(180)
check('F-12 retention age check', len(old) == 1 and old[0]['prompt'] == 'cu')

ai_client.get_config = _orig_cfg
failed = [n for n, ok in CHECKS if not ok]
print(f'{len(CHECKS) - len(failed)}/{len(CHECKS)} feedback checks passed')
assert not failed, failed
