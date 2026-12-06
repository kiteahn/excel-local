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
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

import ai_client
import app as excel_app

ROOT = Path(__file__).resolve().parent
SESSION_COOKIE = 'excel_session'
SESSION_TTL_SECONDS = 86400
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 256 * 1024
ALLOWED_EXTS = {'.csv', '.xlsx'}
USERNAME_RE = re.compile(r'^[a-zA-Z0-9_.-]{3,40}$')
LOGIN_MAX_FAILS = 5
LOGIN_WINDOW_SECONDS = 60.0
HEADLESS_WORKBOOK_ACTIONS = frozenset(('lookup', 'summary', 'clean', 'filter'))
BATCH_ACTIONS = frozenset(('verify', 'scan')) | HEADLESS_WORKBOOK_ACTIONS
BATCH_MAX_FILES = 50
BATCH_EXEC_TIMEOUT_SECONDS = 120.0
_monotonic = time.monotonic
XLSX_EXPORT_MAX_ROWS = 50_000
# Reuse app.py's stdlib sanitizer so Web download and Desktop GUI share one rule set.
_neutralize_csv_cell = excel_app._neutralize_verify_csv_cell
_sanitize_verify_csv_bytes = excel_app.sanitize_verify_csv_bytes
_sanitize_report_csv_bytes = excel_app.sanitize_report_csv_bytes


_ORIG_INSPECT_FILE = excel_app.inspect_file
_ORIG_LOAD_XLSX_FAST = excel_app.load_xlsx_fast
_ORIG_LOAD_CSV = excel_app.load_csv
_SNAP_CACHE_MAX = 16
_SNAP_CACHE: dict[tuple[str, str, str, int, bool], dict] = {}
_SNAP_CACHE_LOCK = threading.Lock()


class _BoundedCache:
    """Thread-safe bounded mapping for app._cached_verify across preview -> execute."""

    def __init__(self, max_items: int = 16):
        self._max = max_items
        self._lock = threading.Lock()
        self._data: dict[str, Any] = {}

    def __contains__(self, key: str) -> bool:
        with self._lock:
            return key in self._data

    def __getitem__(self, key: str) -> Any:
        with self._lock:
            return self._data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = value
            while len(self._data) > self._max:
                self._data.pop(next(iter(self._data)))


def _inspect_uploaded(path: Path, sheet: str = '', header_row: int = 1, auto_heal: bool = False) -> dict:
    # Headless server reads .xlsx via pure-Python fast loader (no Excel COM spawn),
    # while keeping strict ragged CSV validation on .csv uploads.
    # Reuses cached snapshot only when live on-disk SHA-256 matches and loaders are unpatched.
    p = Path(path)
    heal = bool(auto_heal) and p.suffix.lower() == '.xlsx'
    use_cache = (
        excel_app.inspect_file is _ORIG_INSPECT_FILE
        and excel_app.load_xlsx_fast is _ORIG_LOAD_XLSX_FAST
        and excel_app.load_csv is _ORIG_LOAD_CSV
        and isinstance(header_row, int)
        and not isinstance(header_row, bool)
        and header_row >= 1
    )
    cache_key = None
    if use_cache and p.is_file():
        resolved = p.resolve(strict=True)
        if not (resolved.suffix.lower() in ('.xlsx', '.xlsm') and resolved.with_name('~$' + resolved.name).exists()):
            cache_key = (str(resolved), excel_app.file_hash(resolved), str(sheet or ''), header_row, heal)
            with _SNAP_CACHE_LOCK:
                cached = _SNAP_CACHE.get(cache_key)
            if cached is not None:
                return dict(cached)
    snap = excel_app.inspect_file(
        p, sheet, header_row,
        lenient=(p.suffix.lower() == '.xlsx'),
        auto_heal=heal,
        allow_com=False,
    )
    if cache_key is not None and snap.get('hash') == cache_key[1]:
        with _SNAP_CACHE_LOCK:
            _SNAP_CACHE[cache_key] = snap
            while len(_SNAP_CACHE) > _SNAP_CACHE_MAX:
                _SNAP_CACHE.pop(next(iter(_SNAP_CACHE)))
    return dict(snap)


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
    tmp_json = output_dir / f'{basename}.tmp-{secrets.token_hex(3)}.json'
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
        tmp_json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8',
        )
        os.replace(tmp_json, json_target)
    except BaseException:
        tmp_json.unlink(missing_ok=True)
        json_target.unlink(missing_ok=True)
        final_xlsx.unlink(missing_ok=True)
        raise
    return report


_PLAIN_NUM_RE = re.compile(r'^[+-]?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$')


def _csv_to_safe_xlsx_bytes(raw_csv: bytes, sheet_title: str = 'Bao_cao', max_rows: int | None = None, preserve_dialect: bool = False) -> bytes:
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
    dialect = excel_app._sniff_csv_dialect(text) if preserve_dialect else csv.excel
    # Pre-check row limit before opening openpyxl write_only temp stream so
    # an over-limit request never leaks an unclosed openpyxl temp handle on Windows.
    row_count = sum(1 for _ in csv.reader(io.StringIO(text, newline=''), dialect=dialect))
    if max(0, row_count - 1) > row_limit:
        raise OverflowError(
            f'Báo cáo vượt quá {row_limit:,} dòng để chuyển đổi XLSX trực tiếp; hãy tải bản CSV an toàn.'
        )
    wb = openpyxl.Workbook(write_only=True)
    try:
        ws = wb.create_sheet(title=re.sub(r'[:\\/?*\[\]]+', '_', sheet_title)[:31] or 'Bao_cao')
        ws.freeze_panes = 'A2'
        for r_idx, row in enumerate(csv.reader(io.StringIO(text, newline=''), dialect=dialect), 1):
            out_row = []
            for val in row:
                if val == '':
                    out_row.append(None)
                else:
                    val = val.replace('\r\n', '\n').replace('\r', '\n')
                    if r_idx > 1 and _PLAIN_NUM_RE.fullmatch(val):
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


