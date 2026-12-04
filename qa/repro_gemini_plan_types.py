"""Finding fixture F-SAN-02: real Gemini plans are rejected by
validate_plan because selected_columns arrives as a JSON list or null.

Recorded live on 2026-11-27 from gemini-2.5-flash (the app's provider
family) with a system prompt mirroring the app's plan contract: the
model recognizes every action correctly, but emits selected_columns
as ["Điểm"] (filter), [] (verify) or null (lookup), and null for other
unused fields. sanitize_plan normalizes the string fields (F-SAN-01)
but deliberately leaves selected_columns under its old list/default
rules, so it reaches validate_plan as a list/null and is rejected:
"Tham số kế hoạch selected_columns phải là chuỗi ngắn."

The plans below are the verbatim recorded model outputs (prompts:
lookup/filter/verify over columns Mã/Tên/Điểm). Expected behaviour:
after sanitize, each plan should pass validate_plan (selected_columns
bridged to the app's comma-joined string form, or '' when empty).
Exit 1 while the rejection reproduces; exit 0 once bridged.

Usage: python3 qa/repro_gemini_plan_types.py
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app  # noqa: E402
import ai_client  # noqa: E402

SRC = ['Mã', 'Tên', 'Điểm']
RECORDED = [
    ('lookup', {'action': 'lookup', 'key': 'Mã', 'value': None, 'ref_key': 'Mã',
                'ref_value': 'Tên', 'message': 'Đối chiếu cột Mã để lấy Tên.',
                'selected_columns': None, 'agg': None}),
    ('filter', {'action': 'filter', 'key': None, 'value': '> 8', 'ref_key': None,
                'ref_value': None, 'message': 'Lọc ra những sinh viên có điểm trên 8',
                'selected_columns': ['Điểm'], 'agg': None}),
    ('verify', {'action': 'verify', 'key': 'Mã', 'value': 'Điểm', 'ref_key': 'Mã',
                'ref_value': 'Điểm', 'message': 'Kiểm chứng đối chiếu điểm.',
                'selected_columns': [], 'agg': None}),
]


def main():
    bad = 0
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        app.WORK = base / 'work'
        app.WORK.mkdir()
        csv_text = 'Mã,Tên,Điểm\nSV01,An,8\nSV02,Bình,7.5\n'
        src = base / 's.csv'
        ref = base / 'r.csv'
        src.write_text(csv_text, encoding='utf-8')
        ref.write_text(csv_text, encoding='utf-8')
        snap = app.inspect_file(src)
        ref_snap = app.inspect_file(ref)
        for name, raw in RECORDED:
            plan = ai_client.sanitize_plan(json_copy(raw), SRC, SRC)
            try:
                app.validate_plan(plan, snap, ref_snap, allow_clarify=True)
                print(f'{name}: validates OK (selected_columns={plan.get("selected_columns")!r})')
            except Exception as exc:
                bad += 1
                print(f'{name}: REJECTED after sanitize: {exc} (selected_columns={plan.get("selected_columns")!r})')
    print(f'repro_gemini_plan_types: {bad}/{len(RECORDED)} recorded plans rejected')
    return 1 if bad else 0


def json_copy(obj):
    import copy
    return copy.deepcopy(obj)


if __name__ == '__main__':
    sys.exit(main())
