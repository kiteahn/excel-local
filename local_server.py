"""Local FastAPI + SQLite workspace server for Excel Local Lazy.

Stores users, sessions, uploaded files, run history, plan templates, and
PII-masked prompt feedback in SQLite on disk (default: D:\\Excel_update\\server_data),
keeping all data 100% local with scrypt authentication and IDOR isolation.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

import ai_client
import app as excel_app

ROOT = Path(__file__).resolve().parent
SESSION_COOKIE = 'excel_session'
SESSION_TTL_SECONDS = 86400
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
ALLOWED_EXTS = {'.csv', '.xlsx'}
USERNAME_RE = re.compile(r'^[a-zA-Z0-9_.-]{3,40}$')
LOGIN_MAX_FAILS = 5
LOGIN_WINDOW_SECONDS = 60.0
HEADLESS_WORKBOOK_ACTIONS = frozenset(('lookup', 'summary', 'clean', 'filter'))
BATCH_ACTIONS = frozenset(('verify', 'scan'))
BATCH_MAX_FILES = 50
BATCH_EXEC_TIMEOUT_SECONDS = 120.0
_monotonic = time.monotonic
XLSX_EXPORT_MAX_ROWS = 50_000
# Reuse app.py's stdlib sanitizer so Web download and Desktop GUI share one rule set.
_neutralize_csv_cell = excel_app._neutralize_verify_csv_cell
_sanitize_verify_csv_bytes = excel_app.sanitize_verify_csv_bytes
_sanitize_report_csv_bytes = excel_app.sanitize_report_csv_bytes


def _inspect_uploaded(path: Path, sheet: str = '', header_row: int = 1) -> dict:
    # Headless server reads .xlsx via pure-Python openpyxl fast loader (no Excel COM spawn),
    # while keeping strict ragged CSV validation on .csv uploads.
    return excel_app.inspect_file(
        path, sheet, header_row,
        lenient=(path.suffix.lower() == '.xlsx'),
        allow_com=False,
    )


def _inject_cached_formula_values(xlsx_path: Path, specs: list[dict]) -> None:
    """Populate OOXML cached <v> elements next to allowlisted <f> formula cells
    written by openpyxl so both data_only readers and live Excel recalculation
    see identical verified values without spawning Excel COM.
    """
    formula_sheets = {s['name']: s['formulas'] for s in specs if s.get('formulas')}
    if not formula_sheets:
        return
    import xml.etree.ElementTree as ET

    s_ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    ET.register_namespace('', s_ns)
    with zipfile.ZipFile(xlsx_path, 'r') as zin:
        parts = excel_app.worksheet_parts(zin)
        target_map = {}
        for s_name, patches in formula_sheets.items():
            rel = parts[s_name]
            arc = rel.lstrip('/') if rel.startswith('/') else 'xl/' + rel
            target_map[arc] = {
                excel_app.column_name(int(p['col'])) + str(int(p['row'])): p.get('expected')
                for p in patches
            }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                raw = zin.read(item.filename)
                if item.filename in target_map:
                    root = ET.fromstring(raw)
                    expected_by_ref = target_map[item.filename]
                    for cell in root.findall(f'.//{{{s_ns}}}sheetData/{{{s_ns}}}row/{{{s_ns}}}c'):
                        ref = cell.get('r')
                        if ref not in expected_by_ref:
                            continue
                        exp = expected_by_ref[ref]
                        v_el = cell.find(f'{{{s_ns}}}v')
                        if exp is None or exp == '':
                            cell.set('t', 'str')
                            if v_el is not None:
                                cell.remove(v_el)
                        elif isinstance(exp, bool):
                            cell.set('t', 'b')
                            if v_el is None:
                                v_el = ET.SubElement(cell, f'{{{s_ns}}}v')
                            v_el.text = '1' if exp else '0'
                        elif isinstance(exp, (int, float)):
                            cell.attrib.pop('t', None)
                            if v_el is None:
                                v_el = ET.SubElement(cell, f'{{{s_ns}}}v')
                            v_el.text = str(exp)
                        else:
                            cell.set('t', 'str')
                            if v_el is None:
                                v_el = ET.SubElement(cell, f'{{{s_ns}}}v')
                            v_el.text = str(exp)
                    raw = ET.tostring(root, encoding='utf-8', xml_declaration=True)
                zout.writestr(item, raw)
    xlsx_path.write_bytes(buf.getvalue())


def _execute_workbook_headless(
    source: dict,
    reference: dict | None,
    plan: dict,
    output_dir: Path,
    approval_token: str,
    check_claim=None,
) -> dict:
    """Headless pure-Python XLSX publisher for lookup/summary/clean/filter.

    Preserves original sheets when source is .xlsx, writes user text cells
    explicitly as inlineStr (data_type='s', never <f>), emits allowlisted
    live Excel formulas + cached <v> values on computed cells, and runs
    excel_app.verify_saved_result + preserve_check before atomic publish.
    """
    import openpyxl

    excel_app.validate_plan(plan, source, reference)
    ref_used = reference if plan.get('action') == 'lookup' else None
    if not excel_app._token_matches(source, ref_used, plan, approval_token, False, output_dir):
        raise ValueError('Thiếu chấp nhận hoặc bản xem trước đã đổi; cần kiểm tra kết quả dự kiến lại.')
    for snap in (source, ref_used):
        if snap and excel_app.file_hash(snap['path']) != snap['hash']:
            raise ValueError('File đã thay đổi sau khi đọc; cần nạp lại trước khi chạy.')

    token = secrets.token_hex(4)
    sheets, result_name, stats = excel_app.prepare_sheets(source, ref_used, plan, token)
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    basename = f'{time.strftime("%Y%m%d-%H%M%S")}_{plan["action"]}_{token}'
    final_xlsx = output_dir / f'{basename}.xlsx'
    tmp_xlsx = output_dir / f'{basename}.tmp-{secrets.token_hex(3)}.xlsx'

    src_is_xlsx = Path(source['path']).suffix.lower() == '.xlsx'
    wb = openpyxl.load_workbook(source['path']) if src_is_xlsx else openpyxl.Workbook()
    try:
        for idx, spec in enumerate(sheets):
            ws = wb.create_sheet() if (src_is_xlsx or idx > 0) else wb.active
            ws.title = str(spec['name'])[:31]
            formula_coords = {(int(p['row']), int(p['col'])): p for p in spec.get('formulas', [])}
            for r_idx, row in enumerate(spec['rows'], 1):
                for c_idx, val in enumerate(row, 1):
                    if (r_idx, c_idx) in formula_coords:
                        continue
                    if val is None or val == '':
                        continue
                    if isinstance(val, str):
                        cell = ws.cell(r_idx, c_idx)
                        cell.value = val
                        cell.data_type = 's'
                    else:
                        ws.cell(r_idx, c_idx, val)
            for (r_idx, c_idx), patch in formula_coords.items():
                ws.cell(r_idx, c_idx).value = patch['formula']
            for fmt in spec.get('formats', []):
                ws.cell(int(fmt['row']), int(fmt['col'])).number_format = fmt['format']
        wb.save(tmp_xlsx)
        _inject_cached_formula_values(tmp_xlsx, sheets)
        saved_checks = excel_app.verify_saved_result(tmp_xlsx, sheets)
        preservation = (
            excel_app.preserve_check(source['path'], tmp_xlsx)
            if src_is_xlsx else {'original_sheets': 0, 'unchanged': True}
        )
        if not preservation['unchanged']:
            raise RuntimeError(
                'Workbook thay đổi sheet gốc ngoài phạm vi; không bàn giao kết quả: '
                + ', '.join(preservation.get('changed_addresses', []))
            )
        for snap in (source, ref_used):
            if snap and excel_app.file_hash(snap['path']) != snap['hash']:
                raise ValueError('File nguồn thay đổi trong lúc chạy; không bàn giao kết quả.')
        if check_claim is not None:
            check_claim()
        os.replace(tmp_xlsx, final_xlsx)
    except BaseException:
        tmp_xlsx.unlink(missing_ok=True)
        raise

    json_target = output_dir / f'{basename}.json'
    try:
        out_sha = excel_app.file_hash(final_xlsx)
        report = dict(
            stats,
            action=plan['action'],
            stats=dict(stats),
            result_sheet=result_name,
            workbook_engine='openpyxl-headless-formulas',
            formula_checks=sum(len(s.get('formulas', [])) for s in sheets),
            saved_cell_checks=saved_checks,
            preservation=preservation,
            source_unchanged=True,
            output=str(final_xlsx),
            output_sha256=out_sha,
        )
        json_target.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8',
        )
    except BaseException:
        final_xlsx.unlink(missing_ok=True)
        json_target.unlink(missing_ok=True)
        raise
    return report


_PLAIN_NUM_RE = re.compile(r'^[+-]?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$')


def _csv_to_safe_xlsx_bytes(raw_csv: bytes, sheet_title: str = 'Bao_cao', max_rows: int | None = None) -> bytes:
    """Convert a canonical CSV report to a safe .xlsx workbook using streaming
    write_only=True where all text cells (including formula-shaped strings like
    '=1+1', '+CMD|test', '@SUM') are stored explicitly as inlineStr
    (data_type='s', zero <f> tags, no visible leading apostrophe), while plain
    numeric values remain real Excel numbers and leading-zero codes stay text.
    Never modifies the canonical CSV.
    """
    import openpyxl
    from openpyxl.cell import WriteOnlyCell

    row_limit = XLSX_EXPORT_MAX_ROWS if max_rows is None else max_rows
    text = raw_csv.decode('utf-8-sig')
    # Pre-check row limit before opening openpyxl write_only temp stream so
    # an over-limit request never leaks an unclosed openpyxl temp handle on Windows.
    row_count = sum(1 for _ in csv.reader(io.StringIO(text, newline='')))
    if max(0, row_count - 1) > row_limit:
        raise OverflowError(
            f'Báo cáo vượt quá {row_limit:,} dòng để chuyển đổi XLSX trực tiếp; hãy tải bản CSV an toàn.'
        )
    wb = openpyxl.Workbook(write_only=True)
    try:
        ws = wb.create_sheet(title=re.sub(r'[:\\/?*\[\]]+', '_', sheet_title)[:31] or 'Bao_cao')
        ws.freeze_panes = 'A2'
        for r_idx, row in enumerate(csv.reader(io.StringIO(text, newline='')), 1):
            out_row = []
            for val in row:
                if val == '':
                    out_row.append(None)
                elif r_idx > 1 and _PLAIN_NUM_RE.fullmatch(val):
                    num = float(val) if ('.' in val or 'e' in val or 'E' in val) else int(val)
                    out_row.append(num)
                elif val.startswith('='):
                    cell = WriteOnlyCell(ws, val)
                    cell.data_type = 's'
                    out_row.append(cell)
                else:
                    out_row.append(val)
            ws.append(out_row)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()
    finally:
        wb.close()


def _build_run_report_pdf(run_row: sqlite3.Row, report_detail: dict | None, target: Path) -> bytes:
    """Render a clean Unicode Vietnamese PDF report for any completed run
    (XLSX, CSV, split, or batch) headlessly via ReportLab (no Excel COM).
    """
    from xml.sax.saxutils import escape as xml_esc
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font_name = 'Helvetica'
    for candidate in (Path('C:/Windows/Fonts/arial.ttf'), Path('C:/Windows/Fonts/segoeui.ttf'), Path('C:/Windows/Fonts/tahoma.ttf')):
        if candidate.is_file():
            try:
                if 'ExcelUni' not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont('ExcelUni', str(candidate)))
                font_name = 'ExcelUni'
            except Exception:
                font_name = 'Helvetica'
            break

    title_st = ParagraphStyle('t', fontName=font_name, fontSize=14, leading=18, textColor=colors.HexColor('#166534'))
    body_st = ParagraphStyle('b', fontName=font_name, fontSize=9, leading=13, textColor=colors.HexColor('#0f172a'))
    cell_st = ParagraphStyle('c', fontName=font_name, fontSize=8, leading=10, textColor=colors.HexColor('#0f172a'))

    stats = json.loads(run_row['stats_json']) if run_row['stats_json'] else {}
    story = [
        Paragraph(xml_esc(f"Excel Local Lazy — Báo cáo phiên #{run_row['id']} ({run_row['action']})"), title_st),
        Spacer(1, 6),
        Paragraph(
            xml_esc(
                f"Trạng thái: {run_row['status']} | Thời gian: {run_row['created_at']} | "
                f"Tệp kết quả: {target.name}"
            ),
            body_st,
        ),
    ]
    if run_row['prompt_masked']:
        story.append(Paragraph(xml_esc(f"Yêu cầu (đã che PII): {run_row['prompt_masked']}"), body_st))
    if isinstance(report_detail, dict) and report_detail.get('output_sha256'):
        story.append(Paragraph(xml_esc(f"SHA-256 kết quả: {report_detail['output_sha256']}"), body_st))
    story.append(Spacer(1, 8))

    if stats:
        stat_rows = [[Paragraph('Chỉ số', cell_st), Paragraph('Giá trị', cell_st)]]
        for k, v in stats.items():
            stat_rows.append([Paragraph(xml_esc(str(k)), cell_st), Paragraph(xml_esc(str(v)), cell_st)])
        st_tbl = Table(stat_rows, colWidths=[220, 480], repeatRows=1)
        st_tbl.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e2e8f0')),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('PADDING', (0, 0), (-1, -1), 4),
        ]))
        story.extend([st_tbl, Spacer(1, 10)])

    # Extract up to 40 preview rows from the produced artifact (capped to keep PDF fast & compact).
    table_rows: list[list[str]] = []
    if target.is_file() and target.suffix.lower() == '.xlsx':
        import openpyxl

        wb = openpyxl.load_workbook(target, data_only=True, read_only=True)
        try:
            sh_name = (report_detail or {}).get('result_sheet')
            ws = wb[sh_name] if (sh_name and sh_name in wb.sheetnames) else wb.worksheets[0]
            for i, r in enumerate(ws.iter_rows(values_only=True)):
                if i > 40:
                    break
                table_rows.append(['' if v is None else str(v) for v in r[:10]])
        finally:
            wb.close()
    elif target.is_file() and target.suffix.lower() == '.csv':
        with open(target, encoding='utf-8-sig', newline='') as fh:
            for i, r in enumerate(csv.reader(fh)):
                if i > 40:
                    break
                table_rows.append([str(v) for v in r[:10]])
    elif target.is_dir():
        if (target / 'batch_summary.json').is_file():
            bs = json.loads((target / 'batch_summary.json').read_text(encoding='utf-8'))
            table_rows.append(['STT', 'Tên file', 'Trạng thái', 'Tệp báo cáo / Lỗi'])
            for item in bs.get('results', [])[:40]:
                table_rows.append([
                    str(item.get('index', '')), str(item.get('orig_name', '')),
                    str(item.get('status', '')), str(item.get('output_file') or item.get('error') or ''),
                ])
        elif (target / 'index.json').is_file():
            idx = json.loads((target / 'index.json').read_text(encoding='utf-8'))
            table_rows.append(['Giá trị nhóm', 'File CSV', 'Số dòng'])
            for item in idx.get('files', [])[:40]:
                table_rows.append([str(item.get('value', '')), str(item.get('file', '')), str(item.get('rows', ''))])

    if table_rows:
        ncols = max(len(r) for r in table_rows)
        norm = [r + [''] * (ncols - len(r)) for r in table_rows]
        col_w = max(50, int(740 / max(1, ncols)))
        pdf_rows = [[Paragraph(xml_esc(c[:120]), cell_st) for c in row] for row in norm]
        dt = Table(pdf_rows, colWidths=[col_w] * ncols, repeatRows=1)
        dt.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#dcfce7')),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#cbd5e1')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('PADDING', (0, 0), (-1, -1), 3),
        ]))
        story.append(dt)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=28, rightMargin=28, topMargin=28, bottomMargin=28)
    doc.build(story)
    return buf.getvalue()


def _now_iso() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S')


def _source_ext(stored_path: str | None) -> str:
    if not stored_path:
        return ''
    p = Path(stored_path)
    try:
        p = p.resolve()
    except OSError:
        pass
    return p.suffix.lower()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode('utf-8'), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f'scrypt${salt.hex()}${digest.hex()}'


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, hash_hex = stored.split('$', 2)
        if scheme != 'scrypt':
            return False
        digest = hashlib.scrypt(
            password.encode('utf-8'),
            salt=bytes.fromhex(salt_hex),
            n=16384, r=8, p=1, dklen=32,
        )
        return hmac.compare_digest(digest.hex(), hash_hex)
    except Exception:
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


_SCHEMA_DDL = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        expires_at REAL NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS uploaded_files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        orig_name TEXT NOT NULL,
        stored_path TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        sheets_json TEXT NOT NULL,
        headers_json TEXT NOT NULL,
        row_count INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        header_row INTEGER NOT NULL DEFAULT 1
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS run_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        action TEXT NOT NULL,
        prompt_masked TEXT NOT NULL,
        source_file_id INTEGER,
        ref_file_id INTEGER,
        plan_json TEXT NOT NULL,
        approval_token TEXT NOT NULL,
        status TEXT NOT NULL,
        stats_json TEXT NOT NULL,
        output_path TEXT NOT NULL,
        error TEXT NOT NULL,
        created_at TEXT NOT NULL,
        claim_token TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS plan_templates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        plan_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(user_id, name)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS prompt_feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        prompt_masked TEXT NOT NULL,
        predicted_action TEXT NOT NULL,
        corrected_action TEXT NOT NULL,
        columns_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
)


def _init_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path, timeout=15.0, isolation_level=None)
    try:
        conn.execute('PRAGMA busy_timeout=15000')
        conn.execute('PRAGMA foreign_keys=ON')
        # Retry rollback->WAL transition if two workers start concurrently on a legacy DB.
        for attempt in range(6):
            try:
                conn.execute('PRAGMA journal_mode=WAL')
                break
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if attempt == 5 or ('locked' not in msg and 'busy' not in msg):
                    raise
                time.sleep(0.05 * (attempt + 1))
        conn.execute('BEGIN IMMEDIATE')
        try:
            for stmt in _SCHEMA_DDL:
                conn.execute(stmt)
            run_cols = {r[1] for r in conn.execute('PRAGMA table_info(run_history)').fetchall()}
            if 'claim_token' not in run_cols:
                try:
                    conn.execute("ALTER TABLE run_history ADD COLUMN claim_token TEXT NOT NULL DEFAULT ''")
                except sqlite3.OperationalError as exc:
                    if 'duplicate column name' not in str(exc).lower():
                        raise
            up_cols = {r[1] for r in conn.execute('PRAGMA table_info(uploaded_files)').fetchall()}
            if 'header_row' not in up_cols:
                try:
                    conn.execute('ALTER TABLE uploaded_files ADD COLUMN header_row INTEGER NOT NULL DEFAULT 1')
                except sqlite3.OperationalError as exc:
                    if 'duplicate column name' not in str(exc).lower():
                        raise
            conn.execute('COMMIT')
        except BaseException:
            if conn.in_transaction:
                conn.execute('ROLLBACK')
            raise
    finally:
        conn.close()


class RegisterReq(BaseModel):
    username: str
    password: str
    role: str = 'user'


class LoginReq(BaseModel):
    username: str
    password: str


class ChangePasswordReq(BaseModel):
    current_password: str
    new_password: str


class ProposeReq(BaseModel):
    source_file_id: int
    ref_file_id: int | None = None
    prompt: str
    sheet: str = ''
    header_row: int | None = None
    ref_sheet: str = ''
    ref_header_row: int | None = None


class PreviewReq(BaseModel):
    source_file_id: int
    ref_file_id: int | None = None
    prompt: str = ''
    plan: dict[str, Any]
    sheet: str = ''
    header_row: int | None = None
    ref_sheet: str = ''
    ref_header_row: int | None = None


class ExecuteReq(BaseModel):
    run_id: int
    approval_token: str


class MergePreviewReq(BaseModel):
    file_ids: list[int]
    prompt: str = ''


class DedupeRemovePreviewReq(BaseModel):
    source_file_id: int
    key: str
    selected_columns: str = ''
    threshold: float = 0.85
    fold_diacritics: bool = True
    keep: dict[str, dict[str, Any]]
    prompt: str = ''


class BatchPreviewReq(BaseModel):
    action: str
    file_ids: list[int]
    ref_file_id: int | None = None
    plan: dict[str, Any]
    prompt: str = ''
    sheet: str = ''
    header_row: int | None = None
    ref_sheet: str = ''
    ref_header_row: int | None = None


class TemplateReq(BaseModel):
    name: str
    plan: dict[str, Any]


class FeedbackReq(BaseModel):
    kind: str = 'correction'
    prompt: str
    predicted_action: str = ''
    corrected_action: str = ''
    columns: list[str] = []


def create_app(data_dir: Path | str | None = None) -> FastAPI:
    base_dir = Path(data_dir or os.environ.get('EXCEL_SERVER_DATA_DIR') or (ROOT / 'server_data')).resolve()
    uploads_dir = base_dir / 'uploads'
    outputs_dir = base_dir / 'outputs'
    tmp_dir = base_dir / 'tmp'
    for d in (base_dir, uploads_dir, outputs_dir, tmp_dir):
        d.mkdir(parents=True, exist_ok=True)
    excel_app.WORK = tmp_dir
    os.environ['TEMP'] = str(tmp_dir)
    os.environ['TMP'] = str(tmp_dir)
    tempfile.tempdir = str(tmp_dir)

    db_path = base_dir / 'excel_server.db'
    _init_db(db_path)

    def db_conn(isolation_level: str | None = '') -> sqlite3.Connection:
        conn = sqlite3.connect(db_path, timeout=15.0, isolation_level=isolation_level, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA busy_timeout=15000')
        conn.execute('PRAGMA foreign_keys=ON')
        return conn

    # Recover any runs orphaned mid-execution by a prior crash/restart and prune expired sessions.
    _boot_conn = db_conn(isolation_level=None)
    try:
        _boot_conn.execute('BEGIN IMMEDIATE')
        try:
            _boot_conn.execute(
                "UPDATE run_history SET status = 'failed', claim_token = '', "
                "error = 'Phiên chạy bị gián đoạn khi server khởi động lại; có thể thử lại.' "
                "WHERE status = 'running'"
            )
            _boot_conn.execute('DELETE FROM sessions WHERE expires_at < ?', (time.time(),))
            _boot_conn.execute('COMMIT')
        except BaseException:
            if _boot_conn.in_transaction:
                _boot_conn.execute('ROLLBACK')
            raise
    finally:
        _boot_conn.close()

    def _remove_output_artifacts(path_str: str, user_out_root: Path) -> None:
        if not path_str:
            return
        root_resolved = user_out_root.resolve()
        target = Path(path_str).resolve()
        if root_resolved not in target.parents or target == root_resolved:
            return
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        else:
            target.unlink(missing_ok=True)
        for twin in (target.with_suffix('.json'), target.with_name(target.stem + '_report.json')):
            try:
                if root_resolved in twin.resolve().parents:
                    twin.unlink(missing_ok=True)
            except OSError:
                pass

    class _StaleClaimError(Exception):
        pass

    def _is_claim_active(run_id: int, user_id: int, token: str) -> bool:
        c = db_conn()
        try:
            r = c.execute(
                'SELECT status, claim_token FROM run_history WHERE id = ? AND user_id = ?',
                (run_id, user_id),
            ).fetchone()
            return bool(r and r['status'] == 'running' and hmac.compare_digest(r['claim_token'], token))
        finally:
            c.close()

    def _has_users(conn: sqlite3.Connection) -> bool:
        return conn.execute('SELECT 1 FROM users LIMIT 1').fetchone() is not None

    def _extract_token(request: Request, authorization: str | None) -> str | None:
        if authorization and authorization.lower().startswith('bearer '):
            return authorization[7:].strip()
        return request.cookies.get(SESSION_COOKIE)

    def _get_user_by_token(conn: sqlite3.Connection, token: str | None) -> dict | None:
        if not token:
            return None
        row = conn.execute(
            """
            SELECT u.id, u.username, u.role, u.created_at, s.expires_at
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (_token_hash(token),),
        ).fetchone()
        if not row:
            return None
        if float(row['expires_at']) < time.time():
            conn.execute('DELETE FROM sessions WHERE token_hash = ?', (_token_hash(token),))
            conn.commit()
            return None
        return {'id': row['id'], 'username': row['username'], 'role': row['role'], 'created_at': row['created_at']}

    def require_user(request: Request, authorization: str | None = Header(default=None)) -> dict:
        token = _extract_token(request, authorization)
        conn = db_conn()
        try:
            user = _get_user_by_token(conn, token)
        finally:
            conn.close()
        if not user:
            raise HTTPException(status_code=401, detail='Chưa đăng nhập hoặc phiên đã hết hạn.')
        return user

    def _owned_file(conn: sqlite3.Connection, file_id: int, user_id: int) -> sqlite3.Row:
        row = conn.execute(
            'SELECT * FROM uploaded_files WHERE id = ? AND user_id = ?',
            (file_id, user_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail='Không tìm thấy file thuộc tài khoản hiện tại.')
        if not Path(row['stored_path']).exists():
            raise HTTPException(status_code=404, detail='File lưu trữ trên đĩa không còn tồn tại.')
        return row

    api = FastAPI(title='Excel Local Lazy — Private Server', version='1.8.0')
    login_fails: dict[tuple[str, str], list[float]] = {}
    login_lock = threading.Lock()

    @api.get('/', response_class=HTMLResponse)
    def index_page():
        return HTMLResponse(_WEB_UI_HTML)

    @api.get('/api/health')
    def health():
        conn = db_conn()
        try:
            has_users = _has_users(conn)
        finally:
            conn.close()
        return {'status': 'ok', 'db': 'sqlite', 'has_users': has_users}

    @api.get('/api/auth/bootstrap-status')
    def bootstrap_status():
        conn = db_conn()
        try:
            return {'has_users': _has_users(conn)}
        finally:
            conn.close()

    @api.post('/api/auth/register')
    def register(req: RegisterReq, request: Request, response: Response, authorization: str | None = Header(default=None)):
        uname = req.username.strip()
        # Atomic BEGIN IMMEDIATE prevents two concurrent initial requests from both bootstrapping as admin.
        conn = db_conn(isolation_level=None)
        try:
            conn.execute('BEGIN IMMEDIATE')
            try:
                has_users = _has_users(conn)
                if not has_users:
                    role = 'admin'
                else:
                    caller = _get_user_by_token(conn, _extract_token(request, authorization))
                    if not caller:
                        raise HTTPException(status_code=401, detail='Cần đăng nhập bằng tài khoản admin để tạo người dùng mới.')
                    if caller['role'] != 'admin':
                        raise HTTPException(status_code=403, detail='Chỉ tài khoản admin mới có quyền tạo người dùng mới.')
                    role = 'admin' if req.role == 'admin' else 'user'
                if not USERNAME_RE.match(uname):
                    raise HTTPException(status_code=400, detail='Tên đăng nhập phải dài 3-40 ký tự (a-z, 0-9, _ . -).')
                if len(req.password) < 8:
                    raise HTTPException(status_code=400, detail='Mật khẩu phải có ít nhất 8 ký tự.')
                if conn.execute('SELECT 1 FROM users WHERE username = ?', (uname,)).fetchone():
                    raise HTTPException(status_code=409, detail='Tên đăng nhập đã tồn tại.')
                cur = conn.execute(
                    'INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)',
                    (uname, hash_password(req.password), role, _now_iso()),
                )
                user_id = cur.lastrowid
                raw_token = ''
                if not has_users:
                    raw_token = secrets.token_urlsafe(32)
                    conn.execute(
                        'INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)',
                        (_token_hash(raw_token), user_id, time.time() + SESSION_TTL_SECONDS, _now_iso()),
                    )
                conn.execute('COMMIT')
            except BaseException:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise
        finally:
            conn.close()
        if raw_token:
            response.set_cookie(SESSION_COOKIE, raw_token, httponly=True, samesite='lax', max_age=SESSION_TTL_SECONDS)
        return {'user': {'id': user_id, 'username': uname, 'role': role}, 'token': raw_token}

    @api.post('/api/auth/login')
    def login(req: LoginReq, request: Request, response: Response):
        uname = req.username.strip()
        client_host = request.client.host if request.client else ''
        throttle_key = (client_host, uname.lower())
        now = time.monotonic()
        with login_lock:
            recent = [t for t in login_fails.get(throttle_key, []) if now - t < LOGIN_WINDOW_SECONDS]
            if len(recent) >= LOGIN_MAX_FAILS:
                login_fails[throttle_key] = recent
                raise HTTPException(status_code=429, detail='Quá nhiều lần đăng nhập sai. Vui lòng thử lại sau 1 phút.')
            if recent:
                login_fails[throttle_key] = recent
            else:
                login_fails.pop(throttle_key, None)
        conn = db_conn()
        try:
            row = conn.execute('SELECT * FROM users WHERE username = ?', (uname,)).fetchone()
            if not row or not verify_password(req.password, row['password_hash']):
                with login_lock:
                    login_fails.setdefault(throttle_key, []).append(time.monotonic())
                raise HTTPException(status_code=401, detail='Sai tên đăng nhập hoặc mật khẩu.')
            with login_lock:
                login_fails.pop(throttle_key, None)
            raw_token = secrets.token_urlsafe(32)
            conn.execute(
                'INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)',
                (_token_hash(raw_token), row['id'], time.time() + SESSION_TTL_SECONDS, _now_iso()),
            )
            conn.commit()
            user = {'id': row['id'], 'username': row['username'], 'role': row['role']}
        finally:
            conn.close()
        response.set_cookie(SESSION_COOKIE, raw_token, httponly=True, samesite='lax', max_age=SESSION_TTL_SECONDS)
        return {'user': user, 'token': raw_token}

    @api.post('/api/auth/logout')
    def logout(request: Request, response: Response, authorization: str | None = Header(default=None)):
        token = _extract_token(request, authorization)
        if token:
            conn = db_conn()
            try:
                conn.execute('DELETE FROM sessions WHERE token_hash = ?', (_token_hash(token),))
                conn.commit()
            finally:
                conn.close()
        response.delete_cookie(SESSION_COOKIE)
        return {'ok': True}

    @api.get('/api/auth/me')
    def auth_me(user: dict = Depends(require_user)):
        return {'user': user}

    @api.post('/api/auth/change-password')
    def change_password(
        req: ChangePasswordReq,
        request: Request,
        authorization: str | None = Header(default=None),
        user: dict = Depends(require_user),
    ):
        if len(req.new_password) < 8:
            raise HTTPException(status_code=400, detail='Mật khẩu mới phải có ít nhất 8 ký tự.')
        current_token = _extract_token(request, authorization)
        cur_hash = _token_hash(current_token) if current_token else ''
        conn = db_conn()
        try:
            row = conn.execute('SELECT password_hash, username FROM users WHERE id = ?', (user['id'],)).fetchone()
            if not row or not verify_password(req.current_password, row['password_hash']):
                raise HTTPException(status_code=401, detail='Mật khẩu hiện tại không đúng.')
            conn.execute(
                'UPDATE users SET password_hash = ? WHERE id = ?',
                (hash_password(req.new_password), user['id']),
            )
            # Revoke all other sessions for this user while keeping the caller's active session.
            revoked = conn.execute(
                'DELETE FROM sessions WHERE user_id = ? AND token_hash != ?',
                (user['id'], cur_hash),
            ).rowcount
            conn.commit()
            uname_low = row['username'].lower()
        finally:
            conn.close()
        with login_lock:
            for k in [key for key in login_fails if key[1] == uname_low]:
                login_fails.pop(k, None)
        return {'ok': True, 'revoked_other_sessions': revoked}

    def require_admin(user: dict = Depends(require_user)) -> dict:
        if user.get('role') != 'admin':
            raise HTTPException(status_code=403, detail='Chỉ tài khoản admin mới có quyền truy cập.')
        return user

    @api.get('/api/admin/users')
    def admin_list_users(admin: dict = Depends(require_admin)):
        conn = db_conn()
        try:
            rows = conn.execute(
                """
                SELECT u.id, u.username, u.role, u.created_at,
                       (SELECT COUNT(*) FROM uploaded_files f WHERE f.user_id = u.id) AS files_count,
                       (SELECT COUNT(*) FROM run_history r WHERE r.user_id = u.id) AS runs_count
                FROM users u ORDER BY u.id ASC
                """
            ).fetchall()
        finally:
            conn.close()
        return {
            'users': [
                {
                    'id': r['id'], 'username': r['username'], 'role': r['role'],
                    'created_at': r['created_at'], 'files_count': r['files_count'], 'runs_count': r['runs_count'],
                }
                for r in rows
            ]
        }

    @api.delete('/api/admin/users/{target_user_id}')
    def admin_delete_user(target_user_id: int, admin: dict = Depends(require_admin)):
        if target_user_id == admin['id']:
            raise HTTPException(status_code=400, detail='Không thể tự xóa tài khoản admin đang đăng nhập.')
        conn = db_conn()
        try:
            cur = conn.execute('DELETE FROM users WHERE id = ?', (target_user_id,))
            conn.commit()
        finally:
            conn.close()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail='Không tìm thấy người dùng.')
        for root_dir in (uploads_dir, outputs_dir):
            u_dir = (root_dir / str(target_user_id)).resolve()
            if root_dir.resolve() in u_dir.parents and u_dir.is_dir():
                shutil.rmtree(u_dir, ignore_errors=True)
        return {'ok': True, 'deleted_user_id': target_user_id}

    @api.post('/api/files/upload')
    async def upload_file(file: UploadFile = File(...), user: dict = Depends(require_user)):
        orig_name = Path(file.filename or 'upload.csv').name
        ext = Path(orig_name).suffix.lower()
        if ext not in ALLOWED_EXTS:
            raise HTTPException(status_code=400, detail='Chỉ hỗ trợ file .csv hoặc .xlsx (hãy lưu .xls sang .xlsx trước).')
        safe_stem = re.sub(r'[^A-Za-z0-9_.-]+', '_', Path(orig_name).stem).strip('._') or 'data'
        user_up_dir = uploads_dir / str(user['id'])
        user_up_dir.mkdir(parents=True, exist_ok=True)
        dest = user_up_dir / f'{int(time.time())}_{secrets.token_hex(4)}_{safe_stem}{ext}'
        raw = await file.read()
        if len(raw) == 0:
            raise HTTPException(status_code=400, detail='File tải lên đang rỗng.')
        if len(raw) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail='File vượt quá giới hạn 25 MB.')
        def _store_and_inspect() -> tuple[dict, str]:
            dest.write_bytes(raw)
            try:
                try:
                    s = _inspect_uploaded(dest)
                except excel_app.HeaderValidationError:
                    # Auto-detect real header row on banner .xlsx workbooks; never relax strict CSV validation.
                    if ext != '.xlsx':
                        raise
                    s = _inspect_uploaded(dest, header_row='auto')
            except Exception:
                dest.unlink(missing_ok=True)
                raise
            return s, excel_app.file_hash(dest)

        try:
            snap, file_sha = await run_in_threadpool(_store_and_inspect)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f'File không hợp lệ: {exc}')
        detected_header_row = int(snap.get('header_row', 1) or 1)
        conn = db_conn()
        try:
            cur = conn.execute(
                """
                INSERT INTO uploaded_files (user_id, orig_name, stored_path, sha256, sheets_json, headers_json, row_count, created_at, header_row)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user['id'], orig_name, str(dest), file_sha,
                    json.dumps(snap.get('sheets', []), ensure_ascii=False),
                    json.dumps(snap.get('headers', []), ensure_ascii=False),
                    len(snap.get('data', [])), _now_iso(), detected_header_row,
                ),
            )
            file_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        return {
            'id': file_id, 'orig_name': orig_name, 'sha256': file_sha,
            'sheets': snap.get('sheets', []), 'headers': snap.get('headers', []),
            'row_count': len(snap.get('data', [])), 'header_row': detected_header_row,
        }

    @api.get('/api/files')
    def list_files(user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            rows = conn.execute(
                'SELECT id, orig_name, sha256, sheets_json, headers_json, row_count, header_row, created_at '
                'FROM uploaded_files WHERE user_id = ? ORDER BY id DESC',
                (user['id'],),
            ).fetchall()
        finally:
            conn.close()
        return {
            'files': [
                {
                    'id': r['id'], 'orig_name': r['orig_name'], 'sha256': r['sha256'],
                    'sheets': json.loads(r['sheets_json']),
                    'headers': json.loads(r['headers_json']),
                    'row_count': r['row_count'], 'header_row': int(r['header_row'] or 1), 'created_at': r['created_at'],
                }
                for r in rows
            ]
        }

    @api.delete('/api/files/{file_id}')
    def delete_file(file_id: int, user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            row = conn.execute(
                'SELECT id, stored_path FROM uploaded_files WHERE id = ? AND user_id = ?',
                (file_id, user['id']),
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail='Không tìm thấy file thuộc tài khoản hiện tại.')
            conn.execute('DELETE FROM uploaded_files WHERE id = ? AND user_id = ?', (file_id, user['id']))
            conn.commit()
        finally:
            conn.close()
        user_up_root = (uploads_dir / str(user['id'])).resolve()
        stored = Path(row['stored_path']).resolve()
        if user_up_root in stored.parents:
            stored.unlink(missing_ok=True)
        return {'ok': True, 'deleted_id': file_id}

    @api.post('/api/ai/propose')
    def ai_propose(req: ProposeReq, user: dict = Depends(require_user)):
        prompt = req.prompt.strip()
        if not prompt or len(prompt) > 8000:
            raise HTTPException(status_code=400, detail='Nhập yêu cầu từ 1 đến 8000 ký tự.')
        conn = db_conn()
        try:
            src_row = _owned_file(conn, req.source_file_id, user['id'])
            ref_row = _owned_file(conn, req.ref_file_id, user['id']) if req.ref_file_id else None
        finally:
            conn.close()
        src_hrow = req.header_row if req.header_row is not None else int(src_row['header_row'] or 1)
        ref_hrow = (req.ref_header_row if req.ref_header_row is not None else int(ref_row['header_row'] or 1)) if ref_row else 1
        try:
            src_snap = _inspect_uploaded(Path(src_row['stored_path']), req.sheet, src_hrow)
            ref_snap = _inspect_uploaded(Path(ref_row['stored_path']), req.ref_sheet, ref_hrow) if ref_row else None
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f'Không đọc được bảng: {exc}')

        src_cols = list(src_snap['headers'])
        ref_cols = list(ref_snap['headers']) if ref_snap else []
        clean_prompt = ai_client.PrivacyGuard.anonymize_prompt(prompt)
        clean_src, src_map = ai_client.PrivacyGuard.anonymize_columns(src_cols)
        clean_ref, ref_map = ai_client.PrivacyGuard.anonymize_columns(ref_cols)
        mapping = {**src_map, **ref_map}

        plan = ai_client.infer_smart_plan(clean_prompt, clean_src, clean_ref)
        if plan is None:
            conn = db_conn()
            try:
                conn.execute(
                    'INSERT INTO prompt_feedback (user_id, kind, prompt_masked, predicted_action, corrected_action, columns_json, created_at) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?)',
                    (user['id'], 'fallthrough', clean_prompt, '', '', json.dumps(clean_src, ensure_ascii=False), _now_iso()),
                )
                conn.commit()
            finally:
                conn.close()
            return {'plan': {'action': 'clarify', 'key': '', 'value': '', 'ref_key': '', 'ref_value': '',
                             'message': 'Mô hình cục bộ chưa chắc chắn ý định; hãy nêu rõ thao tác hoặc tên cột.'},
                    'prompt_masked': clean_prompt, 'engine': 'local_fallthrough'}

        plan = ai_client.PrivacyGuard.deanonymize_plan(plan, mapping)
        plan = ai_client.sanitize_plan(plan, src_cols, ref_cols)
        return {'plan': plan, 'prompt_masked': clean_prompt, 'engine': 'local_smart_engine'}

    @api.post('/api/jobs/preview')
    def jobs_preview(req: PreviewReq, user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            src_row = _owned_file(conn, req.source_file_id, user['id'])
            ref_row = _owned_file(conn, req.ref_file_id, user['id']) if req.ref_file_id else None
        finally:
            conn.close()
        user_out_dir = outputs_dir / str(user['id'])
        user_out_dir.mkdir(parents=True, exist_ok=True)
        src_hrow = req.header_row if req.header_row is not None else int(src_row['header_row'] or 1)
        ref_hrow = (req.ref_header_row if req.ref_header_row is not None else int(ref_row['header_row'] or 1)) if ref_row else 1
        try:
            src_snap = _inspect_uploaded(Path(src_row['stored_path']), req.sheet, src_hrow)
            ref_snap = _inspect_uploaded(Path(ref_row['stored_path']), req.ref_sheet, ref_hrow) if ref_row else None
            preview = excel_app.preview_plan(src_snap, ref_snap, dict(req.plan), output_dir=user_out_dir)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        masked_prompt = ai_client.PrivacyGuard.anonymize_prompt(req.prompt or '')
        conn = db_conn()
        try:
            cur = conn.execute(
                """
                INSERT INTO run_history (user_id, action, prompt_masked, source_file_id, ref_file_id,
                                         plan_json, approval_token, status, stats_json, output_path, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user['id'], req.plan.get('action', ''), masked_prompt,
                    req.source_file_id, req.ref_file_id,
                    json.dumps(dict(req.plan, sheet=req.sheet, header_row=src_hrow,
                                    ref_sheet=req.ref_sheet, ref_header_row=ref_hrow), ensure_ascii=False),
                    preview['approval_token'], 'previewed',
                    json.dumps(preview.get('stats', {}), ensure_ascii=False),
                    '', '', _now_iso(),
                ),
            )
            run_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        return {
            'run_id': run_id,
            'approval_token': preview['approval_token'],
            'stats': preview.get('stats', {}),
            'preview': {k: v for k, v in preview.items() if k != 'approval_token'},
        }

    @api.post('/api/jobs/merge/preview')
    def jobs_merge_preview(req: MergePreviewReq, user: dict = Depends(require_user)):
        if len(req.file_ids) < 2:
            raise HTTPException(status_code=400, detail='Gộp file (Merge) cần chọn ít nhất 2 file CSV.')
        if len(req.file_ids) > excel_app.MERGE_MAX_FILES:
            raise HTTPException(status_code=400, detail=f'Tối đa {excel_app.MERGE_MAX_FILES} file trong một lần gộp.')
        conn = db_conn()
        try:
            file_rows = [_owned_file(conn, fid, user['id']) for fid in req.file_ids]
        finally:
            conn.close()
        user_out_dir = outputs_dir / str(user['id'])
        user_out_dir.mkdir(parents=True, exist_ok=True)
        try:
            preview = excel_app.preview_merge([Path(r['stored_path']) for r in file_rows], output_dir=user_out_dir)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        masked_prompt = ai_client.PrivacyGuard.anonymize_prompt(
            req.prompt.strip() or f'Gộp {len(file_rows)} file CSV'
        )
        stored_meta = {'action': 'merge', 'file_ids': list(req.file_ids), 'manifest': preview['manifest']}
        conn = db_conn()
        try:
            cur = conn.execute(
                """
                INSERT INTO run_history (user_id, action, prompt_masked, source_file_id, ref_file_id,
                                         plan_json, approval_token, status, stats_json, output_path, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user['id'], 'merge', masked_prompt,
                    req.file_ids[0], None,
                    json.dumps(stored_meta, ensure_ascii=False),
                    preview['approval_token'], 'previewed',
                    json.dumps(preview.get('stats', {}), ensure_ascii=False),
                    '', '', _now_iso(),
                ),
            )
            run_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        safe_files = [
            {'file_id': fid, 'orig_name': r['orig_name'], 'rows': m['row_count']}
            for fid, r, m in zip(req.file_ids, file_rows, preview['manifest'])
        ]
        return {
            'run_id': run_id,
            'approval_token': preview['approval_token'],
            'stats': preview.get('stats', {}),
            'preview': {
                'action': 'merge',
                'schema': preview['schema'],
                'files': safe_files,
                'warnings': preview.get('warnings', []),
                'sample_rows': preview.get('sample_rows', []),
            },
        }

    @api.post('/api/jobs/dedupe-remove/preview')
    def jobs_dedupe_remove_preview(req: DedupeRemovePreviewReq, user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            src_row = _owned_file(conn, req.source_file_id, user['id'])
        finally:
            conn.close()
        user_out_dir = outputs_dir / str(user['id'])
        plan = {
            'action': 'dedupe_remove',
            'key': req.key,
            'selected_columns': req.selected_columns,
            'threshold': req.threshold,
            'fold_diacritics': req.fold_diacritics,
            'keep': req.keep,
        }
        try:
            preview = excel_app.preview_dedupe_remove(
                Path(src_row['stored_path']), plan, output_dir=user_out_dir, allow_com=False,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        masked_prompt = ai_client.PrivacyGuard.anonymize_prompt(
            req.prompt.strip() or f"Loại trùng (F6b) theo '{req.key}'"
        )
        conn = db_conn()
        try:
            cur = conn.execute(
                """
                INSERT INTO run_history (user_id, action, prompt_masked, source_file_id, ref_file_id,
                                         plan_json, approval_token, status, stats_json, output_path, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user['id'], 'dedupe_remove', masked_prompt,
                    req.source_file_id, None,
                    json.dumps(plan, ensure_ascii=False),
                    preview['token'], 'previewed',
                    json.dumps(preview['stats'], ensure_ascii=False),
                    '', '', _now_iso(),
                ),
            )
            run_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        return {
            'run_id': run_id,
            'approval_token': preview['token'],
            'stats': preview['stats'],
            'preview': {
                'action': 'dedupe_remove',
                'groups': preview['groups'],
                'scope': 'Tạo bản CSV mới đã loại các dòng trùng ngoài dòng giữ; file nguồn giữ nguyên.',
            },
        }

    @api.post('/api/jobs/batch/preview')
    def jobs_batch_preview(req: BatchPreviewReq, user: dict = Depends(require_user)):
        act = req.action.strip().lower()
        if act not in BATCH_ACTIONS:
            raise HTTPException(status_code=400, detail='Batch hiện chỉ hỗ trợ verify hoặc scan.')
        if len(req.file_ids) < 2:
            raise HTTPException(status_code=400, detail='Chạy hàng loạt (Batch) cần chọn ít nhất 2 file.')
        if len(req.file_ids) > BATCH_MAX_FILES:
            raise HTTPException(status_code=400, detail=f'Tối đa {BATCH_MAX_FILES} file trong một đợt batch.')
        if act == 'verify' and not req.ref_file_id:
            raise HTTPException(status_code=400, detail='Batch verify cần chọn file đối chiếu.')
        conn = db_conn()
        try:
            file_rows = [_owned_file(conn, fid, user['id']) for fid in req.file_ids]
            ref_row = _owned_file(conn, req.ref_file_id, user['id']) if (act == 'verify' and req.ref_file_id) else None
        finally:
            conn.close()
        user_out_dir = outputs_dir / str(user['id'])
        user_out_dir.mkdir(parents=True, exist_ok=True)
        plan_obj = dict(req.plan, action=act)
        ref_hrow = (req.ref_header_row if req.ref_header_row is not None else int(ref_row['header_row'] or 1)) if ref_row else 1
        batch_hrows = [req.header_row if req.header_row is not None else int(r['header_row'] or 1) for r in file_rows]
        try:
            file_hashes = [excel_app.file_hash(Path(r['stored_path'])) for r in file_rows]
            ref_hash = excel_app.file_hash(Path(ref_row['stored_path'])) if ref_row else ''
            # Validate reference file is readable upfront for batch verify.
            if ref_row:
                _inspect_uploaded(Path(ref_row['stored_path']), req.ref_sheet, ref_hrow)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f'Không đọc được file trong batch: {exc}')

        token_payload = {
            'kind': f'batch_{act}',
            'file_hashes': file_hashes,
            'ref_hash': ref_hash,
            'plan': plan_obj,
            'sheet': req.sheet, 'header_row': req.header_row if req.header_row is not None else batch_hrows,
            'ref_sheet': req.ref_sheet, 'ref_header_row': ref_hrow,
            'output_dir': str(user_out_dir.resolve()),
        }
        approval_token = hashlib.sha256(
            json.dumps(token_payload, ensure_ascii=False, sort_keys=True).encode('utf-8')
        ).hexdigest()
        stats = {'files': len(file_rows), 'batch_action': act}
        stored_meta = {
            'action': f'batch_{act}',
            'batch_action': act,
            'file_ids': list(req.file_ids),
            'file_hashes': file_hashes,
            'ref_file_id': req.ref_file_id if act == 'verify' else None,
            'ref_hash': ref_hash,
            'plan': plan_obj,
            'sheet': req.sheet, 'header_row': req.header_row,
            'ref_sheet': req.ref_sheet, 'ref_header_row': ref_hrow,
        }
        masked_prompt = ai_client.PrivacyGuard.anonymize_prompt(
            req.prompt.strip() or f'Batch {act} ({len(file_rows)} file)'
        )
        conn = db_conn()
        try:
            cur = conn.execute(
                """
                INSERT INTO run_history (user_id, action, prompt_masked, source_file_id, ref_file_id,
                                         plan_json, approval_token, status, stats_json, output_path, error, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user['id'], f'batch_{act}', masked_prompt,
                    req.file_ids[0], req.ref_file_id if act == 'verify' else None,
                    json.dumps(stored_meta, ensure_ascii=False),
                    approval_token, 'previewed',
                    json.dumps(stats, ensure_ascii=False),
                    '', '', _now_iso(),
                ),
            )
            run_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        return {
            'run_id': run_id,
            'approval_token': approval_token,
            'stats': stats,
            'preview': {
                'action': f'batch_{act}',
                'columns': ['File ID', 'Tên file', 'Số dòng'],
                'sample_rows': [[fid, r['orig_name'], r['row_count']] for fid, r in zip(req.file_ids, file_rows)],
                'scope': f'Chạy {act} độc lập trên {len(file_rows)} file (lỗi ở một file không dừng các file khác); xuất thư mục báo cáo + batch_summary.json.',
            },
        }

    @api.post('/api/jobs/execute')
    def jobs_execute(req: ExecuteReq, user: dict = Depends(require_user)):
        # Atomic SQLite claim (BEGIN IMMEDIATE) so a valid run executes at most
        # once even under concurrent requests, without holding any DB
        # transaction while the spreadsheet engine runs.
        submitted_token = req.approval_token.strip()
        src_row = None
        ref_row = None
        merge_meta = None
        batch_meta = None
        batch_file_rows = None
        conn = db_conn(isolation_level=None)
        try:
            conn.execute('BEGIN IMMEDIATE')
            try:
                run_row = conn.execute(
                    'SELECT * FROM run_history WHERE id = ? AND user_id = ?',
                    (req.run_id, user['id']),
                ).fetchone()
                if not run_row:
                    conn.execute('ROLLBACK')
                    raise HTTPException(status_code=404, detail='Không tìm thấy phiên xem trước thuộc tài khoản hiện tại.')
                if not hmac.compare_digest(run_row['approval_token'], submitted_token):
                    conn.execute('ROLLBACK')
                    raise HTTPException(status_code=400, detail='Mã duyệt không khớp bản xem trước.')

                cur_status = run_row['status']
                if cur_status == 'completed':
                    saved_out = run_row['output_path']
                    saved_stats = json.loads(run_row['stats_json'])
                    conn.execute('COMMIT')
                    return {
                        'run_id': req.run_id,
                        'status': 'completed',
                        'output_path': Path(saved_out).name if saved_out else '',
                        'stats': saved_stats,
                        'replayed': True,
                    }
                if cur_status == 'running':
                    conn.execute('ROLLBACK')
                    raise HTTPException(status_code=409, detail='Phiên chạy này đang được thực thi. Vui lòng chờ hoàn tất.')

                if run_row['action'] == 'merge':
                    merge_meta = json.loads(run_row['plan_json'])
                    fids = merge_meta.get('file_ids') or []
                    if len(fids) < 2:
                        raise HTTPException(status_code=400, detail='Manifest merge không hợp lệ.')
                    for fid in fids:
                        _owned_file(conn, fid, user['id'])
                elif run_row['action'] in ('batch_verify', 'batch_scan'):
                    batch_meta = json.loads(run_row['plan_json'])
                    fids = batch_meta.get('file_ids') or []
                    if len(fids) < 2:
                        raise HTTPException(status_code=400, detail='Danh sách file batch không hợp lệ.')
                    batch_file_rows = [_owned_file(conn, fid, user['id']) for fid in fids]
                    ref_row = _owned_file(conn, batch_meta['ref_file_id'], user['id']) if batch_meta.get('ref_file_id') else None
                elif run_row['action'] == 'dedupe_remove':
                    src_row = _owned_file(conn, run_row['source_file_id'], user['id'])
                    if _source_ext(src_row['stored_path']) != '.csv':
                        raise HTTPException(status_code=400, detail='Loại bỏ trùng (F6b) v1 chỉ hỗ trợ file CSV.')
                else:
                    src_row = _owned_file(conn, run_row['source_file_id'], user['id'])
                    ref_row = _owned_file(conn, run_row['ref_file_id'], user['id']) if run_row['ref_file_id'] else None
                claim_token = secrets.token_hex(16)
                claimed = conn.execute(
                    "UPDATE run_history SET status = 'running', error = '', claim_token = ? "
                    "WHERE id = ? AND user_id = ? AND status IN ('previewed', 'failed')",
                    (claim_token, req.run_id, user['id']),
                )
                if claimed.rowcount != 1:
                    conn.execute('ROLLBACK')
                    raise HTTPException(status_code=409, detail='Phiên chạy không ở trạng thái có thể thực thi.')
                conn.execute('COMMIT')
            except BaseException:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise
        finally:
            conn.close()

        user_out_dir = outputs_dir / str(user['id'])
        exec_started = _monotonic()
        try:
            user_out_dir.mkdir(parents=True, exist_ok=True)
            if run_row['action'] == 'merge':
                report = excel_app.execute_merge(
                    merge_meta['manifest'], submitted_token, output_dir=user_out_dir,
                )
            elif run_row['action'] == 'dedupe_remove':
                meta = json.loads(run_row['plan_json'])
                report = excel_app.execute_dedupe_remove(
                    Path(src_row['stored_path']), meta, submitted_token, output_dir=user_out_dir, allow_com=False,
                )
            elif run_row['action'] in ('batch_verify', 'batch_scan'):
                act = batch_meta['batch_action']
                for frow, expected_h in zip(batch_file_rows, batch_meta.get('file_hashes', [])):
                    if excel_app.file_hash(Path(frow['stored_path'])) != expected_h:
                        raise ValueError(f"File '{frow['orig_name']}' đã thay đổi sau khi xem trước batch.")
                ref_snap = None
                if ref_row:
                    if excel_app.file_hash(Path(ref_row['stored_path'])) != batch_meta.get('ref_hash', ''):
                        raise ValueError('File đối chiếu đã thay đổi sau khi xem trước batch.')
                    ref_snap = _inspect_uploaded(Path(ref_row['stored_path']), batch_meta.get('ref_sheet', ''), batch_meta.get('ref_header_row', 1))
                b_tok = secrets.token_hex(4)
                b_name = f'{time.strftime("%Y%m%d-%H%M%S")}_batch_{act}_{b_tok}'
                tmp_dir_b = user_out_dir / f'{b_name}.tmp-{b_tok}'
                final_dir_b = user_out_dir / b_name
                vcache = {} if act == 'verify' else None
                per_file = []
                succeeded = 0
                failed = 0
                timed_out = False
                try:
                    tmp_dir_b.mkdir(parents=True, exist_ok=False)
                    batch_started = _monotonic()
                    for idx_b, frow in enumerate(batch_file_rows, 1):
                        if not _is_claim_active(req.run_id, user['id'], claim_token):
                            raise _StaleClaimError()
                        if _monotonic() - batch_started > BATCH_EXEC_TIMEOUT_SECONDS:
                            timed_out = True
                            failed += 1
                            per_file.append({
                                'index': idx_b, 'file_id': frow['id'], 'orig_name': frow['orig_name'],
                                'status': 'failed',
                                'error': f'Vượt thời hạn xử lý batch ({int(BATCH_EXEC_TIMEOUT_SECONDS)}s).',
                            })
                            continue
                        try:
                            frow_hrow = batch_meta['header_row'] if batch_meta.get('header_row') is not None else int(frow['header_row'] or 1)
                            snap = _inspect_uploaded(Path(frow['stored_path']), batch_meta.get('sheet', ''), frow_hrow)
                            sub_plan = dict(batch_meta['plan'], action=act)
                            sub_pv = excel_app.preview_plan(snap, ref_snap, sub_plan, output_dir=tmp_dir_b, _verify_cache=vcache)
                            sub_rep = excel_app.execute(
                                snap, ref_snap, sub_plan,
                                output_dir=tmp_dir_b, approval_token=sub_pv['approval_token'],
                                _usage_batch=True, _verify_cache=vcache,
                            )
                            succeeded += 1
                            per_file.append({
                                'index': idx_b, 'file_id': frow['id'], 'orig_name': frow['orig_name'],
                                'status': 'success', 'output_file': Path(sub_rep['output']).name,
                                'stats': sub_rep.get('stats', {}),
                            })
                        except Exception as sub_exc:
                            failed += 1
                            per_file.append({
                                'index': idx_b, 'file_id': frow['id'], 'orig_name': frow['orig_name'],
                                'status': 'failed', 'error': str(sub_exc),
                            })
                    b_summary = {
                        'action': f'batch_{act}', 'batch_action': act,
                        'files_processed': len(batch_file_rows), 'succeeded': succeeded, 'failed': failed,
                        'timed_out': timed_out,
                        'results': per_file,
                    }
                    (tmp_dir_b / 'batch_summary.json').write_text(
                        json.dumps(b_summary, ensure_ascii=False, indent=2), encoding='utf-8',
                    )
                    if not _is_claim_active(req.run_id, user['id'], claim_token):
                        raise _StaleClaimError()
                    os.replace(tmp_dir_b, final_dir_b)
                except BaseException:
                    shutil.rmtree(tmp_dir_b, ignore_errors=True)
                    raise
                report = {
                    'output': str(final_dir_b),
                    'stats': {'files_processed': len(batch_file_rows), 'succeeded': succeeded, 'failed': failed},
                }
            else:
                meta = json.loads(run_row['plan_json'])
                sheet = meta.pop('sheet', '')
                header_row = meta.pop('header_row', 1)
                ref_sheet = meta.pop('ref_sheet', '')
                ref_header_row = meta.pop('ref_header_row', 1)
                src_snap = _inspect_uploaded(Path(src_row['stored_path']), sheet, header_row)
                ref_snap = _inspect_uploaded(Path(ref_row['stored_path']), ref_sheet, ref_header_row) if ref_row else None

                def _ensure_claim() -> None:
                    if not _is_claim_active(req.run_id, user['id'], claim_token):
                        raise _StaleClaimError()

                _ensure_claim()
                if meta.get('action') in HEADLESS_WORKBOOK_ACTIONS:
                    report = _execute_workbook_headless(
                        src_snap, ref_snap, meta,
                        output_dir=user_out_dir, approval_token=submitted_token,
                        check_claim=_ensure_claim,
                    )
                else:
                    report = excel_app.execute(
                        src_snap, ref_snap, meta,
                        output_dir=user_out_dir, approval_token=submitted_token,
                    )
            if report.get('report_error'):
                _remove_output_artifacts(str(report.get('output') or report.get('output_path') or ''), user_out_dir)
                raise RuntimeError(str(report['report_error']))
        except _StaleClaimError:
            c_chk = db_conn()
            try:
                cur_row = c_chk.execute(
                    'SELECT 1 FROM run_history WHERE id = ? AND user_id = ?',
                    (req.run_id, user['id']),
                ).fetchone()
            finally:
                c_chk.close()
            if not cur_row:
                raise HTTPException(status_code=404, detail='Phiên chạy đã bị xóa trong lúc thực thi.')
            raise HTTPException(status_code=409, detail='Lượt chạy cũ đã hết hiệu lực và không được ghi đè kết quả mới.')
        except Exception as exc:
            row_exists_err = True
            conn = db_conn()
            try:
                cur = conn.execute(
                    "UPDATE run_history SET status = 'failed', error = ?, claim_token = '' "
                    "WHERE id = ? AND user_id = ? AND status = 'running' AND claim_token = ?",
                    (str(exc), req.run_id, user['id'], claim_token),
                )
                if cur.rowcount != 1:
                    row_exists_err = conn.execute(
                        'SELECT 1 FROM run_history WHERE id = ? AND user_id = ?',
                        (req.run_id, user['id']),
                    ).fetchone() is not None
                conn.commit()
            finally:
                conn.close()
            if cur.rowcount != 1:
                if not row_exists_err:
                    raise HTTPException(status_code=404, detail='Phiên chạy đã bị xóa trong lúc thực thi.')
                raise HTTPException(status_code=409, detail='Lượt chạy cũ đã hết hiệu lực sau khi có phiên mới hơn.')
            raise HTTPException(status_code=400, detail=str(exc))

        out_path = str(report.get('output') or report.get('output_path') or '')
        stats = report.get('stats') or {
            k: report[k]
            for k in ('rows_removed', 'groups_resolved', 'groups_unresolved', 'source_unchanged')
            if k in report
        }
        committed = False
        row_exists = True
        committed_out = ''
        conn = db_conn(isolation_level=None)
        try:
            conn.execute('BEGIN IMMEDIATE')
            try:
                cur = conn.execute(
                    "UPDATE run_history SET status = 'completed', stats_json = ?, output_path = ?, error = '', claim_token = '' "
                    "WHERE id = ? AND user_id = ? AND status = 'running' AND claim_token = ?",
                    (json.dumps(stats, ensure_ascii=False), out_path, req.run_id, user['id'], claim_token),
                )
                if cur.rowcount == 1:
                    committed = True
                else:
                    cur_row = conn.execute(
                        'SELECT output_path FROM run_history WHERE id = ? AND user_id = ?',
                        (req.run_id, user['id']),
                    ).fetchone()
                    row_exists = cur_row is not None
                    committed_out = (cur_row['output_path'] or '') if cur_row else ''
                conn.execute('COMMIT')
            except BaseException:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise
        except BaseException:
            _remove_output_artifacts(out_path, user_out_dir)
            raise
        finally:
            conn.close()
        if not committed:
            if out_path and (not committed_out or Path(out_path).resolve() != Path(committed_out).resolve()):
                _remove_output_artifacts(out_path, user_out_dir)
            if not row_exists:
                raise HTTPException(status_code=404, detail='Phiên chạy đã bị xóa trong lúc thực thi.')
            raise HTTPException(status_code=409, detail='Lượt chạy cũ đã hết hiệu lực và không được ghi đè kết quả mới.')
        return {
            'run_id': req.run_id,
            'status': 'completed',
            'output_path': Path(out_path).name if out_path else '',
            'stats': stats,
            'replayed': False,
            'duration_ms': round((_monotonic() - exec_started) * 1000, 1),
        }

    @api.get('/api/runs')
    def list_runs(user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            rows = conn.execute(
                'SELECT r.id, r.action, r.prompt_masked, r.status, r.stats_json, '
                'r.output_path, r.error, r.created_at, '
                'f.stored_path AS source_stored_path '
                'FROM run_history r '
                'LEFT JOIN uploaded_files f ON f.id = r.source_file_id AND f.user_id = r.user_id '
                'WHERE r.user_id = ? ORDER BY r.id DESC LIMIT 100',
                (user['id'],),
            ).fetchall()
        finally:
            conn.close()
        return {
            'runs': [
                {
                    'id': r['id'], 'action': r['action'], 'prompt_masked': r['prompt_masked'],
                    'status': r['status'], 'stats': json.loads(r['stats_json']),
                    'has_output': bool(r['output_path']), 'error': r['error'], 'created_at': r['created_at'],
                    'source_ext': _source_ext(r['source_stored_path']),
                }
                for r in rows
            ]
        }

    @api.get('/api/runs/{run_id}')
    def get_run_detail(run_id: int, user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            row = conn.execute(
                'SELECT r.id, r.action, r.prompt_masked, r.source_file_id, r.ref_file_id, r.plan_json, '
                'r.approval_token, r.status, r.stats_json, r.output_path, r.error, r.created_at, '
                'f.stored_path AS source_stored_path '
                'FROM run_history r '
                'LEFT JOIN uploaded_files f ON f.id = r.source_file_id AND f.user_id = r.user_id '
                'WHERE r.id = ? AND r.user_id = ?',
                (run_id, user['id']),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            raise HTTPException(status_code=404, detail='Không tìm thấy phiên chạy thuộc tài khoản hiện tại.')
        raw_plan = json.loads(row['plan_json'])
        safe_plan = {
            k: v for k, v in raw_plan.items()
            if k in excel_app._TEMPLATE_FIELDS or k in ('file_ids', 'sheet', 'header_row', 'ref_sheet', 'ref_header_row', 'keep')
        }
        report_detail = None
        if row['output_path']:
            user_out_root = (outputs_dir / str(user['id'])).resolve()
            target = Path(row['output_path']).resolve()
            if user_out_root in target.parents:
                for cand in (
                    target / 'batch_summary.json',
                    target.with_suffix('.json'),
                    target.with_name(target.stem + '_report.json'),
                ):
                    if cand.is_file():
                        try:
                            data = json.loads(cand.read_text(encoding='utf-8'))
                            if isinstance(data, dict):
                                data.pop('approval', None)
                                if isinstance(data.get('output'), str):
                                    data['output'] = Path(data['output']).name
                                if isinstance(data.get('inputs'), list):
                                    data['inputs'] = [
                                        {k: (Path(v).name if k == 'path' and isinstance(v, str) else v)
                                         for k, v in item.items()}
                                        for item in data['inputs'] if isinstance(item, dict)
                                    ]
                                report_detail = data
                        except (OSError, ValueError):
                            pass
                        break
        detail = {
            'id': row['id'],
            'action': row['action'],
            'prompt_masked': row['prompt_masked'],
            'source_file_id': row['source_file_id'],
            'source_ext': _source_ext(row['source_stored_path']),
            'ref_file_id': row['ref_file_id'],
            'plan': safe_plan,
            'status': row['status'],
            'stats': json.loads(row['stats_json']),
            'output_name': Path(row['output_path']).name if row['output_path'] else '',
            'error': row['error'],
            'created_at': row['created_at'],
            'report': report_detail,
        }
        if row['status'] in ('previewed', 'failed'):
            detail['approval_token'] = row['approval_token']
        return detail

    @api.delete('/api/runs/{run_id}')
    def delete_run(run_id: int, user: dict = Depends(require_user)):
        conn = db_conn(isolation_level=None)
        try:
            conn.execute('BEGIN IMMEDIATE')
            try:
                row = conn.execute(
                    'SELECT status, output_path FROM run_history WHERE id = ? AND user_id = ?',
                    (run_id, user['id']),
                ).fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail='Không tìm thấy phiên chạy thuộc tài khoản hiện tại.')
                if row['status'] == 'running':
                    raise HTTPException(status_code=409, detail='Không thể xóa phiên đang thực thi.')
                conn.execute('DELETE FROM run_history WHERE id = ? AND user_id = ?', (run_id, user['id']))
                conn.execute('COMMIT')
            except BaseException:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise
        finally:
            conn.close()
        if row['output_path']:
            _remove_output_artifacts(row['output_path'], outputs_dir / str(user['id']))
        return {'ok': True, 'deleted_id': run_id}

    @api.get('/api/stats')
    def workspace_stats(user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            files_count = conn.execute('SELECT COUNT(*) FROM uploaded_files WHERE user_id = ?', (user['id'],)).fetchone()[0]
            templates_count = conn.execute('SELECT COUNT(*) FROM plan_templates WHERE user_id = ?', (user['id'],)).fetchone()[0]
            feedback_count = conn.execute('SELECT COUNT(*) FROM prompt_feedback WHERE user_id = ?', (user['id'],)).fetchone()[0]
            status_rows = conn.execute(
                'SELECT status, COUNT(*) AS cnt FROM run_history WHERE user_id = ? GROUP BY status',
                (user['id'],),
            ).fetchall()
            action_rows = conn.execute(
                'SELECT action, COUNT(*) AS cnt FROM run_history WHERE user_id = ? GROUP BY action',
                (user['id'],),
            ).fetchall()
        finally:
            conn.close()
        by_status = {r['status']: r['cnt'] for r in status_rows}
        by_action = {r['action']: r['cnt'] for r in action_rows}
        return {
            'files_count': files_count,
            'templates_count': templates_count,
            'feedback_count': feedback_count,
            'runs_total': sum(by_status.values()),
            'runs_completed': by_status.get('completed', 0),
            'runs_failed': by_status.get('failed', 0),
            'by_status': by_status,
            'by_action': by_action,
        }

    @api.get('/api/runs/{run_id}/download')
    def download_run_output(run_id: int, format: str = '', user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            row = conn.execute(
                'SELECT action, output_path, status FROM run_history WHERE id = ? AND user_id = ?',
                (run_id, user['id']),
            ).fetchone()
        finally:
            conn.close()
        if not row or not row['output_path']:
            raise HTTPException(status_code=404, detail='Không có kết quả để tải.')
        user_out_root = (outputs_dir / str(user['id'])).resolve()
        target = Path(row['output_path']).resolve()
        if user_out_root not in target.parents and target != user_out_root:
            raise HTTPException(status_code=403, detail='Đường dẫn không hợp lệ.')
        if not target.exists():
            raise HTTPException(status_code=404, detail='File kết quả không còn trên đĩa.')
        if target.is_dir():
            # shortcut: buffers split/batch ZIP in memory (uploads capped at 25 MB); stream to a unique temp file if upload cap grows.
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(target.rglob('*')):
                    if p.is_file():
                        data = p.read_bytes()
                        if p.suffix.lower() == '.csv':
                            if row['action'] == 'split':
                                data = excel_app.sanitize_split_csv_bytes(data)
                            elif row['action'] in ('batch_verify', 'batch_scan'):
                                data = _sanitize_report_csv_bytes(data, action=row['action'][6:])
                        zf.writestr(p.relative_to(target).as_posix(), data)
            safe_zip = re.sub(r'["\r\n]', '', target.name)
            return Response(
                content=buf.getvalue(),
                media_type='application/zip',
                headers={'Content-Disposition': f'attachment; filename="{safe_zip}.zip"'},
            )
        if target.suffix.lower() == '.csv' and (
            row['action'] in excel_app._REPORT_CSV_SCHEMAS or row['action'] in ('merge', 'dedupe_remove')
        ):
            if format.strip().lower() == 'xlsx':
                safe_xlsx = re.sub(r'["\r\n]', '', target.stem + '.xlsx')
                try:
                    xlsx_bytes = _csv_to_safe_xlsx_bytes(target.read_bytes(), sheet_title=row['action'])
                except OverflowError as exc:
                    raise HTTPException(status_code=413, detail=str(exc))
                return Response(
                    content=xlsx_bytes,
                    media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': f'attachment; filename="{safe_xlsx}"'},
                )
            safe_name = re.sub(r'["\r\n]', '', target.name)
            safe_bytes = (
                excel_app.sanitize_split_csv_bytes(target.read_bytes())
                if row['action'] in ('merge', 'dedupe_remove')
                else _sanitize_report_csv_bytes(target.read_bytes(), action=row['action'])
            )
            return Response(
                content=safe_bytes,
                media_type='text/csv; charset=utf-8',
                headers={'Content-Disposition': f'attachment; filename="{safe_name}"'},
            )
        return FileResponse(target, filename=target.name)

    @api.get('/api/runs/{run_id}/report.pdf')
    def download_run_report_pdf(run_id: int, user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            row = conn.execute(
                'SELECT id, action, prompt_masked, status, stats_json, output_path, created_at '
                'FROM run_history WHERE id = ? AND user_id = ?',
                (run_id, user['id']),
            ).fetchone()
        finally:
            conn.close()
        if not row or not row['output_path']:
            raise HTTPException(status_code=404, detail='Không có kết quả để xuất PDF.')
        user_out_root = (outputs_dir / str(user['id'])).resolve()
        target = Path(row['output_path']).resolve()
        if user_out_root not in target.parents and target != user_out_root:
            raise HTTPException(status_code=403, detail='Đường dẫn không hợp lệ.')
        if not target.exists():
            raise HTTPException(status_code=404, detail='File kết quả không còn trên đĩa.')
        report_detail = None
        for cand in (target / 'batch_summary.json', target.with_suffix('.json'), target.with_name(target.stem + '_report.json')):
            if cand.is_file():
                try:
                    report_detail = json.loads(cand.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    pass
                break
        pdf_bytes = _build_run_report_pdf(row, report_detail, target)
        safe_pdf = re.sub(r'["\r\n]', '', f'report_run_{run_id}_{row["action"]}.pdf')
        return Response(
            content=pdf_bytes,
            media_type='application/pdf',
            headers={'Content-Disposition': f'attachment; filename="{safe_pdf}"'},
        )

    @api.get('/api/templates')
    def list_templates(user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            rows = conn.execute(
                'SELECT id, name, plan_json, created_at FROM plan_templates WHERE user_id = ? ORDER BY id DESC',
                (user['id'],),
            ).fetchall()
        finally:
            conn.close()
        return {'templates': [{'id': r['id'], 'name': r['name'], 'plan': json.loads(r['plan_json']), 'created_at': r['created_at']} for r in rows]}

    @api.post('/api/templates')
    def save_template(req: TemplateReq, user: dict = Depends(require_user)):
        name = req.name.strip()
        if not name or len(name) > 80:
            raise HTTPException(status_code=400, detail='Tên template dài 1-80 ký tự.')
        safe_plan = {k: v for k, v in req.plan.items() if k in excel_app._TEMPLATE_FIELDS}
        if safe_plan.get('action') not in ('lookup', 'summary', 'clean', 'filter', 'verify', 'scan', 'split', 'dedupe'):
            raise HTTPException(status_code=400, detail='Action của template không hợp lệ.')
        conn = db_conn()
        try:
            conn.execute(
                """
                INSERT INTO plan_templates (user_id, name, plan_json, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, name) DO UPDATE SET plan_json = excluded.plan_json, created_at = excluded.created_at
                """,
                (user['id'], name, json.dumps(safe_plan, ensure_ascii=False), _now_iso()),
            )
            row = conn.execute('SELECT id FROM plan_templates WHERE user_id = ? AND name = ?', (user['id'], name)).fetchone()
            conn.commit()
        finally:
            conn.close()
        return {'id': row['id'], 'name': name, 'plan': safe_plan}

    @api.delete('/api/templates/{tpl_id}')
    def delete_template(tpl_id: int, user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            cur = conn.execute('DELETE FROM plan_templates WHERE id = ? AND user_id = ?', (tpl_id, user['id']))
            conn.commit()
        finally:
            conn.close()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail='Không tìm thấy template.')
        return {'ok': True}

    @api.get('/api/feedback')
    def list_feedback(user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            rows = conn.execute(
                'SELECT id, kind, prompt_masked, predicted_action, corrected_action, columns_json, created_at '
                'FROM prompt_feedback WHERE user_id = ? ORDER BY id DESC LIMIT 200',
                (user['id'],),
            ).fetchall()
        finally:
            conn.close()
        return {
            'records': [
                {
                    'id': r['id'], 'kind': r['kind'], 'prompt_masked': r['prompt_masked'],
                    'predicted_action': r['predicted_action'], 'corrected_action': r['corrected_action'],
                    'columns': json.loads(r['columns_json']), 'created_at': r['created_at'],
                }
                for r in rows
            ]
        }

    @api.post('/api/feedback')
    def add_feedback(req: FeedbackReq, user: dict = Depends(require_user)):
        masked = ai_client.PrivacyGuard.anonymize_prompt(req.prompt.strip())
        cols_masked, _ = ai_client.PrivacyGuard.anonymize_columns([str(c) for c in req.columns])
        conn = db_conn()
        try:
            cur = conn.execute(
                'INSERT INTO prompt_feedback (user_id, kind, prompt_masked, predicted_action, corrected_action, columns_json, created_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?)',
                (user['id'], req.kind[:32], masked, req.predicted_action[:32], req.corrected_action[:32],
                 json.dumps(cols_masked, ensure_ascii=False), _now_iso()),
            )
            rec_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        return {'id': rec_id, 'prompt_masked': masked}

    @api.delete('/api/feedback/{rec_id}')
    def delete_feedback(rec_id: int, user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            cur = conn.execute('DELETE FROM prompt_feedback WHERE id = ? AND user_id = ?', (rec_id, user['id']))
            conn.commit()
        finally:
            conn.close()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail='Không tìm thấy bản ghi.')
        return {'ok': True}

    return api


_WEB_UI_HTML = """<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Excel Local Lazy — Server Cục Bộ (SQLite + Auth)</title>
  <style>
    body { font-family: "Segoe UI", sans-serif; background: #f8fafc; color: #0f172a; margin: 0; padding: 24px; }
    .wrap { max-width: 1080px; margin: 0 auto; }
    .card { background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 18px; margin-bottom: 16px; box-shadow: 0 1px 2px rgba(15,23,42,.04); }
    h1 { font-size: 20px; margin: 0 0 8px; color: #16a34a; }
    h2 { font-size: 16px; margin: 0 0 12px; }
    label { display: block; font-size: 13px; font-weight: 600; margin: 8px 0 4px; }
    input, select, textarea { width: 100%; box-sizing: border-box; padding: 8px 10px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 14px; }
    button { background: #16a34a; color: #fff; border: none; border-radius: 6px; padding: 9px 14px; font-weight: 600; cursor: pointer; }
    button.sec { background: #334155; }
    button.danger { background: #dc2626; padding: 5px 10px; font-size: 12px; }
    .row { display: flex; gap: 12px; flex-wrap: wrap; align-items: end; }
    .col { flex: 1; min-width: 220px; }
    .tabs { display: flex; gap: 8px; margin-bottom: 12px; }
    .tabs button { background: #e2e8f0; color: #0f172a; }
    .tabs button.active { background: #0f172a; color: #fff; }
    pre { background: #f1f5f9; padding: 10px; border-radius: 6px; overflow: auto; font-size: 12px; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 8px; border-bottom: 1px solid #e2e8f0; }
    .hidden { display: none; }
    .msg { margin-top: 8px; font-size: 13px; color: #0f172a; }
  </style>
</head>
<body>
<div class="wrap">
  <div class="card row" style="justify-content:space-between;align-items:center;">
    <div>
      <h1>Excel Local Lazy — Server Làm Việc Riêng</h1>
      <div style="font-size:13px;color:#475569;">100% cục bộ · SQLite trên ổ D: · Bảo vệ PrivacyGuard & Approval Token</div>
    </div>
    <div id="userBar" class="hidden">
      <span id="userLabel" style="margin-right:10px;font-weight:600;"></span>
      <button class="sec" onclick="logout()">Đăng xuất</button>
    </div>
  </div>

  <div id="authCard" class="card">
    <h2 id="authTitle">Đăng nhập</h2>
    <div class="row">
      <div class="col"><label>Tên đăng nhập</label><input id="uName" placeholder="admin" /></div>
      <div class="col"><label>Mật khẩu (>= 8 ký tự)</label><input id="uPass" type="password" /></div>
    </div>
    <div style="margin-top:12px;">
      <button id="authBtn" onclick="submitAuth()">Đăng nhập</button>
    </div>
    <div id="authMsg" class="msg"></div>
  </div>

  <div id="appCard" class="hidden">
    <div id="statsBar" class="card" style="padding:12px 18px;font-size:13px;color:#334155;">Đang tải thống kê...</div>
    <div class="card">
      <h2>1. Nạp bảng tính & Phân tích AI cục bộ</h2>
      <div class="row">
        <div class="col"><label>Tải file (.csv / .xlsx)</label><input id="fileInput" type="file" /></div>
        <div><button onclick="uploadFile()">Tải lên</button></div>
      </div>
      <div class="row" style="margin-top:10px;">
        <div class="col"><label>File nguồn</label><select id="srcSelect" onchange="syncFileMeta()"></select></div>
        <div style="width:150px;"><label>Sheet nguồn</label><select id="srcSheet"></select></div>
        <div style="width:110px;"><label>Dòng tiêu đề</label><input id="srcHeader" type="number" min="1" value="1" /></div>
      </div>
      <div id="srcMeta" class="msg" style="color:#475569;margin-top:4px;"></div>
      <div class="row" style="margin-top:8px;">
        <div class="col"><label>File đối chiếu (tuỳ chọn)</label><select id="refSelect" onchange="syncFileMeta()"></select></div>
        <div style="width:150px;"><label>Sheet đối chiếu</label><select id="refSheet"></select></div>
        <div style="width:110px;"><label>Dòng tiêu đề</label><input id="refHeader" type="number" min="1" value="1" /></div>
      </div>
      <label>Yêu cầu tiếng Việt</label>
      <textarea id="promptBox" rows="2" placeholder="VD: tổng hợp Điểm theo Lớp / kiểm chứng dữ liệu với file đối chiếu"></textarea>
      <div class="row" style="margin-top:10px;">
        <button onclick="proposePlan()">AI đề xuất cục bộ</button>
        <button class="sec" onclick="previewJob()">Xem trước & Cấp token</button>
        <button id="execBtn" onclick="executeJob()">Thực thi theo token</button>
        <button class="sec" onclick="saveAsTemplate()">Lưu làm Template</button>
      </div>
      <div id="jobMsg" class="msg"></div>
      <label>Kế hoạch JSON</label>
      <textarea id="planJson" rows="5"></textarea>
      <div id="tokenBox" class="msg"></div>
      <div id="previewBox" class="msg"></div>
    </div>

    <div class="card">
      <div class="tabs">
        <button class="active" onclick="showTab('runs', this)">Lịch sử chạy (SQL)</button>
        <button onclick="showTab('files', this)">Tệp, Merge & Batch</button>
        <button onclick="showTab('templates', this)">Templates (SQL)</button>
        <button onclick="showTab('feedback', this)">Flywheel Log (SQL)</button>
        <button onclick="showTab('account', this)">Đổi mật khẩu</button>
        <button id="adminTabBtn" class="hidden" onclick="showTab('admin', this)">Quản trị tài khoản</button>
      </div>
      <div id="tab-runs"></div>
      <div id="f6bBox" class="hidden" style="margin-top:12px;padding:12px;border:1px solid #cbd5e1;border-radius:8px;background:#f8fafc;"></div>
      <div id="tab-files" class="hidden"></div>
      <div id="tab-templates" class="hidden"></div>
      <div id="tab-feedback" class="hidden"></div>
      <div id="tab-account" class="hidden">
        <div class="row">
          <div class="col"><label>Mật khẩu hiện tại</label><input id="curPass" type="password" /></div>
          <div class="col"><label>Mật khẩu mới (>= 8 ký tự)</label><input id="newPass" type="password" /></div>
          <div><button onclick="changePassword()">Cập nhật mật khẩu</button></div>
        </div>
        <div id="acctMsg" class="msg"></div>
      </div>
      <div id="tab-admin" class="hidden">
        <div class="row">
          <div class="col"><label>Tên người dùng mới</label><input id="newU" /></div>
          <div class="col"><label>Mật khẩu (>= 8 ký tự)</label><input id="newP" type="password" /></div>
          <div class="col"><label>Quyền</label><select id="newR"><option value="user">user</option><option value="admin">admin</option></select></div>
          <div><button onclick="createUser()">Tạo user</button></div>
        </div>
        <div id="adminMsg" class="msg"></div>
        <div id="adminUsers" style="margin-top:12px;"></div>
      </div>
    </div>
  </div>
</div>

<script>
let hasUsers = true, lastPreview = null, execBusy = false, loadedRuns = [], runsPollTimer = null, wasAnyRunning = false, loadedTemplates = [], loadedFiles = [], activeF6b = null, currentUser = null;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function api(url, opts={}) {
  const { timeoutMs = 30000, ...fetchOpts } = opts;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch(url, { credentials: 'same-origin', signal: ctrl.signal, ...fetchOpts });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      const err = new Error(data.detail || r.statusText);
      err.status = r.status;
      throw err;
    }
    return data;
  } catch (e) {
    if (e && e.name === 'AbortError') {
      const ab = new Error(`Hết thời gian chờ phản hồi (${Math.round(timeoutMs / 1000)}s). Phiên có thể vẫn đang chạy trên server — hãy xem tab Lịch sử chạy.`);
      ab.code = 'TIMEOUT';
      throw ab;
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
}
async function boot() {
  const st = await api('/api/auth/bootstrap-status');
  hasUsers = st.has_users;
  document.getElementById('authTitle').textContent = hasUsers ? 'Đăng nhập vào Server' : 'Khởi tạo tài khoản Admin đầu tiên';
  document.getElementById('authBtn').textContent = hasUsers ? 'Đăng nhập' : 'Tạo Admin & Đăng nhập';
  try {
    const me = await api('/api/auth/me');
    onAuthed(me.user);
  } catch (_) {}
}
async function submitAuth() {
  const username = document.getElementById('uName').value, password = document.getElementById('uPass').value;
  try {
    const url = hasUsers ? '/api/auth/login' : '/api/auth/register';
    const res = await api(url, { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({username, password}) });
    onAuthed(res.user);
  } catch (e) { document.getElementById('authMsg').textContent = 'Lỗi: ' + e.message; }
}
function onAuthed(user) {
  currentUser = user;
  document.getElementById('authCard').classList.add('hidden');
  document.getElementById('appCard').classList.remove('hidden');
  document.getElementById('userBar').classList.remove('hidden');
  document.getElementById('userLabel').textContent = `${user.username} (${user.role})`;
  if (user.role === 'admin') {
    document.getElementById('adminTabBtn').classList.remove('hidden');
    loadAdminUsers();
  }
  refreshAll();
}
async function logout() {
  execBusy = false;
  wasAnyRunning = false;
  if (runsPollTimer) { clearTimeout(runsPollTimer); runsPollTimer = null; }
  await api('/api/auth/logout', { method:'POST' });
  location.reload();
}
async function refreshAll() {
  await Promise.all([loadStats(), loadFiles(), loadRuns(), loadTemplates(), loadFeedback()]);
}
async function loadStats() {
  try {
    const s = await api('/api/stats');
    const acts = Object.entries(s.by_action || {}).map(([k, v]) => `${esc(k)}: ${Number(v)}`).join(' · ');
    document.getElementById('statsBar').innerHTML = `<b>Tổng quan workspace:</b> ${Number(s.files_count)} tệp · ${Number(s.runs_total)} phiên (${Number(s.runs_completed)} hoàn tất, ${Number(s.runs_failed)} lỗi) · ${Number(s.templates_count)} template` + (acts ? ` <span style="color:#64748b;">| ${acts}</span>` : '');
  } catch (_) {}
}
async function uploadFile() {
  const f = document.getElementById('fileInput').files[0];
  if (!f) return;
  const fd = new FormData(); fd.append('file', f);
  try {
    const r = await api('/api/files/upload', { method:'POST', body: fd, timeoutMs: 60000 });
    document.getElementById('jobMsg').textContent = `Đã nạp ${r.orig_name} (${r.row_count} dòng)`;
    await loadFiles();
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi nạp: ' + e.message; }
}
function _fillSheets(selectId, fileObj) {
  const el = document.getElementById(selectId);
  if (!el) return;
  const sheets = (fileObj && Array.isArray(fileObj.sheets)) ? fileObj.sheets : [];
  el.innerHTML = sheets.length
    ? sheets.map(sh => `<option value="${esc(sh)}">${esc(sh)}</option>`).join('')
    : '<option value="">(Mặc định)</option>';
}
function syncFileMeta() {
  const srcId = Number(document.getElementById('srcSelect').value);
  const refId = Number(document.getElementById('refSelect').value);
  const src = loadedFiles.find(f => Number(f.id) === srcId);
  const ref = loadedFiles.find(f => Number(f.id) === refId);
  _fillSheets('srcSheet', src);
  _fillSheets('refSheet', ref);
  const sh = document.getElementById('srcHeader'), rh = document.getElementById('refHeader');
  if (sh) sh.value = Number((src && src.header_row) || 1);
  if (rh) rh.value = Number((ref && ref.header_row) || 1);
  const meta = document.getElementById('srcMeta');
  if (meta) {
    const hInfo = src && Number(src.header_row || 1) > 1 ? ` · dòng tiêu đề ${Number(src.header_row)}` : '';
    meta.textContent = src ? `Cột nguồn (${(src.headers || []).length}${hInfo}): ${(src.headers || []).join(', ')}` : '';
  }
}
async function loadFiles() {
  const res = await api('/api/files');
  loadedFiles = res.files || [];
  const s = document.getElementById('srcSelect'), r = document.getElementById('refSelect');
  s.innerHTML = ''; r.innerHTML = '<option value="">-- Không dùng --</option>';
  loadedFiles.forEach(f => {
    const opt = `<option value="${Number(f.id)}">#${Number(f.id)} ${esc(f.orig_name)} (${Number(f.row_count)} dòng)</option>`;
    s.innerHTML += opt; r.innerHTML += opt;
  });
  syncFileMeta();
  const rows = loadedFiles.map(f => `<tr><td><input type="checkbox" class="mergeChk" value="${Number(f.id)}" style="width:auto;" /></td><td>#${Number(f.id)}</td><td>${esc(f.orig_name)}</td><td>${esc((f.sheets || []).join(', '))}</td><td>${esc((f.headers || []).slice(0, 6).join(', '))}</td><td>${Number(f.row_count)}</td><td><button class="danger" onclick="delFile(${Number(f.id)})">Xóa</button></td></tr>`).join('');
  document.getElementById('tab-files').innerHTML = `<div class="row" style="margin-bottom:10px;justify-content:space-between;align-items:center;"><div style="font-size:13px;color:#475569;">Chọn >= 2 file rồi bấm Merge (CSV cùng cột) hoặc chạy hàng loạt Batch Scan / Verify theo kế hoạch JSON hiện tại.</div><div class="row" style="gap:6px;"><button class="sec" onclick="previewMerge()">Xem trước Merge</button><button class="sec" onclick="previewBatch('scan')">Batch Scan</button><button class="sec" onclick="previewBatch('verify')">Batch Verify</button></div></div><table><tr><th>Chọn</th><th>ID</th><th>Tên file</th><th>Sheets</th><th>Cột</th><th>Số dòng</th><th></th></tr>${rows}</table>`;
}
async function delFile(id) {
  try {
    await api('/api/files/' + Number(id), { method: 'DELETE' });
    document.getElementById('jobMsg').textContent = `Đã xóa file #${Number(id)}.`;
    await loadFiles();
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi xóa file: ' + e.message; }
}
function renderPreview(res) {
  const box = document.getElementById('previewBox');
  if (!box) return;
  const p = res.preview || {};
  const stats = Object.entries(res.stats || {})
    .map(([k, v]) => `<b>${esc(k)}</b>: ${esc(typeof v === 'object' ? JSON.stringify(v) : v)}`)
    .join(' · ');
  const cols = p.columns || p.schema || [];
  const rows = Array.isArray(p.sample_rows) ? p.sample_rows.slice(0, 10) : [];
  const warns = Array.isArray(p.warnings) && p.warnings.length
    ? `<div style="color:#b45309;margin-top:4px;">Cảnh báo: ${p.warnings.map(w => esc(w)).join('; ')}</div>` : '';
  const scope = p.scope ? `<div style="color:#475569;margin-top:4px;">${esc(p.scope)}</div>` : '';
  const tbl = cols.length && rows.length
    ? `<div style="overflow:auto;margin-top:8px;"><table><tr>${cols.map(c => `<th>${esc(c)}</th>`).join('')}</tr>${rows.map(rw => `<tr>${rw.map(cell => `<td>${esc(cell)}</td>`).join('')}</tr>`).join('')}</table></div>`
    : '';
  box.innerHTML = `<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:10px;margin-top:6px;"><div>${stats || 'Đã tạo bản xem trước.'}</div>${scope}${warns}${tbl}</div>`;
}
async function proposePlan() {
  const source_file_id = Number(document.getElementById('srcSelect').value);
  const refVal = document.getElementById('refSelect').value;
  const prompt = document.getElementById('promptBox').value;
  const sheet = document.getElementById('srcSheet').value || '';
  const header_row = Math.max(1, Number(document.getElementById('srcHeader').value) || 1);
  const ref_sheet = document.getElementById('refSheet').value || '';
  const ref_header_row = Math.max(1, Number(document.getElementById('refHeader').value) || 1);
  try {
    const res = await api('/api/ai/propose', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ source_file_id, ref_file_id: refVal ? Number(refVal) : null, prompt, sheet, header_row, ref_sheet, ref_header_row })
    });
    document.getElementById('planJson').value = JSON.stringify(res.plan, null, 2);
    document.getElementById('jobMsg').textContent = `Đề xuất (${res.engine}): ${res.plan.action}`;
    await loadFeedback();
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi AI: ' + e.message; }
}
async function previewJob() {
  const source_file_id = Number(document.getElementById('srcSelect').value);
  const refVal = document.getElementById('refSelect').value;
  const sheet = document.getElementById('srcSheet').value || '';
  const header_row = Math.max(1, Number(document.getElementById('srcHeader').value) || 1);
  const ref_sheet = document.getElementById('refSheet').value || '';
  const ref_header_row = Math.max(1, Number(document.getElementById('refHeader').value) || 1);
  try {
    const plan = JSON.parse(document.getElementById('planJson').value);
    const res = await api('/api/jobs/preview', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ source_file_id, ref_file_id: refVal ? Number(refVal) : null, prompt: document.getElementById('promptBox').value, plan, sheet, header_row, ref_sheet, ref_header_row })
    });
    lastPreview = res;
    document.getElementById('tokenBox').textContent = `Run #${res.run_id} · Approval token: ${res.approval_token}`;
    renderPreview(res);
    await loadRuns();
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi preview: ' + e.message; }
}
async function previewMerge() {
  const file_ids = Array.from(document.querySelectorAll('.mergeChk:checked')).map(el => Number(el.value));
  if (file_ids.length < 2) {
    document.getElementById('jobMsg').textContent = 'Lỗi merge: hãy tích chọn ít nhất 2 file CSV trong tab Tệp & Gộp file.';
    return;
  }
  try {
    const res = await api('/api/jobs/merge/preview', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ file_ids, prompt: document.getElementById('promptBox').value })
    });
    lastPreview = res;
    document.getElementById('tokenBox').textContent = `Run #${res.run_id} (Merge) · Approval token: ${res.approval_token}`;
    renderPreview(res);
    document.getElementById('jobMsg').textContent = `Sẵn sàng gộp ${res.stats.files} file (${res.stats.total_rows} dòng). Bấm "Thực thi theo token" để chạy.`;
    await loadRuns();
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi merge preview: ' + e.message; }
}
async function previewBatch(action) {
  const file_ids = Array.from(document.querySelectorAll('.mergeChk:checked')).map(el => Number(el.value));
  if (file_ids.length < 2) {
    document.getElementById('jobMsg').textContent = `Lỗi batch ${action}: hãy tích chọn ít nhất 2 file trong tab Tệp, Merge & Batch.`;
    return;
  }
  const refVal = document.getElementById('refSelect').value;
  try {
    const planText = document.getElementById('planJson').value.trim();
    const plan = planText ? JSON.parse(planText) : { action };
    const res = await api('/api/jobs/batch/preview', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        action, file_ids, ref_file_id: refVal ? Number(refVal) : null,
        plan: { ...plan, action }, prompt: document.getElementById('promptBox').value,
        sheet: document.getElementById('srcSheet').value || '',
        header_row: Math.max(1, Number(document.getElementById('srcHeader').value) || 1),
        ref_sheet: document.getElementById('refSheet').value || '',
        ref_header_row: Math.max(1, Number(document.getElementById('refHeader').value) || 1),
      })
    });
    lastPreview = res;
    document.getElementById('tokenBox').textContent = `Run #${res.run_id} (Batch ${action}) · Approval token: ${res.approval_token}`;
    renderPreview(res);
    document.getElementById('jobMsg').textContent = `Sẵn sàng chạy batch ${action} cho ${res.stats.files} file. Bấm "Thực thi theo token" để chạy.`;
    await Promise.all([loadRuns(), loadStats()]);
  } catch (e) { document.getElementById('jobMsg').textContent = `Lỗi batch ${action}: ` + e.message; }
}
function syncExecBtn() {
  const btn = document.getElementById('execBtn');
  if (!btn) return;
  if (execBusy) {
    btn.disabled = true;
    btn.textContent = 'Đang thực thi...';
    return;
  }
  const cur = lastPreview ? loadedRuns.find(r => Number(r.id) === Number(lastPreview.run_id)) : null;
  if (cur && cur.status === 'running') {
    btn.disabled = true;
    btn.textContent = `Run #${Number(cur.id)} đang chạy...`;
  } else if (cur && cur.status === 'completed') {
    btn.disabled = false;
    btn.textContent = 'Xem lại kết quả (đã hoàn tất)';
  } else if (cur && cur.status === 'failed') {
    btn.disabled = false;
    btn.textContent = 'Thử lại theo token';
  } else {
    btn.disabled = false;
    btn.textContent = 'Thực thi theo token';
  }
}
async function executeJob() {
  if (!lastPreview) return alert('Hãy bấm Xem trước trước.');
  if (execBusy) return;
  const target = { run_id: lastPreview.run_id, approval_token: lastPreview.approval_token };
  const cur = loadedRuns.find(r => Number(r.id) === Number(target.run_id));
  if (cur && cur.status === 'running') {
    document.getElementById('jobMsg').textContent = `Run #${Number(target.run_id)} đang chạy trên server. Vui lòng chờ tự động cập nhật.`;
    syncExecBtn();
    return;
  }
  execBusy = true;
  syncExecBtn();
  document.getElementById('jobMsg').textContent = `Đang thực thi Run #${Number(target.run_id)}...`;
  try {
    const res = await api('/api/jobs/execute', {
      method:'POST', headers:{'Content-Type':'application/json'}, timeoutMs: 120000,
      body: JSON.stringify({ run_id: target.run_id, approval_token: target.approval_token })
    });
    if (!lastPreview || Number(lastPreview.run_id) === Number(target.run_id)) {
      const st = res.stats || {};
      const batchNote = (typeof st.files_processed === 'number' && st.failed > 0)
        ? ` (${Number(st.succeeded || 0)}/${Number(st.files_processed)} OK, ${Number(st.failed)} lỗi/quá hạn)`
        : '';
      document.getElementById('jobMsg').textContent = res.replayed
        ? `Run #${Number(res.run_id)} đã hoàn tất trước đó (dùng lại kết quả): ${res.output_path}${batchNote}`
        : `Hoàn tất Run #${Number(res.run_id)}: ${res.output_path}${batchNote}`;
    }
    await Promise.all([loadRuns(), loadStats()]);
  } catch (e) {
    if (!lastPreview || Number(lastPreview.run_id) === Number(target.run_id)) {
      if (e && (e.code === 'TIMEOUT' || e.status === 409)) {
        document.getElementById('jobMsg').textContent = `Run #${Number(target.run_id)}: ${e.message} Đang tự động theo dõi trạng thái...`;
      } else {
        document.getElementById('jobMsg').textContent = 'Lỗi thực thi: ' + e.message;
      }
    }
    await Promise.all([loadRuns().catch(() => {}), loadStats().catch(() => {})]);
    if (e && (e.code === 'TIMEOUT' || e.status === 409) && (!lastPreview || Number(lastPreview.run_id) === Number(target.run_id))) {
      const after = loadedRuns.find(r => Number(r.id) === Number(target.run_id));
      if (after && after.status === 'completed') {
        document.getElementById('jobMsg').textContent = `Run #${Number(after.id)} đã hoàn tất trên server.`;
      } else if (after && after.status === 'failed') {
        document.getElementById('jobMsg').textContent = `Run #${Number(after.id)} thất bại: ${after.error || 'Có thể thử lại.'}`;
      }
    }
  } finally {
    execBusy = false;
    syncExecBtn();
  }
}
async function saveAsTemplate() {
  const name = prompt('Tên template:'); if (!name) return;
  try {
    const plan = JSON.parse(document.getElementById('planJson').value);
    await api('/api/templates', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({name, plan}) });
    await loadTemplates();
  } catch (e) { alert(e.message); }
}
async function loadRuns() {
  const res = await api('/api/runs');
  loadedRuns = res.runs || [];
  const hasRunning = loadedRuns.some(r => r.status === 'running');
  const rows = loadedRuns.map(r => {
    const csvActs = ['verify','scan','dedupe','merge','dedupe_remove'];
    const xlsxLink = (r.has_output && csvActs.includes(r.action)) ? ` · <a href="/api/runs/${Number(r.id)}/download?format=xlsx">XLSX</a>` : '';
    const isBatch = r.action === 'batch_verify' || r.action === 'batch_scan';
    const batchBadge = (isBatch && r.status === 'completed' && r.stats && typeof r.stats.files_processed === 'number')
      ? ` (${Number(r.stats.succeeded || 0)}/${Number(r.stats.files_processed)} OK${Number(r.stats.failed || 0) > 0 ? `, ${Number(r.stats.failed)} lỗi` : ''})`
      : '';
    const statusLabel = r.status === 'running'
      ? '<span style="color:#b45309;font-weight:600;">running (đang xử lý...)</span>'
      : `${esc(r.status)}${esc(batchBadge)}`;
    const dl = r.status === 'running'
      ? '<span style="color:#64748b;">Đang chạy trên server (tự động cập nhật)...</span>'
      : (r.has_output ? `<a href="/api/runs/${Number(r.id)}/download">Tải về</a>${xlsxLink} · <a href="/api/runs/${Number(r.id)}/report.pdf">PDF</a>` : esc(r.error || ''));
    const detBtn = (isBatch && r.status === 'completed')
      ? ` <button class="sec" style="padding:4px 8px;font-size:12px;" onclick="viewRunDetail(${Number(r.id)})">Chi tiết</button>`
      : '';
    const retryBtn = (r.status === 'failed' || r.status === 'previewed')
      ? ` <button class="sec" style="padding:4px 8px;font-size:12px;" onclick="retryRun(${Number(r.id)})">${r.status === 'failed' ? 'Thử lại' : 'Thực thi'}</button>`
      : '';
    const srcExt = String(r.source_ext || '').toLowerCase();
    const f6b = (r.action === 'dedupe' && r.status === 'completed')
      ? (srcExt === '.csv'
        ? ` <button class="sec" style="padding:4px 8px;font-size:12px;" onclick="openF6b(${Number(r.id)})">Loại trùng (F6b)</button>`
        : (srcExt
          ? ` <button class="sec" disabled title="Loại trùng (F6b) chỉ hỗ trợ file CSV" style="padding:4px 8px;font-size:12px;opacity:.55;cursor:not-allowed;">Loại trùng (F6b · chỉ CSV)</button>`
          : ''))
      : '';
    const del = r.status !== 'running' ? ` <button class="danger" onclick="delRun(${Number(r.id)})">Xóa</button>` : '';
    return `<tr><td>#${Number(r.id)}</td><td>${esc(r.action)}</td><td>${statusLabel}</td><td>${esc(r.prompt_masked)}</td><td>${dl}${detBtn}${retryBtn}${f6b}${del}</td></tr>`;
  }).join('');
  const bar = `<div class="row" style="margin-bottom:8px;justify-content:space-between;align-items:center;"><div style="font-size:12px;color:#475569;">${hasRunning ? 'Có phiên đang chạy trên server — tự động cập nhật mỗi 2 giây.' : 'Lịch sử phiên chạy (SQLite).'}</div><button class="sec" style="padding:5px 10px;font-size:12px;" onclick="loadRuns()">Làm mới</button></div>`;
  document.getElementById('tab-runs').innerHTML = `${bar}<table><tr><th>ID</th><th>Thao tác</th><th>Trạng thái</th><th>Prompt (đã che PII)</th><th>Kết quả</th></tr>${rows}</table>`;
  if (runsPollTimer) { clearTimeout(runsPollTimer); runsPollTimer = null; }
  if (hasRunning) {
    runsPollTimer = setTimeout(() => { loadRuns().catch(() => {}); }, 2000);
  } else if (wasAnyRunning) {
    loadStats();
    if (lastPreview) {
      const done = loadedRuns.find(r => Number(r.id) === Number(lastPreview.run_id));
      if (done && done.status === 'completed') {
        document.getElementById('jobMsg').textContent = `Run #${Number(done.id)} đã hoàn tất trên server.`;
      } else if (done && done.status === 'failed') {
        document.getElementById('jobMsg').textContent = `Run #${Number(done.id)} thất bại: ${done.error || 'Có thể thử lại.'}`;
      }
    }
  }
  wasAnyRunning = hasRunning;
  syncExecBtn();
}
async function retryRun(id) {
  if (execBusy) return;
  try {
    const d = await api('/api/runs/' + Number(id));
    if (!d.approval_token) {
      document.getElementById('jobMsg').textContent = `Run #${Number(id)} hiện ở trạng thái ${d.status}; không thể chạy lại.`;
      await loadRuns();
      return;
    }
    lastPreview = { run_id: d.id, approval_token: d.approval_token };
    document.getElementById('tokenBox').textContent = `Run #${Number(d.id)} (${d.action}) · Approval token: ${d.approval_token}`;
    await executeJob();
  } catch (e) {
    document.getElementById('jobMsg').textContent = 'Lỗi thử lại phiên: ' + e.message;
    await loadRuns().catch(() => {});
  }
}
async function viewRunDetail(id) {
  const box = document.getElementById('f6bBox');
  try {
    const d = await api('/api/runs/' + Number(id));
    const items = (d.report && Array.isArray(d.report.results)) ? d.report.results : [];
    const lines = items.map(it => `<tr><td>#${Number(it.index || 0)}</td><td>${esc(it.orig_name)}</td><td>${esc(it.status)}</td><td>${esc(it.error || it.output_file || '')}</td></tr>`).join('');
    box.classList.remove('hidden');
    box.innerHTML = `<div class="row" style="justify-content:space-between;align-items:center;"><b>Chi tiết Run #${Number(id)} (${esc(d.action)} · ${esc(d.status)})</b><button class="danger" onclick="document.getElementById('f6bBox').classList.add('hidden')">Đóng</button></div>`
      + (lines ? `<table style="margin-top:8px;"><tr><th>#</th><th>File</th><th>Trạng thái</th><th>Kết quả / Lỗi</th></tr>${lines}</table>` : `<div class="msg">${esc(d.error || 'Không có chi tiết bổ sung.')}</div>`);
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi xem chi tiết: ' + e.message; }
}
async function delRun(id) {
  try {
    await api('/api/runs/' + Number(id), { method: 'DELETE' });
    await Promise.all([loadRuns(), loadStats()]);
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi xóa phiên: ' + e.message; }
}
async function openF6b(runId) {
  const box = document.getElementById('f6bBox');
  try {
    const d = await api('/api/runs/' + Number(runId));
    const srcExt = String(d.source_ext || '').toLowerCase();
    if (srcExt !== '.csv') {
      activeF6b = null;
      const reason = srcExt
        ? `Run #${Number(runId)} dùng tệp ${srcExt}; loại trùng (F6b) chỉ hỗ trợ file CSV.`
        : `Run #${Number(runId)} thiếu thông tin định dạng tệp nguồn; không thể mở loại trùng (F6b).`;
      box.classList.remove('hidden');
      box.textContent = reason;
      document.getElementById('jobMsg').textContent = reason;
      return;
    }
    const groups = (d.report && Array.isArray(d.report.groups)) ? d.report.groups : [];
    if (!groups.length) {
      box.classList.remove('hidden');
      box.textContent = `Run #${Number(runId)} không có nhóm nghi trùng nào để loại bỏ.`;
      return;
    }
    activeF6b = { run_id: d.id, source_file_id: d.source_file_id, source_ext: srcExt, plan: d.plan || {}, groups };
    const items = groups.map((g, gi) => {
      const radios = (g.rows || []).map((rn, ri) => `<label style="display:inline-block;margin-right:10px;font-weight:400;"><input type="radio" name="f6b_g_${gi}" value="${Number(rn)}" ${ri === 0 ? 'checked' : ''} style="width:auto;" /> Giữ dòng ${Number(rn)}</label>`).join('');
      const skip = `<label style="display:inline-block;font-weight:400;color:#64748b;"><input type="radio" name="f6b_g_${gi}" value="" style="width:auto;" /> Bỏ qua</label>`;
      return `<div style="padding:6px 0;border-bottom:1px solid #e2e8f0;"><b>${esc(g.group)}</b> (${esc(g.type)}, min=${esc(g.min_pair_score)}${g.conflict ? ', có xung đột' : ''}): ${radios}${skip}</div>`;
    }).join('');
    box.classList.remove('hidden');
    box.innerHTML = `<div class="row" style="justify-content:space-between;align-items:center;"><b>Loại bỏ trùng có kiểm soát (F6b) từ Run #${Number(runId)}</b><div><button class="sec" onclick="previewDedupeRemove()">Xem trước loại trùng & Cấp token</button> <button class="danger" onclick="document.getElementById('f6bBox').classList.add('hidden')">Đóng</button></div></div><div style="margin-top:8px;">${items}</div>`;
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi nạp chi tiết F6b: ' + e.message; }
}
async function previewDedupeRemove() {
  if (!activeF6b) return;
  if (activeF6b.source_ext !== '.csv') {
    document.getElementById('jobMsg').textContent = activeF6b.source_ext
      ? 'Loại trùng (F6b) chỉ hỗ trợ file CSV.'
      : 'Thiếu thông tin tệp nguồn CSV; không thể xem trước F6b.';
    return;
  }
  const keep = {};
  activeF6b.groups.forEach((g, gi) => {
    const sel = document.querySelector(`input[name="f6b_g_${gi}"]:checked`);
    if (sel && sel.value) keep[g.group] = { rows: g.rows, keep: Number(sel.value) };
  });
  try {
    const p = activeF6b.plan || {};
    const res = await api('/api/jobs/dedupe-remove/preview', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        source_file_id: activeF6b.source_file_id,
        key: p.key || '', selected_columns: p.selected_columns || '',
        threshold: p.threshold ?? 0.85, fold_diacritics: p.fold_diacritics ?? true,
        keep, prompt: document.getElementById('promptBox').value,
      })
    });
    lastPreview = res;
    document.getElementById('tokenBox').textContent = `Run #${res.run_id} (F6b) · Approval token: ${res.approval_token}`;
    renderPreview(res);
    document.getElementById('jobMsg').textContent = `Sẵn sàng loại ${res.stats.rows_to_remove} dòng trùng (giữ ${res.stats.rows_to_remain} dòng). Bấm "Thực thi theo token" để chạy.`;
    await Promise.all([loadRuns(), loadStats()]);
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi F6b preview: ' + e.message; }
}
async function changePassword() {
  try {
    const r = await api('/api/auth/change-password', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ current_password: document.getElementById('curPass').value, new_password: document.getElementById('newPass').value })
    });
    document.getElementById('curPass').value = ''; document.getElementById('newPass').value = '';
    document.getElementById('acctMsg').textContent = `Đã đổi mật khẩu (đã thu hồi ${Number(r.revoked_other_sessions)} phiên đăng nhập khác).`;
  } catch (e) { document.getElementById('acctMsg').textContent = 'Lỗi: ' + e.message; }
}
function applyTpl(idx) {
  const t = loadedTemplates[idx];
  if (t) document.getElementById('planJson').value = JSON.stringify(t.plan, null, 2);
}
async function loadTemplates() {
  const res = await api('/api/templates');
  loadedTemplates = res.templates;
  const rows = res.templates.map((t, i) => `<tr><td>${esc(t.name)}</td><td>${esc(t.plan.action)}</td><td><button class="sec" onclick="applyTpl(${i})">Nạp</button> <button class="danger" onclick="delTpl(${Number(t.id)})">Xóa</button></td></tr>`).join('');
  document.getElementById('tab-templates').innerHTML = `<table><tr><th>Tên</th><th>Thao tác</th><th>Hành động</th></tr>${rows}</table>`;
}
async function delTpl(id) { await api('/api/templates/' + id, {method:'DELETE'}); loadTemplates(); }
async function loadFeedback() {
  const res = await api('/api/feedback');
  const rows = res.records.map(r => `<tr><td>#${Number(r.id)}</td><td>${esc(r.kind)}</td><td>${esc(r.prompt_masked)}</td><td>${esc(r.predicted_action)} -&gt; ${esc(r.corrected_action)}</td><td><button class="danger" onclick="delFb(${Number(r.id)})">Xóa</button></td></tr>`).join('');
  document.getElementById('tab-feedback').innerHTML = `<table><tr><th>ID</th><th>Loại</th><th>Prompt (đã che PII)</th><th>Nhãn</th><th></th></tr>${rows}</table>`;
}
async function delFb(id) { await api('/api/feedback/' + id, {method:'DELETE'}); loadFeedback(); }
async function loadAdminUsers() {
  try {
    const res = await api('/api/admin/users');
    const rows = (res.users || []).map(u => {
      const canDel = !currentUser || Number(u.id) !== Number(currentUser.id);
      const btn = canDel ? `<button class="danger" onclick="delUser(${Number(u.id)})">Xóa</button>` : '<span style="color:#64748b;">(Bạn)</span>';
      return `<tr><td>#${Number(u.id)}</td><td>${esc(u.username)}</td><td>${esc(u.role)}</td><td>${Number(u.files_count)}</td><td>${Number(u.runs_count)}</td><td>${btn}</td></tr>`;
    }).join('');
    document.getElementById('adminUsers').innerHTML = `<table><tr><th>ID</th><th>Tên đăng nhập</th><th>Quyền</th><th>Tệp</th><th>Phiên</th><th></th></tr>${rows}</table>`;
  } catch (_) {}
}
async function delUser(id) {
  try {
    await api('/api/admin/users/' + Number(id), { method: 'DELETE' });
    document.getElementById('adminMsg').textContent = `Đã xóa người dùng #${Number(id)}.`;
    await loadAdminUsers();
  } catch (e) { document.getElementById('adminMsg').textContent = 'Lỗi xóa user: ' + e.message; }
}
async function createUser() {
  try {
    await api('/api/auth/register', { method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ username: document.getElementById('newU').value, password: document.getElementById('newP').value, role: document.getElementById('newR').value }) });
    document.getElementById('adminMsg').textContent = 'Đã tạo tài khoản thành công.';
    await loadAdminUsers();
  } catch (e) { document.getElementById('adminMsg').textContent = 'Lỗi: ' + e.message; }
}
function showTab(name, btn) {
  ['runs','files','templates','feedback','account','admin'].forEach(t => document.getElementById('tab-' + t).classList.add('hidden'));
  document.getElementById('tab-' + name).classList.remove('hidden');
  document.querySelectorAll('.tabs button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
}
window.addEventListener('beforeunload', e => {
  if (execBusy || wasAnyRunning) { e.preventDefault(); e.returnValue = ''; }
});
boot();
</script>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description='Excel Local Lazy — Private Local Server')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8787)
    parser.add_argument('--data-dir', default='')
    args = parser.parse_args()
    import uvicorn
    srv = create_app(args.data_dir or None)
    uvicorn.run(srv, host=args.host, port=args.port, log_level='info')


if __name__ == '__main__':
    main()