def _extract_output_preview_rows(
    target: Path,
    report_detail: dict | None,
    max_rows: int = 40,
    max_cols: int = 10,
) -> list[list[str]]:
    """Extract header + up to max_rows preview rows from a completed run artifact
    (.xlsx result sheet, .csv output, batch_summary.json, or split index.json)
    using pure Python (no Excel COM)."""
    table_rows: list[list[str]] = []
    if target.is_file() and target.suffix.lower() == '.xlsx':
        import openpyxl

        wb = openpyxl.load_workbook(target, data_only=True, read_only=True)
        try:
            sh_name = (report_detail or {}).get('result_sheet')
            ws = wb[sh_name] if (sh_name and sh_name in wb.sheetnames) else wb.worksheets[0]
            for i, r in enumerate(ws.iter_rows(values_only=True)):
                if i > max_rows:
                    break
                table_rows.append(['' if v is None else str(v) for v in r[:max_cols]])
        finally:
            wb.close()
    elif target.is_file() and target.suffix.lower() == '.csv':
        with open(target, encoding='utf-8-sig', newline='') as fh:
            for i, r in enumerate(csv.reader(fh)):
                if i > max_rows:
                    break
                table_rows.append([str(v) for v in r[:max_cols]])
    elif target.is_dir():
        if (target / 'batch_summary.json').is_file():
            bs = json.loads((target / 'batch_summary.json').read_text(encoding='utf-8'))
            table_rows.append(['STT', 'Tên file', 'Trạng thái', 'Tệp báo cáo / Lỗi'])
            for item in bs.get('results', [])[:max_rows]:
                table_rows.append([
                    str(item.get('index', '')), str(item.get('orig_name', '')),
                    str(item.get('status', '')), str(item.get('output_file') or item.get('error') or ''),
                ])
        elif (target / 'index.json').is_file():
            idx = json.loads((target / 'index.json').read_text(encoding='utf-8'))
            table_rows.append(['Giá trị nhóm', 'File CSV', 'Số dòng'])
            for item in idx.get('files', [])[:max_rows]:
                table_rows.append([str(item.get('value', '')), str(item.get('file', '')), str(item.get('rows', ''))])
    return table_rows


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
    for candidate in (
        Path('C:/Windows/Fonts/arial.ttf'),
        Path('C:/Windows/Fonts/segoeui.ttf'),
        Path('C:/Windows/Fonts/tahoma.ttf'),
        Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),
        Path('/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf'),
        Path('/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf'),
    ):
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
    table_rows = _extract_output_preview_rows(target, report_detail, max_rows=40, max_cols=10)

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


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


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
        header_row INTEGER NOT NULL DEFAULT 1,
        auto_heal INTEGER NOT NULL DEFAULT 0,
        formula_cells INTEGER NOT NULL DEFAULT 0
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


def _formula_cells_count(snap: dict) -> int:
    return int(((snap.get('metadata') or {}).get('sheets') or {}).get(snap.get('sheet', ''), {}).get('formula_cells', 0) or 0)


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
            if 'auto_heal' not in up_cols:
                try:
                    conn.execute('ALTER TABLE uploaded_files ADD COLUMN auto_heal INTEGER NOT NULL DEFAULT 0')
                except sqlite3.OperationalError as exc:
                    if 'duplicate column name' not in str(exc).lower():
                        raise
            if 'formula_cells' not in up_cols:
                try:
                    conn.execute('ALTER TABLE uploaded_files ADD COLUMN formula_cells INTEGER NOT NULL DEFAULT 0')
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
    engine_mode: str = 'heuristic'
    cloud_approval_token: str = ''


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
    include_source_col: bool = False
    sheets: dict[str, str] | None = None


class DedupeRemovePreviewReq(BaseModel):
    source_file_id: int
    key: str
    selected_columns: str | list[str] = ''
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


class AdminAiSettingsReq(BaseModel):
    provider: str | None = None
    vn_dot_thousands: bool | None = None
    auto_fallback: bool | None = None
    openai_model: str | None = None
    openai_base_url: str | None = None
    provider_keys: dict[str, str] | None = None


class TemplateReq(BaseModel):
    name: str
    plan: dict[str, Any]


class TemplatesImportReq(BaseModel):
    templates: list[TemplateReq]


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
    web_ui_html = _load_web_ui_html()
    verify_cache = _BoundedCache(max_items=16)
    login_fails: dict[tuple[str, str], list[float]] = {}
    login_lock = threading.Lock()

    @api.get('/', response_class=HTMLResponse)
    def index_page():
        return HTMLResponse(web_ui_html)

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

    @api.get('/api/auth/session')
    def auth_session(request: Request, authorization: str | None = Header(default=None)):
        token = _extract_token(request, authorization)
        conn = db_conn()
        try:
            user = _get_user_by_token(conn, token)
        finally:
            conn.close()
        return {'authenticated': bool(user), 'user': user}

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

    _ADMIN_AI_PROVIDERS = frozenset(('ollama', 'heuristic', 'smart', 'smart_local', 'gemini', 'groq', 'openai', 'openrouter'))
    _ADMIN_AI_KEY_NAMES = frozenset(('gemini', 'groq', 'openai', 'openrouter'))

    def _safe_ai_settings_payload(cfg: dict) -> dict:
        pkeys = cfg.get('provider_keys') if isinstance(cfg.get('provider_keys'), dict) else {}
        return {
            'provider': str(cfg.get('provider') or 'ollama'),
            'vn_dot_thousands': bool(cfg.get('vn_dot_thousands', True)),
            'auto_fallback': bool(cfg.get('auto_fallback', True)),
            'openai_model': str(cfg.get('openai_model') or 'gpt-4o-mini'),
            'openai_base_url': str(cfg.get('openai_base_url') or 'https://api.openai.com/v1'),
            'configured_keys': {
                'gemini': bool(pkeys.get('gemini')),
                'groq': bool(pkeys.get('groq')),
                'openai': bool(pkeys.get('openai') or cfg.get('openai_api_key')),
                'openrouter': bool(pkeys.get('openrouter')),
            },
            'dpapi_supported': os.name == 'nt',
            'ollama_url': ai_client.OLLAMA_API,
        }

    @api.get('/api/admin/ai-settings')
    def admin_get_ai_settings(admin: dict = Depends(require_admin)):
        return _safe_ai_settings_payload(ai_client.get_config())

    @api.post('/api/admin/ai-settings')
    def admin_save_ai_settings(req: AdminAiSettingsReq, admin: dict = Depends(require_admin)):
        cfg = ai_client.get_config()
        updates: dict[str, Any] = {}
        if req.provider is not None:
            prov = req.provider.strip().lower()
            if prov not in _ADMIN_AI_PROVIDERS:
                raise HTTPException(status_code=400, detail=f'Động cơ AI không hợp lệ: {req.provider}')
            updates['provider'] = prov
        if req.vn_dot_thousands is not None:
            updates['vn_dot_thousands'] = bool(req.vn_dot_thousands)
        if req.auto_fallback is not None:
            updates['auto_fallback'] = bool(req.auto_fallback)
        if req.openai_model is not None:
            updates['openai_model'] = req.openai_model.strip()[:120]
        if req.openai_base_url is not None:
            burl = req.openai_base_url.strip()
            if burl and not burl.startswith(('https://', 'http://127.0.0.1', 'http://localhost')):
                raise HTTPException(status_code=400, detail='Endpoint phải bắt đầu bằng https:// hoặc http://localhost / http://127.0.0.1.')
            updates['openai_base_url'] = burl
        if req.provider_keys is not None:
            merged_keys = dict(cfg.get('provider_keys') or {})
            for k, v in req.provider_keys.items():
                kn = str(k).strip().lower()
                if kn not in _ADMIN_AI_KEY_NAMES:
                    raise HTTPException(status_code=400, detail=f'Nhà cung cấp khóa không hợp lệ: {k}')
                kv = str(v or '').strip()
                merged_keys[kn] = kv
                if kn == 'openai' and not kv:
                    updates['openai_api_key'] = ''
            updates['provider_keys'] = merged_keys
        try:
            saved = ai_client.save_config(updates)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return _safe_ai_settings_payload(saved)

    def _register_uploaded_file(user_id: int, orig_name: str, dest: Path, file_sha: str, snap: dict, force_auto_heal: bool = False) -> dict:
        detected_header_row = int(snap.get('header_row', 1) or 1)
        detected_auto_heal = int((bool(force_auto_heal) and dest.suffix.lower() == '.xlsx') or bool(snap.get('auto_healed')))
        detected_formula_cells = _formula_cells_count(snap)
        conn = db_conn()
        try:
            cur = conn.execute(
                """
                INSERT INTO uploaded_files (user_id, orig_name, stored_path, sha256, sheets_json, headers_json, row_count, created_at, header_row, auto_heal, formula_cells)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id, orig_name, str(dest), file_sha,
                    json.dumps(snap.get('sheets', []), ensure_ascii=False),
                    json.dumps(snap.get('headers', []), ensure_ascii=False),
                    len(snap.get('data', [])), _now_iso(), detected_header_row, detected_auto_heal, detected_formula_cells,
                ),
            )
            file_id = cur.lastrowid
            conn.commit()
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        finally:
            conn.close()
        return {
            'id': file_id, 'orig_name': orig_name, 'sha256': file_sha,
            'sheets': snap.get('sheets', []), 'headers': snap.get('headers', []),
            'row_count': len(snap.get('data', [])), 'header_row': detected_header_row,
            'auto_heal': bool(detected_auto_heal), 'formula_cells': detected_formula_cells,
        }

    @api.post('/api/files/upload')
    async def upload_file(file: UploadFile = File(...), auto_heal: bool = False, user: dict = Depends(require_user)):
        orig_name = Path(file.filename or 'upload.csv').name
        ext = Path(orig_name).suffix.lower()
        if ext not in ALLOWED_EXTS:
            raise HTTPException(status_code=400, detail='Chỉ hỗ trợ file .csv hoặc .xlsx (hãy lưu .xls sang .xlsx trước).')
        safe_stem = re.sub(r'[^A-Za-z0-9_.-]+', '_', Path(orig_name).stem).strip('._') or 'data'
        user_up_dir = uploads_dir / str(user['id'])
        user_up_dir.mkdir(parents=True, exist_ok=True)
        dest = user_up_dir / f'{int(time.time())}_{secrets.token_hex(4)}_{safe_stem}{ext}'
        total_written = 0
        try:
            with open(dest, 'wb') as out_fh:
                while True:
                    chunk = await file.read(UPLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > MAX_UPLOAD_BYTES:
                        raise HTTPException(status_code=413, detail='File vượt quá giới hạn 25 MB.')
                    out_fh.write(chunk)
            if total_written == 0:
                raise HTTPException(status_code=400, detail='File tải lên đang rỗng.')
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        finally:
            await file.close()

        def _inspect_stored() -> tuple[dict, str]:
            try:
                try:
                    s = _inspect_uploaded(dest)
                except excel_app.HeaderValidationError:
                    # Auto-detect real header row on banner .xlsx workbooks; only heal merged cells when opted in.
                    if ext != '.xlsx':
                        raise
                    try:
                        s = _inspect_uploaded(dest, header_row='auto')
                    except excel_app.HeaderValidationError:
                        if not auto_heal:
                            raise
                        s = _inspect_uploaded(dest, header_row='auto', auto_heal=True)
            except Exception:
                dest.unlink(missing_ok=True)
                raise
            return s, excel_app.file_hash(dest)

        try:
            snap, file_sha = await run_in_threadpool(_inspect_stored)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f'File không hợp lệ: {exc}')
        return _register_uploaded_file(user['id'], orig_name, dest, file_sha, snap, force_auto_heal=bool(auto_heal))

    @api.get('/api/files')
    def list_files(user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            rows = conn.execute(
                'SELECT id, orig_name, sha256, sheets_json, headers_json, row_count, header_row, auto_heal, formula_cells, created_at '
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
                    'row_count': r['row_count'], 'header_row': int(r['header_row'] or 1),
                    'auto_heal': bool(r['auto_heal']), 'formula_cells': int(r['formula_cells'] or 0),
                    'created_at': r['created_at'],
                }
                for r in rows
            ]
        }

    @api.get('/api/files/{file_id}/sample')
    def get_file_sample(
        file_id: int,
        sheet: str = '',
        header_row: str = '0',
        limit: int = 10,
        user: dict = Depends(require_user),
    ):
        conn = db_conn()
        try:
            row = _owned_file(conn, file_id, user['id'])
        finally:
            conn.close()
        raw_hr = str(header_row or '0').strip().lower()
        if raw_hr == 'auto':
            hrow_arg: int | str = 'auto'
        else:
            try:
                hr_int = int(raw_hr)
            except ValueError:
                raise HTTPException(status_code=400, detail='header_row không hợp lệ.')
            hrow_arg = hr_int if hr_int >= 1 else int(row['header_row'] or 1)
        clamped_limit = max(1, min(int(limit or 10), 50))
        fpath = Path(row['stored_path'])
        heal_flag = bool(row['auto_heal'])
        try:
            try:
                snap = _inspect_uploaded(fpath, sheet, hrow_arg, auto_heal=heal_flag)
            except excel_app.HeaderValidationError:
                if fpath.suffix.lower() != '.xlsx' or hrow_arg == 'auto' or raw_hr not in ('', '0'):
                    raise
                snap = _inspect_uploaded(fpath, sheet, header_row='auto', auto_heal=heal_flag)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f'Không đọc được mẫu bảng: {exc}')
        sample_rows = [
            ['' if c is None else (c if isinstance(c, (int, float, bool, str)) else str(c)) for c in r]
            for r in snap.get('data', [])[:clamped_limit]
        ]
        return {
            'id': row['id'],
            'orig_name': row['orig_name'],
            'sheet': snap.get('sheet', ''),
            'sheets': list(snap.get('sheets', [])),
            'header_row': int(snap.get('header_row', 1) or 1),
            'row_count': len(snap.get('data', [])),
            'headers': list(snap.get('headers', [])),
            'formula_cells': _formula_cells_count(snap),
            'sample_rows': sample_rows,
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

    def _inspect_propose_sources(req: ProposeReq, user_id: int) -> tuple[str, dict, dict | None]:
        prompt = req.prompt.strip()
        if not prompt or len(prompt) > 8000:
            raise HTTPException(status_code=400, detail='Nhập yêu cầu từ 1 đến 8000 ký tự.')
        conn = db_conn()
        try:
            src_row = _owned_file(conn, req.source_file_id, user_id)
            ref_row = _owned_file(conn, req.ref_file_id, user_id) if req.ref_file_id else None
        finally:
            conn.close()
        src_hrow = req.header_row if req.header_row is not None else int(src_row['header_row'] or 1)
        ref_hrow = (req.ref_header_row if req.ref_header_row is not None else int(ref_row['header_row'] or 1)) if ref_row else 1
        try:
            src_snap = _inspect_uploaded(Path(src_row['stored_path']), req.sheet, src_hrow, auto_heal=bool(src_row['auto_heal']))
            ref_snap = _inspect_uploaded(Path(ref_row['stored_path']), req.ref_sheet, ref_hrow, auto_heal=bool(ref_row['auto_heal'])) if ref_row else None
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f'Không đọc được bảng: {exc}')
        return prompt, src_snap, ref_snap

    def _cloud_approval_token(
        user_id: int,
        source_file_id: int,
        ref_file_id: int | None,
        src_sha: str,
        ref_sha: str,
        preview: dict,
    ) -> str:
        payload = {
            'kind': 'cloud_ai_preview',
            'user_id': int(user_id),
            'source_file_id': int(source_file_id),
            'ref_file_id': int(ref_file_id) if ref_file_id else None,
            'src_sha': src_sha,
            'ref_sha': ref_sha,
            'prompt': preview.get('prompt', ''),
            'source_columns': list(preview.get('source_columns') or []),
            'reference_columns': list(preview.get('reference_columns') or []),
        }
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()

    @api.post('/api/ai/cloud-preview')
    def ai_cloud_preview(req: ProposeReq, user: dict = Depends(require_user)):
        prompt, src_snap, ref_snap = _inspect_propose_sources(req, user['id'])
        src_cols = list(src_snap['headers'])
        ref_cols = list(ref_snap['headers']) if ref_snap else []
        pv = ai_client.cloud_preview(prompt, src_cols, ref_cols, provider='smart')
        tok = _cloud_approval_token(
            user['id'],
            req.source_file_id,
            req.ref_file_id,
            str(src_snap.get('hash') or ''),
            str(ref_snap.get('hash') or '') if ref_snap else '',
            pv,
        )
        return {
            'prompt_masked': pv['prompt'],
            'source_columns': pv['source_columns'],
            'reference_columns': pv['reference_columns'],
            'providers': pv['providers'],
            'will_send': bool(pv['will_send']),
            'reason': pv['reason'],
            'cloud_approval_token': tok,
        }

    @api.post('/api/ai/propose')
    def ai_propose(req: ProposeReq, user: dict = Depends(require_user)):
        prompt, src_snap, ref_snap = _inspect_propose_sources(req, user['id'])

        mode = (req.engine_mode or 'heuristic').strip().lower()
        if mode not in ('heuristic', 'auto', 'ollama', 'cloud'):
            raise HTTPException(status_code=400, detail='engine_mode chỉ hỗ trợ heuristic, auto, ollama hoặc cloud.')

        src_cols = list(src_snap['headers'])
        ref_cols = list(ref_snap['headers']) if ref_snap else []
        clean_prompt = ai_client.PrivacyGuard.anonymize_prompt(prompt)
        clean_src, src_map = ai_client.PrivacyGuard.anonymize_columns(src_cols)
        clean_ref, ref_map = ai_client.PrivacyGuard.anonymize_columns(ref_cols)
        mapping = {**src_map, **ref_map}

        if mode == 'cloud':
            pv = ai_client.cloud_preview(prompt, src_cols, ref_cols, provider='smart')
            expected_tok = _cloud_approval_token(
                user['id'],
                req.source_file_id,
                req.ref_file_id,
                str(src_snap.get('hash') or ''),
                str(ref_snap.get('hash') or '') if ref_snap else '',
                pv,
            )
            if not req.cloud_approval_token or not secrets.compare_digest(req.cloud_approval_token, expected_tok):
                raise HTTPException(status_code=400, detail='Cần xem trước nội dung đã che PII và xác nhận trước khi gửi lên Cloud AI.')
            if not pv['will_send'] and pv['reason'] == 'no_cloud_key':
                raise HTTPException(status_code=400, detail='Chưa cấu hình API Key Cloud AI trên máy (cài trong ứng dụng Desktop hoặc biến môi trường).')
            try:
                c_plan = ai_client.request_plan(prompt, src_cols, ref_cols, provider='smart')
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f'Cloud AI lỗi: {ai_client.PrivacyGuard.sanitize_error(str(exc))}')
            safe_c_plan = ai_client.sanitize_plan(dict(c_plan), src_cols, ref_cols)
            return {'plan': safe_c_plan, 'prompt_masked': pv['prompt'], 'engine': safe_c_plan.get('engine_used') or 'cloud_smart'}

        if mode == 'ollama':
            try:
                o_plan = ai_client.request_plan(prompt, src_cols, ref_cols, provider='ollama')
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f'Ollama cục bộ chưa sẵn sàng: {exc}')
            safe_o_plan = ai_client.sanitize_plan(dict(o_plan), src_cols, ref_cols)
            return {'plan': safe_o_plan, 'prompt_masked': clean_prompt, 'engine': 'ollama_local'}

        plan = ai_client.infer_smart_plan(clean_prompt, clean_src, clean_ref)
        if plan is None and mode == 'auto':
            try:
                o_plan = ai_client.request_plan(prompt, src_cols, ref_cols, provider='ollama')
                if isinstance(o_plan, dict) and o_plan.get('action') and o_plan.get('action') != 'clarify':
                    safe_o_plan = ai_client.sanitize_plan(dict(o_plan), src_cols, ref_cols)
                    return {'plan': safe_o_plan, 'prompt_masked': clean_prompt, 'engine': 'ollama_local'}
            except Exception:
                pass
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
            src_snap = _inspect_uploaded(Path(src_row['stored_path']), req.sheet, src_hrow, auto_heal=bool(src_row['auto_heal']))
            ref_snap = _inspect_uploaded(Path(ref_row['stored_path']), req.ref_sheet, ref_hrow, auto_heal=bool(ref_row['auto_heal'])) if ref_row else None
            preview = excel_app.preview_plan(
                src_snap, ref_snap, dict(req.plan),
                output_dir=user_out_dir, _verify_cache=verify_cache,
            )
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
            raise HTTPException(status_code=400, detail='Gộp file (Merge) cần chọn ít nhất 2 file.')
        if len(req.file_ids) > excel_app.MERGE_MAX_FILES:
            raise HTTPException(status_code=400, detail=f'Tối đa {excel_app.MERGE_MAX_FILES} file trong một lần gộp.')
        conn = db_conn()
        try:
            file_rows = [_owned_file(conn, fid, user['id']) for fid in req.file_ids]
        finally:
            conn.close()
        user_out_dir = outputs_dir / str(user['id'])
        user_out_dir.mkdir(parents=True, exist_ok=True)
        sheets_map = req.sheets if isinstance(req.sheets, dict) else {}
        specs = [
            {
                'path': Path(r['stored_path']),
                'sheet': str(sheets_map.get(str(r['id']), '') or ''),
                'header_row': int(r['header_row'] or 1),
                'auto_heal': bool(r['auto_heal']),
                'source_label': r['orig_name'],
            }
            for r in file_rows
        ]
        try:
            preview = excel_app.preview_merge(
                None, output_dir=user_out_dir, allow_xlsx=True, input_specs=specs,
                include_source_col=bool(req.include_source_col), allow_com=False,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        masked_prompt = ai_client.PrivacyGuard.anonymize_prompt(
            req.prompt.strip() or f'Gộp {len(file_rows)} file'
        )
        stored_meta = {
            'action': 'merge', 'file_ids': list(req.file_ids), 'manifest': preview['manifest'],
            'include_source_col': bool(req.include_source_col),
        }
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
            raise HTTPException(status_code=400, detail='Batch hiện chỉ hỗ trợ verify, scan, summary, clean, filter hoặc lookup.')
        if len(req.file_ids) < 2:
            raise HTTPException(status_code=400, detail='Chạy hàng loạt (Batch) cần chọn ít nhất 2 file.')
        if len(req.file_ids) > BATCH_MAX_FILES:
            raise HTTPException(status_code=400, detail=f'Tối đa {BATCH_MAX_FILES} file trong một đợt batch.')
        needs_ref = act in ('verify', 'lookup')
        if needs_ref and not req.ref_file_id:
            raise HTTPException(status_code=400, detail=f'Batch {act} cần chọn file đối chiếu.')
        conn = db_conn()
        try:
            file_rows = [_owned_file(conn, fid, user['id']) for fid in req.file_ids]
            ref_row = _owned_file(conn, req.ref_file_id, user['id']) if (needs_ref and req.ref_file_id) else None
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
            # Validate reference file is readable upfront for batch verify/lookup.
            if ref_row:
                _inspect_uploaded(Path(ref_row['stored_path']), req.ref_sheet, ref_hrow, auto_heal=bool(ref_row['auto_heal']))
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
            'ref_file_id': req.ref_file_id if needs_ref else None,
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
                    req.file_ids[0], req.ref_file_id if needs_ref else None,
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
                elif run_row['action'].startswith('batch_') and run_row['action'][6:] in BATCH_ACTIONS:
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
                    include_source_col=bool(merge_meta.get('include_source_col', False)),
                    allow_com=False,
                )
            elif run_row['action'] == 'dedupe_remove':
                meta = json.loads(run_row['plan_json'])
                report = excel_app.execute_dedupe_remove(
                    Path(src_row['stored_path']), meta, submitted_token, output_dir=user_out_dir, allow_com=False,
                )
            elif run_row['action'].startswith('batch_') and run_row['action'][6:] in BATCH_ACTIONS:
                act = batch_meta['batch_action']
                for frow, expected_h in zip(batch_file_rows, batch_meta.get('file_hashes', [])):
                    if excel_app.file_hash(Path(frow['stored_path'])) != expected_h:
                        raise ValueError(f"File '{frow['orig_name']}' đã thay đổi sau khi xem trước batch.")
                ref_snap = None
                if ref_row:
                    if excel_app.file_hash(Path(ref_row['stored_path'])) != batch_meta.get('ref_hash', ''):
                        raise ValueError('File đối chiếu đã thay đổi sau khi xem trước batch.')
                    ref_snap = _inspect_uploaded(Path(ref_row['stored_path']), batch_meta.get('ref_sheet', ''), batch_meta.get('ref_header_row', 1), auto_heal=bool(ref_row['auto_heal']))
                b_tok = secrets.token_hex(4)
                b_name = f'{time.strftime("%Y%m%d-%H%M%S")}_batch_{act}_{b_tok}'
                tmp_dir_b = user_out_dir / f'{b_name}.tmp-{b_tok}'
                final_dir_b = user_out_dir / b_name
                vcache = {} if act == 'verify' else None
                per_file = []
                succeeded = 0
                failed = 0
                timed_out = False

                def _check_batch_claim():
                    if not _is_claim_active(req.run_id, user['id'], claim_token):
                        raise _StaleClaimError()

                try:
                    tmp_dir_b.mkdir(parents=True, exist_ok=False)
                    batch_started = _monotonic()
                    for idx_b, frow in enumerate(batch_file_rows, 1):
                        _check_batch_claim()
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
                            snap = _inspect_uploaded(Path(frow['stored_path']), batch_meta.get('sheet', ''), frow_hrow, auto_heal=bool(frow['auto_heal']))
                            sub_plan = dict(batch_meta['plan'], action=act)
                            sub_pv = excel_app.preview_plan(snap, ref_snap, sub_plan, output_dir=tmp_dir_b, _verify_cache=vcache)
                            if act in HEADLESS_WORKBOOK_ACTIONS:
                                sub_rep = _execute_workbook_headless(
                                    snap, ref_snap, sub_plan,
                                    output_dir=tmp_dir_b, approval_token=sub_pv['approval_token'],
                                    check_claim=_check_batch_claim,
                                )
                            else:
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
                src_snap = _inspect_uploaded(Path(src_row['stored_path']), sheet, header_row, auto_heal=bool(src_row['auto_heal']))
                ref_snap = _inspect_uploaded(Path(ref_row['stored_path']), ref_sheet, ref_header_row, auto_heal=bool(ref_row['auto_heal'])) if ref_row else None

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
                        _verify_cache=verify_cache,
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

    def _enrich_dedupe_group_previews(
        src_path: Path, raw_plan: dict, groups: list, header_row: int, auto_heal: bool,
    ) -> None:
        """Attach bounded per-row summaries to dedupe groups in memory for F6b UI choices."""
        try:
            if not src_path.is_file():
                return
            snap = _inspect_uploaded(
                src_path,
                str(raw_plan.get('sheet') or ''),
                int(raw_plan.get('header_row') or header_row or 1),
                auto_heal=bool(auto_heal),
            )
        except Exception:
            return
        headers = list(snap.get('headers') or [])
        data = snap.get('data') or []
        snap_hrow = int(snap.get('header_row') or 1)
        if not headers or not data:
            return
        base_cols: list[str] = []
        if raw_plan.get('key'):
            base_cols.append(str(raw_plan.get('key')))
        sel_cols = excel_app._parse_selected_columns(raw_plan.get('selected_columns'), headers)
        for g in groups[:200]:
            if not isinstance(g, dict):
                continue
            cand_cols: list[str] = []
            for col in base_cols + list(g.get('conflicting_columns') or []) + sel_cols + headers:
                if col in headers and col not in cand_cols:
                    cand_cols.append(col)
                if len(cand_cols) >= 3:
                    break
            col_idxs = [headers.index(c) for c in cand_cols]
            previews: dict[str, str] = {}
            for rn in (g.get('rows') or [])[:25]:
                try:
                    idx = int(rn) - snap_hrow - 1
                except (TypeError, ValueError):
                    continue
                if 0 <= idx < len(data):
                    row_vals = data[idx]
                    parts: list[str] = []
                    for cidx in col_idxs:
                        val = row_vals[cidx] if cidx < len(row_vals) else None
                        txt = ' '.join(str(val).split()) if val is not None else ''
                        if txt:
                            parts.append(txt[:40] + ('…' if len(txt) > 40 else ''))
                    summary = ' · '.join(parts)
                    if len(summary) > 100:
                        summary = summary[:99] + '…'
                    previews[str(int(rn))] = summary
            g['row_previews'] = previews

    @api.get('/api/runs/{run_id}')
    def get_run_detail(run_id: int, user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            row = conn.execute(
                'SELECT r.id, r.action, r.prompt_masked, r.source_file_id, r.ref_file_id, r.plan_json, '
                'r.approval_token, r.status, r.stats_json, r.output_path, r.error, r.created_at, '
                'f.stored_path AS source_stored_path, f.header_row AS source_header_row, f.auto_heal AS source_auto_heal '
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
        output_preview: list[list[str]] = []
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
                if row['status'] == 'completed' and target.exists():
                    try:
                        output_preview = _extract_output_preview_rows(target, report_detail, max_rows=30, max_cols=12)
                    except Exception:
                        output_preview = []
        if (
            row['action'] == 'dedupe'
            and row['status'] == 'completed'
            and isinstance(report_detail, dict)
            and isinstance(report_detail.get('groups'), list)
            and row['source_stored_path']
        ):
            _enrich_dedupe_group_previews(
                Path(row['source_stored_path']),
                raw_plan,
                report_detail['groups'],
                int(row['source_header_row'] or 1),
                bool(row['source_auto_heal']),
            )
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
            'output_preview': output_preview,
        }
        if row['status'] in ('previewed', 'failed'):
            detail['approval_token'] = row['approval_token']
        return detail

    @api.post('/api/runs/{run_id}/promote-to-file')
    async def promote_run_output(run_id: int, user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            row = conn.execute(
                'SELECT action, status, output_path FROM run_history WHERE id = ? AND user_id = ?',
                (run_id, user['id']),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            raise HTTPException(status_code=404, detail='Không tìm thấy phiên chạy thuộc tài khoản hiện tại.')
        if row['status'] != 'completed' or not row['output_path']:
            raise HTTPException(status_code=400, detail='Chỉ có thể dùng kết quả của phiên đã hoàn tất.')
        user_out_root = (outputs_dir / str(user['id'])).resolve()
        target = Path(row['output_path']).resolve()
        if user_out_root not in target.parents:
            raise HTTPException(status_code=403, detail='Đường dẫn không hợp lệ.')
        if not target.exists():
            raise HTTPException(status_code=404, detail='File kết quả không còn trên đĩa.')
        if target.is_dir():
            raise HTTPException(status_code=400, detail='Kết quả dạng thư mục ZIP không thể đưa trực tiếp làm tệp nguồn.')
        ext = target.suffix.lower()
        if ext not in ALLOWED_EXTS:
            raise HTTPException(status_code=400, detail=f'Định dạng kết quả {ext or "(trống)"} không thể làm tệp nguồn.')
        size_b = target.stat().st_size
        if size_b == 0:
            raise HTTPException(status_code=400, detail='File kết quả đang rỗng.')
        if size_b > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail='File kết quả vượt quá giới hạn 25 MB.')

        result_sheet = ''
        if ext == '.xlsx':
            rep_file = target.with_suffix('.json')
            if rep_file.is_file():
                try:
                    result_sheet = str(json.loads(rep_file.read_text(encoding='utf-8')).get('result_sheet') or '')
                except Exception:
                    result_sheet = ''
        orig_name = target.name
        safe_stem = re.sub(r'[^A-Za-z0-9_.-]+', '_', target.stem).strip('._') or 'output'
        user_up_dir = uploads_dir / str(user['id'])
        user_up_dir.mkdir(parents=True, exist_ok=True)
        dest = user_up_dir / f'{int(time.time())}_{secrets.token_hex(4)}_{safe_stem}{ext}'

        def _copy_and_inspect() -> tuple[dict, str]:
            shutil.copy2(target, dest)
            try:
                try:
                    s = _inspect_uploaded(dest, sheet=result_sheet)
                except excel_app.HeaderValidationError:
                    if ext != '.xlsx':
                        raise
                    try:
                        s = _inspect_uploaded(dest, sheet=result_sheet, header_row='auto')
                    except excel_app.HeaderValidationError:
                        s = _inspect_uploaded(dest, sheet=result_sheet, header_row='auto', auto_heal=True)
            except Exception:
                dest.unlink(missing_ok=True)
                raise
            return s, excel_app.file_hash(dest)

        try:
            snap, file_sha = await run_in_threadpool(_copy_and_inspect)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f'Không thể nạp kết quả làm tệp nguồn: {exc}')
        registered = _register_uploaded_file(user['id'], orig_name, dest, file_sha, snap)
        registered['promoted_from_run_id'] = run_id
        registered['default_sheet'] = snap.get('sheet', '')
        return registered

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
            tmp_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_zip_str = tempfile.mkstemp(prefix='dlzip-', suffix='.zip', dir=str(tmp_dir))
            os.close(fd)
            tmp_zip = Path(tmp_zip_str)
            try:
                with zipfile.ZipFile(tmp_zip, 'w', zipfile.ZIP_DEFLATED) as zf:
                    for p in sorted(target.rglob('*')):
                        if not p.is_file():
                            continue
                        arcname = p.relative_to(target).as_posix()
                        if p.suffix.lower() == '.csv' and row['action'] in ('split', 'batch_verify', 'batch_scan'):
                            data = p.read_bytes()
                            if row['action'] == 'split':
                                data = excel_app.sanitize_split_csv_bytes(data)
                            else:
                                data = _sanitize_report_csv_bytes(data, action=row['action'][6:])
                            zf.writestr(arcname, data)
                        else:
                            zf.write(p, arcname=arcname)
            except BaseException:
                tmp_zip.unlink(missing_ok=True)
                raise
            safe_zip = re.sub(r'["\r\n]', '', target.name)
            return FileResponse(
                tmp_zip,
                media_type='application/zip',
                headers={'Content-Disposition': f'attachment; filename="{safe_zip}.zip"'},
                background=BackgroundTask(_unlink_quiet, tmp_zip),
            )
        if target.suffix.lower() == '.csv' and (
            row['action'] in excel_app._REPORT_CSV_SCHEMAS or row['action'] in ('merge', 'dedupe_remove')
        ):
            if format.strip().lower() == 'xlsx':
                safe_xlsx = re.sub(r'["\r\n]', '', target.stem + '.xlsx')
                try:
                    xlsx_bytes = _csv_to_safe_xlsx_bytes(
                        target.read_bytes(), sheet_title=row['action'],
                        preserve_dialect=(row['action'] in ('merge', 'dedupe_remove')),
                    )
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

    _ALLOWED_TPL_ACTIONS = ('lookup', 'summary', 'clean', 'filter', 'verify', 'scan', 'split', 'dedupe')

    @api.get('/api/templates/export')
    def export_templates(user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            rows = conn.execute(
                'SELECT name, plan_json FROM plan_templates WHERE user_id = ? ORDER BY name ASC',
                (user['id'],),
            ).fetchall()
        finally:
            conn.close()
        items = []
        for r in rows:
            raw_plan = json.loads(r['plan_json'])
            safe_plan = {k: v for k, v in raw_plan.items() if k in excel_app._TEMPLATE_FIELDS}
            items.append({'name': r['name'], 'plan': safe_plan})
        return {'version': 1, 'exported_at': _now_iso(), 'templates': items}

    @api.post('/api/templates/import')
    def import_templates(req: TemplatesImportReq, user: dict = Depends(require_user)):
        if not req.templates or len(req.templates) > 100:
            raise HTTPException(status_code=400, detail='Số lượng template nhập phải từ 1 đến 100.')
        validated: list[tuple[str, str]] = []
        for item in req.templates:
            name = item.name.strip()
            if not name or len(name) > 80:
                raise HTTPException(status_code=400, detail='Mỗi template phải có tên dài 1-80 ký tự.')
            if not isinstance(item.plan, dict):
                raise HTTPException(status_code=400, detail=f'Kế hoạch của template "{name}" không hợp lệ.')
            safe_plan = {k: v for k, v in item.plan.items() if k in excel_app._TEMPLATE_FIELDS}
            if safe_plan.get('action') not in _ALLOWED_TPL_ACTIONS:
                raise HTTPException(status_code=400, detail=f'Action của template "{name}" không hợp lệ.')
            validated.append((name, json.dumps(safe_plan, ensure_ascii=False)))
        now = _now_iso()
        conn = db_conn(isolation_level=None)
        try:
            conn.execute('BEGIN IMMEDIATE')
            try:
                for name, plan_json in validated:
                    conn.execute(
                        """
                        INSERT INTO plan_templates (user_id, name, plan_json, created_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(user_id, name) DO UPDATE SET plan_json = excluded.plan_json, created_at = excluded.created_at
                        """,
                        (user['id'], name, plan_json, now),
                    )
                conn.execute('COMMIT')
            except BaseException:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise
        finally:
            conn.close()
        return {'imported': len(validated)}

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


_WEB_UI_PATH = ROOT / 'web_ui.html'


def _load_web_ui_html() -> str:
    return _WEB_UI_PATH.read_text(encoding='utf-8')


_WEB_UI_HTML = _load_web_ui_html()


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
