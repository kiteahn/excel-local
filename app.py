"""Excel Local Lazy: fixed operations, independent checks, native Excel, dual-engine AI (OpenAI & Ollama).

Python standard library only. Run `python app.py` or use start.cmd.
"""
from __future__ import annotations

import sys
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass
if sys.stderr and hasattr(sys.stderr, 'reconfigure'):
    try: sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except (AttributeError, OSError, ValueError): pass

import argparse
import collections
import csv
import datetime
import hashlib
import io
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
import uuid
import xml.etree.ElementTree as ET
import zipfile
from decimal import Decimal, InvalidOperation

import ai_client

ROOT = Path(__file__).resolve().parent
WORK = ROOT / '.work'
OUTPUT = ROOT / 'output'
NS = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
SAFE_FUNCTIONS = set('SUM SUMIF SUMIFS COUNT COUNTA COUNTBLANK COUNTIF COUNTIFS AVERAGE AVERAGEIF AVERAGEIFS MIN MAX IF IFS IFNA IFERROR AND OR NOT TRUE FALSE VLOOKUP HLOOKUP LOOKUP XLOOKUP INDEX MATCH XMATCH FILTER SORT SORTBY UNIQUE LET ROW ROWS COLUMN COLUMNS ROUND ROUNDUP ROUNDDOWN ABS INT MOD SUMPRODUCT SUBTOTAL AGGREGATE TRIM CLEAN LOWER UPPER PROPER LEN LEFT RIGHT MID SUBSTITUTE REPLACE TEXT VALUE NUMBERVALUE EXACT CONCAT CONCATENATE TEXTJOIN FIND SEARCH DATE DAY MONTH YEAR TODAY NOW DATEDIF EOMONTH ISBLANK ISNUMBER ISTEXT ISERROR ISNA CHOOSE OFFSET INDIRECT TRANSPOSE SEQUENCE'.split())
SAFE_FUNCTIONS.discard('INDIRECT')
SAFE_FUNCTIONS.add('NA')
BUILTIN_FORMATS = {0:'General', 1:'0', 2:'0.00', 9:'0%', 10:'0.00%', 14:'mm-dd-yy', 15:'d-mmm-yy', 16:'d-mmm', 17:'mmm-yy', 20:'h:mm', 21:'h:mm:ss', 22:'m/d/yy h:mm', 49:'@'}


def cleanup_stale_work_dirs(max_age_seconds=3600):
    """Clean up stale temporary directories in .work older than max_age_seconds.
    Guarantees no lingering sensitive data in temporary directories.
    """
    if not WORK.exists():
        return
    now = time.time()
    for item in WORK.iterdir():
        if item.is_dir() and item.name.startswith(('inspect-', 'run-', 'cleanup-', 'detect')):
            try:
                mtime = item.stat().st_mtime
                if now - mtime > max_age_seconds:
                    shutil.rmtree(item, ignore_errors=True)
            except OSError:
                pass


def file_hash(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def publish_file(source, target):
    """Publish a complete file atomically on Windows; never replace an output."""
    source, target = Path(source), Path(target)
    pending = target.with_name(target.name + '.partial-' + uuid.uuid4().hex[:8])
    try:
        with pending.open('xb') as out, source.open('rb') as incoming:
            shutil.copyfileobj(incoming, out)
            out.flush()
            os.fsync(out.fileno())
        if target.exists():
            raise FileExistsError('Tệp đầu ra đã tồn tại.')
        os.rename(pending, target)
    finally:
        pending.unlink(missing_ok=True)


def column_name(index):
    name = ''
    while index:
        index, rem = divmod(index - 1, 26)
        name = chr(65 + rem) + name
    return name


def formula_preflight(formula, lenient=False):
    without_text = re.sub(r'"(?:[^"]|"")*"', '', formula)
    if not lenient and any(token in without_text for token in ('[', ']', '|', '\\')):
        raise ValueError('V1 không nhận tham chiếu workbook ngoài, DDE hoặc tham chiếu bảng có ngoặc vuông.')
    if lenient:
        if any(token in without_text for token in ('|', '\\')):
            raise ValueError('Công thức chứa ký tự không an toàn.')
        return
    masked = re.sub(r'"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\'', '', formula)
    names = re.findall(r'([A-Za-z_][A-Za-z0-9_.]*)\s*\(', masked)
    unsupported = {name.upper().removeprefix('_XLFN.').removeprefix('_XLWS.') for name in names} - SAFE_FUNCTIONS
    if unsupported:
        raise ValueError('Công thức chưa được hỗ trợ an toàn: ' + ', '.join(sorted(unsupported)))


def read_xml(archive, name):
    data = archive.read(name)
    markup = data.replace(b'\x00', b'').upper()
    if b'<!DOCTYPE' in markup or b'<!ENTITY' in markup:
        raise ValueError('XML có DTD/entity; không hỗ trợ.')
    return ET.fromstring(data)


def preflight(path, lenient=False):
    path = Path(path).resolve(strict=True)
    if path.suffix.lower() not in ('.xlsx', '.csv', '.xls'):
        raise ValueError('V1 chỉ nhận XLSX, CSV hoặc XLS; không nhận XLSM/XLSB.')
    if path.stat().st_size > 80 * 1024 * 1024:
        raise ValueError('File vượt giới hạn 80 MB của v1.')
    if path.suffix.lower() == '.csv':
        return {'sheets': {'CSV': {}}}
    if path.suffix.lower() == '.xls':
        return {'sheets': {}}
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > 10000 or sum(e.file_size for e in entries) > 256 * 1024 * 1024:
            raise ValueError('XLSX vượt giới hạn giải nén 256 MB / 10000 thành phần.')
        names = {e.filename for e in entries}
        if len(names) != len(entries):
            raise ValueError('XLSX có thành phần ZIP trùng tên.')
        for entry in entries:
            name = entry.filename.lower()
            if name.startswith('/') or '..' in name.split('/') or '\\' in name:
                raise ValueError('Đường dẫn ZIP không hợp lệ.')
            if entry.file_size > max(1024 * 1024, entry.compress_size * 1000):
                raise ValueError('Tỷ lệ nén XLSX vượt giới hạn.')
            if name.endswith('.xml'):
                raw_xml = archive.read(entry.filename)
                markup = raw_xml.replace(b'\x00', b'').upper()
                if b'<!DOCTYPE' in markup or b'<!ENTITY' in markup:
                    raise ValueError('Thành phần XML có DTD/entity; không hỗ trợ.')
            forbidden = ('vbaproject', 'embeddings/', 'activex/', 'connections.xml', 'querytables/', 'customui/') if lenient else ('vbaproject', 'externallinks/', 'embeddings/', 'activex/', 'connections.xml', 'querytables/', 'customui/')
            if any(token in name for token in forbidden):
                raise ValueError('File có macro, liên kết, kết nối hoặc đối tượng nhúng; v1 từ chối mở.')
            if name.endswith('.rels'):
                relationships = read_xml(archive, entry.filename)
                for relationship in relationships:
                    if relationship.get('TargetMode', '').lower() == 'external':
                        rel_type = relationship.get('Type', '')
                        if not rel_type.endswith('/hyperlink'):
                            if not (lenient and 'externallink' in rel_type.lower()):
                                raise ValueError('File có quan hệ bên ngoài (kể cả hyperlink); v1 từ chối mở.')
        types = ET.tostring(read_xml(archive, '[Content_Types].xml'), encoding='unicode').lower()
        if any(token in types for token in ('macroenabled', 'macrosheet', 'dialogsheet', 'vba', 'oleobject', 'activex')):
            raise ValueError('File giả đuôi XLSX chứa macro.')
        workbook = read_xml(archive, 'xl/workbook.xml')
        for defined in workbook.findall('s:definedNames/s:definedName', NS):
            if not defined.get('name', '').startswith('_xlnm.'):
                formula_preflight(defined.text or '', lenient=lenient)
        relationships = read_xml(archive, 'xl/_rels/workbook.xml.rels')
        for relationship in relationships:
            if relationship.get('Type', '').endswith(('/macrosheet', '/intlMacrosheet', '/dialogsheet')):
                raise ValueError('Workbook chứa sheet macro Excel 4.0 hoặc dialog sheet; không hỗ trợ.')
        targets = {r.get('Id'): r.get('Target') for r in relationships}
        style_codes = ['General']
        if 'xl/styles.xml' in names:
            styles = read_xml(archive, 'xl/styles.xml')
            custom = {int(e.get('numFmtId')): e.get('formatCode') for e in styles.findall('s:numFmts/s:numFmt', NS)}
            style_codes = [custom.get(int(e.get('numFmtId', 0)), BUILTIN_FORMATS.get(int(e.get('numFmtId', 0)), 'General')) for e in styles.findall('s:cellXfs/s:xf', NS)]
        sheets = {}
        for sheet in workbook.findall('s:sheets/s:sheet', NS):
            relation = sheet.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
            target = targets[relation]
            target = target.lstrip('/') if target.startswith('/') else 'xl/' + target
            xml = read_xml(archive, target)
            formats = {}
            formula_cells = 0
            for cell in xml.findall('.//s:sheetData/s:row/s:c', NS):
                formula = cell.find('s:f', NS)
                if formula is not None:
                    formula_cells += 1
                    formula_preflight(formula.text or '', lenient=lenient)
                    if formula.get('t') in ('dataTable',):
                        raise ValueError('V1 chưa hỗ trợ công thức data table.')
                style = int(cell.get('s', 0))
                if style < len(style_codes) and style_codes[style] != 'General':
                    formats[cell.get('r')] = style_codes[style]
            sheets[sheet.get('name')] = {'formats': formats, 'formula_cells': formula_cells}
        return {'sheets': sheets}


def terminate_active_bridges():
    try:
        subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
            'Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*excel_bridge.ps1*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        for p in WORK.glob('*/excel-process.json'):
            try:
                rec = json.loads(p.read_text(encoding='utf-8-sig'))
                if rec.get('owned') and rec.get('pid'):
                    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', f'Stop-Process -Id {int(rec["pid"])} -Force -ErrorAction SilentlyContinue'],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=5)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
    except OSError:
        pass


def load_xlsx_fast(path, sheet_name=''):
    try:
        import openpyxl
    except ImportError:
        return None
    try:
        wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
    except (Exception, MemoryError):
        return None
    try:
        names = list(wb.sheetnames)
        if not names:
            return None
        target_name = sheet_name if sheet_name and sheet_name in names else names[0]
        sheet = wb[target_name]
        rows = []
        max_w = 0
        pending_empty = 0
        # Bound memory on malformed/over-formatted sheets while staying above V1 limits (20001x60 / 400k cells).
        max_rows, max_cols, max_cells, max_trailing_empty = 25000, 128, 500000, 2000
        for r in sheet.iter_rows(values_only=True):
            end = len(r)
            while end > 0 and r[end - 1] is None:
                end -= 1
            if end == 0:
                pending_empty += 1
                if pending_empty > max_trailing_empty:
                    break
                continue
            if end > max_cols or len(rows) + pending_empty >= max_rows:
                return None
            if pending_empty:
                rows.extend([[] for _ in range(pending_empty)])
                pending_empty = 0
            row_list = list(r[:end])
            for c_idx in range(end):
                val = row_list[c_idx]
                if isinstance(val, (datetime.date, datetime.datetime)):
                    row_list[c_idx] = val.strftime('%Y-%m-%d %H:%M:%S') if isinstance(val, datetime.datetime) and (val.hour or val.minute or val.second) else val.strftime('%Y-%m-%d')
            if end > max_w:
                max_w = end
            if (len(rows) + 1) * max_w > max_cells:
                return None
            rows.append(row_list)
        for i in range(len(rows)):
            if len(rows[i]) < max_w:
                rows[i] = rows[i] + [None] * (max_w - len(rows[i]))
        return {
            'ok': True,
            'sheets': names,
            'sheet': target_name,
            'rows': rows,
            'excel_version': '16.0'
        }
    except (Exception, MemoryError):
        return None
    finally:
        try:
            wb.close()
        except Exception:
            pass


def _bridge_cleanup(command, options):
    try:
        cleanup = subprocess.run(command + ['-CleanupOnly'], timeout=20, **options)
        return cleanup.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def bridge(job, directory, timeout=240, attempts=2):
    """Run one bridge job; retry only failures that can be transient.

    A timeout is retried once, and only after the owned Excel process was
    cleaned up. A missing result file is retried because the bridge may have
    died before writing it. A real Excel error (ok=false / non-zero exit) is
    never retried; it must surface to the user unchanged.
    """
    directory = Path(directory)
    request = directory / 'job.json'
    result = directory / 'result.json'
    internal_timeout = max(5, int(timeout) - 10) if int(timeout) > 15 else max(1, int(timeout))
    job = dict(job, result_file=str(result), timeout_seconds=internal_timeout)
    request.write_text(json.dumps(job, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    env = dict(os.environ, TEMP=str(directory), TMP=str(directory))
    command = ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(ROOT / 'excel_bridge.ps1'), '-JobFile', str(request)]
    options = dict(env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    for attempt in range(1, attempts + 1):
        result.unlink(missing_ok=True)
        try:
            completed = subprocess.run(command, timeout=timeout, **options)
        except subprocess.TimeoutExpired as exc:
            print(f'[bridge] attempt {attempt}/{attempts} TIMED OUT after {timeout}s (op={job.get("operation")})', file=sys.stderr, flush=True)
            cleaned = _bridge_cleanup(command, options)
            if cleaned and attempt < attempts:
                time.sleep(min(2, attempt))
                continue
            message = 'Excel quá thời gian; đã yêu cầu dọn đúng tiến trình của tác vụ.' if cleaned else 'Excel quá thời gian; dọn tiến trình chưa thành công. Kiểm tra .work.'
            if attempts > 1:
                message += f' Đã thử tối đa {attempts} lần.'
            raise RuntimeError(message) from exc
        if not result.exists():
            print(f'[bridge] attempt {attempt}/{attempts} produced NO result file (op={job.get("operation")})', file=sys.stderr, flush=True)
            _bridge_cleanup(command, options)
            if attempt < attempts:
                time.sleep(min(2, attempt))
                continue
            raise RuntimeError('Không nhận được kết quả từ Excel. Kiểm tra Excel desktop và quyền chạy PowerShell.')
        response = json.loads(result.read_text(encoding='utf-8-sig'))
        if completed.returncode or not response.get('ok'):
            if response.get('retryable') and attempt < attempts:
                print(f'[bridge] attempt {attempt}/{attempts} retryable COM error: {response.get("error", "")}', file=sys.stderr, flush=True)
                cleaned = _bridge_cleanup(command, options)
                if cleaned:
                    time.sleep(min(2, attempt))
                    continue
            raise RuntimeError('Excel: ' + response.get('error', 'Thao tác thất bại'))
        return response


def _dialect_dict(dialect):
    """Serialisable snapshot of a csv dialect (F1: dialect propagation).

    inspect_file stores this on CSV snapshots so the Rust sidecar can be
    given the exact dialect that produced the user's preview instead of
    guessing quote axes on its own."""
    return {
        'delimiter': dialect.delimiter,
        'quotechar': dialect.quotechar,
        'quoting': int(dialect.quoting),
        'doublequote': bool(dialect.doublequote),
        'skipinitialspace': bool(dialect.skipinitialspace),
        'escapechar': dialect.escapechar or None,
    }


def load_csv(path, strict_ragged=True):
    rows, _dialect = _load_csv_full(path, strict_ragged=strict_ragged)
    return rows


def _decode_csv_text(raw):
    for enc in ('utf-8-sig', 'utf-16', 'utf-8', 'cp1258', 'cp1252', 'latin1'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def _sniff_csv_dialect(text):
    # Sniffer is sensitive to CRLF inside the sample: with comma-heavy cell
    # content (Vietnamese decimal commas) it can fail outright on valid
    # semicolon files exported by Excel on Windows, and the comma fallback
    # then rejects them as ragged. Normalise line endings in the SAMPLE
    # only; the parser below still reads the original text untouched.
    sniff_sample = text[:8192].replace('\r\n', '\n').replace('\r', '\n')
    truncated = len(text) > 8192
    probe = sniff_sample.rsplit('\n', 1)[0] if (truncated and '\n' in sniff_sample) else sniff_sample

    def _valid_width(dlct):
        rows = []
        try:
            for row in csv.reader(io.StringIO(probe, newline=''), dlct, strict=True):
                rows.append(row)
                if len(rows) >= 50:
                    break
        except csv.Error as exc:
            # Slicing at 8192 chars can cut inside a quoted multiline record at EOF;
            # keep complete rows already parsed before the truncated tail.
            if not (truncated and len(rows) >= 2 and 'unexpected end of data' in str(exc).lower()):
                return 0
        if not rows:
            return 0
        w = len(rows[0])
        return w if (w >= 2 and all(len(r) == w for r in rows)) else 0

    try:
        sniffed = csv.Sniffer().sniff(sniff_sample, delimiters=',;\t')
    except csv.Error:
        sniffed = None
    if sniffed is not None and _valid_width(sniffed) >= 2:
        return sniffed

    # Sniffer can either raise csv.Error or mis-detect ',' from quoted text like
    # "=HYPERLINK(""http://x"",""click"")" inside a ';' CSV; probe candidates safely.
    best_delim, best_width = None, 1
    for cand in (',', ';', '\t'):
        cand_dlct = csv.excel if cand == ',' else type('_SniffedExcel', (csv.excel,), {'delimiter': cand})
        w = _valid_width(cand_dlct)
        if w > best_width:
            best_delim, best_width = cand, w
    if best_delim is not None:
        return csv.excel if best_delim == ',' else type('_SniffedExcel', (csv.excel,), {'delimiter': best_delim})
    return sniffed if sniffed is not None else csv.excel


def _dialect_for(path):
    """The dialect load_csv would use for this file (decode + sniff only).

    inspect_file calls this alongside load_csv so the public load_csv
    stays the single patchable loading seam (test_safety_limits L-06
    relies on patching it); both run inside inspect's before/after hash
    check, so a file changing mid-read is still caught."""
    text = _decode_csv_text(Path(path).read_bytes())
    if text is None:
        return None
    return _dialect_dict(_sniff_csv_dialect(text))


def _load_csv_full(path, strict_ragged=True):
    raw = Path(path).read_bytes()
    text = _decode_csv_text(raw)
    if text is None:
        raise ValueError('CSV phải là UTF-8 hoặc UTF-16 có BOM; hãy chuyển encoding rõ ràng.')
    dialect = _sniff_csv_dialect(text)
    rows = []
    width = None
    try:
        for row in csv.reader(io.StringIO(text, newline=''), dialect, strict=True):
            if not strict_ragged and not any(c.strip() for c in row if isinstance(c, str)):
                continue
            if width is None:
                width = len(row)
            if strict_ragged:
                if len(row) != width:
                    raise ValueError('Các dòng CSV có số cột khác nhau; cần sửa cấu trúc trước.')
            else:
                # Lenient: never truncate a longer row (that silently drops
                # data). Track the widest row and pad shorter rows at the end,
                # so banner lines above the real header survive intact.
                width = max(width, len(row))
            if not width or width > 60 or (len(rows) + 1) * width > 400000 or len(rows) >= 20001:
                raise ValueError('CSV vượt giới hạn 20000 dòng dữ liệu / 60 cột / 400000 ô.')
            if any(len(value) > 32767 or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', value) for value in row):
                raise ValueError('CSV có ô dài quá 32767 ký tự hoặc ký tự điều khiển không hợp lệ trong Excel.')
            rows.append(row)
    except csv.Error as exc:
        raise ValueError('CSV có ô quá lớn hoặc dấu nháy/cấu trúc không hợp lệ.') from exc
    if not rows:
        raise ValueError('CSV rỗng.')
    if not strict_ragged:
        width = max(len(row) for row in rows)
        rows = [row + [''] * (width - len(row)) for row in rows]
    return rows, _dialect_dict(dialect)


class HeaderValidationError(ValueError):
    def __init__(self, message, snapshot):
        super().__init__(message)
        self.snapshot = snapshot


def detect_header_row(rows, max_search=25):
    """Auto-detect the most likely header row among the top rows of a spreadsheet,
    specifically tailored for Vietnamese administrative & university documents with banners.
    """
    best_row = 1
    best_score = -999999
    limit = min(max_search, len(rows))

    BANNER_PHRASES = (
        'cộng hòa', 'độc lập', 'tự do', 'hạnh phúc', 'quốc hiệu', 'tiêu ngữ',
        'bộ giáo dục', 'sở giáo dục', 'ubnd', 'ủy ban nhân dân',
        'trường đại học', 'học viện', 'viện nghiên cứu', 'khoa công nghệ',
        'danh sách sinh viên', 'danh sách ban cán sự', 'danh sách lớp', 'danh sách học sinh',
        'bảng tổng hợp', 'bảng kê', 'báo cáo', 'công văn', 'thông báo',
        'ngày ... tháng', 'ngày   tháng'
    )

    HEADER_KEYWORDS = (
        'stt', 'số tt', 'tt', 'no', 'mã', 'mssv', 'mã sv', 'mã sinh viên', 'mã học sinh', 'mã hs',
        'họ và tên', 'họ tên', 'tên', 'họ', 'chức vụ', 'chức danh', 'vai trò', 'nhiệm vụ', 'vị trí',
        'lớp', 'lớp sinh hoạt', 'khoa', 'ngành', 'phòng', 'ban', 'đơn vị',
        'ngày sinh', 'năm sinh', 'nơi sinh', 'quê quán', 'địa chỉ', 'giới tính',
        'sđt', 'số điện thoại', 'điện thoại', 'email', 'cccd', 'cmnd',
        'điểm', 'điểm rèn luyện', 'học lực', 'kết quả', 'xếp loại',
        'số tiền', 'tiền', 'học phí', 'lương', 'thành tiền', 'số lượng', 'đơn giá',
        'trạng thái', 'tình trạng', 'ghi chú', 'kỳ học', 'học kỳ'
    )

    for r in range(limit):
        row = rows[r]
        if not row:
            continue
        cells = [str(c).strip() for c in row if c is not None and str(c).strip() != '']
        if len(cells) < 2:
            continue

        row_text_low = ' '.join(cells).lower()

        # Banner row penalty: skip banner rows
        banner_hits = sum(1 for b in BANNER_PHRASES if b in row_text_low)
        if banner_hits > 0:
            continue

        kw_hits = 0
        for cell_low in [c.lower() for c in cells]:
            if any(cell_low == kw or cell_low.startswith(kw + ' ') or cell_low.endswith(' ' + kw) or f' {kw} ' in f' {cell_low} ' for kw in HEADER_KEYWORDS):
                kw_hits += 1

        distinct_ratio = len(set(cells)) / len(cells)
        has_data_below = (r + 1 < len(rows)) and sum(1 for c in rows[r + 1] if c is not None and str(c).strip() != '') >= 2

        score = (len(cells) * 3) + (kw_hits * 15) + int(distinct_ratio * 10) + (25 if has_data_below else 0)

        numeric_count = sum(1 for c in cells if c.replace('.', '', 1).replace('-', '', 1).isdigit())
        if numeric_count > len(cells) // 2:
            score -= 50

        if score > best_score:
            best_score = score
            best_row = r + 1

    return best_row


def select_header(snapshot, header_row, auto_heal=False):
    """Select a table row explicitly; optionally auto-heal merged or missing columns."""
    rows = snapshot['rows']
    if not 1 <= header_row <= len(rows):
        raise HeaderValidationError(f'Dòng tiêu đề {header_row} không tồn tại. Chọn từ 1 đến {len(rows)} rồi bấm Đọc.', snapshot)
    table = rows[header_row - 1:]
    width = len(table[0])
    occupied = [any(row[c] is not None and row[c] != '' for row in table) for c in range(width)]
    if not any(occupied):
        raise HeaderValidationError('Không có dữ liệu từ dòng tiêu đề đã chọn. Chọn lại hàng tiêu đề rồi bấm Đọc.', snapshot)
    first = occupied.index(True)
    last = width - occupied[::-1].index(True)
    raw_headers = [str(value).strip() if value is not None else '' for value in table[0][first:last]]

    populated_count = sum(bool(h) for h in raw_headers)
    if auto_heal and populated_count > 1:
        headers = []
        counts = collections.Counter()
        last_non_empty = None
        for i, val in enumerate(raw_headers):
            col_letter = column_name(first + i + 1)
            name = val
            if not name:
                if last_non_empty:
                    name = f"{last_non_empty}_phụ"
                else:
                    name = f"Cột_{col_letter}"
            else:
                last_non_empty = val
            counts[name] += 1
            if counts[name] > 1:
                name = f"{name}_{counts[name]}"
            headers.append(name)
        snapshot = dict(snapshot, headers=headers, data=[row[first:last] for row in rows[header_row:]], header_row=header_row, column_offset=first, auto_healed=True)
        return snapshot

    empty = [f'{column_name(first+i+1)}{header_row}' for i, value in enumerate(raw_headers) if not value]
    repeated = collections.defaultdict(list)
    for i, value in enumerate(raw_headers):
        if value:
            # Compare headers after NFC normalisation: an NFC and an NFD
            # spelling of the same name look identical to the user and would
            # make column references ambiguous.
            repeated[unicodedata.normalize('NFC', value)].append(f'{column_name(first+i+1)}{header_row}')
    duplicates = [f'“{value[:60]}” tại ' + ', '.join(addresses) for value, addresses in repeated.items() if len(addresses) > 1]
    problems = []
    if empty:
        problems.append('Ô tiêu đề trống: ' + ', '.join(empty[:10]))
    if duplicates:
        problems.append('Tên cột trùng: ' + '; '.join(duplicates[:5]))
    if problems:
        raise HeaderValidationError(f'Sheet {snapshot["sheet"]}, dòng tiêu đề {header_row}.\n' + '\n'.join(problems) + '\nChọn dòng chứa tên cột thực tế ở ô Tiêu đề rồi bấm Đọc. Nếu đúng dòng, cần tên riêng cho từng cột; ô gộp không dùng làm tiêu đề bảng.', snapshot)
    if any(len(header) > 200 for header in raw_headers):
        raise HeaderValidationError('Tên cột vượt 200 ký tự. Kiểm tra có chọn nhầm dòng hoặc dùng bản sao với tên cột ngắn hơn.', snapshot)
    snapshot = dict(snapshot, headers=raw_headers, data=[row[first:last] for row in rows[header_row:]], header_row=header_row, column_offset=first)
    return snapshot


def inspect_file(path, sheet='', header_row=1, lenient=False, auto_heal=False, allow_com=True):
    path = Path(path).resolve(strict=True)
    if path.suffix.lower() in ('.xlsx', '.xlsm') and path.with_name('~$' + path.name).exists():
        # shortcut: stale Excel owner files also block reads; add process-level detection if false positives matter.
        raise ValueError('Tệp đang được mở trong Excel. Hãy đóng tệp rồi thử lại.')
    before = file_hash(path)
    metadata = preflight(path, lenient=lenient) if lenient else preflight(path)
    WORK.mkdir(exist_ok=True)
    if path.suffix.lower() == '.csv':
        # Auto header detection needs tolerant parsing: banner lines above the
        # header have fewer fields and must survive until detect_header_row.
        tolerant = lenient or header_row in ('auto', 0)
        snapshot = {'sheets': ['CSV'], 'sheet': 'CSV', 'rows': load_csv(path, strict_ragged=not tolerant), 'excel_version': None, 'dialect': _dialect_for(path)}
    elif lenient and path.suffix.lower() == '.xlsx':
        snapshot = load_xlsx_fast(path, sheet_name=sheet)
        if not snapshot:
            if not allow_com:
                raise ValueError('Không đọc được tệp .xlsx bằng bộ đọc cục bộ (tệp có thể bị hỏng hoặc không tương thích ở chế độ máy chủ không dùng Excel COM).')
            with tempfile.TemporaryDirectory(prefix='inspect-', dir=WORK) as directory:
                copy = Path(directory) / ('input' + path.suffix.lower())
                shutil.copyfile(path, copy)
                if file_hash(copy) != before:
                    raise ValueError('Bản sao nguồn thay đổi trong lúc đọc; nạp lại file.')
                metadata = preflight(copy, lenient=lenient) if lenient else preflight(copy)
                snapshot = bridge({'operation': 'inspect', 'input': str(copy), 'sheet': sheet, 'lenient': bool(lenient)}, directory)
    else:
        if not allow_com:
            raise ValueError('Định dạng hoặc chế độ đọc này yêu cầu Excel COM và không được bật ở chế độ máy chủ không dùng Excel COM.')
        with tempfile.TemporaryDirectory(prefix='inspect-', dir=WORK) as directory:
            copy = Path(directory) / ('input' + path.suffix.lower())
            shutil.copyfile(path, copy)
            if file_hash(copy) != before:
                raise ValueError('Bản sao nguồn thay đổi trong lúc đọc; nạp lại file.')
            metadata = preflight(copy, lenient=lenient) if lenient else preflight(copy)
            snapshot = bridge({'operation': 'inspect', 'input': str(copy), 'sheet': sheet, 'lenient': bool(lenient)}, directory)
    if file_hash(path) != before:
        raise ValueError('File nguồn thay đổi trong lúc đọc; hãy thử lại.')
    snapshot.update(path=str(path), hash=before, metadata=metadata)
    if header_row in ('auto', 0) and snapshot.get('rows'):
        header_row = detect_header_row(snapshot['rows'])
    return select_header(snapshot, header_row, auto_heal=auto_heal)


def key_value(value, format_code='General', allow_dates=False):
    if value is None or value == '':
        return ''
    if isinstance(value, bool):
        raise ValueError('Không dùng giá trị TRUE/FALSE làm mã đối chiếu.')
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError('Khóa có số không hữu hạn.')
        if re.fullmatch(r'0+', format_code) and float(value).is_integer():
            return ('-' if value < 0 else '') + str(abs(int(value))).zfill(len(format_code))
        stripped = re.sub(r'"[^"]*"|\[[^]]*\]', '', format_code.lower())
        if re.search(r'[dyh]', stripped):
            if not allow_dates:
                raise ValueError('Khóa có định dạng ngày/giờ. V1 yêu cầu chuyển mã ngày thành chuỗi theo quy tắc rõ ràng.')
            base_date = datetime.date(1899, 12, 30)
            date_val = base_date + datetime.timedelta(days=int(value))
            return date_val.strftime('%Y-%m-%d')
        value = str(int(value)) if float(value).is_integer() else str(value)
    elif allow_dates and isinstance(value, str):
        v_str = value.strip()
        m_dmy = re.fullmatch(r'(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})', v_str)
        if m_dmy:
            d, m, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
            if 1 <= m <= 12 and 1 <= d <= 31:
                try:
                    return datetime.date(y, m, d).strftime('%Y-%m-%d')
                except ValueError:
                    pass
        m_ymd = re.fullmatch(r'(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})', v_str)
        if m_ymd:
            y, m, d = int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))
            if 1 <= m <= 12 and 1 <= d <= 31:
                try:
                    return datetime.date(y, m, d).strftime('%Y-%m-%d')
                except ValueError:
                    pass
    clean_val = str(value).replace('\u00a0', ' ')
    clean_val = re.sub(r'[\u200b\u200c\u200d\ufeff\u200e\u200f]', '', clean_val)
    return unicodedata.normalize('NFC', clean_val).strip().casefold()


def format_at(snapshot, data_row, col):
    address = f'{column_name(col+1+snapshot.get("column_offset",0))}{snapshot["header_row"] + data_row + 1}'
    return snapshot['metadata']['sheets'].get(snapshot['sheet'], {}).get('formats', {}).get(address, 'General')


def normalized_keys(snapshot, col, allow_dates=False):
    return [key_value(row[col], format_at(snapshot, i, col), allow_dates=allow_dates) for i, row in enumerate(snapshot['data'])]


def _composite_keys(snapshot, cols, allow_dates=False):
    """F1/F3 composite key: per-column normalized values joined by
    ' ␟ ' (U+241F). Any blank component makes the whole key blank,
    preserving the single-key blank semantics of every caller.

    Collision-proofing (CTO condition, M1): the separator character
    inside a component is doubled ('␟' -> '␟␟') before joining, so
    two different tuples can never produce the same composite — e.g.
    ("A ␟ B", "C") and ("A", "B ␟ C") stay distinct. Components
    without the separator are unchanged."""
    per_col = [normalized_keys(snapshot, snapshot['headers'].index(c), allow_dates=allow_dates) for c in cols]
    return [' ␟ '.join(p.replace('␟', '␟␟') for p in parts) if all(parts) else '' for parts in zip(*per_col)]


def _vn_dot_thousands():
    """Setting: in lenient parsing, treat '500.000' (one dot + exactly 3
    digits after it) as a VN thousands-grouped integer (500000).
    User decision 2026-10-30; stored in config as 'vn_dot_thousands',
    default True, switchable in AI Settings."""
    try:
        return bool(ai_client.get_config().get('vn_dot_thousands', True))
    except (OSError, ValueError, RuntimeError):
        return True


RUST_VERIFY_TIMEOUT = 30  # seconds per file for the Rust sidecar (R1)


def _rust_verify_enabled():
    """Feature flag (config 'rust_verify_engine', default OFF): route CSV
    verification through the Rust excel-core sidecar when eligible."""
    try:
        return bool(ai_client.get_config().get('rust_verify_engine', False))
    except (OSError, ValueError, RuntimeError):
        return False


def _rust_core_path():
    custom = ''
    try:
        custom = ai_client.get_config().get('rust_core_path', '') or ''
    except (OSError, ValueError, RuntimeError):
        custom = ''
    if custom:
        return Path(custom)
    exe = 'excel-core.exe' if os.name == 'nt' else 'excel-core'
    return ROOT / 'rust-core' / 'target' / 'release' / exe


def _rust_verify_eligible(source, reference):
    """R1 scope: CSV inputs inspected with header row 1 only. Anything else
    stays on the Python engine by design (not a fallback)."""
    for snap in (source, reference):
        if not snap or not str(snap.get('path', '')).lower().endswith('.csv'):
            return False
        if snap.get('header_row') != 1:
            return False
    return True


def _validate_rust_summary(resp, request_id, source, reference, compare, csv_target):
    """Accept a sidecar response only if it is well-formed AND consistent
    with the snapshots Python already validated; anything else is an
    engine error, never a verification result."""
    bad = ValueError('Động cơ Rust trả về kết quả không hợp lệ; kết quả không được chấp nhận và không tự chạy lại bằng Python.')
    if not isinstance(resp, dict) or resp.get('protocol_version') != 1 \
            or str(resp.get('request_id')) != str(request_id) or resp.get('status') != 'ok':
        raise bad
    result = resp.get('result')
    if not isinstance(result, dict):
        raise bad
    summary = result.get('summary')
    keys = ('source_rows', 'reference_rows', 'compared_columns', 'matched_rows', 'mismatch_rows',
            'missing_rows', 'duplicate_ref_rows', 'blank_key_rows', 'extra_ref_rows',
            'reference_duplicate_keys', 'cells_compared', 'cells_mismatch')
    if not isinstance(summary, dict) or summary.get('action') != 'verify' \
            or any(not isinstance(summary.get(k), int) or isinstance(summary.get(k), bool) or summary.get(k) < 0 for k in keys):
        raise bad
    if summary['source_rows'] != len(source['data']) or summary['reference_rows'] != len(reference['data']) \
            or summary['compared_columns'] != len(compare):
        raise bad
    if summary['matched_rows'] + summary['mismatch_rows'] + summary['missing_rows'] \
            + summary['duplicate_ref_rows'] + summary['blank_key_rows'] != summary['source_rows']:
        raise bad
    if result.get('output_csv') != str(csv_target) or not Path(csv_target).exists():
        raise bad
    return summary


def _rust_verify_report(source, reference, plan, approval_token, csv_target, request_id):
    """R1 engine routing for one verify execution. Returns (report, None)
    when the Rust sidecar produced the report; (None, 'python-fallback')
    when the binary was missing before anything ran, so the caller may use
    the Python engine exactly once; (None, None) when the flag is off or
    the inputs are outside the R1 scope. Raises ValueError when the engine
    ran but its outcome cannot be trusted (timeout, non-zero exit, invalid
    or inconsistent response): the caller must NOT fall back then, because
    the report may already have been written — no double execution, no
    overwriting a completed report. The approval token is checked by the
    caller before this runs and is never sent to the sidecar."""
    if not _rust_verify_enabled() or not _rust_verify_eligible(source, reference):
        return None, None
    binary = _rust_core_path()
    if not binary.exists():
        return None, 'python-fallback'
    compare = _parse_selected_columns(plan.get('selected_columns'), source.get('headers'))
    request = {
        'protocol_version': 1, 'request_id': str(request_id), 'action': 'verify_csv',
        'params': {
            'source': str(source['path']), 'reference': str(reference['path']),
            'key': plan['key'], 'ref_key': plan['ref_key'], 'compare_columns': compare,
            'output_csv': str(csv_target), 'allow_dates': bool(plan.get('allow_dates', False)),
            'vn_dot_thousands': _vn_dot_thousands(),
            'source_sha256': source.get('hash', ''), 'reference_sha256': reference.get('hash', ''),
            # F1: hand the sidecar the dialect each snapshot was actually
            # parsed with, so execution interprets the files exactly as
            # the preview did. Absent for non-CSV snapshots (ineligible
            # anyway) and ignored by pre-F1 binaries.
            'source_dialect': source.get('dialect'), 'reference_dialect': reference.get('dialect'),
        },
    }
    try:
        proc = subprocess.run([str(binary)], input=json.dumps(request, ensure_ascii=False),
                              capture_output=True, text=True, timeout=RUST_VERIFY_TIMEOUT)
    except FileNotFoundError:
        return None, 'python-fallback'
    except subprocess.TimeoutExpired as exc:
        raise ValueError('Động cơ Rust quá thời gian chờ; kết quả kiểm chứng chưa xác định nên không tự chạy lại bằng Python. Hãy thử lại.') from exc
    if proc.returncode != 0:
        code = ''
        try:
            code = str(json.loads(proc.stdout).get('error', {}).get('code', ''))
        except (ValueError, AttributeError):
            code = ''
        raise ValueError(f"Động cơ Rust báo lỗi (exit {proc.returncode}{', ' + code if code else ''}); không tự chạy lại bằng Python để tránh thực thi hai lần.")
    try:
        resp = json.loads(proc.stdout)
    except ValueError as exc:
        raise ValueError('Động cơ Rust trả về dữ liệu không phải JSON; kết quả không được chấp nhận.') from exc
    summary = _validate_rust_summary(resp, request_id, source, reference, compare, csv_target)
    report = dict(summary,
                  stats=dict(summary),
                  approval=dict(token=approval_token, plan=dict(plan), export_pdf=False),
                  formula_checks=0, saved_cell_checks=0,
                  preservation={'original_sheets': 0, 'unchanged': True},
                  source_unchanged=True, output=str(csv_target), pdf=None,
                  pdf_layout='Không yêu cầu',
                  security='Local; kiểm chứng chỉ đọc, không ghi file nguồn hay file đối chiếu',
                  key_policy='NFC + trim + casefold; giữ 0 đầu; số so theo giá trị',
                  output_sha256=file_hash(csv_target),
                  verify_engine='rust')
    return report, None


def parse_lenient_number(value, allow_blank_zero=True, dot_thousands=None):
    if value is None or value == '':
        if allow_blank_zero:
            return Decimal(0)
        raise ValueError('Cột tổng hợp có ô trống.')
    if isinstance(value, bool):
        raise ValueError('Không nhận giá trị TRUE/FALSE.')
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError('Số không hữu hạn.')
        return Decimal(str(value))
    cleaned = str(value).strip()
    cleaned = re.sub(r'[\sđĐVNDvnđ\$€¥]', '', cleaned)
    if not cleaned:
        if allow_blank_zero:
            return Decimal(0)
        raise ValueError('Số rỗng sau khi làm sạch.')
    is_negative = False
    if cleaned.startswith('(') and cleaned.endswith(')'):
        is_negative = True
        cleaned = cleaned[1:-1].strip()
    elif cleaned.endswith('-'):
        is_negative = True
        cleaned = cleaned[:-1].strip()
    elif cleaned.startswith('-'):
        is_negative = True
        cleaned = cleaned[1:].strip()
    elif cleaned.startswith('+'):
        cleaned = cleaned[1:].strip()

    if any(c in cleaned for c in ('-', '+', '(', ')')):
        raise ValueError(f'Dấu số không hợp lệ trong "{value}".')

    if '.' in cleaned and ',' in cleaned:
        if cleaned.rfind(',') > cleaned.rfind('.'):
            int_part, dec_part = cleaned.rsplit(',', 1)
            groups = int_part.split('.')
            if len(groups) > 1 and any(len(g) != 3 for g in groups[1:]):
                raise ValueError(f'Định dạng số không hợp lệ: "{value}".')
            cleaned = int_part.replace('.', '') + '.' + dec_part
        else:
            int_part, dec_part = cleaned.rsplit('.', 1)
            groups = int_part.split(',')
            if len(groups) > 1 and any(len(g) != 3 for g in groups[1:]):
                raise ValueError(f'Định dạng số không hợp lệ: "{value}".')
            cleaned = int_part.replace(',', '') + '.' + dec_part
    elif ',' in cleaned:
        parts = cleaned.split(',')
        if len(parts) == 2 and len(parts[1]) <= 2:
            cleaned = cleaned.replace(',', '.')
        else:
            if any(len(p) != 3 for p in parts[1:]):
                raise ValueError(f'Định dạng dấu phẩy không hợp lệ: "{value}".')
            cleaned = cleaned.replace(',', '')
    elif '.' in cleaned:
        parts = cleaned.split('.')
        if len(parts) > 2:
            if any(len(p) != 3 for p in parts[1:]):
                raise ValueError(f'Định dạng dấu chấm không hợp lệ: "{value}".')
            cleaned = cleaned.replace('.', '')
        elif (dot_thousands if dot_thousands is not None else _vn_dot_thousands()) \
                and len(parts[1]) == 3 and parts[0] not in ('', '0'):
            # '500.000' with exactly 3 digits after the single dot reads as a
            # thousands group in VN money writing (setting vn_dot_thousands).
            # '0.500' stays a decimal (integer part 0) either way.
            cleaned = parts[0] + parts[1]
    try:
        res = Decimal(cleaned)
        if is_negative:
            res = -res
    except InvalidOperation as exc:
        raise ValueError(f'Không thể chuyển đổi giá trị "{value}" sang số.') from exc
    if not res.is_finite() or abs(res) > Decimal('1e14'):
        raise ValueError('Số vượt giới hạn 10^14.')
    return res


def number(value, lenient=False, dot_thousands=None):
    if lenient:
        return parse_lenient_number(value, dot_thousands=dot_thousands)
    if value is None or value == '' or isinstance(value, bool):
        raise ValueError('Cột tổng hợp có ô trống/TRUE/FALSE; v1 không tự đổi thành 0.')
    if isinstance(value, str) and not re.fullmatch(r'[+-]?\d+(?:\.\d+)?', value.strip()):
        raise ValueError('Số dạng chuỗi không rõ định dạng. Chỉ nhận số Excel hoặc chuỗi số dùng dấu chấm thập phân, không phân nhóm nghìn.')
    try:
        result = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise ValueError('Giá trị không phải số hợp lệ.') from exc
    if not result.is_finite() or abs(result) > Decimal('1e14'):
        raise ValueError('Giá trị không hữu hạn hoặc vượt 10^14 của v1.')
    if len(result.normalize().as_tuple().digits) > 15:
        raise ValueError('V1 không chuyển số có hơn 15 chữ số có nghĩa sang Excel.')
    return result


ACTION_LABELS = {'lookup': 'Đối chiếu', 'summary': 'Tổng hợp', 'clean': 'Làm sạch',
                 'filter': 'Lọc & trích xuất', 'verify': 'Kiểm chứng đối chiếu',
                 'scan': 'Quét chất lượng', 'split': 'Tách file', 'dedupe': 'Nghi trùng',
                 'dedupe_remove': 'Loại bỏ trùng đã chọn',
                 'clarify': 'Cần làm rõ'}
AGG_TO_LABEL = {'sum': 'Tổng', 'avg': 'Trung bình', 'count': 'Đếm dòng', 'min': 'Nhỏ nhất', 'max': 'Lớn nhất'}
LABEL_TO_AGG = {v: k for k, v in AGG_TO_LABEL.items()}


def _parse_selected_columns(raw, headers=None):
    """Parse selected_columns from either list[str] (preserves commas/semicolons) or delimited str."""
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(c).strip() for c in raw if isinstance(c, str) and str(c).strip()]
    text = str(raw).strip()
    if not text:
        return []
    if headers and text in headers:
        return [text]
    return [c.strip() for c in re.split(r'[,;\n]', text) if c.strip()]


def _pack_selected_columns(cols):
    """Return list[str] when any column contains a delimiter; otherwise comma-joined str."""
    clean = [str(c) for c in cols if c]
    if any((',' in c or ';' in c or '\n' in c) for c in clean):
        return clean
    return ', '.join(clean)


def _validate_sort_and_limit(plan, source, action):
    """Validate F5 filters / sort_by / sort_order / limit on summary & filter."""
    if action == 'filter' and plan.get('filters') is not None:
        raw_filters = plan.get('filters')
        if not isinstance(raw_filters, list):
            raise ValueError('Danh sách điều kiện lọc phụ (filters) phải là mảng đối tượng.')
        if len(raw_filters) > 10:
            raise ValueError('Tối đa 10 điều kiện lọc phụ trong một kế hoạch.')
        norm_filters = []
        for idx, item in enumerate(raw_filters, 1):
            if not isinstance(item, dict):
                raise ValueError(f'Điều kiện lọc phụ #{idx} phải là đối tượng.')
            col_raw = str(item.get('column') or '').strip()
            val_raw = str(item.get('value') or '').strip()
            if not col_raw or not val_raw:
                raise ValueError(f'Điều kiện lọc phụ #{idx} cần đủ tên cột và giá trị lọc.')
            matched = col_raw if col_raw in source['headers'] else ai_client.fuzzy_match_column(col_raw, source['headers'])
            if matched not in source['headers']:
                raise ValueError(f'Cột lọc phụ "{col_raw}" không tồn tại trong nguồn.')
            norm_filters.append({'column': matched, 'value': val_raw})
        plan['filters'] = norm_filters

    sort_by_raw = str(plan.get('sort_by') or '').strip() if plan.get('sort_by') is not None else ''
    if sort_by_raw:
        if action == 'filter':
            matched = sort_by_raw if sort_by_raw in source['headers'] else ai_client.fuzzy_match_column(sort_by_raw, source['headers'])
            if matched not in source['headers']:
                raise ValueError(f'Cột sắp xếp "{sort_by_raw}" không tồn tại trong nguồn.')
            plan['sort_by'] = matched
        elif action == 'summary':
            agg = plan.get('agg', 'sum')
            val_cols = []
            if plan.get('value'):
                val_cols.append(plan['value'])
            val_cols.extend(_parse_selected_columns(plan.get('selected_columns'), source['headers']))
            valid_aliases = {'key', 'Nhom_chuan_hoa', 'count', 'So_dong', 'value', 'Tong', 'Trung_binh', 'Nho_nhat', 'Lon_nhat'} | set(val_cols)
            if sort_by_raw not in valid_aliases:
                raise ValueError(f'Trường sắp xếp "{sort_by_raw}" không hợp lệ cho tổng hợp.')
            if agg == 'count' and sort_by_raw in ('value', 'Tong', 'Trung_binh', 'Nho_nhat', 'Lon_nhat'):
                raise ValueError('Tổng hợp đếm (count) chỉ sắp xếp theo nhóm hoặc số dòng (key / count).')
            plan['sort_by'] = sort_by_raw

    if plan.get('sort_order') not in (None, ''):
        so = str(plan['sort_order']).strip().lower()
        if so not in ('asc', 'desc'):
            raise ValueError("Thứ tự sắp xếp chỉ nhận 'asc' hoặc 'desc'.")
        plan['sort_order'] = so

    if plan.get('limit') is not None and plan.get('limit') != '':
        lim = plan['limit']
        if isinstance(lim, bool) or not isinstance(lim, int) or lim < 1 or lim > 20000:
            raise ValueError('Giới hạn số dòng (limit / Top N) phải là số nguyên từ 1 đến 20.000.')


def validate_plan(plan, source, reference=None, allow_clarify=False):
    allowed = {'action', 'key', 'value', 'ref_key', 'ref_value', 'message', 'lenient_numbers', 'allow_dates', 'provider', 'clean_output', 'engine_used', 'condition', 'selected_columns', 'agg', 'threshold', 'fold_diacritics', 'keep', 'filters', 'sort_by', 'sort_order', 'limit'}
    if not isinstance(plan, dict) or set(plan) - allowed:
        raise ValueError('Kế hoạch chứa trường không được phép.')
    for k in ('action', 'key', 'value', 'ref_key', 'ref_value', 'message', 'engine_used', 'condition', 'sort_by', 'sort_order'):
        if k in plan and plan.get(k) is not None:
            val = plan.get(k, '')
            if not isinstance(val, str) or len(val) > 2000:
                raise ValueError(f'Tham số kế hoạch {k} phải là chuỗi ngắn.')
    if 'selected_columns' in plan:
        sel_val = plan.get('selected_columns', '')
        if isinstance(sel_val, list):
            if len(sel_val) > 200 or any(not isinstance(x, str) or len(x) > 500 for x in sel_val) or sum(len(x) for x in sel_val) > 4000:
                raise ValueError('Tham số kế hoạch selected_columns chứa danh sách không hợp lệ.')
        elif not isinstance(sel_val, str) or len(sel_val) > 2000:
            raise ValueError('Tham số kế hoạch selected_columns phải là chuỗi ngắn hoặc danh sách tên cột.')
    action = plan.get('action')
    if action not in ('lookup', 'summary', 'clean', 'filter', 'verify', 'clarify', 'scan', 'split', 'dedupe', 'dedupe_remove'):
        raise ValueError('Thao tác ngoài danh sách được phép.')
    if action == 'clarify':
        if allow_clarify:
            return plan
        raise ValueError(plan.get('message') or 'Yêu cầu chưa đủ rõ.')
    if action == 'scan':
        # F4 data health scan: single-file, read-only. The key column is
        # optional (empty = skip key checks), so this branch resolves
        # its own columns BEFORE the generic key gate below.
        raw_key = plan.get('key') or ''
        if raw_key:
            if raw_key not in source['headers']:
                match = ai_client.fuzzy_match_column(raw_key, source['headers'])
                if match in source['headers']:
                    plan['key'] = match
                elif allow_clarify:
                    return {'action': 'clarify', 'key': '', 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột khóa "{raw_key}" trong bảng nguồn để quét trùng.'}
                else:
                    raise ValueError(f'Cột khóa quét "{raw_key}" không tồn tại trong nguồn.')
        candidates = _parse_selected_columns(plan.get('selected_columns'), source['headers'])
        resolved = []
        for cand in candidates:
            matched = cand if cand in source['headers'] else ai_client.fuzzy_match_column(cand, source['headers'])
            if matched not in source['headers']:
                raise ValueError(f'Cột quét "{cand}" không tồn tại trong nguồn.')
            if matched != plan.get('key') and matched not in resolved:
                resolved.append(matched)
        plan['selected_columns'] = _pack_selected_columns(resolved)
        if not plan.get('key') and not resolved:
            if allow_clarify:
                return {'action': 'clarify', 'key': '', 'value': '', 'ref_key': '', 'ref_value': '', 'message': 'Quét chất lượng cần ít nhất một cột khóa (để tìm trùng) hoặc một cột cần kiểm tra ô trống/lỗi. Hãy chọn cột trước khi quét.'}
            raise ValueError('Quét chất lượng cần cột khóa hoặc ít nhất một cột cần quét.')
        plan['value'] = ''
        plan['ref_value'] = ''
        return plan
    if action == 'split':
        # F2a split: single-file, one required split column; resolves
        # its own columns before the generic key gate, like scan.
        raw_key = plan.get('key') or ''
        if not raw_key:
            if allow_clarify:
                return {'action': 'clarify', 'key': '', 'value': '', 'ref_key': '', 'ref_value': '', 'message': 'Tách file cần một cột để tách theo (ví dụ Lớp). Hãy chọn cột trước khi tách.'}
            raise ValueError('Tách file cần một cột để tách theo.')
        if raw_key not in source['headers']:
            match = ai_client.fuzzy_match_column(raw_key, source['headers'])
            if match in source['headers']:
                plan['key'] = match
            elif allow_clarify:
                return {'action': 'clarify', 'key': '', 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột tách "{raw_key}" trong bảng nguồn. Vui lòng kiểm tra lại tên cột.'}
            else:
                raise ValueError(f'Cột tách "{raw_key}" không tồn tại trong nguồn.')
        candidates = _parse_selected_columns(plan.get('selected_columns'), source['headers'])
        resolved = []
        for cand in candidates:
            matched = cand if cand in source['headers'] else ai_client.fuzzy_match_column(cand, source['headers'])
            if matched not in source['headers']:
                raise ValueError(f'Cột xuất "{cand}" không tồn tại trong nguồn.')
            if matched not in resolved:
                resolved.append(matched)
        plan['selected_columns'] = _pack_selected_columns(resolved)
        plan['value'] = ''
        plan['ref_value'] = ''
        return plan
    if action == 'dedupe':
        # F6 fuzzy dedupe (analysis only, read-only): resolves its own
        # columns like scan/split, and validates the two new plan
        # fields STRICTLY (CTO conditions): threshold must be a finite
        # real number in [0.70, 1.00] — never clamped, NaN/Inf and
        # wrong types refused; fold_diacritics must be a real bool.
        raw_key = plan.get('key') or ''
        if not raw_key:
            if allow_clarify:
                return {'action': 'clarify', 'key': '', 'value': '', 'ref_key': '', 'ref_value': '', 'message': 'Tìm dòng nghi trùng cần một cột chính để so sánh (ví dụ Họ tên). Hãy chọn cột trước.'}
            raise ValueError('Tìm dòng nghi trùng cần một cột chính để so sánh.')
        if raw_key not in source['headers']:
            match = ai_client.fuzzy_match_column(raw_key, source['headers'])
            if match in source['headers']:
                plan['key'] = match
            elif allow_clarify:
                return {'action': 'clarify', 'key': '', 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột so sánh "{raw_key}" trong bảng nguồn.'}
            else:
                raise ValueError(f'Cột so sánh "{raw_key}" không tồn tại trong nguồn.')
        candidates = _parse_selected_columns(plan.get('selected_columns'), source['headers'])
        resolved = []
        for cand in candidates:
            matched = cand if cand in source['headers'] else ai_client.fuzzy_match_column(cand, source['headers'])
            if matched not in source['headers']:
                raise ValueError(f'Cột so sánh "{cand}" không tồn tại trong nguồn.')
            if matched != plan.get('key') and matched not in resolved:
                resolved.append(matched)
        plan['selected_columns'] = _pack_selected_columns(resolved)
        thr = plan.get('threshold', 0.85)
        if isinstance(thr, bool) or not isinstance(thr, (int, float)) or not math.isfinite(thr) or not (0.70 <= float(thr) <= 1.00):
            raise ValueError('Ngưỡng tương đồng (threshold) phải là một số từ 0.70 đến 1.00.')
        plan['threshold'] = float(thr)
        fold = plan.get('fold_diacritics', True)
        if not isinstance(fold, bool):
            raise ValueError('fold_diacritics phải là true/false.')
        plan['fold_diacritics'] = fold
        plan['value'] = ''
        plan['ref_value'] = ''
        return plan
    if action == 'dedupe_remove':
        # F6b controlled removal (CTO design §7): the analysis fields
        # validate EXACTLY like dedupe (delegated via a shadow plan so
        # there is one implementation of the strict rules); the keep
        # map is shape-checked here and membership-checked against a
        # fresh analysis at preview/execute time.
        keep = plan.get('keep') or {}
        if not isinstance(keep, dict):
            raise ValueError('Bản đồ dòng giữ (keep) phải là một đối tượng {nhóm: {rows, keep}}.')
        for gid, entry in keep.items():
            if not isinstance(gid, str) or not isinstance(entry, dict) or set(entry) != {'rows', 'keep'}:
                raise ValueError('Mỗi quyết định giữ dòng phải có đúng hai trường rows và keep.')
            rows = entry['rows']
            if (not isinstance(rows, list) or not rows
                    or any(not isinstance(r, int) or isinstance(r, bool) for r in rows)
                    or rows != sorted(set(rows))):
                raise ValueError('rows của mỗi nhóm phải là danh sách số dòng tăng dần, không trùng.')
            if not isinstance(entry['keep'], int) or isinstance(entry['keep'], bool) or entry['keep'] not in rows:
                raise ValueError('Dòng giữ (keep) phải thuộc danh sách rows của chính nhóm đó.')
        shadow = {k: plan.get(k) for k in ('key', 'selected_columns', 'threshold', 'fold_diacritics')
                  if k in plan}
        shadow['action'] = 'dedupe'
        validated = validate_plan(shadow, source, reference, allow_clarify)
        if validated.get('action') == 'clarify':
            return validated
        for field in ('key', 'selected_columns', 'threshold', 'fold_diacritics'):
            plan[field] = validated[field]
        plan['keep'] = keep
        plan['value'] = ''
        plan['ref_value'] = ''
        return plan
    if action == 'summary' and (',' in str(plan.get('key') or '')
                                or bool(_parse_selected_columns(plan.get('selected_columns'), source['headers']))
                                or plan.get('agg') in ('count', 'min', 'max')):
        # F3 extended summary: multi-column group-by, extra value
        # columns, or the new aggregations. Resolves every column
        # itself and returns early; plain single-key sum/avg plans
        # keep flowing through the legacy gates below untouched.
        group_raw = [c.strip() for c in re.split(r'[,;\n]', str(plan.get('key') or '')) if c.strip()]
        if not group_raw:
            raise ValueError('Tổng hợp cần ít nhất một cột nhóm.')
        group_cols = []
        for cand in group_raw:
            matched = cand if cand in source['headers'] else ai_client.fuzzy_match_column(cand, source['headers'])
            if matched not in source['headers']:
                if allow_clarify:
                    return {'action': 'clarify', 'key': '', 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột nhóm "{cand}" trong bảng nguồn. Vui lòng kiểm tra lại tên cột.'}
                raise ValueError(f'Cột khóa/nhóm/làm sạch/lọc "{cand}" không tồn tại trong nguồn.')
            if matched not in group_cols:
                group_cols.append(matched)
        agg = plan.get('agg', 'sum')
        if agg not in ('sum', 'avg', 'count', 'min', 'max'):
            raise ValueError(f"Phép tổng hợp \"{agg}\" chưa được hỗ trợ (chỉ 'sum', 'avg', 'count', 'min' hoặc 'max').")
        plan['agg'] = agg
        value_cols = []
        if agg != 'count':
            raw_value = plan.get('value') or ''
            if raw_value:
                matched = raw_value if raw_value in source['headers'] else ai_client.fuzzy_match_column(raw_value, source['headers'])
                if matched not in source['headers']:
                    if allow_clarify:
                        return {'action': 'clarify', 'key': plan.get('key', ''), 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột cần cộng "{raw_value}" trong nguồn.'}
                    raise ValueError(f'Cột cần cộng "{raw_value}" không tồn tại trong nguồn.')
                value_cols.append(matched)
            extra_raw = _parse_selected_columns(plan.get('selected_columns'), source['headers'])
            for cand in extra_raw:
                matched = cand if cand in source['headers'] else ai_client.fuzzy_match_column(cand, source['headers'])
                if matched not in source['headers']:
                    raise ValueError(f'Cột cần cộng "{cand}" không tồn tại trong nguồn.')
                if matched not in value_cols and matched not in group_cols:
                    value_cols.append(matched)
            if not value_cols:
                raise ValueError('Tổng hợp cần ít nhất một cột giá trị.')
            plan['value'] = value_cols[0]
            plan['selected_columns'] = _pack_selected_columns(value_cols[1:])
        else:
            plan['selected_columns'] = ''
        plan['key'] = ', '.join(group_cols)
        _validate_sort_and_limit(plan, source, 'summary')
        return plan
    if action == 'lookup' and (',' in str(plan.get('key') or '') or ',' in str(plan.get('ref_key') or '')):
        # F1 multi-key lookup: paired key columns on both sides,
        # resolved part by part; returns early like the other
        # extended branches. Single-key lookups keep the legacy path.
        if reference is None:
            if allow_clarify:
                return {'action': 'clarify', 'key': plan.get('key', ''), 'value': '', 'ref_key': '', 'ref_value': '', 'message': 'Yêu cầu đối chiếu cần có bảng danh mục. Vui lòng chọn và nạp file Danh mục trước khi tiếp tục.'}
            raise ValueError('Đối chiếu cần một bảng danh mục.')
        src_raw = [c.strip() for c in re.split(r'[,;\n]', str(plan.get('key') or '')) if c.strip()]
        ref_raw = [c.strip() for c in re.split(r'[,;\n]', str(plan.get('ref_key') or '')) if c.strip()]
        if not src_raw or len(src_raw) != len(ref_raw):
            raise ValueError('Số cột khóa ở file gốc và file đối chiếu phải bằng nhau để ghép theo cặp.')
        src_cols = []
        for cand in src_raw:
            matched = cand if cand in source['headers'] else ai_client.fuzzy_match_column(cand, source['headers'])
            if matched not in source['headers']:
                if allow_clarify:
                    return {'action': 'clarify', 'key': '', 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột khóa "{cand}" trong bảng nguồn. Vui lòng kiểm tra lại tên cột.'}
                raise ValueError(f'Cột khóa "{cand}" không tồn tại trong nguồn.')
            src_cols.append(matched)
        ref_cols = []
        for cand in ref_raw:
            matched = cand if cand in reference['headers'] else ai_client.fuzzy_match_column(cand, reference['headers'])
            if matched not in reference['headers']:
                if allow_clarify:
                    return {'action': 'clarify', 'key': plan.get('key', ''), 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột đối chiếu "{cand}" trong danh mục.'}
                raise ValueError(f'Cột đối chiếu "{cand}" không tồn tại trong danh mục.')
            ref_cols.append(matched)
        if plan.get('ref_value') not in reference['headers']:
            match = ai_client.fuzzy_match_column(plan.get('ref_value', ''), reference['headers'])
            if match in reference['headers']:
                plan['ref_value'] = match
            elif allow_clarify:
                return {'action': 'clarify', 'key': plan.get('key', ''), 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột trả về "{plan.get("ref_value")}" trong danh mục.'}
            else:
                raise ValueError(f'Cột trả về "{plan.get("ref_value")}" không tồn tại trong danh mục.')
        plan['key'] = ', '.join(src_cols)
        plan['ref_key'] = ', '.join(ref_cols)
        return plan
    if plan.get('key') not in source['headers']:
        match = ai_client.fuzzy_match_column(plan.get('key', ''), source['headers'])
        if match in source['headers']:
            plan['key'] = match
        elif allow_clarify:
            return {'action': 'clarify', 'key': '', 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột "{plan.get("key")}" trong bảng nguồn. Vui lòng kiểm tra lại tên cột.'}
        else:
            raise ValueError(f'Cột khóa/nhóm/làm sạch/lọc "{plan.get("key")}" không tồn tại trong nguồn.')
    if action == 'filter':
        if not plan.get('value'):
            plan['value'] = '*'
        sel = plan.get('selected_columns') or plan.get('ref_key')
        if sel:
            raw_candidates = _parse_selected_columns(sel, source['headers'])
            resolved = []
            unresolved = []
            for c in raw_candidates:
                matched_c = c if c in source['headers'] else ai_client.fuzzy_match_column(c, source['headers'])
                if matched_c in source['headers']:
                    if matched_c not in resolved:
                        resolved.append(matched_c)
                else:
                    unresolved.append(c)
            if unresolved:
                # VD-18: silently dropping an unresolvable selected column
                # hides typos from the user; key/ref columns are hard
                # errors, so selected columns are held to the same rule.
                raise ValueError(f'Cột trích xuất "{unresolved[0]}" không tồn tại trong nguồn.')
            if resolved:
                plan['selected_columns'] = _pack_selected_columns(resolved)
                plan['ref_key'] = ', '.join(resolved)[:2000]
        _validate_sort_and_limit(plan, source, 'filter')
        return plan
    if action == 'summary':
        if plan.get('value') not in source['headers']:
            match = ai_client.fuzzy_match_column(plan.get('value', ''), source['headers'])
            if match in source['headers']:
                plan['value'] = match
            elif allow_clarify:
                return {'action': 'clarify', 'key': plan.get('key', ''), 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột cần cộng "{plan.get("value")}" trong nguồn.'}
            else:
                raise ValueError(f'Cột cần cộng "{plan.get("value")}" không tồn tại trong nguồn.')
    if action == 'summary':
        agg = plan.get('agg', 'sum')
        if agg not in ('sum', 'avg'):
            raise ValueError(f"Phép tổng hợp \"{agg}\" chưa được hỗ trợ (chỉ 'sum' hoặc 'avg').")
        plan['agg'] = agg
    if action == 'lookup':
        if reference is None:
            if allow_clarify:
                return {'action': 'clarify', 'key': plan.get('key', ''), 'value': '', 'ref_key': '', 'ref_value': '', 'message': 'Yêu cầu đối chiếu cần có bảng danh mục. Vui lòng chọn và nạp file Danh mục trước khi tiếp tục.'}
            raise ValueError('Đối chiếu cần một bảng danh mục.')
        if plan.get('ref_key') not in reference['headers']:
            match = ai_client.fuzzy_match_column(plan.get('ref_key', ''), reference['headers'])
            if match in reference['headers']:
                plan['ref_key'] = match
            elif allow_clarify:
                return {'action': 'clarify', 'key': plan.get('key', ''), 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột đối chiếu "{plan.get("ref_key")}" trong danh mục.'}
            else:
                raise ValueError(f'Cột đối chiếu "{plan.get("ref_key")}" không tồn tại trong danh mục.')
        if plan.get('ref_value') not in reference['headers']:
            match = ai_client.fuzzy_match_column(plan.get('ref_value', ''), reference['headers'])
            if match in reference['headers']:
                plan['ref_value'] = match
            elif allow_clarify:
                return {'action': 'clarify', 'key': plan.get('key', ''), 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột trả về "{plan.get("ref_value")}" trong danh mục.'}
            else:
                raise ValueError(f'Cột trả về "{plan.get("ref_value")}" không tồn tại trong danh mục.')
    if action == 'verify':
        if reference is None:
            if allow_clarify:
                return {'action': 'clarify', 'key': plan.get('key', ''), 'value': '', 'ref_key': '', 'ref_value': '', 'message': 'Kiểm chứng cần có file đối chiếu. Vui lòng chọn và nạp file ở khung "File đối chiếu / Danh mục" trước khi tiếp tục.'}
            raise ValueError('Kiểm chứng cần một file đối chiếu.')
        if plan.get('ref_key') not in reference['headers']:
            match = ai_client.fuzzy_match_column(plan.get('ref_key', ''), reference['headers'])
            if match in reference['headers']:
                plan['ref_key'] = match
            elif allow_clarify:
                return {'action': 'clarify', 'key': plan.get('key', ''), 'value': '', 'ref_key': '', 'ref_value': '', 'message': f'Không tìm thấy cột khóa "{plan.get("ref_key")}" trong file đối chiếu.'}
            else:
                raise ValueError(f'Cột khóa "{plan.get("ref_key")}" không tồn tại trong file đối chiếu.')
        candidates = _parse_selected_columns(plan.get('selected_columns'), source['headers'])
        if not candidates:
            if allow_clarify:
                return {'action': 'clarify', 'key': plan.get('key', ''), 'value': '', 'ref_key': plan.get('ref_key', ''), 'ref_value': '', 'message': 'Chưa chọn cột cần kiểm chứng. Hãy liệt kê các cột cần so (có cùng tên ở cả hai file), ngăn cách bằng dấu phẩy.'}
            raise ValueError('Kiểm chứng cần ít nhất một cột để so sánh.')
        resolved = []
        for cand in candidates:
            src_match = cand if cand in source['headers'] else ai_client.fuzzy_match_column(cand, source['headers'])
            ref_match = cand if cand in reference['headers'] else ai_client.fuzzy_match_column(cand, reference['headers'])
            if src_match not in source['headers'] or ref_match not in reference['headers'] or src_match != ref_match:
                raise ValueError(f'Cột kiểm chứng "{cand}" phải tồn tại với cùng một tên ở cả file gốc và file đối chiếu.')
            if src_match != plan.get('key') and src_match not in resolved:
                resolved.append(src_match)
        if not resolved:
            raise ValueError('Không còn cột nào để kiểm chứng ngoài cột khóa.')
        plan['selected_columns'] = _pack_selected_columns(resolved)
        plan['value'] = ''
        plan['ref_value'] = ''
    if action in ('summary', 'filter'):
        _validate_sort_and_limit(plan, source, action)
    return plan


def _verify_norm(value, format_code, allow_dates):
    """Normalize one cell for verification comparison; never raises."""
    try:
        return key_value(value, format_code, allow_dates=allow_dates)
    except (ValueError, TypeError):
        return unicodedata.normalize('NFC', str(value)).strip().casefold()


def _verify_cell_equal(source, s_row, s_col, reference, r_row, r_col, allow_dates):
    a = source['data'][s_row][s_col]
    b = reference['data'][r_row][r_col]
    a_blank = a is None or a == ''
    b_blank = b is None or b == ''
    if a_blank or b_blank:
        return a_blank and b_blank
    if _verify_norm(a, format_at(source, s_row, s_col), allow_dates) == \
            _verify_norm(b, format_at(reference, r_row, r_col), allow_dates):
        return True
    # Numeric equivalence across representations: '500.000' vs 500000,
    # '1,5' vs 1.5, '1000' vs 1000. Text that does not parse stays unequal.
    try:
        return parse_lenient_number(a, allow_blank_zero=False) == \
            parse_lenient_number(b, allow_blank_zero=False)
    except (ValueError, TypeError):
        return False


def run_verify(source, reference, plan):
    """Read-only reconciliation: check every source row against the reference
    file by key and report per-cell differences. Writes nothing anywhere.

    Returns {'summary': {...counts...}, 'issues': [ {row, key, column,
    source_value, reference_value, status}, ... ]}.
    """
    allow_dates = bool(plan.get('allow_dates', False))
    key_col = source['headers'].index(plan['key'])
    ref_key_col = reference['headers'].index(plan['ref_key'])
    compare = _parse_selected_columns(plan.get('selected_columns'), source['headers'])
    src_keys = normalized_keys(source, key_col, allow_dates=allow_dates)
    ref_keys = normalized_keys(reference, ref_key_col, allow_dates=allow_dates)
    ref_index = {}
    ref_dup_keys = set()
    for j, k in enumerate(ref_keys):
        if not k:
            continue
        if k in ref_index:
            ref_dup_keys.add(k)
        else:
            ref_index[k] = j
    src_idx = {c: source['headers'].index(c) for c in compare}
    ref_idx = {c: reference['headers'].index(c) for c in compare}

    def disp(value):
        return '' if value is None else str(value)

    issues = []
    matched_rows = mismatch_rows = missing_rows = 0
    duplicate_ref_rows = blank_key_rows = 0
    cells_compared = cells_mismatch = 0
    used_ref = set()
    for i, row in enumerate(source['data']):
        excel_row = source['header_row'] + 1 + i
        k = src_keys[i]
        key_disp = disp(row[key_col])
        if not k:
            blank_key_rows += 1
            issues.append({'row': excel_row, 'key': key_disp, 'column': '', 'source_value': '', 'reference_value': '', 'status': 'Khóa trống'})
            continue
        if k in ref_dup_keys:
            duplicate_ref_rows += 1
            used_ref.add(k)
            issues.append({'row': excel_row, 'key': key_disp, 'column': '', 'source_value': '', 'reference_value': '', 'status': 'Khóa trùng trong file đối chiếu'})
            continue
        j = ref_index.get(k)
        if j is None:
            missing_rows += 1
            issues.append({'row': excel_row, 'key': key_disp, 'column': '', 'source_value': '', 'reference_value': '', 'status': 'Không có trong file đối chiếu'})
            continue
        used_ref.add(k)
        row_bad = False
        for col_name in compare:
            cells_compared += 1
            if not _verify_cell_equal(source, i, src_idx[col_name], reference, j, ref_idx[col_name], allow_dates):
                cells_mismatch += 1
                row_bad = True
                issues.append({'row': excel_row, 'key': key_disp, 'column': col_name,
                               'source_value': disp(row[src_idx[col_name]]),
                               'reference_value': disp(reference['data'][j][ref_idx[col_name]]),
                               'status': 'Lệch'})
        if row_bad:
            mismatch_rows += 1
        else:
            matched_rows += 1
    extra_ref_keys = [k for k in ref_index if k not in used_ref]
    summary = {
        'action': 'verify',
        'source_rows': len(source['data']),
        'reference_rows': len(reference['data']),
        'compared_columns': len(compare),
        'matched_rows': matched_rows,
        'mismatch_rows': mismatch_rows,
        'missing_rows': missing_rows,
        'duplicate_ref_rows': duplicate_ref_rows,
        'blank_key_rows': blank_key_rows,
        'extra_ref_rows': len(extra_ref_keys),
        'reference_duplicate_keys': len(ref_dup_keys),
        'cells_compared': cells_compared,
        'cells_mismatch': cells_mismatch,
    }
    return {'summary': summary, 'issues': issues, 'extra_ref_keys': extra_ref_keys}


_VERIFY_USER_COLS = (1, 2, 3, 4)  # Khóa, Cột, Giá trị file gốc, Giá trị file đối chiếu
# Per-action report CSV schema: (header_user_from, data_user_cols, data_user_from)
# Keep fixed system headers/columns untouched while neutralizing user-controlled names and cells.
_REPORT_CSV_SCHEMAS = {
    'verify': (None, _VERIFY_USER_COLS, None),  # Khóa, Cột, Giá trị gốc, Giá trị đối chiếu
    'scan': (None, (1, 3), None),               # Cột, Giá trị (giữ Dòng và Loại vấn đề)
    'dedupe': (6, (5,), 6),                     # Header[6:] (compare_cols); data[5] (Cột xung đột) + data[6:] (values)
}
_VERIFY_FORMULA_TRIGGERS = ('=', '+', '-', '@')
_VERIFY_CONTROL_PREFIXES = ('\t', '\r', '\n')
_SAFE_SIGNED_NUM_RE = re.compile(
    r'[+-](?:'
    r'\d{1,3}(?:\.\d{3})+(?:,\d+)?'
    r'|\d{1,3}(?:,\d{3})+(?:\.\d+)?'
    r'|\d+(?:[.,]\d+)?'
    r'|\.\d+'
    r'|(?:\d+(?:\.\d+)?|\.\d+)[eE][+-]?\d+'
    r')'
)


def _neutralize_verify_csv_cell(value: str) -> str:
    if not value:
        return value
    if value[0] in _VERIFY_CONTROL_PREFIXES:
        return "'" + value
    stripped = value.lstrip()
    if not stripped or stripped[0] not in _VERIFY_FORMULA_TRIGGERS:
        return value
    if stripped[0] in ('+', '-') and _SAFE_SIGNED_NUM_RE.fullmatch(value.strip(' ')):
        return value
    return "'" + value


_SPLIT_CSV_SCHEMA = (0, (), 0)  # Split CSVs are pure user data: neutralize formula triggers on all headers/cells


def _sanitize_csv_bytes_with_schema(raw: bytes, schema: tuple, preserve_dialect: bool = False) -> bytes:
    header_from, data_cols, data_from = schema
    text = raw.decode('utf-8-sig')
    dialect = _sniff_csv_dialect(text) if preserve_dialect else csv.excel
    out = io.StringIO(newline='')
    writer = csv.writer(out, dialect=dialect)
    for row_idx, row in enumerate(csv.reader(io.StringIO(text, newline=''), dialect=dialect)):
        if row_idx == 0:
            if header_from is not None:
                row = [
                    _neutralize_verify_csv_cell(cell) if col_idx >= header_from else cell
                    for col_idx, cell in enumerate(row)
                ]
        else:
            row = [
                _neutralize_verify_csv_cell(cell)
                if (col_idx in data_cols or (data_from is not None and col_idx >= data_from))
                else cell
                for col_idx, cell in enumerate(row)
            ]
        writer.writerow(row)
    return out.getvalue().encode('utf-8-sig')


def sanitize_report_csv_bytes(raw: bytes, action: str = 'verify') -> bytes:
    """Neutralize formula-shaped input cells for spreadsheet viewing on
    supported report CSVs (verify, scan, dedupe) without touching the
    canonical on-disk CSV, JSON twin, or output_sha256.
    """
    # shortcut: buffers full report CSV in memory (capped at 20k rows by app.py), stream if row cap increases.
    schema = _REPORT_CSV_SCHEMAS.get(action)
    if not schema:
        return raw
    return _sanitize_csv_bytes_with_schema(raw, schema)


def sanitize_split_csv_bytes(raw: bytes) -> bytes:
    """Neutralize formula-shaped headers and cells in a split CSV for safe
    spreadsheet download without modifying canonical on-disk split files.
    """
    return _sanitize_csv_bytes_with_schema(raw, _SPLIT_CSV_SCHEMA, preserve_dialect=True)


def sanitize_verify_csv_bytes(raw: bytes) -> bytes:
    return sanitize_report_csv_bytes(raw, action='verify')


def safe_report_csv_for_open(csv_path, action: str = 'verify', safe_dir=None) -> Path:
    """Create (or reuse) a spreadsheet-safe copy of a canonical verify/scan/dedupe
    CSV under WORK/run-<action>-open so Desktop GUI never opens the raw report
    CSV directly in Excel. Never modifies csv_path.
    """
    src = Path(csv_path).resolve(strict=True)
    default_subdir = 'run-verify-open' if action == 'verify' else f'run-{action}-open'
    out_dir = (Path(safe_dir) if safe_dir is not None else (WORK / default_subdir)).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_bytes = sanitize_report_csv_bytes(src.read_bytes(), action=action)
    path_key = hashlib.sha256(os.path.normcase(str(src)).encode('utf-8')).hexdigest()[:12]
    base = f'{src.stem}_{path_key}_safe'
    target = out_dir / f'{base}.csv'
    try:
        if target.exists() and target.read_bytes() == safe_bytes:
            return target
    except OSError:
        pass
    tmp = out_dir / f'{base}.{uuid.uuid4().hex[:6]}.tmp'
    try:
        tmp.write_bytes(safe_bytes)
        try:
            os.replace(tmp, target)
            return target
        except PermissionError:
            # Windows Excel locks an already-open CSV; publish under a fresh name.
            alt = out_dir / f'{base}_{uuid.uuid4().hex[:6]}.csv'
            os.replace(tmp, alt)
            return alt
    finally:
        tmp.unlink(missing_ok=True)


def safe_verify_csv_for_open(csv_path, safe_dir=None) -> Path:
    return safe_report_csv_for_open(csv_path, action='verify', safe_dir=safe_dir)


def safe_split_dir_for_open(split_dir, safe_dir=None) -> Path:
    """Create (or reuse) a spreadsheet-safe mirror of a canonical split folder
    under WORK/run-split-open so Desktop GUI never opens raw split CSVs in
    Excel. Preserves index.json and never modifies split_dir.
    """
    src = Path(split_dir).resolve(strict=True)
    if not src.is_dir():
        raise ValueError(f'Không phải thư mục kết quả split: {src}')
    out_root = (Path(safe_dir) if safe_dir is not None else (WORK / 'run-split-open')).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    path_key = hashlib.sha256(os.path.normcase(str(src)).encode('utf-8')).hexdigest()[:12]
    base = f'{src.name}_{path_key}_safe'
    target = out_root / base
    expected = {
        p.name: (sanitize_split_csv_bytes(p.read_bytes()) if p.suffix.lower() == '.csv' else p.read_bytes())
        for p in sorted(src.iterdir())
        if p.is_file()
    }
    try:
        if target.is_dir():
            existing = {p.name: p for p in target.iterdir() if p.is_file()}
            if set(existing) == set(expected) and all(existing[n].read_bytes() == b for n, b in expected.items()):
                return target
    except OSError:
        pass
    dest = target
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for name, data in expected.items():
            dst_file = dest / name
            tmp = dest / f'.{name}.{uuid.uuid4().hex[:6]}.tmp'
            try:
                tmp.write_bytes(data)
                os.replace(tmp, dst_file)
            finally:
                tmp.unlink(missing_ok=True)
        return dest
    except PermissionError:
        # Windows Excel locks an already-open CSV inside dest; publish into a fresh sibling folder.
        alt = out_root / f'{base}_{uuid.uuid4().hex[:6]}'
        alt.mkdir(parents=True, exist_ok=True)
        for name, data in expected.items():
            (alt / name).write_bytes(data)
        return alt


def resolve_gui_open_path(output_path, action=None, safe_dir=None) -> Path:
    """Resolve the path Desktop GUI hands to os.startfile.

    Verify, scan, and dedupe CSV reports (plus split output folders) open via
    sanitized copies; other outputs (XLSX) open directly as before.
    """
    target = Path(output_path)
    if target.suffix.lower() == '.csv' and action in _REPORT_CSV_SCHEMAS:
        return safe_report_csv_for_open(target, action=action, safe_dir=safe_dir)
    if action == 'split' and target.is_dir():
        return safe_split_dir_for_open(target, safe_dir=safe_dir)
    return target


SCAN_ISSUE_CAP = 5000
_EXCEL_ERROR_LITERALS = frozenset(('#DIV/0!', '#N/A', '#VALUE!', '#REF!', '#NAME?', '#NUM!', '#NULL!', '#GETTING_DATA'))


def run_scan(source, plan):
    """F4 data health scan: read-only quality checks over ONE snapshot.

    Checks (keys normalized exactly like verify: NFC + trim + casefold):
    duplicate keys, blank keys, blank cells in the selected columns,
    Excel error literals, and leading/trailing whitespace in text
    cells. Writes nothing anywhere. Returns {'summary', 'issues'} with
    issues capped at SCAN_ISSUE_CAP (the summary always counts all).
    """
    allow_dates = bool(plan.get('allow_dates', False))
    key_name = plan.get('key') or ''
    key_col = source['headers'].index(key_name) if key_name else None
    checked = _parse_selected_columns(plan.get('selected_columns'), source['headers'])
    checked_idx = {c: source['headers'].index(c) for c in checked}

    def disp(value):
        return '' if value is None else str(value)

    issues = []
    issues_total = 0

    def add(row_no, column, kind, value):
        nonlocal issues_total
        issues_total += 1
        if len(issues) < SCAN_ISSUE_CAP:
            issues.append({'row': row_no, 'column': column, 'type': kind, 'value': value})

    duplicate_groups = duplicate_rows = blank_key_rows = 0
    if key_col is not None:
        norm = normalized_keys(source, key_col, allow_dates=allow_dates)
        seen = {}
        for i, k in enumerate(norm):
            if not k:
                blank_key_rows += 1
                add(source['header_row'] + 1 + i, key_name, 'Khóa trống', disp(source['data'][i][key_col]))
            elif k in seen:
                duplicate_rows += 1
                if seen[k] == 1:
                    duplicate_groups += 1
                seen[k] += 1
                add(source['header_row'] + 1 + i, key_name, 'Khóa trùng', disp(source['data'][i][key_col]))
            else:
                seen[k] = 1
    blank_cells = error_cells = whitespace_cells = 0
    for i, row in enumerate(source['data']):
        row_no = source['header_row'] + 1 + i
        for col_name, idx in checked_idx.items():
            value = row[idx]
            text = disp(value)
            stripped = text.strip()
            if not stripped:
                blank_cells += 1
                add(row_no, col_name, 'Ô trống', text)
            elif stripped in _EXCEL_ERROR_LITERALS:
                error_cells += 1
                add(row_no, col_name, 'Ô lỗi Excel', text)
            elif isinstance(value, str) and text != stripped:
                whitespace_cells += 1
                add(row_no, col_name, 'Thừa khoảng trắng', text)
    summary = {
        'action': 'scan',
        'source_rows': len(source['data']),
        'key_column': key_name,
        'checked_columns': len(checked),
        'duplicate_groups': duplicate_groups,
        'duplicate_rows': duplicate_rows,
        'blank_key_rows': blank_key_rows,
        'blank_cells': blank_cells,
        'error_cells': error_cells,
        'whitespace_cells': whitespace_cells,
        'issues_total': issues_total,
        'issues_truncated': issues_total > len(issues),
    }
    return {'summary': summary, 'issues': issues}


DEDUPE_DEFAULT_THRESHOLD = 0.85
DEDUPE_WINDOW = 100
DEDUPE_MAX_GROUPS_REPORT = 1000
DEDUPE_MAX_COMPARISONS = 5_000_000


def _dedupe_normalize(value, fold):
    """Comparison form of one cell for F6: the shared key
    normalization (NFC + trim + casefold), internal whitespace
    collapsed, and — when fold is on — Vietnamese diacritics removed
    ('đ' mapped explicitly first: it does NOT decompose under NFD).
    The report always shows the RAW value; this form is only ever
    used for scoring."""
    text = ' '.join(str(key_value(value)).split())
    if fold:
        text = text.replace('đ', 'd')
        text = ''.join(c for c in unicodedata.normalize('NFD', text)
                       if unicodedata.category(c) != 'Mn')
    return text


def _dice_multiset(a, b):
    """Dice coefficient over character bigrams as MULTISETS
    (Counter), so repeated bigrams count fully — the set form makes
    '100' and '1000' identical (1.0); the multiset form gives 0.8."""
    if a == b:
        return 1.0
    if len(a) < 2 or len(b) < 2:
        return 0.0
    from collections import Counter
    ca = Counter(a[i:i + 2] for i in range(len(a) - 1))
    cb = Counter(b[i:i + 2] for i in range(len(b) - 1))
    inter = sum((ca & cb).values())
    return 2 * inter / (sum(ca.values()) + sum(cb.values()))


def _dedupe_is_numeric_cell(value):
    """C1 cell test: numeric by the app's number() semantics, EXCEPT
    identifier-like digit strings (leading zero, or longer than 6
    digits) which are text identifiers — customer codes, phone
    numbers — not measurements."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    text = str(value).strip()
    if not text:
        return False
    if text.isdigit() and (len(text) > 6 or (len(text) > 1 and text.startswith('0'))):
        return False
    try:
        number(value)
        return True
    except Exception:
        return False


def run_dedupe(source, plan):
    """F6 fuzzy dedupe — ANALYSIS ONLY, read-only. Finds groups of
    rows whose compared columns are similar (multiset bigram Dice
    over normalized text) and reports them for a human to judge.
    Nothing is deleted or modified, ever, in v1.

    Blocking is a sorted-neighborhood window (DEDUPE_WINDOW), NOT an
    exhaustive all-pairs scan; the comparison budget
    DEDUPE_MAX_COMPARISONS aborts the run instead of producing a
    partial-looking report (CTO C5). min_pair_score is the minimum
    over the pairs ACTUALLY EVALUATED inside each group (CTO C4).
    """
    threshold = float(plan.get('threshold', DEDUPE_DEFAULT_THRESHOLD))
    fold = bool(plan.get('fold_diacritics', True))
    compare_cols = [plan['key']] + _parse_selected_columns(plan.get('selected_columns'), source['headers'])
    compare_idx = [source['headers'].index(c) for c in compare_cols]
    data = source['data']

    # C1: refuse a fuzzy column that is mostly numbers.
    for col_name, idx in zip(compare_cols, compare_idx):
        nonblank = [row[idx] for row in data if str(row[idx] or '').strip()]
        if nonblank:
            numeric_share = sum(1 for v in nonblank if _dedupe_is_numeric_cell(v)) / len(nonblank)
            if numeric_share >= 0.8:
                raise ValueError(f'Cột "{col_name}" chủ yếu là số — không dùng để so sánh tương đồng '
                                 '(số gần giống nhau về ký tự nhưng khác hẳn về nghĩa). '
                                 'Hãy bỏ cột này khỏi danh sách so sánh.')

    strings = []
    for row in data:
        parts = [_dedupe_normalize(row[idx], fold) for idx in compare_idx]
        strings.append('␟'.join(parts))
    blank_rows = sum(1 for s in strings if not s.replace('␟', '').strip())
    live = [i for i, s in enumerate(strings) if s.replace('␟', '').strip()]

    # Budget first (C5): the window cost is known before evaluating.
    n = len(live)
    expected = sum(min(DEDUPE_WINDOW, n - 1 - pos) for pos in range(n))
    if expected > DEDUPE_MAX_COMPARISONS:
        raise ValueError(f'Phân tích nghi trùng cần khoảng {expected} phép so sánh, vượt ngân sách '
                         f'{DEDUPE_MAX_COMPARISONS} — đã dừng, không xuất báo cáo dở dang.')

    order = sorted(live, key=lambda i: strings[i])
    parent = {i: i for i in live}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    # Precompute bigram dicts & lengths once per live row so the window loop
    # never rebuilds Counters per pair and skips mathematically impossible pairs.
    bg_dicts = {}
    bg_lens = {}
    for i in live:
        s = strings[i]
        slen = len(s)
        if slen < 2:
            bg_dicts[i] = None
            bg_lens[i] = 0
        else:
            d = {}
            for k in range(slen - 1):
                g = s[k:k + 2]
                d[g] = d.get(g, 0) + 1
            bg_dicts[i] = d
            bg_lens[i] = slen - 1

    edges = []
    comparisons = 0
    for pos, i in enumerate(order):
        si = strings[i]
        ca = bg_dicts[i]
        la = bg_lens[i]
        for j in order[pos + 1: pos + 1 + DEDUPE_WINDOW]:
            comparisons += 1
            sj = strings[j]
            if si == sj:
                score = 1.0
            else:
                lb = bg_lens[j]
                if la == 0 or lb == 0:
                    continue
                if 2 * (la if la < lb else lb) + 1e-12 < threshold * (la + lb):
                    continue
                cb = bg_dicts[j]
                small, big = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
                inter = 0
                for g, cnt in small.items():
                    bc = big.get(g)
                    if bc:
                        inter += cnt if cnt < bc else bc
                score = 2 * inter / (la + lb)
            if score >= threshold:
                edges.append((i, j, score))
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[ri] = rj
    members = {}
    for i in live:
        members.setdefault(find(i), []).append(i)
    groups_idx = [sorted(v) for v in members.values() if len(v) > 1]
    edge_set = {(min(i, j), max(i, j)): s for i, j, s in edges}

    def disp(value):
        return '' if value is None else str(value)

    other_idx = [k for k in range(len(source['headers'])) if k not in compare_idx]
    groups = []
    report_rows = []
    for gi, idxs in enumerate(sorted(groups_idx, key=lambda v: v[0]), start=1):
        # C4: min over pairs actually evaluated inside the group —
        # all intra-group pairs for small groups; for very large
        # groups only the forming edges, flagged as partial.
        if len(idxs) <= 200:
            scores = [_dice_multiset(strings[a], strings[b])
                      for x, a in enumerate(idxs) for b in idxs[x + 1:]]
            min_score = min(scores) if scores else 1.0
            min_partial = False
        else:
            scores = [s for (a, b), s in edge_set.items() if a in idxs and b in idxs]
            min_score = min(scores) if scores else threshold
            min_partial = True
        idx_set = set(idxs)
        group_edges = [s for (a, b), s in edge_set.items() if a in idx_set and b in idx_set]
        kind = 'exact' if group_edges and all(s == 1.0 for s in group_edges) else 'fuzzy'
        conflicting = []
        for k in other_idx:
            vals = {key_value(data[i][k]) for i in idxs}
            if len(vals) > 1:
                conflicting.append(source['headers'][k])
        gid = f'G{gi:03d}'
        groups.append({'group': gid, 'rows': [source['header_row'] + 1 + i for i in idxs],
                       'type': kind, 'min_pair_score': round(min_score, 3),
                       'min_pair_partial': min_partial,
                       'conflict': bool(conflicting), 'conflicting_columns': conflicting})
        for i in idxs:
            report_rows.append({'group': gid, 'row': source['header_row'] + 1 + i,
                                'type': kind, 'min_score': round(min_score, 3),
                                'conflict': 'Có' if conflicting else '',
                                'conflict_columns': ', '.join(conflicting),
                                'values': [disp(data[i][k]) for k in compare_idx]})
    groups_total = len(groups)
    truncated = groups_total > DEDUPE_MAX_GROUPS_REPORT
    if truncated:
        keep_rows = {g['group'] for g in groups[:DEDUPE_MAX_GROUPS_REPORT]}
        groups = groups[:DEDUPE_MAX_GROUPS_REPORT]
        report_rows = [r for r in report_rows if r['group'] in keep_rows]
    summary = {
        'action': 'dedupe',
        'source_rows': len(data),
        'compare_columns': compare_cols,
        'threshold': threshold,
        'fold_diacritics': fold,
        'blocking': f'sorted-window W={DEDUPE_WINDOW} (không exhaustive)',
        'comparisons': comparisons,
        'groups_total': groups_total,
        'groups_reported': len(groups),
        'groups_truncated': truncated,
        'rows_in_groups': sum(len(g['rows']) for g in groups),
        'exact_groups': sum(1 for g in groups if g['type'] == 'exact'),
        'fuzzy_groups': sum(1 for g in groups if g['type'] == 'fuzzy'),
        'conflict_groups': sum(1 for g in groups if g['conflict']),
        'blank_rows': blank_rows,
    }
    return {'summary': summary, 'rows': report_rows, 'groups': groups}


SPLIT_MAX_GROUPS = 200


_WINDOWS_RESERVED_STEMS = frozenset(
    {'CON', 'PRN', 'AUX', 'NUL'} | {f'COM{i}' for i in range(1, 10)} | {f'LPT{i}' for i in range(1, 10)})


def _split_filename(display, used):
    """Windows-safe CSV filename for one split group: forbidden and
    control characters become '_', trailing dots/spaces are trimmed
    (Windows strips them silently, which would break the manifest),
    reserved device stems (CON, NUL, COM1...) get a prefix, the base
    is capped at 60 chars, and collisions get a numeric suffix. The
    blank group is named 'trong'."""
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', str(display or ''))
    base = base.strip().rstrip('. ').strip()[:60].rstrip('. ').strip()
    if not base:
        base = 'nhom'
    if base.split('.')[0].upper() in _WINDOWS_RESERVED_STEMS:
        base = 'nhom_' + base
    name = base + '.csv'
    n = 2
    while name.lower() in used:
        name = f'{base}_{n}.csv'
        n += 1
    used.add(name.lower())
    return name


def plan_split_groups(source, plan):
    """F2a split planning (pure, read-only): group row indices by the
    normalized split-column key. Returns {'summary', 'groups'} where
    each group is {'value' (first-seen display), 'filename', 'rows'}.
    Raises when the group count exceeds SPLIT_MAX_GROUPS."""
    allow_dates = bool(plan.get('allow_dates', False))
    key_col = source['headers'].index(plan['key'])
    norm = normalized_keys(source, key_col, allow_dates=allow_dates)
    order = []
    by_key = {}
    for i, k in enumerate(norm):
        if k not in by_key:
            by_key[k] = {'value': '' if source['data'][i][key_col] is None else str(source['data'][i][key_col]),
                         'rows': []}
            order.append(k)
        by_key[k]['rows'].append(i)
    if len(order) > SPLIT_MAX_GROUPS:
        raise ValueError(f'Quá nhiều nhóm để tách ({len(order)} > {SPLIT_MAX_GROUPS}); hãy lọc bớt dữ liệu trước khi tách.')
    used = set()
    groups = []
    for k in order:
        g = by_key[k]
        display = g['value'] if k else '(trống)'
        groups.append({'value': display,
                       'filename': _split_filename('trong' if not k else g['value'], used),
                       'rows': g['rows']})
    summary = {'action': 'split', 'source_rows': len(source['data']),
               'split_column': plan['key'], 'groups': len(groups),
               'group_counts': {g['value']: len(g['rows']) for g in groups}}
    return {'summary': summary, 'groups': groups}


def escape_criteria(cell):
    return f'SUBSTITUTE(SUBSTITUTE(SUBSTITUTE({cell},"~","~~"),"*","~*"),"?","~?")'


def _prepare_lookup(source, reference, plan, rows, keys, stats, helper):
    """Build helper/result data and MATCH formulas for one lookup plan.

    Returns (headers, formulas, stats, sheets); caller keeps sheet order.
    `rows` is intentionally mutated in place for in-place targets.
    """
    allow_dates = bool(plan.get('allow_dates', False))
    sheets = []
    formulas = []
    if ',' in str(plan.get('ref_key') or ''):
        ref_key_cols = [c.strip() for c in plan['ref_key'].split(',') if c.strip()]
        ref_col = reference['headers'].index(ref_key_cols[0])
        ref_keys = _composite_keys(reference, ref_key_cols, allow_dates=allow_dates)
    else:
        ref_col = reference['headers'].index(plan['ref_key'])
        ref_keys = normalized_keys(reference, ref_col, allow_dates=allow_dates)
    val_col = reference['headers'].index(plan['ref_value'])
    groups = collections.defaultdict(list)
    for i, key in enumerate(ref_keys):
        if key:
            groups[key].append(reference['data'][i][val_col])
    table = [['Khoa_chuan_hoa', 'Gia_tri']]
    for key, values in groups.items():
        if len(values) == 1:
            table.append([key, values[0]])
    if len(table) == 1:
        table.append(['', None])
    clean_output = bool(plan.get('clean_output', False))
    if clean_output:
        max_helper_len = max(len(table), len(keys) + 1)
        helper_rows = []
        for r in range(max_helper_len):
            row_ab = table[r] if r < len(table) else ['', None]
            key_d = 'Khoa_nguon' if r == 0 else (keys[r - 1] if r - 1 < len(keys) else '')
            helper_rows.append([row_ab[0], row_ab[1], '', key_d])
        sheets.append({'name': helper, 'rows': helper_rows, 'formulas': [], 'formats': []})
        target_col_name = plan.get('value')
        if target_col_name and target_col_name in source['headers']:
            headers = list(source['headers'])
            value_result_col = headers.index(target_col_name) + 1
            inplace_target = True
        else:
            val_label = plan.get('ref_value', 'Giá trị đối chiếu')
            label = f'{val_label} (đối chiếu)' if val_label in source['headers'] else val_label
            unique = label
            while unique in source['headers']:
                unique += ' (mới)'
            headers = source['headers'] + [unique]
            value_result_col = len(headers)
            inplace_target = False
        stats.update(matched=0, missing=0, duplicate=0)
        for i, (row, key) in enumerate(zip(rows, keys), 2):
            status = 'KHOP'
            if not key:
                status = 'KHOA_TRONG'
            elif key not in groups:
                status = 'KHONG_TIM_THAY'
            elif len(groups[key]) > 1:
                status = 'KHOA_TRUNG'
            if status == 'KHOP':
                stats['matched'] += 1
                last = len(table)
                match = f'MATCH({escape_criteria(f"\'{helper}\'!$D${i}")},\'{helper}\'!$A$2:$A${last},0)'
                result = f'INDEX(\'{helper}\'!$B$2:$B${last},{match})'
                formula = f'=IF({result}="","",{result})'
                expected = groups[key][0]
                formulas.append({'row': i, 'col': value_result_col, 'formula': formula, 'expected': expected if expected is not None else ''})
            elif status == 'KHOA_TRUNG':
                stats['duplicate'] += 1
            else:
                stats['missing'] += 1
            if inplace_target:
                row[value_result_col - 1] = None
            else:
                row.append(None)
        stats['reference_duplicate_keys'] = sum(len(v) > 1 for v in groups.values())
    else:
        sheets.append({'name': helper, 'rows': table, 'formulas': [], 'formats': []})
        extra_headers = []
        for label in ('Giá trị đối chiếu', 'Trạng thái đối chiếu', 'Khóa chuẩn hóa'):
            unique = label
            while unique in source['headers'] or unique in extra_headers:
                unique += ' (mới)'
            extra_headers.append(unique)
        headers = source['headers'] + extra_headers
        key_result_col = len(headers)
        value_result_col = len(headers) - 2
        stats.update(matched=0, missing=0, duplicate=0)
        for i, (row, key) in enumerate(zip(rows, keys), 2):
            status = 'KHOP'
            if not key:
                status = 'KHOA_TRONG'
            elif key not in groups:
                status = 'KHONG_TIM_THAY'
            elif len(groups[key]) > 1:
                status = 'KHOA_TRUNG'
            if status == 'KHOP':
                stats['matched'] += 1
                last = len(table)
                match = f'MATCH({escape_criteria(column_name(key_result_col)+str(i))},\'{helper}\'!$A$2:$A${last},0)'
                result = f'INDEX(\'{helper}\'!$B$2:$B${last},{match})'
                formula = f'=IF({result}="","",{result})'
                expected = groups[key][0]
                formulas.append({'row': i, 'col': value_result_col, 'formula': formula, 'expected': expected if expected is not None else ''})
            elif status == 'KHOA_TRUNG':
                stats['duplicate'] += 1
            else:
                stats['missing'] += 1
            row.extend([None, status, key])
        stats['reference_duplicate_keys'] = sum(len(v) > 1 for v in groups.values())
    return headers, formulas, stats, sheets


def _order_summary_keys(raw_keys, counts, value_score_fn, plan):
    ordered = list(raw_keys)
    sort_by = str(plan.get('sort_by') or '').strip()
    limit = plan.get('limit')
    has_limit = isinstance(limit, int) and not isinstance(limit, bool) and limit > 0
    if not sort_by and not has_limit:
        return ordered
    sort_key = sort_by or 'value'
    sort_order = str(plan.get('sort_order') or ('desc' if (has_limit or sort_key != 'key') else 'asc')).strip().lower()
    desc = sort_order == 'desc'
    if sort_key in ('key', 'Nhom_chuan_hoa'):
        ordered.sort(key=lambda k: unicodedata.normalize('NFC', str(k)).casefold(), reverse=desc)
    elif sort_key in ('count', 'So_dong'):
        ordered.sort(key=lambda k: counts[k], reverse=desc)
    else:
        ordered.sort(key=lambda k: value_score_fn(k, sort_key), reverse=desc)
    if has_limit:
        ordered = ordered[:limit]
    return ordered


def _is_summary_footer_row(row):
    """Detect printed total rows or trailing administrative signature lines."""
    non_empty = [str(v).strip() for v in row if v is not None and str(v).strip() != '']
    if not non_empty:
        return False
    text = ' '.join(v.lower() for v in non_empty)
    if any(marker in text for marker in ('tổng cộng', 'tong cong', 'tổng:', 'tong:')):
        return True
    return len(non_empty) <= 2 and any(
        any(sig in c.lower() for sig in ('người lập biểu', 'trưởng khoa', 'hiệu trưởng', 'giám đốc', 'ngày ... tháng', 'ngày   tháng'))
        for c in non_empty
    )


def _prepare_summary_ext(source, plan, rows, keys, stats, helper, lenient_nums, dot_thousands):
    """F3 generalized summary: composite group keys (already joined in
    `keys` by prepare_sheets), several value columns sharing one
    aggregation, and the count/min/max aggregations. Same guarded
    block-formula pattern as the legacy path; expectations are
    computed independently in Python."""
    agg = plan.get('agg', 'sum')
    value_cols = []
    if agg != 'count':
        value_cols = [plan['value']] + _parse_selected_columns(plan.get('selected_columns'), source['headers'])
    if len(value_cols) > 24:
        raise ValueError('Tổng hợp tối đa 24 cột giá trị trong một lần chạy.')
    value_idx = [source['headers'].index(c) for c in value_cols]
    counts = collections.Counter()
    grouped = collections.defaultdict(lambda: [[] for _ in value_cols])
    table = [['Nhom_chuan_hoa'] + value_cols]
    skipped_total_rows = 0
    for row, key in zip(rows, keys):
        if not key:
            if _is_summary_footer_row(row):
                skipped_total_rows += 1
                continue
            raise ValueError('Cột nhóm có khóa trống; cần xử lý rõ trước khi tổng hợp.')
        counts[key] += 1
        for j, idx in enumerate(value_idx):
            grouped[key][j].append(float(number(row[idx], lenient=lenient_nums, dot_thousands=dot_thousands)))
    stats['total_rows_skipped'] = skipped_total_rows
    label = {'sum': 'Tong', 'avg': 'Trung_binh', 'min': 'Nho_nhat', 'max': 'Lon_nhat'}[agg] if agg != 'count' else ''
    headers = ['Nhom_chuan_hoa', 'So_dong'] + [f'{label}_{c}' for c in value_cols]
    fn = {'sum': 'SUM', 'avg': 'AVERAGE', 'min': 'MIN', 'max': 'MAX'}[agg] if agg != 'count' else ''
    def _ext_score(k, col_name):
        if agg == 'count' or not value_cols:
            return counts[k]
        j = value_cols.index(col_name) if col_name in value_cols else 0
        vals = grouped[k][j]
        return {'sum': sum(vals), 'avg': sum(vals) / len(vals), 'min': min(vals), 'max': max(vals)}[agg]
    ordered_keys = _order_summary_keys(counts.keys(), counts, _ext_score, plan)
    formulas = []
    out_rows = []
    for i, key in enumerate(ordered_keys, 2):
        out_rows.append([key] + [None] * (1 + len(value_cols)))
        first = len(table) + 1
        block = list(zip(*(grouped[key][j] for j in range(len(value_cols))))) if value_cols else [()] * counts[key]
        table.extend([key] + list(vals) for vals in block)
        last = len(table)
        guard = f"A{i}='{helper}'!$A${first}"
        formulas.append({'row': i, 'col': 2, 'formula': f"=IF({guard},COUNTA('{helper}'!$A${first}:$A${last}),NA())", 'expected': counts[key]})
        for j in range(len(value_cols)):
            letter = chr(ord('B') + j)
            vals = grouped[key][j]
            expected = {'sum': sum(vals), 'avg': sum(vals) / len(vals), 'min': min(vals), 'max': max(vals)}[agg]
            formulas.append({'row': i, 'col': 3 + j,
                             'formula': f"=IF({guard},{fn}('{helper}'!${letter}${first}:${letter}${last}),NA())",
                             'expected': float(expected)})
    helper_sheet = {'name': helper, 'rows': table, 'formulas': [], 'formats': []}
    primary_total = sum(sum(grouped[k][0]) for k in ordered_keys) if value_cols else Decimal(0)
    stats.update(groups=len(ordered_keys), independent_total=str(primary_total), agg=agg,
                 group_columns=plan.get('key', ''), value_columns=', '.join(value_cols))
    if len(ordered_keys) != len(counts):
        stats['groups_before_limit'] = len(counts)
    return headers, out_rows, formulas, helper_sheet


def _prepare_summary(source, plan, rows, keys, stats, helper, lenient_nums, dot_thousands):
    """Summary branch of prepare_sheets: group rows by the normalized
    key, build the helper value table and the COUNT/SUM|AVERAGE
    formulas with independently computed expectations."""
    if ',' in str(plan.get('key') or '') or bool(_parse_selected_columns(plan.get('selected_columns'), source['headers'])) \
            or plan.get('agg') in ('count', 'min', 'max'):
        return _prepare_summary_ext(source, plan, rows, keys, stats, helper, lenient_nums, dot_thousands)
    formulas = []
    value_col = source['headers'].index(plan['value'])
    totals = collections.defaultdict(lambda: Decimal(0))
    counts = collections.Counter()
    grouped = collections.defaultdict(list)
    table = [['Nhom_chuan_hoa', 'Gia_tri']]
    skipped_total_rows = 0
    for row, key in zip(rows, keys):
        if not key:
            if _is_summary_footer_row(row):
                # A printed total or trailing signature row is not a data group.
                skipped_total_rows += 1
                continue
            raise ValueError('Cột nhóm có khóa trống; cần xử lý rõ trước khi tổng hợp.')
        val_num = number(row[value_col], lenient=lenient_nums, dot_thousands=dot_thousands)
        totals[key] += val_num
        counts[key] += 1
        grouped[key].append(float(val_num))
    stats['total_rows_skipped'] = skipped_total_rows
    agg = plan.get('agg', 'sum')
    headers = ['Nhom_chuan_hoa', 'So_dong', 'Trung_binh' if agg == 'avg' else 'Tong']
    def _legacy_score(k, _col):
        return (totals[k] / counts[k]) if agg == 'avg' else totals[k]
    ordered_keys = _order_summary_keys(totals.keys(), counts, _legacy_score, plan)
    rows = []
    for i, key in enumerate(ordered_keys, 2):
        number(totals[key], lenient=lenient_nums, dot_thousands=dot_thousands)
        rows.append([key, None, None])
        first = len(table) + 1
        table.extend([key, value] for value in grouped[key])
        last = len(table)
        guard = f'A{i}=\'{helper}\'!$A${first}'
        values = f"'{helper}'!$B${first}:$B${last}"
        formulas.extend([
            {'row': i, 'col': 2, 'formula': f'=IF({guard},COUNT({values}),NA())', 'expected': counts[key]},
            {'row': i, 'col': 3, 'formula': f'=IF({guard},AVERAGE({values}),NA())' if agg == 'avg' else f'=IF({guard},SUM({values}),NA())', 'expected': (float(totals[key]) / counts[key]) if agg == 'avg' else float(totals[key])},
        ])
    helper_sheet = {'name': helper, 'rows': table, 'formulas': [], 'formats': []}
    stats.update(groups=len(ordered_keys), independent_total=str(sum(totals[k] for k in ordered_keys)), agg=agg)
    if len(ordered_keys) != len(totals):
        stats['groups_before_limit'] = len(totals)
    return headers, rows, formulas, helper_sheet


def _match_filter_cell(raw_val, crit, lenient_nums=False, dot_thousands=None):
    crit = str(crit or '').strip()
    num_match = re.match(r'^([><!=]=?)\s*([+-]?[0-9]+(?:[\.,][0-9]+)?)$', crit)
    is_not_empty = crit in ('*', '[khác rỗng]', 'khác rỗng', 'không trống', 'khac rong', 'khong trong')
    if is_not_empty:
        if raw_val is None:
            return False
        s_val = str(raw_val).strip()
        return bool(s_val and s_val.lower() not in ('-', 'none', 'null', 'không', 'k'))
    if num_match:
        op, target_str = num_match.groups()
        target_val = float(target_str.replace(',', '.'))
        try:
            c_num = float(str(raw_val).replace(',', '.'))
        except (ValueError, TypeError):
            try:
                c_num = float(number(raw_val, lenient=lenient_nums, dot_thousands=dot_thousands))
            except Exception:
                return False
        if op == '>': return c_num > target_val
        if op == '>=': return c_num >= target_val
        if op == '<': return c_num < target_val
        if op == '<=': return c_num <= target_val
        if op in ('==', '='): return c_num == target_val
        return c_num != target_val
    if raw_val is None:
        return False
    keywords = [unicodedata.normalize('NFC', k.strip().lower()) for k in re.split(r'[,;\n/]', crit) if k.strip()]
    cell_clean = unicodedata.normalize('NFC', str(raw_val).strip().lower())
    return any(kw in cell_clean for kw in keywords)


def _sort_cell_key(val, lenient_nums=False, dot_thousands=None):
    if isinstance(val, bool):
        return (1, str(val).casefold())
    if isinstance(val, (int, float)) and math.isfinite(val):
        return (0, float(val))
    text = str(val).strip()
    if not (text.isdigit() and len(text) > 1 and text.startswith('0')):
        try:
            return (0, float(number(val, lenient=lenient_nums, dot_thousands=dot_thousands)))
        except Exception:
            pass
    return (1, unicodedata.normalize('NFC', text).casefold())


def _sort_rows_with_indices(rows, indices, col_idx, desc=False, lenient_nums=False, dot_thousands=None):
    nums, texts, blank = [], [], []
    for r, idx in zip(rows, indices):
        v = r[col_idx] if col_idx < len(r) else None
        if v is None or str(v).strip() == '':
            blank.append((r, idx))
            continue
        is_num, sort_v = _sort_cell_key(v, lenient_nums, dot_thousands)
        if is_num == 0:
            nums.append((sort_v, r, idx))
        else:
            texts.append((sort_v, r, idx))
    nums.sort(key=lambda t: t[0], reverse=bool(desc))
    texts.sort(key=lambda t: t[0], reverse=bool(desc))
    ordered = [(r, idx) for _, r, idx in nums] + [(r, idx) for _, r, idx in texts] + blank
    return [p[0] for p in ordered], [p[1] for p in ordered]


def _prepare_filter(source, plan, rows, stats, key_col):
    """Filter branch of prepare_sheets: match rows against single or
    multiple criteria, optionally sort and take top-N, and project
    selected columns."""
    crit = str(plan.get('value', '')).strip()
    lenient_nums = bool(plan.get('lenient_numbers', False))
    dot_thousands = _vn_dot_thousands() if lenient_nums else None
    extra_filters = [
        (source['headers'].index(f['column']), f['value'])
        for f in (plan.get('filters') or [])
    ]
    filtered_rows = []
    filtered_indices = []

    for orig_i, row in enumerate(rows):
        # Skip completely blank rows
        if not any(c is not None and str(c).strip() != '' for c in row):
            continue

        # Skip trailing administrative/signature rows (e.g. "Hà Nội, ngày...", "Người lập biểu")
        non_empty_cells = [str(c).strip() for c in row if c is not None and str(c).strip() != '']
        if len(non_empty_cells) <= 2 and any(any(sig in c.lower() for sig in ['người lập biểu', 'trưởng khoa', 'hiệu trưởng', 'giám đốc', 'ngày ... tháng', 'ngày   tháng']) for c in non_empty_cells):
            continue

        if _match_filter_cell(row[key_col], crit, lenient_nums, dot_thousands) and all(
            _match_filter_cell(row[fc_idx], f_val, lenient_nums, dot_thousands)
            for fc_idx, f_val in extra_filters
        ):
            filtered_rows.append(list(row[:len(source['headers'])]))
            filtered_indices.append(orig_i)

    matched_before_limit = len(filtered_rows)
    if plan.get('sort_by'):
        sort_idx = source['headers'].index(plan['sort_by'])
        sort_desc = str(plan.get('sort_order') or 'asc').strip().lower() == 'desc'
        filtered_rows, filtered_indices = _sort_rows_with_indices(
            filtered_rows, filtered_indices, sort_idx,
            desc=sort_desc, lenient_nums=lenient_nums, dot_thousands=dot_thousands,
        )
        stats.update(sort_by=plan['sort_by'], sort_order='desc' if sort_desc else 'asc')

    lim = plan.get('limit')
    if isinstance(lim, int) and not isinstance(lim, bool) and lim > 0:
        filtered_rows = filtered_rows[:lim]
        filtered_indices = filtered_indices[:lim]
        stats['limit'] = lim
        if len(filtered_rows) != matched_before_limit:
            stats['matched_before_limit'] = matched_before_limit
    if extra_filters:
        stats['extra_filters'] = len(extra_filters)

    sel = plan.get('selected_columns') or plan.get('ref_key')
    selected_cols = []
    if sel:
        raw_cands = _parse_selected_columns(sel, source['headers'])
        for c in raw_cands:
            mc = c if c in source['headers'] else ai_client.fuzzy_match_column(c, source['headers'])
            if mc in source['headers'] and mc not in selected_cols:
                selected_cols.append(mc)

    if selected_cols:
        col_indices = [source['headers'].index(c) for c in selected_cols]
        headers = selected_cols
        rows = [[r[idx] for idx in col_indices] for r in filtered_rows]
        stats.update(filtered_rows=len(filtered_rows), criteria=crit, source_rows=len(source['data']), selected_columns=len(headers))
    else:
        headers = source['headers'][:]
        rows = filtered_rows
        stats.update(filtered_rows=len(filtered_rows), criteria=crit, source_rows=len(source['data']))
    return headers, rows, selected_cols, filtered_indices


def _prepare_clean(source, rows, key_col, stats):
    """Clean branch of prepare_sheets: strip invisible characters,
    normalize NFC and trim the key column in place."""
    changed = 0
    for row in rows:
        value = row[key_col]
        if isinstance(value, str):
            c_val = value.replace('\u00a0', ' ')
            c_val = re.sub(r'[\u200b\u200c\u200d\ufeff\u200e\u200f]', '', c_val)
            clean = unicodedata.normalize('NFC', c_val).strip()
            if clean != value:
                changed += 1
            row[key_col] = clean
    headers = source['headers'][:]
    stats['changed_cells'] = changed
    return headers


def _collect_formats(source, action, rows, selected_cols=None, filtered_indices=None):
    """Carry the source number formats of numeric cells over to the
    result sheet (filter results keep their original row mapping)."""
    formats = []
    if action == 'filter':
        if selected_cols:
            col_indices = [source['headers'].index(c) for c in selected_cols]
            for i, (orig_i, row) in enumerate(zip(filtered_indices, rows), 2):
                for c, orig_c in enumerate(col_indices):
                    value = row[c]
                    fmt = format_at(source, orig_i, orig_c)
                    if isinstance(value, (int, float)) and not isinstance(value, bool) and fmt != 'General':
                        formats.append({'row': i, 'col': c + 1, 'format': fmt})
        else:
            for i, (orig_i, row) in enumerate(zip(filtered_indices, rows), 2):
                for c, value in enumerate(row[:len(source['headers'])]):
                    fmt = format_at(source, orig_i, c)
                    if isinstance(value, (int, float)) and not isinstance(value, bool) and fmt != 'General':
                        formats.append({'row': i, 'col': c + 1, 'format': fmt})
    elif action != 'summary':
        for i, row in enumerate(rows, 2):
            for c, value in enumerate(row[:len(source['headers'])]):
                fmt = format_at(source, i - 2, c)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and fmt != 'General':
                    formats.append({'row': i, 'col': c + 1, 'format': fmt})
    return formats


def prepare_sheets(source, reference, plan, token):
    validate_plan(plan, source, reference)
    name = 'Ket_qua_' + token
    helper = '_EL_' + token
    action = plan['action']
    if action in ('summary', 'lookup') and ',' in str(plan.get('key') or ''):
        key_col = source['headers'].index(plan['key'].split(',')[0].strip())
    else:
        key_col = source['headers'].index(plan['key'])
    allow_dates = bool(plan.get('allow_dates', False))
    lenient_nums = bool(plan.get('lenient_numbers', False))
    dot_thousands = _vn_dot_thousands() if lenient_nums else None
    keys = normalized_keys(source, key_col, allow_dates=allow_dates) if action not in ('clean', 'filter') else []
    if action == 'summary' and ',' in str(plan.get('key') or ''):
        # F3: composite group key (blank component = blank key, so the
        # legacy blank-key rules in _prepare_summary still apply).
        group_cols = [c.strip() for c in plan['key'].split(',') if c.strip()]
        keys = _composite_keys(source, group_cols, allow_dates=allow_dates)
    if action == 'lookup' and ',' in str(plan.get('key') or ''):
        # F1: composite lookup key, same convention as F3.
        key_cols = [c.strip() for c in plan['key'].split(',') if c.strip()]
        keys = _composite_keys(source, key_cols, allow_dates=allow_dates)
    rows = [list(row) for row in source['data']]
    if not rows:
        raise ValueError('Nguồn không có dòng dữ liệu.')
    for i, row in enumerate(rows):
        fmt = format_at(source, i, key_col)
        if action == 'lookup' and isinstance(row[key_col], (int, float)) and re.fullmatch(r'0+', fmt):
            row[key_col] = key_value(row[key_col], fmt, allow_dates=allow_dates)
    formulas = []
    sheets = []
    selected_cols = None
    filtered_indices = None
    stats = {'action': action, 'source_rows': len(rows)}
    if action not in ('clean', 'filter'):
        stats['blank_keys'] = sum(not k for k in keys)
    if action == 'lookup':
        headers, formulas, stats, lookup_sheets = _prepare_lookup(
            source, reference, plan, rows, keys, stats, helper)
        sheets.extend(lookup_sheets)
    elif action == 'summary':
        headers, rows, formulas, summary_sheet = _prepare_summary(
            source, plan, rows, keys, stats, helper, lenient_nums, dot_thousands)
        sheets.append(summary_sheet)
    elif action == 'filter':
        headers, rows, selected_cols, filtered_indices = _prepare_filter(
            source, plan, rows, stats, key_col)
    else:
        headers = _prepare_clean(source, rows, key_col, stats)
    formats = _collect_formats(source, action, rows, selected_cols, filtered_indices)
    sheets.append({'name': name, 'rows': [headers] + rows, 'formulas': formulas, 'formats': formats})
    audit_name = 'Kiem_tra_' + token
    audit_rows = [['Hang_muc', 'Ket_qua'], ['Thao_tac', action], ['Sheet_nguon', source['sheet']], ['SHA256_nguon', source['hash']], ['Chinh_sach_khoa', 'NFC, bo khoang trang hai dau, khong phan biet hoa thuong; giu so 0 dau'], ['Cong_thuc_can_doi_soat', len(formulas)]]
    audit_rows += [[key, str(value)] for key, value in stats.items()]
    sheets.append({'name': audit_name, 'rows': audit_rows, 'formulas': [], 'formats': []})
    return sheets, name, stats


def _snapshot_digest(source, reference):
    return hashlib.sha256(json.dumps([
        {key: snapshot[key] for key in ('headers', 'data', 'metadata')} if snapshot else None
        for snapshot in (source, reference)], ensure_ascii=False, sort_keys=True, allow_nan=False, default=str).encode('utf-8')).hexdigest()


# P1-a: registry of previews issued by THIS process. The approval token
# is a hash of the whole preview dict, whose only non-deterministic
# inputs are the plan, the two snapshots (bound by _snapshot_digest and
# their path/sheet/hash/header fields), export_pdf and the output
# directory; stats/samples/columns are deterministic functions of
# those. A recheck can therefore verify "this token was issued for
# exactly these inputs" from a cheap fingerprint (~24 ms at 20k rows)
# instead of recomputing the full verify (~800 ms) just to compare
# token strings. On a registry miss the recheck falls back to the
# exact legacy recomputation, so semantics never change.
_ISSUED_PREVIEWS = {}
_ISSUED_PREVIEWS_MAX = 128


def _preview_fingerprint(source, reference, plan, export_pdf, output_dir, snapshot_digest):
    def identity(snapshot):
        if not snapshot:
            return None
        return dict(path=snapshot['path'], sheet=snapshot['sheet'], hash=snapshot['hash'],
                    header_row=snapshot['header_row'], column_offset=snapshot.get('column_offset', 0))
    payload = dict(plan=dict(plan), source=identity(source), reference=identity(reference),
                   export_pdf=bool(export_pdf), output_directory=str(Path(output_dir).resolve()),
                   snapshot_digest=snapshot_digest)
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False, default=str).encode('utf-8')).hexdigest()


def _register_preview(source, reference, plan, export_pdf, output_dir, preview):
    token = preview['approval_token']
    _ISSUED_PREVIEWS[token] = _preview_fingerprint(source, reference, plan, export_pdf, output_dir, preview['snapshot_digest'])
    while len(_ISSUED_PREVIEWS) > _ISSUED_PREVIEWS_MAX:
        _ISSUED_PREVIEWS.pop(next(iter(_ISSUED_PREVIEWS)))
    return token


def _token_matches(source, reference, plan, approval_token, export_pdf=False, output_dir=OUTPUT):
    reference = reference if plan.get('action') in ('lookup', 'verify') else None
    fingerprint = _preview_fingerprint(source, reference, plan, export_pdf, output_dir, _snapshot_digest(source, reference))
    if _ISSUED_PREVIEWS.get(approval_token) == fingerprint:
        return True
    return preview_plan(source, reference, plan, export_pdf, output_dir)['approval_token'] == approval_token


# P1-b: within ONE execute_batch call, a verify plan's preview and its
# execution run the same deterministic run_verify on identical inputs.
# The checked result may be reused when the cache key matches: both
# file hashes, the snapshot digest (parsed content + metadata, hence
# dialect effects), the full plan, and an engine tag. Reuse happens
# only at points already past validate_plan and the file-hash
# re-checks (preview_plan and _execute_impl both reach the verify
# computation after those gates). Errors are never cached: a raising
# run_verify stores nothing, so a later identical input retries
# honestly. The Rust path never consults this cache. Outside a batch
# the cache is None and behaviour is exactly as before.
def _verify_cache_key(source, reference, plan):
    payload = dict(engine='python-verify-v1',
                   source_hash=source['hash'],
                   reference_hash=reference['hash'] if reference else None,
                   snapshot_digest=_snapshot_digest(source, reference),
                   plan=dict(plan))
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False, default=str).encode('utf-8')).hexdigest()


def _cached_verify(source, reference, plan, cache):
    if cache is None:
        return run_verify(source, reference, plan)
    key = _verify_cache_key(source, reference, plan)
    if key in cache:
        return cache[key]
    checked = run_verify(source, reference, plan)
    cache[key] = checked
    return checked


def preview_plan(source, reference, plan, export_pdf=False, output_dir=OUTPUT, _verify_cache=None):
    if isinstance(plan, dict) and plan.get('action') == 'dedupe_remove':
        raise ValueError('Loại bỏ trùng (F6b) dùng vòng đời riêng: preview_dedupe_remove / execute_dedupe_remove.')
    validate_plan(plan, source, reference)
    reference = reference if plan['action'] in ('lookup', 'verify') else None
    for snapshot in (source, reference):
        if snapshot and file_hash(snapshot['path']) != snapshot['hash']:
            raise ValueError('File đã thay đổi sau khi đọc; nạp lại để kiểm tra kết quả dự kiến.')
    if plan['action'] == 'verify':
        checked = _cached_verify(source, reference, plan, _verify_cache)
        stats = checked['summary']
        result_columns = ['Dòng', 'Khóa', 'Cột', 'Giá trị file gốc', 'Giá trị file đối chiếu', 'Kết quả']
        samples = [[issue['row'], issue['key'], issue['column'], issue['source_value'], issue['reference_value'], issue['status']]
                   for issue in checked['issues'][:10]]
        n_formula_checks = 0
        scope_text = 'Chỉ đọc hai file, không sửa file gốc hay file đối chiếu; khi chấp nhận sẽ xuất báo cáo CSV vào thư mục kết quả.'
        status_text = 'Chưa thực hiện; kết quả dự kiến tính hoàn toàn bằng Python (không ghi qua Excel).'
    elif plan['action'] == 'scan':
        checked = run_scan(source, plan)
        stats = checked['summary']
        result_columns = ['Dòng', 'Cột', 'Loại vấn đề', 'Giá trị']
        samples = [[issue['row'], issue['column'], issue['type'], issue['value']]
                   for issue in checked['issues'][:10]]
        n_formula_checks = 0
        scope_text = 'Chỉ đọc file nguồn, không sửa file; khi chấp nhận sẽ xuất báo cáo CSV vào thư mục kết quả.'
        status_text = 'Chưa thực hiện; kết quả dự kiến tính hoàn toàn bằng Python (không ghi qua Excel).'
    elif plan['action'] == 'split':
        planned = plan_split_groups(source, plan)
        stats = planned['summary']
        result_columns = ['Giá trị', 'Số dòng', 'Tên file']
        samples = [[g['value'], len(g['rows']), g['filename']] for g in planned['groups'][:10]]
        n_formula_checks = 0
        scope_text = 'Chỉ đọc file nguồn, không sửa file; khi chấp nhận sẽ tạo một thư mục con chứa một file CSV cho mỗi giá trị của cột tách.'
        status_text = 'Chưa thực hiện; kết quả dự kiến tính hoàn toàn bằng Python (không ghi qua Excel).'
    elif plan['action'] == 'dedupe':
        checked = run_dedupe(source, plan)
        stats = checked['summary']
        compare_cols = stats['compare_columns']
        result_columns = ['Nhóm', 'Dòng', 'Loại', 'Điểm thấp nhất nhóm', 'Xung đột', 'Cột xung đột'] + compare_cols
        samples = [[r['group'], r['row'], r['type'], r['min_score'], r['conflict'], r['conflict_columns']] + r['values']
                   for r in checked['rows'][:10]]
        n_formula_checks = 0
        scope_text = 'Chỉ đọc file nguồn, không sửa hay xóa bất kỳ dòng nào; khi chấp nhận sẽ xuất báo cáo các nhóm dòng nghi trùng để bạn tự kiểm tra.'
        status_text = 'Chưa thực hiện; kết quả dự kiến tính hoàn toàn bằng Python (không ghi qua Excel).'
    else:
        sheets, name, stats = prepare_sheets(source, reference, plan, 'preview')
        result = next(sheet for sheet in sheets if sheet['name'] == name)
        samples = [row[:] for row in result['rows'][1:11]]
        for patch in result['formulas']:
            if patch['row'] <= len(samples) + 1:
                samples[patch['row'] - 2][patch['col'] - 1] = patch['expected']
        result_columns = result['rows'][0]
        n_formula_checks = len(result['formulas'])
        scope_text = 'Tạo workbook mới; thêm sheet kết quả, dữ liệu đối soát và kiểm tra. Giữ file gốc.'
        status_text = 'Chưa thực hiện; kết quả dự kiến tính bằng Python, sẽ đối soát bằng Excel sau khi chấp nhận.'
    preview = dict(plan=dict(plan), source=dict(path=source['path'], sheet=source['sheet'], hash=source['hash'], header_row=source['header_row'], column_offset=source.get('column_offset', 0)),
                   reference=dict(path=reference['path'], sheet=reference['sheet'], hash=reference['hash'], header_row=reference['header_row'], column_offset=reference.get('column_offset', 0)) if reference else None,
                   export_pdf=bool(export_pdf), stats=stats, columns=result_columns, sample_rows=samples,
                   formula_checks=n_formula_checks, output_directory=str(Path(output_dir).resolve()),
                   scope=scope_text,
                   status=status_text)
    preview['snapshot_digest'] = _snapshot_digest(source, reference)
    preview['approval_token'] = hashlib.sha256(json.dumps(preview, ensure_ascii=False, sort_keys=True, allow_nan=False, default=str).encode('utf-8')).hexdigest()
    _register_preview(source, reference, plan, export_pdf, output_dir, preview)
    return preview


# ---------- Usage statistics (dashboard "Thong ke") ----------
# Local-only JSONL log at .work/usage-log.jsonl holding run METADATA only
# (timestamp, action, engine bucket, duration, source row count, status).
# Never row data, prompts or file contents. Recording must never break a
# run, so record_usage swallows its own errors by design.

def _engine_bucket(engine_used):
    text = str(engine_used or '')
    if 'Ollama' in text:
        return 'Ollama'
    if 'Siêu tốc' in text or 'Heuristic' in text:
        return 'Heuristic'
    if text:
        return 'Cloud'
    return 'Không rõ'


# ---------- F2b: merge (multi-input transaction, CTO design) ----------
# Separate lifecycle from the single-file preview/execute flow:
# build_merge_manifest -> preview_merge (token bound to the WHOLE
# ordered input set + schema + output dir) -> execute_merge
# (hash re-check -> in-memory snapshots -> hash re-check -> temp
# write + fsync -> verify -> atomic publish -> JSON report twin).
# v1 scope: vertical append only, identical schema required,
# CSV inputs only. Spec: docs/F2b-merge.md.
MERGE_MAX_FILES = 50
MERGE_MAX_TOTAL_BYTES = 256 * 1024 * 1024
MERGE_MAX_TOTAL_ROWS = 200_000
_ISSUED_MERGES = {}


def _merge_columns_checked(snapshot, path):
    """CTO condition 1: headers are trimmed only — no case folding,
    no NFC; empty names and duplicates-after-trim are refused."""
    cols = [str(h).strip() for h in snapshot['headers']]
    if any(not c for c in cols):
        raise ValueError(f'File {Path(path).name} có tên cột trống — merge bị từ chối.')
    if len(set(cols)) != len(cols):
        raise ValueError(f'File {Path(path).name} có tên cột trùng nhau sau khi cắt khoảng trắng — merge bị từ chối.')
    return cols


def build_merge_manifest(paths, allow_xlsx=False, input_specs=None, allow_com=True):
    """Freeze the ordered input set: canonical path, SHA-256, size,
    row count and trimmed schema per file. Size limits are checked
    from stat BEFORE any file is loaded (CTO condition 5)."""
    specs = [dict(s, path=Path(s['path'])) for s in input_specs] if input_specs is not None else [{'path': Path(p)} for p in (paths or [])]
    if len(specs) < 2:
        raise ValueError('Merge cần ít nhất 2 file đầu vào.')
    if len(specs) > MERGE_MAX_FILES:
        raise ValueError(f'Merge hỗ trợ tối đa {MERGE_MAX_FILES} file (đang có {len(specs)}).')
    allowed = ('.csv', '.xlsx') if allow_xlsx else ('.csv',)
    resolved = []
    total_bytes = 0
    for spec in specs:
        rp = spec['path'].resolve()
        if not rp.exists():
            raise ValueError(f'Không tìm thấy file đầu vào: {rp}')
        if rp.suffix.lower() not in allowed:
            msg = f'Merge chỉ nhận file CSV hoặc XLSX: {rp.name}' if allow_xlsx else f'Merge v1 chỉ nhận file CSV: {rp.name}'
            raise ValueError(msg)
        total_bytes += rp.stat().st_size
        resolved.append((rp, spec))
    if total_bytes > MERGE_MAX_TOTAL_BYTES:
        raise ValueError(f'Tổng dung lượng đầu vào vượt giới hạn {MERGE_MAX_TOTAL_BYTES // (1024 * 1024)} MB.')
    manifest = []
    total_rows = 0
    for i, (rp, spec) in enumerate(resolved):
        is_xlsx = rp.suffix.lower() == '.xlsx'
        snap = inspect_file(
            rp,
            sheet=str(spec.get('sheet') or ''),
            header_row=spec.get('header_row', 1),
            lenient=is_xlsx,
            auto_heal=bool(spec.get('auto_heal', False)) if is_xlsx else False,
            allow_com=allow_com,
        )
        cols = _merge_columns_checked(snap, rp)
        total_rows += len(snap['data'])
        if total_rows > MERGE_MAX_TOTAL_ROWS:
            raise ValueError(f'Tổng số dòng đầu vào vượt giới hạn {MERGE_MAX_TOTAL_ROWS} dòng.')
        entry = {
            'source_id': i + 1, 'path': str(rp), 'sha256': file_hash(rp),
            'size': rp.stat().st_size, 'row_count': len(snap['data']),
            'columns': cols, 'sheet': snap.get('sheet'),
            'header_row': snap.get('header_row', 1),
        }
        if is_xlsx and spec.get('auto_heal'):
            entry['auto_heal'] = True
        if spec.get('source_label'):
            entry['source_label'] = str(spec['source_label'])
        manifest.append(entry)
    return manifest


def _merge_duplicate_warnings(manifest):
    """CTO ruling: duplicates are ALLOWED with a warning. Identity
    is the canonical path, plus samefile() so two different paths
    pointing at one file are also detected where supported."""
    groups = {}
    for entry in manifest:
        key = entry['path']
        for known in list(groups):
            try:
                if os.path.samefile(known, entry['path']):
                    key = known
                    break
            except OSError:
                pass
        groups.setdefault(key, []).append(entry)
    warnings = []
    for key, entries in groups.items():
        if len(entries) > 1:
            warnings.append(f'Cảnh báo: {Path(key).name} được đưa vào {len(entries)} lần — '
                            f'cả {len(entries)} lần đều sẽ được append theo thứ tự.')
    return warnings


def _merge_token(manifest, schema, output_dir, include_source_col=False):
    payload = {'kind': 'merge', 'version': 1, 'policy': 'append-v1',
               'manifest': manifest, 'schema': schema,
               'output_dir': str(Path(output_dir).resolve())}
    if include_source_col:
        payload['include_source_col'] = True
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def preview_merge(paths, output_dir=None, allow_xlsx=False, input_specs=None, include_source_col=False, allow_com=True):
    """Validate the whole set, check schema equality, and issue the
    approval token. Schema rule (CTO condition 1): every file's
    trimmed headers must equal the first file's, case-sensitively."""
    manifest = build_merge_manifest(paths, allow_xlsx=allow_xlsx, input_specs=input_specs, allow_com=allow_com)
    schema = manifest[0]['columns']
    for entry in manifest[1:]:
        if entry['columns'] != schema:
            raise ValueError(f"Schema của file {Path(entry['path']).name} không khớp file đầu tiên "
                             f"({schema} ≠ {entry['columns']}) — merge bị từ chối.")
    if include_source_col and 'Nguon_tep' in schema:
        raise ValueError("File đầu vào đã có cột 'Nguon_tep' — hãy bỏ chọn thêm cột nguồn hoặc đổi tên cột.")
    out_schema = [*schema, 'Nguon_tep'] if include_source_col else schema
    output_dir = Path(output_dir).resolve() if output_dir else (WORK / 'outputs')
    tok = _merge_token(manifest, schema, output_dir, include_source_col=include_source_col)
    _ISSUED_MERGES[tok] = True
    while len(_ISSUED_MERGES) > 128:
        _ISSUED_MERGES.pop(next(iter(_ISSUED_MERGES)))
    m0 = manifest[0]
    p0 = Path(m0['path'])
    first = inspect_file(
        p0,
        sheet=str(m0.get('sheet') or ''),
        header_row=m0.get('header_row', 1),
        lenient=(p0.suffix.lower() == '.xlsx'),
        auto_heal=bool(m0.get('auto_heal', False)),
        allow_com=allow_com,
    )
    first_label = str(m0.get('source_label') or p0.name)
    sample_rows = [([*r, first_label] if include_source_col else r) for r in first['data'][:5]]
    return {'action': 'merge', 'manifest': manifest, 'schema': out_schema,
            'include_source_col': bool(include_source_col),
            'approval_token': tok,
            'stats': {'files': len(manifest), 'total_rows': sum(e['row_count'] for e in manifest)},
            'warnings': _merge_duplicate_warnings(manifest),
            'sample_rows': sample_rows}


def execute_merge(manifest, approval_token, output_dir=None, include_source_col=False, allow_com=True):
    """Run a previewed merge. Any input whose hash no longer matches
    the manifest — before OR after its snapshot is loaded — aborts
    the whole transaction; execution reads only from the verified
    in-memory snapshots. Output is published atomically; the JSON
    report is an audit twin (see the recovery rule in the spec)."""
    if not isinstance(manifest, list) or len(manifest) < 2:
        raise ValueError('Manifest merge không hợp lệ (cần ít nhất 2 đầu vào).')
    schema = manifest[0]['columns']
    for entry in manifest[1:]:
        if entry['columns'] != schema:
            raise ValueError(f"Schema của file {Path(entry['path']).name} không khớp — merge bị từ chối.")
    if include_source_col and 'Nguon_tep' in schema:
        raise ValueError("File đầu vào đã có cột 'Nguon_tep' — không thể thêm cột nguồn.")
    out_schema = [*schema, 'Nguon_tep'] if include_source_col else schema
    output_dir = Path(output_dir).resolve() if output_dir else (WORK / 'outputs')
    expected = _merge_token(manifest, schema, output_dir, include_source_col=include_source_col)
    import hmac as _hmac
    if not _hmac.compare_digest(expected, str(approval_token or '')):
        raise ValueError('Approval token không khớp với bản xem trước merge '
                         '(tập file, thứ tự hoặc thư mục đích đã thay đổi).')
    snapshots = []
    total_rows = 0
    for entry in manifest:
        p = Path(entry['path'])
        if file_hash(p) != entry['sha256']:
            raise ValueError(f'File nguồn đã thay đổi sau khi xem trước: {p.name} — merge bị hủy.')
        is_xlsx = p.suffix.lower() == '.xlsx'
        snap = inspect_file(
            p,
            sheet=str(entry.get('sheet') or ''),
            header_row=entry.get('header_row', 1),
            lenient=is_xlsx,
            auto_heal=bool(entry.get('auto_heal', False)) if is_xlsx else False,
            allow_com=allow_com,
        )
        if file_hash(p) != entry['sha256']:
            raise ValueError(f'File nguồn thay đổi trong lúc đọc: {p.name} — merge bị hủy.')
        if len(snap['data']) != entry['row_count']:
            raise ValueError(f'Số dòng của {p.name} không khớp manifest — merge bị hủy.')
        snapshots.append((snap, str(entry.get('source_label') or p.name)))
        total_rows += len(snap['data'])
    output_dir.mkdir(parents=True, exist_ok=True)
    token8 = expected[:8]
    # The uuid suffix keeps two executions of the same approved
    # preview within one second from colliding on the output name;
    # the exists-check below still refuses any true collision.
    basename = f'{time.strftime("%Y%m%d-%H%M%S")}_merge_{token8}_{uuid.uuid4().hex[:4]}'
    final = output_dir / f'{basename}.csv'
    if final.exists():
        raise ValueError(f'File kết quả đã tồn tại: {final.name} — không ghi đè.')
    tmp = output_dir / f'{basename}.tmp-{token8}.csv'
    try:
        with open(tmp, 'w', encoding='utf-8-sig', newline='') as handle:
            writer = csv.writer(handle)
            writer.writerow(out_schema)
            for snap, src_label in snapshots:
                for row in snap['data']:
                    out_row = ['' if v is None else v for v in row]
                    if include_source_col:
                        out_row.append(src_label)
                    writer.writerow(out_row)
            handle.flush()
            os.fsync(handle.fileno())
        # Verify by STREAMING, not load_csv: the merged output may
        # legitimately exceed the per-file INPUT limits (20k rows /
        # 400k cells) that load_csv enforces — the CTO-approved
        # merge ceiling is 200k rows. The temp file was written by
        # this same function as utf-8-sig with the default dialect,
        # so a plain csv.reader pass is a faithful check and keeps
        # memory flat.
        with open(tmp, encoding='utf-8-sig', newline='') as handle:
            reader = csv.reader(handle)
            v_headers = next(reader, [])
            v_count = sum(1 for _ in reader)
        if [str(h).strip() for h in v_headers] != out_schema or v_count != total_rows:
            raise ValueError('Kiểm chứng file merge tạm thất bại (header/số dòng lệch) — đã hủy, không công bố kết quả.')
        os.replace(tmp, final)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    report = {'action': 'merge', 'policy': 'append-v1', 'inputs': manifest,
              'schema': out_schema, 'include_source_col': bool(include_source_col),
              'total_rows': total_rows, 'output': final.name,
              'output_sha256': file_hash(final)}
    result = {'output': str(final), 'report': None, 'output_sha256': report['output_sha256'],
              'stats': {'files': len(manifest), 'total_rows': total_rows}}
    rtmp = output_dir / f'{basename}.tmp-report.json'
    rfinal = output_dir / f'{basename}_report.json'
    try:
        rtmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(rtmp, rfinal)
        result['report'] = str(rfinal)
    except OSError as exc:
        # Defined recovery state (spec): the CSV output is complete
        # and authoritative; only the audit report failed to publish.
        rtmp.unlink(missing_ok=True)
        result['report_error'] = f'Không ghi được báo cáo JSON: {exc}'
    return result


# ---------- F6b controlled duplicate removal ----------
# A separate lifecycle (like merge), NOT the generic plan execute:
# F6 stays analysis-only; this action executes ONLY a keeper map
# the user recorded against an F6 analysis, under its own token.
# Design: docs/feature_f6b_dedupe_remove_spec.md §7 (CTO approved
# with conditions A–F, implementation authorized 2026-11-28).

_ISSUED_DEDUP_REMOVALS = {}
_DEDUP_REMOVE_VERSION = 'v1'


def _ensure_not_source(out_path, source_path):
    out_res = Path(out_path).resolve()
    src_res = Path(source_path).resolve()
    same = out_res == src_res
    if not same:
        try:
            same = os.path.samefile(out_res, src_res)
        except OSError:
            same = False
    if same:
        raise ValueError('File đích không được trùng file nguồn.')


def bulk_keep_first(groups):
    """Explicit bulk decision (CTO Q4): keep the earliest source
    row of every group. The returned map records EVERY group
    individually — it is data, fingerprinted like any other map,
    never a hidden policy."""
    return {g['group']: {'rows': list(g['rows']), 'keep': min(g['rows'])} for g in groups}


def _dedup_remove_prepare(source_path, plan, *, allow_com=True):
    """Shared preview/execute preparation: inspect, hash, validate,
    run the F6 analysis itself, and membership-check the keep map
    against the fresh groups (spec §7.1)."""
    source_path = Path(source_path).resolve(strict=True)
    if source_path.suffix.lower() != '.csv':
        raise ValueError('Loại bỏ trùng (F6b) v1 chỉ hỗ trợ file CSV.')
    snapshot = inspect_file(source_path, allow_com=allow_com)
    validated = validate_plan(dict(plan), snapshot, None)
    if validated.get('action') != 'dedupe_remove':
        raise ValueError('Kế hoạch không phải dedupe_remove.')
    analysis = run_dedupe(snapshot, validated)
    groups = {g['group']: g for g in analysis['groups']}
    keep = validated.get('keep') or {}
    for gid, entry in keep.items():
        group = groups.get(gid)
        if group is None:
            raise ValueError(f'Nhóm {gid} không có trong kết quả phân tích hiện tại (ngoài giới hạn báo cáo chi tiết hoặc dữ liệu đã đổi).')
        if list(entry['rows']) != list(group['rows']):
            raise ValueError(f'Danh sách dòng của nhóm {gid} không khớp kết quả phân tích hiện tại.')
    return snapshot, validated, analysis


def _dedup_remove_stats(analysis, keep):
    summary = analysis['summary']
    groups = analysis['groups']
    removed = sum(len(g['rows']) - 1 for g in groups if g['group'] in keep)
    resolved = sum(1 for g in groups if g['group'] in keep)
    return {
        'groups_total': summary['groups_total'],
        'groups_eligible': len(groups),
        'groups_excluded_by_truncation': summary['groups_total'] - len(groups),
        'groups_resolved': resolved,
        'groups_unresolved': len(groups) - resolved,
        'rows_in': summary['source_rows'],
        'rows_to_remove': removed,
        'rows_to_remain': summary['source_rows'] - removed,
    }


def _dedup_remove_token(source_hash, validated, keep, output_dir):
    payload = {'kind': 'dedupe_remove', 'version': _DEDUP_REMOVE_VERSION,
               'source_sha256': source_hash,
               'key': validated.get('key', ''), 'selected_columns': validated.get('selected_columns', ''),
               'threshold': validated.get('threshold'), 'fold_diacritics': validated.get('fold_diacritics'),
               'keep': {gid: {'rows': list(e['rows']), 'keep': e['keep']} for gid, e in sorted(keep.items())},
               'output_dir': str(Path(output_dir).resolve())}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def preview_dedupe_remove(source_path, plan, output_dir=None, *, allow_com=True):
    output_dir = Path(output_dir).resolve() if output_dir else Path(source_path).resolve().parent
    snapshot, validated, analysis = _dedup_remove_prepare(source_path, plan, allow_com=allow_com)
    keep = validated.get('keep') or {}
    token = _dedup_remove_token(file_hash(Path(source_path)), validated, keep, output_dir)
    _ISSUED_DEDUP_REMOVALS[token] = True
    while len(_ISSUED_DEDUP_REMOVALS) > 128:
        _ISSUED_DEDUP_REMOVALS.pop(next(iter(_ISSUED_DEDUP_REMOVALS)))
    return {'token': token, 'stats': _dedup_remove_stats(analysis, keep),
            'groups': analysis['groups']}


def _verify_dedupe_output(output_path, snapshot, groups, keep, source_hash_before):
    """Independent verification (spec §7.4): re-reads the WRITTEN
    file and checks the seven conditions. Returns a list of
    problems; empty means pass."""
    problems = []
    try:
        # Read back with standard csv.reader (matching execute_dedupe_remove's
        # csv.writer) rather than re-sniffing, so 1-col cells containing ';'
        # are never mis-split on output verification.
        with open(Path(output_path), encoding='utf-8-sig', newline='') as fh:
            written = list(csv.reader(fh))
    except Exception as exc:
        return [f'Không đọc lại được file kết quả: {exc}']
    if not written or list(written[0]) != list(snapshot['headers']):
        problems.append('Dòng tiêu đề file kết quả không khớp bảng nguồn.')
    header_row = snapshot['header_row']
    data = snapshot['data']
    file_row = lambda i: header_row + 1 + i  # noqa: E731 — F6 numbering (§7.5)
    removed_rows = set()
    for g in groups:
        if g['group'] in keep:
            removed_rows.update(r for r in g['rows'] if r != keep[g['group']]['keep'])
    expected = [list(data[i]) for i in range(len(data)) if file_row(i) not in removed_rows]
    got = [list(r) for r in written[1:]]
    if len(got) != len(expected):
        problems.append(f'Số dòng kết quả {len(got)} != kỳ vọng {len(expected)}.')
    if got != expected:
        problems.append('Nội dung/thứ tự dòng kết quả không khớp tập dòng kỳ vọng (kiểm chứng verbatim + thứ tự).')
    # Per-group checks (explicit, per CTO condition C) in MULTISET
    # terms: rows can be fully identical (an exact-duplicate pair
    # shares every value), so membership tests by value are wrong
    # — count occurrences. The removed multiset must equal exactly
    # the intended removals; keeper presence is checked against
    # the expected output's own counts.
    from collections import Counter
    data_counter = Counter(tuple(r) for r in data)
    got_counter = Counter(tuple(r) for r in got)
    expected_counter = Counter(tuple(r) for r in expected)
    removed_expected = Counter()
    for g in groups:
        if g['group'] in keep:
            for r in g['rows']:
                if r != keep[g['group']]['keep']:
                    removed_expected[tuple(data[r - header_row - 1])] += 1
    if data_counter - got_counter != removed_expected:
        problems.append('Đa tập dòng bị loại không khớp đúng các dòng đã quyết loại (có dòng mất ngoài dự kiến hoặc thiếu dòng phải loại).')
    for g in groups:
        if g['group'] in keep:
            keeper = tuple(data[keep[g['group']]['keep'] - header_row - 1])
            if got_counter[keeper] != expected_counter[keeper]:
                problems.append(f'Dòng giữ của nhóm {g["group"]} không có mặt đúng số lượng trong kết quả.')
    try:
        if file_hash(Path(snapshot['path'])) != source_hash_before:
            problems.append('File nguồn đã thay đổi trong lúc thực hiện.')
    except Exception:
        problems.append('Không kiểm chứng lại được file nguồn.')
    return problems


def execute_dedupe_remove(source_path, plan, approval_token, output_dir=None, *, allow_com=True):
    source_path = Path(source_path)
    output_dir = Path(output_dir).resolve() if output_dir else source_path.resolve().parent
    snapshot, validated, analysis = _dedup_remove_prepare(source_path, plan, allow_com=allow_com)
    keep = validated.get('keep') or {}
    source_hash = file_hash(source_path)
    expected_token = _dedup_remove_token(source_hash, validated, keep, output_dir)
    tok = approval_token
    if tok != expected_token:
        raise ValueError('Mã duyệt không khớp bản xem trước (dữ liệu, tham số hoặc quyết định giữ dòng đã đổi).')
    stats = _dedup_remove_stats(analysis, keep)
    groups = analysis['groups']
    header_row = snapshot['header_row']
    data = snapshot['data']
    removed_rows = set()
    removed_detail = []
    group_by_id = {g['group']: g for g in groups}
    for gid, entry in keep.items():
        for r in entry['rows']:
            if r != entry['keep']:
                removed_rows.add(r)
                removed_detail.append({'row': r, 'group': gid, 'keep': entry['keep'],
                                       'min_pair_score': group_by_id[gid]['min_pair_score']})
    removed_detail.sort(key=lambda d: d['row'])
    survivors = [data[i] for i in range(len(data)) if header_row + 1 + i not in removed_rows]
    output_dir.mkdir(parents=True, exist_ok=True)
    basename = f"{time.strftime('%Y%m%d-%H%M%S')}_deduped_{expected_token[:8]}_{uuid.uuid4().hex[:4]}"
    final_csv = output_dir / (basename + '.csv')
    _ensure_not_source(final_csv, source_path)
    tmp_csv = output_dir / (basename + '.tmp-' + uuid.uuid4().hex[:6] + '.csv')
    try:
        with open(tmp_csv, 'w', encoding='utf-8-sig', newline='') as fh:
            writer = csv.writer(fh)
            writer.writerow(snapshot['headers'])
            writer.writerows(survivors)
            fh.flush()
            os.fsync(fh.fileno())
        problems = _verify_dedupe_output(tmp_csv, snapshot, groups, keep, source_hash)
        if problems:
            raise ValueError('Kiểm chứng độc lập thất bại: ' + ' '.join(problems))
        os.replace(tmp_csv, final_csv)
    except Exception:
        tmp_csv.unlink(missing_ok=True)
        raise
    result = {'output_path': str(final_csv), 'report_path': None,
              'rows_removed': len(removed_rows),
              'groups_resolved': stats['groups_resolved'],
              'groups_unresolved': stats['groups_unresolved'],
              'source_unchanged': file_hash(source_path) == source_hash}
    report = {'kind': 'dedupe_remove', 'version': _DEDUP_REMOVE_VERSION,
              'source': source_path.name, 'source_sha256': source_hash,
              'key': validated.get('key', ''), 'selected_columns': validated.get('selected_columns', ''),
              'threshold': validated.get('threshold'), 'fold_diacritics': validated.get('fold_diacritics'),
              **stats, 'removed': removed_detail,
              'unresolved_groups': [g['group'] for g in groups if g['group'] not in keep],
              'output': final_csv.name, 'output_sha256': file_hash(final_csv)}
    final_json = output_dir / (basename + '.json')
    tmp_json = output_dir / (basename + '.tmp-' + uuid.uuid4().hex[:6] + '.json')
    try:
        tmp_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp_json, final_json)
        result['report_path'] = str(final_json)
    except OSError as exc:
        tmp_json.unlink(missing_ok=True)
        result['report_error'] = f'Không ghi được báo cáo JSON: {exc}'
    return result


# ---------- F5 plan templates ----------
# A template is a saved PLAN (whitelisted fields only) under a name,
# stored at .work/plan-templates.json. It never contains row data,
# file paths, or an approval token: applying a template returns a
# plan that still goes through the normal preview -> token -> execute
# flow on the new file. A corrupt store reads as empty, never crashes.

_TEMPLATE_FIELDS = ('action', 'key', 'value', 'ref_key', 'ref_value', 'threshold', 'fold_diacritics',
                    'selected_columns', 'agg', 'message', 'allow_dates',
                    'lenient_numbers', 'clean_output')
_TEMPLATE_ACTIONS = ('lookup', 'summary', 'clean', 'filter', 'verify', 'scan', 'split', 'dedupe', 'dedupe_remove')


def _templates_path():
    return WORK / 'plan-templates.json'


def load_templates():
    try:
        data = json.loads(_templates_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict) and isinstance(v.get('plan'), dict)}


def _write_templates(store):
    WORK.mkdir(parents=True, exist_ok=True)
    target = _templates_path()
    tmp = target.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, target)


def save_template(name, plan):
    name = str(name or '').strip()
    if not name or len(name) > 80:
        raise ValueError('Tên mẫu phải có từ 1 đến 80 ký tự.')
    if not isinstance(plan, dict) or plan.get('action') not in _TEMPLATE_ACTIONS:
        raise ValueError('Chỉ lưu được mẫu từ một kế hoạch thao tác hoàn chỉnh.')
    clean = {}
    for field in _TEMPLATE_FIELDS:
        if field in plan and (isinstance(plan[field], (str, bool, int, float)) or plan[field] is None or (field == 'selected_columns' and isinstance(plan[field], list) and all(isinstance(x, str) for x in plan[field]))):
            clean[field] = list(plan[field]) if isinstance(plan[field], list) else plan[field]
    record = {'plan': clean, 'action': clean.get('action', ''),
              'saved_at': datetime.datetime.now().isoformat(timespec='seconds')}
    store = load_templates()
    store[name] = record
    _write_templates(store)
    return record


def delete_template(name):
    store = load_templates()
    if name not in store:
        return False
    del store[name]
    _write_templates(store)
    return True


def list_template_names():
    return sorted(load_templates())


def apply_template(name, source, reference=None):
    store = load_templates()
    if name not in store:
        raise KeyError(f'Không có mẫu thao tác tên "{name}".')
    plan = dict(store[name]['plan'])
    validate_plan(plan, source, reference)
    return plan


def record_usage(action, status, duration_seconds=0.0, rows=0, engine_used='', batch=False, source_name=''):
    try:
        WORK.mkdir(exist_ok=True)
        event = {
            'ts': datetime.datetime.now().isoformat(timespec='seconds'),
            'action': str(action or ''),
            'status': status,
            'duration_seconds': round(float(duration_seconds), 3),
            'rows': int(rows or 0),
            'engine': _engine_bucket(engine_used),
            'batch': bool(batch),
            'source': Path(source_name).name if source_name else '',
        }
        with open(WORK / 'usage-log.jsonl', 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + '\n')
    except (OSError, ValueError, TypeError):
        pass


def load_usage_events():
    events = []
    try:
        lines = (WORK / 'usage-log.jsonl').read_text(encoding='utf-8').splitlines()
    except OSError:
        return events
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get('ts'):
            events.append(item)
    return events


def compute_usage_stats(events, days=30, now=None, until=None):
    now = now or datetime.datetime.now()
    parsed = []
    for item in events:
        try:
            ts = datetime.datetime.fromisoformat(str(item.get('ts', '')))
        except ValueError:
            continue
        parsed.append((ts, item))
    cutoff = now - datetime.timedelta(days=days)
    in_period = [(ts, e) for ts, e in parsed if ts >= cutoff and (until is None or ts <= until)]
    per_day = {}
    for offset in range(days):
        day = (now - datetime.timedelta(days=offset)).date().isoformat()
        per_day[day] = 0
    per_action, per_engine, per_hour = {}, {}, [0] * 24
    success = failed = 0
    durations, total_rows = [], 0
    for ts, e in in_period:
        key = ts.date().isoformat()
        if key in per_day:
            per_day[key] += 1
        per_action[e.get('action', '')] = per_action.get(e.get('action', ''), 0) + 1
        per_engine[e.get('engine', 'Không rõ')] = per_engine.get(e.get('engine', 'Không rõ'), 0) + 1
        per_hour[ts.hour] += 1
        if e.get('status') == 'success':
            success += 1
        else:
            failed += 1
        try:
            durations.append(float(e.get('duration_seconds', 0)))
        except (TypeError, ValueError):
            pass
        try:
            total_rows += int(e.get('rows', 0))
        except (TypeError, ValueError):
            pass
    total_period = success + failed
    today_key = now.date().isoformat()
    recent = [e for _, e in sorted(parsed, key=lambda pair: pair[0])][-10:][::-1]
    return {
        'days': days,
        'total_all': len(parsed),
        'total_period': total_period,
        'today': per_day.get(today_key, 0),
        'success': success,
        'failed': failed,
        'success_rate': (success / total_period * 100) if total_period else 0.0,
        'avg_duration': (sum(durations) / len(durations)) if durations else 0.0,
        'total_rows': total_rows,
        'per_day': per_day,
        'per_action': per_action,
        'per_engine': per_engine,
        'per_hour': per_hour,
        'recent': recent,
    }


def compute_usage_pair(events, days=30, now=None):
    """Current-period stats plus the previous equal-length period, for KPI deltas."""
    now = now or datetime.datetime.now()
    current = compute_usage_stats(events, days=days, now=now, until=now)
    prev_now = now - datetime.timedelta(days=days)
    previous = compute_usage_stats(events, days=days, now=prev_now, until=prev_now)
    return current, previous


def trim_usage_log(max_age_days=365):
    """Drop log events older than max_age_days; returns how many were removed."""
    path = WORK / 'usage-log.jsonl'
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except OSError:
        return 0
    cutoff = datetime.datetime.now() - datetime.timedelta(days=max_age_days)
    kept, removed = [], 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
            ts = datetime.datetime.fromisoformat(str(item.get('ts', '')))
        except (ValueError, AttributeError):
            removed += 1
            continue
        if ts >= cutoff:
            kept.append(line)
        else:
            removed += 1
    if removed:
        try:
            path.write_text('\n'.join(kept) + ('\n' if kept else ''), encoding='utf-8')
        except OSError:
            return 0
    return removed


def load_dashboard_prefs():
    try:
        data = json.loads((WORK / 'dashboard-prefs.json').read_text(encoding='utf-8'))
        days = int(data.get('days', 30))
        mode = data.get('mode', 'day')
    except (OSError, ValueError, TypeError):
        return {'days': 30, 'mode': 'day'}
    return {'days': days if days in (7, 30, 90) else 30, 'mode': mode if mode in ('day', 'week') else 'day'}


def save_dashboard_prefs(days, mode):
    try:
        WORK.mkdir(exist_ok=True)
        (WORK / 'dashboard-prefs.json').write_text(json.dumps({'days': days, 'mode': mode}), encoding='utf-8')
    except OSError:
        pass


def execute(source, reference, plan, export_pdf=False, output_dir=OUTPUT, *, approval_token, _usage_batch=False, _verify_cache=None):
    if isinstance(plan, dict) and plan.get('action') == 'dedupe_remove':
        raise ValueError('Loại bỏ trùng (F6b) dùng vòng đời riêng: preview_dedupe_remove / execute_dedupe_remove.')
    started = time.time()
    action = plan.get('action', '') if isinstance(plan, dict) else ''
    engine_used = plan.get('engine_used', '') if isinstance(plan, dict) else ''
    source_name = source.get('path', '') if isinstance(source, dict) else ''
    try:
        tok = approval_token
        report = _execute_impl(source, reference, plan, export_pdf, output_dir, approval_token=tok, _verify_cache=_verify_cache)
    except Exception:
        record_usage(action, 'failed', time.time() - started, engine_used=engine_used, batch=_usage_batch, source_name=source_name)
        raise
    rows = 0
    if isinstance(source, dict):
        try:
            rows = len(source.get('data', []))
        except TypeError:
            rows = 0
    record_usage(action, 'success', time.time() - started, rows=rows, engine_used=engine_used, batch=_usage_batch, source_name=source_name)
    return report


def _write_csv_atomic(target, rows):
    target = Path(target)
    tmp = target.with_name(target.name + f'.tmp-{uuid.uuid4().hex[:6]}')
    try:
        with open(tmp, 'w', encoding='utf-8-sig', newline='') as handle:
            writer = csv.writer(handle)
            for row in rows:
                writer.writerow(row)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _write_report_json_atomic(json_target, report, artifact_target):
    json_target = Path(json_target)
    tmp = json_target.with_name(json_target.name + f'.tmp-{uuid.uuid4().hex[:6]}')
    try:
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp, json_target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        artifact = Path(artifact_target)
        if artifact.is_dir():
            shutil.rmtree(artifact, ignore_errors=True)
        else:
            artifact.unlink(missing_ok=True)
        raise


def _execute_impl(source, reference, plan, export_pdf=False, output_dir=OUTPUT, *, approval_token, _verify_cache=None):
    validate_plan(plan, source, reference)
    reference = reference if plan['action'] in ('lookup', 'verify') else None
    if not _token_matches(source, reference, plan, approval_token, export_pdf, output_dir):
        raise ValueError('Thiếu chấp nhận hoặc bản xem trước đã đổi; cần kiểm tra kết quả dự kiến lại.')
    for snapshot in (source, reference):
        if snapshot and file_hash(snapshot['path']) != snapshot['hash']:
            raise ValueError('File đã thay đổi sau khi đọc; cần nạp lại trước khi chạy.')
    if plan['action'] == 'verify':
        # Read-only path: recompute the reconciliation and publish a CSV
        # report (+ JSON twin, same convention as workbook runs). Neither
        # input file is ever written.
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex[:8]
        basename = f'{time.strftime("%Y%m%d-%H%M%S")}_verify_{token}'
        csv_target = output_dir / (basename + '.csv')
        rust_report, rust_state = _rust_verify_report(source, reference, plan, approval_token, csv_target, token)
        if rust_report is not None:
            _write_report_json_atomic(output_dir / (basename + '.json'), rust_report, csv_target)
            return rust_report
        checked = _cached_verify(source, reference, plan, _verify_cache)
        rows = [['Dòng', 'Khóa', 'Cột', 'Giá trị file gốc', 'Giá trị file đối chiếu', 'Kết quả']]
        rows.extend([issue['row'], issue['key'], issue['column'], issue['source_value'], issue['reference_value'], issue['status']]
                    for issue in checked['issues'])
        rows.extend(['', key, '', '', '', 'Chỉ có trong file đối chiếu'] for key in checked['extra_ref_keys'])
        _write_csv_atomic(csv_target, rows)
        report = dict(checked['summary'],
                      stats=dict(checked['summary']),
                      approval=dict(token=approval_token, plan=dict(plan), export_pdf=False),
                      formula_checks=0, saved_cell_checks=0,
                      preservation={'original_sheets': 0, 'unchanged': True},
                      source_unchanged=True, output=str(csv_target), pdf=None,
                      pdf_layout='Không yêu cầu',
                      security='Local; kiểm chứng chỉ đọc, không ghi file nguồn hay file đối chiếu',
                      key_policy='NFC + trim + casefold; giữ 0 đầu; số so theo giá trị',
                      output_sha256=file_hash(csv_target))
        if rust_state:
            report['verify_engine'] = rust_state
        _write_report_json_atomic(output_dir / (basename + '.json'), report, csv_target)
        return report
    if plan['action'] == 'scan':
        # F4 read-only path: publish a CSV report (+ JSON twin) with the
        # data-quality issues found. The source file is never written.
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex[:8]
        basename = f'{time.strftime("%Y%m%d-%H%M%S")}_scan_{token}'
        csv_target = output_dir / (basename + '.csv')
        checked = run_scan(source, plan)
        rows = [['Dòng', 'Cột', 'Loại vấn đề', 'Giá trị']]
        rows.extend([issue['row'], issue['column'], issue['type'], issue['value']] for issue in checked['issues'])
        _write_csv_atomic(csv_target, rows)
        report = dict(checked['summary'],
                      stats=dict(checked['summary']),
                      approval=dict(token=approval_token, plan=dict(plan), export_pdf=False),
                      formula_checks=0, saved_cell_checks=0,
                      preservation={'original_sheets': 0, 'unchanged': True},
                      source_unchanged=True, output=str(csv_target), pdf=None,
                      pdf_layout='Không yêu cầu',
                      security='Local; quét chất lượng chỉ đọc, không ghi file nguồn',
                      key_policy='NFC + trim + casefold; giữ 0 đầu; số so theo giá trị',
                      output_sha256=file_hash(csv_target))
        _write_report_json_atomic(output_dir / (basename + '.json'), report, csv_target)
        return report
    if plan['action'] == 'dedupe':
        # F6 read-only path: publish the candidate-group report (CSV +
        # JSON twin with full group detail). Analysis only — no row is
        # ever deleted or modified in v1.
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex[:8]
        basename = f'{time.strftime("%Y%m%d-%H%M%S")}_dedupe_{token}'
        csv_target = output_dir / (basename + '.csv')
        checked = run_dedupe(source, plan)
        compare_cols = checked['summary']['compare_columns']
        rows = [['Nhóm', 'Dòng', 'Loại', 'Điểm thấp nhất nhóm', 'Xung đột', 'Cột xung đột'] + compare_cols]
        rows.extend([r['group'], r['row'], r['type'], r['min_score'], r['conflict'], r['conflict_columns']] + r['values']
                    for r in checked['rows'])
        _write_csv_atomic(csv_target, rows)
        report = dict(checked['summary'],
                      stats=dict(checked['summary']),
                      groups=checked['groups'],
                      approval=dict(token=approval_token, plan=dict(plan), export_pdf=False),
                      formula_checks=0, saved_cell_checks=0,
                      preservation={'original_sheets': 0, 'unchanged': True},
                      source_unchanged=True, output=str(csv_target), pdf=None,
                      pdf_layout='Không yêu cầu',
                      security='Local; phân tích nghi trùng chỉ đọc, không ghi/xóa file nguồn',
                      key_policy='NFC + trim + casefold (+ bỏ dấu nếu fold_diacritics); Dice bigram đa tập',
                      output_sha256=file_hash(csv_target))
        _write_report_json_atomic(output_dir / (basename + '.json'), report, csv_target)
        return report
    if plan['action'] == 'split':
        # F2a read-only path: one CSV per split value inside a dedicated
        # subfolder, plus an index.json manifest there and the usual
        # JSON report next to it. The source file is never written.
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex[:8]
        basename = f'{time.strftime("%Y%m%d-%H%M%S")}_split_{token}'
        subdir = output_dir / basename
        # CTO condition (M1): write into a temporary sibling directory
        # and rename it into place only after every file + the index
        # are complete, so a failure mid-write never leaves a partial
        # result that looks finished. The temp dir is removed on error.
        tmp_subdir = output_dir / (basename + f'.tmp-{token}')
        planned = plan_split_groups(source, plan)
        sel = _parse_selected_columns(plan.get('selected_columns'), source['headers'])
        out_headers = sel if sel else list(source['headers'])
        out_idx = [source['headers'].index(c) for c in out_headers]
        manifest = []
        try:
            tmp_subdir.mkdir(parents=True, exist_ok=False)
            for g in planned['groups']:
                target = tmp_subdir / g['filename']
                with open(target, 'w', encoding='utf-8-sig', newline='') as handle:
                    writer = csv.writer(handle)
                    writer.writerow(out_headers)
                    for i in g['rows']:
                        writer.writerow(['' if source['data'][i][j] is None else source['data'][i][j] for j in out_idx])
                manifest.append({'value': g['value'], 'file': g['filename'], 'rows': len(g['rows'])})
            index_path = tmp_subdir / 'index.json'
            index_path.write_text(json.dumps({'split_column': plan['key'], 'files': manifest},
                                             ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(tmp_subdir, subdir)
        except BaseException:
            shutil.rmtree(tmp_subdir, ignore_errors=True)
            raise
        index_path = subdir / 'index.json'
        report = dict(planned['summary'],
                      stats=dict(planned['summary']),
                      approval=dict(token=approval_token, plan=dict(plan), export_pdf=False),
                      formula_checks=0, saved_cell_checks=0,
                      preservation={'original_sheets': 0, 'unchanged': True},
                      source_unchanged=True, output=str(subdir), pdf=None,
                      pdf_layout='Không yêu cầu',
                      security='Local; tách file chỉ đọc file nguồn, ghi file con mới vào thư mục kết quả',
                      key_policy='NFC + trim + casefold; giữ 0 đầu; số so theo giá trị',
                      files=manifest,
                      output_sha256=file_hash(index_path))
        _write_report_json_atomic(output_dir / (basename + '.json'), report, subdir)
        return report
    token = uuid.uuid4().hex[:8]
    sheets, result_name, stats = prepare_sheets(source, reference, plan, token)
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='run-', dir=WORK) as directory:
        directory = Path(directory)
        input_copy = None
        if Path(source['path']).suffix.lower() in ('.xlsx', '.xls'):
            input_copy = directory / ('input' + Path(source['path']).suffix.lower())
            shutil.copyfile(source['path'], input_copy)
            if file_hash(input_copy) != source['hash']:
                raise ValueError('Bản sao nguồn không khớp với dữ liệu đã đọc.')
        staging = directory / 'result.xlsx'
        pdf = directory / 'preview.pdf' if export_pdf else None
        verified = bridge({'operation': 'write', 'input': str(input_copy) if input_copy else None, 'output': str(staging), 'pdf': str(pdf) if pdf else None, 'result_sheet': result_name, 'sheets': sheets, 'tolerance': 0.000001}, directory)
        if not staging.exists() or not zipfile.is_zipfile(staging):
            raise RuntimeError('Excel chưa tạo XLSX hợp lệ.')
        saved_checks = verify_saved_result(staging, sheets)
        preservation = preserve_check(source['path'], staging) if input_copy else {'original_sheets': 0, 'unchanged': True}
        if not preservation['unchanged']:
            raise RuntimeError('Workbook thay đổi nội dung ngoài phạm vi; không bàn giao kết quả: ' + ', '.join(preservation['changed_addresses']))
        for snapshot in (source, reference):
            if snapshot and file_hash(snapshot['path']) != snapshot['hash']:
                raise RuntimeError('File nguồn thay đổi trong lúc chạy; không bàn giao kết quả.')
        expected_checks = sum(len(spec['formulas']) for spec in sheets)
        if verified['formula_checks'] != expected_checks:
            raise RuntimeError('Số phép kiểm tra công thức không khớp.')
        basename = f'{time.strftime("%Y%m%d-%H%M%S")}_{plan["action"]}_{token}'
        target = output_dir / (basename + '.xlsx')
        pdf_target = None
        if pdf:
            if not pdf.exists() or not pdf.read_bytes().startswith(b'%PDF-'):
                raise RuntimeError('PDF không xuất thành công.')
            pdf_target = output_dir / (basename + '.pdf')
        report = dict(stats, **verified, approval=dict(token=approval_token, plan=dict(plan), export_pdf=bool(export_pdf)), saved_cell_checks=saved_checks, preservation=preservation, source_unchanged=True, output=str(target), pdf=str(pdf_target) if pdf_target else None, pdf_layout='Chưa kiểm tra trực quan' if pdf_target else 'Không yêu cầu', security='Local; chưa nghiệm thu mã hóa/egress/AutoRecover của toàn máy', key_policy='NFC + trim + casefold; giữ 0 đầu', output_sha256=file_hash(staging))
        report_staging = directory / 'report.json'
        report_staging.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        files = [(staging, target)]
        if pdf:
            files.append((pdf, pdf_target))
        files.append((report_staging, output_dir / (basename + '.json')))
        published = []
        try:
            for private_path, public_path in files:
                publish_file(private_path, public_path)
                published.append(public_path)
        except Exception:
            for public_path in published:
                public_path.unlink(missing_ok=True)
            raise
    return report


def execute_batch(source_dir, reference_path=None, plan=None, output_dir=OUTPUT, *,
                  export_pdf=False, file_pattern=None, sheet='', header_row=1,
                  auto_heal=True, lenient=True, on_progress=None):
    """Execute an approved plan across all spreadsheets in source_dir with 0 AI tokens.
    Processes each file independently, catches per-file errors, and publishes a summary report.
    """
    import fnmatch
    source_dir = Path(source_dir).resolve(strict=True)
    if not source_dir.is_dir():
        raise NotADirectoryError(f'Thư mục nguồn không hợp lệ: {source_dir}')

    if not plan or not isinstance(plan, dict) or plan.get('action') not in ('lookup', 'summary', 'clean', 'filter', 'verify'):
        raise ValueError('Kế hoạch thực thi không hợp lệ. Cần một kế hoạch đối chiếu, tổng hợp, lọc, làm sạch hoặc kiểm chứng đã duyệt.')

    output_dir = Path(output_dir or OUTPUT).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    # 1. Inspect reference once if lookup or verify
    ref_snapshot = None
    if plan['action'] in ('lookup', 'verify'):
        if not reference_path:
            raise ValueError('Thao tác đối chiếu (lookup) cần có file danh mục tham chiếu.' if plan['action'] == 'lookup' else 'Thao tác kiểm chứng (verify) cần có file đối chiếu.')
        ref_snapshot = inspect_file(reference_path, lenient=lenient, auto_heal=auto_heal)
        if plan.get('ref_key') and plan['ref_key'] not in ref_snapshot['headers']:
            matched_rk = ai_client.fuzzy_match_column(plan['ref_key'], ref_snapshot['headers'])
            if matched_rk and matched_rk in ref_snapshot['headers']:
                plan['ref_key'] = matched_rk
        if plan.get('ref_value') and plan['ref_value'] not in ref_snapshot['headers']:
            matched_rv = ai_client.fuzzy_match_column(plan['ref_value'], ref_snapshot['headers'])
            if matched_rv and matched_rv in ref_snapshot['headers']:
                plan['ref_value'] = matched_rv

    # 2. Collect candidate files
    valid_exts = ('.xlsx', '.xls', '.csv')
    candidates = []
    for item in sorted(source_dir.iterdir()):
        if not item.is_file():
            continue
        if item.name.startswith(('~', '.~', '.')):
            continue
        if item.suffix.lower() not in valid_exts:
            continue
        if file_pattern and not fnmatch.fnmatch(item.name.lower(), file_pattern.lower()):
            continue
        if item.parent == output_dir and (bool(re.match(r'^\d{8}-\d{6}_', item.name)) or item.name.startswith('batch_report_')):
            continue
        candidates.append(item)

    if not candidates:
        raise ValueError(f'Không tìm thấy file bảng tính (XLSX, XLS, CSV) nào trong thư mục {source_dir}.')

    start_time = time.time()
    # P1-b: per-batch verify-result cache (see _cached_verify). Created
    # here, threaded into this batch's previews and executions, and
    # dropped when the call returns — never shared between batches,
    # never persisted.
    verify_cache = {} if plan['action'] == 'verify' else None
    results = []
    succeeded = 0
    failed = 0

    for idx, fpath in enumerate(candidates):
        item_res = {
            'index': idx + 1,
            'file': fpath.name,
            'path': str(fpath),
            'status': 'pending',
            'error': None,
            'output': None,
            'rows': 0,
            'stats': {}
        }
        try:
            h_row = header_row
            try:
                src = inspect_file(fpath, sheet=sheet, header_row=h_row, lenient=lenient, auto_heal=auto_heal)
            except HeaderValidationError:
                src = inspect_file(fpath, sheet=sheet, header_row='auto', lenient=lenient, auto_heal=auto_heal)
            item_res['rows'] = len(src.get('data', []))

            # Adaptive column matching:
            file_plan = dict(plan)
            file_plan.setdefault('clean_output', True)
            file_plan.setdefault('lenient_numbers', True)
            file_plan.setdefault('allow_dates', True)
            req_key = file_plan.get('key', '')
            if req_key and req_key not in src['headers']:
                matched_k = ai_client.fuzzy_match_column(req_key, src['headers'])
                if matched_k and matched_k in src['headers']:
                    file_plan['key'] = matched_k
                else:
                    raise ValueError(f"File thiếu cột khóa '{req_key}'. Các cột hiện có: {', '.join(src['headers'][:5])}")

            if file_plan['action'] == 'summary':
                v_col = file_plan.get('value', '')
                if v_col and v_col not in src['headers']:
                    matched_v = ai_client.fuzzy_match_column(v_col, src['headers'])
                    if matched_v and matched_v in src['headers']:
                        file_plan['value'] = matched_v
                    else:
                        raise ValueError(f"File thiếu cột số '{v_col}'.")

            extra = {'_verify_cache': verify_cache} if verify_cache is not None else {}
            prev = preview_plan(src, ref_snapshot, file_plan, export_pdf=export_pdf, output_dir=output_dir, _verify_cache=verify_cache)
            exec_res = execute(src, ref_snapshot, file_plan, export_pdf=export_pdf, output_dir=output_dir, approval_token=prev['approval_token'], _usage_batch=True, **extra)

            item_res['status'] = 'success'
            item_res['output'] = exec_res['output']
            item_res['pdf'] = exec_res.get('pdf')
            item_res['stats'] = exec_res.get('stats', {})
            if plan['action'] == 'verify':
                item_res['engine'] = exec_res.get('verify_engine', 'python')
            succeeded += 1
        except Exception as exc:
            item_res['status'] = 'failed'
            item_res['error'] = str(exc)
            failed += 1

        results.append(item_res)
        if callable(on_progress):
            try:
                on_progress(idx + 1, len(candidates), item_res)
            except Exception:
                pass

    elapsed = round(time.time() - start_time, 2)
    batch_token = uuid.uuid4().hex[:8]
    summary_report = {
        'batch_id': batch_token,
        'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
        'source_dir': str(source_dir),
        'plan': plan,
        'total_files': len(candidates),
        'succeeded': succeeded,
        'failed': failed,
        'duration_seconds': elapsed,
        'zero_tokens_used': True,
        'results': results
    }
    if plan['action'] == 'verify':
        # Auditable roll-up for batch verification: totals are summed from
        # the per-file details above, never a replacement for them. The
        # groups are not mutually exclusive (a duplicated key is counted
        # separately from matched/mismatched rows), exactly as reported
        # per file.
        verify_totals = {'files_processed': len(candidates), 'files_succeeded': succeeded, 'files_failed': failed,
                         'rows_matched': 0, 'rows_mismatched': 0, 'missing_reference': 0,
                         'duplicate_keys': 0, 'empty_keys': 0, 'cells_mismatch': 0}
        for r in results:
            if r['status'] != 'success':
                continue
            st = r.get('stats') or {}
            verify_totals['rows_matched'] += st.get('matched_rows', 0)
            verify_totals['rows_mismatched'] += st.get('mismatch_rows', 0)
            verify_totals['missing_reference'] += st.get('missing_rows', 0)
            verify_totals['duplicate_keys'] += st.get('duplicate_ref_rows', 0)
            verify_totals['empty_keys'] += st.get('blank_key_rows', 0)
            verify_totals['cells_mismatch'] += st.get('cells_mismatch', 0)
        summary_report['verify_totals'] = verify_totals
        summary_report['reference_file'] = str(reference_path) if reference_path else ''
        summary_report['verify_key'] = plan.get('key', '')
        summary_report['verify_ref_key'] = plan.get('ref_key', '')
        summary_report['verify_compared_columns'] = plan.get('selected_columns', '')
    report_file = output_dir / f"batch_report_{time.strftime('%Y%m%d-%H%M%S')}_{batch_token}.json"
    report_file.write_text(json.dumps(summary_report, ensure_ascii=False, indent=2), encoding='utf-8')
    summary_report['report_file'] = str(report_file)
    return summary_report


def xml_text(node):
    text = ''.join(item.text or '' for item in node.findall('s:t', NS) + node.findall('s:r/s:t', NS))
    return decode_excel_text(text)


def decode_excel_text(text):
    unescaped = re.sub(r'_x([0-9A-Fa-f]{4})_', lambda match: chr(int(match[1], 16)), text)
    return unescaped.encode('utf-16-le', errors='surrogatepass').decode('utf-16-le')


def xml_value(cell, strings):
    kind = cell.get('t', 'n')
    value = cell.findtext('s:v', default='', namespaces=NS)
    if kind == 's':
        txt = strings[int(value)]
        return ('text', txt) if txt != '' else ('empty', None)
    if kind == 'inlineStr':
        node = cell.find('s:is', NS)
        # openpyxl writes empty text cells as <c t="inlineStr"/> with no <is>,
        # while other writers emit <is><t/></is>; both represent an empty cell.
        txt = xml_text(node) if node is not None else ''
        return ('text', txt) if txt != '' else ('empty', None)
    if kind == 'b':
        return ('bool', value == '1')
    if kind == 'str':
        txt = decode_excel_text(value)
        return ('text', txt) if txt != '' else ('empty', None)
    if kind in ('n', '') and value:
        return ('number', Decimal(value))
    if not value:
        return ('empty', None)
    return (kind, value)


def worksheet_parts(archive):
    book = read_xml(archive, 'xl/workbook.xml')
    rels = {r.get('Id'): r.get('Target') for r in read_xml(archive, 'xl/_rels/workbook.xml.rels')}
    return {sheet.get('name'): rels[sheet.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')] for sheet in book.findall('s:sheets/s:sheet', NS)}


def verify_saved_result(path, specs):
    checks = 0
    with zipfile.ZipFile(path) as archive:
        strings = [xml_text(item) for item in read_xml(archive, 'xl/sharedStrings.xml')] if 'xl/sharedStrings.xml' in archive.namelist() else []
        parts = worksheet_parts(archive)
        for spec in specs:
            target = parts[spec['name']]
            target = target.lstrip('/') if target.startswith('/') else 'xl/' + target
            cells = {cell.get('r'): cell for cell in read_xml(archive, target).findall('.//s:sheetData/s:row/s:c', NS)}
            formulas = {(patch['row'], patch['col']): patch for patch in spec['formulas']}
            for r, row in enumerate(spec['rows'], 1):
                for c, expected in enumerate(row, 1):
                    cell = cells.get(column_name(c) + str(r))
                    patch = formulas.get((r, c))
                    if (cell is not None and cell.find('s:f', NS) is not None) != bool(patch):
                        raise RuntimeError('Công thức sau khi lưu không khớp với kế hoạch.')
                    if patch:
                        expected = patch['expected']
                    kind, actual = xml_value(cell, strings) if cell is not None else ('empty', None)
                    if expected is None or expected == '':
                        valid = actual is None or actual == ''
                    elif isinstance(expected, bool):
                        valid = kind == 'bool' and actual == expected
                    elif isinstance(expected, (int, float)):
                        valid = kind == 'number' and actual.is_finite() and abs(actual - Decimal(str(expected))) <= Decimal('0.000001')
                    else:
                        valid = kind == 'text' and actual == str(expected)
                    if not valid:
                        raise RuntimeError(f'Giá trị sau khi lưu không khớp: {spec["name"]}!{column_name(c)}{r}')
                    checks += 1
    return checks


def semantic_sheets(path, only_sheets=None):
    if only_sheets is not None and not only_sheets:
        return {}
    with zipfile.ZipFile(path) as archive:
        strings = []
        if 'xl/sharedStrings.xml' in archive.namelist():
            for item in read_xml(archive, 'xl/sharedStrings.xml'):
                strings.append(xml_text(item))
        book = read_xml(archive, 'xl/workbook.xml')
        rels = {r.get('Id'): r.get('Target') for r in read_xml(archive, 'xl/_rels/workbook.xml.rels')}
        result = {}
        for sheet in book.findall('s:sheets/s:sheet', NS):
            sname = sheet.get('name')
            if only_sheets is not None and sname not in only_sheets:
                continue
            rid = sheet.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
            target = rels[rid]
            target = target.lstrip('/') if target.startswith('/') else 'xl/' + target
            cells = {}
            for cell in read_xml(archive, target).findall('.//s:sheetData/s:row/s:c', NS):
                formula = cell.find('s:f', NS)
                if formula is not None:
                    content = ('formula', formula.text or '', tuple(sorted(formula.attrib.items())))
                else:
                    content = xml_value(cell, strings)
                if content[0] != 'empty':
                    cells[cell.get('r')] = content
            result[sname] = cells
        return result


def preserve_check(original, result):
    if not zipfile.is_zipfile(original):
        return {'original_sheets': 1, 'unchanged': True, 'changed_sheets': [], 'changed_addresses': [], 'scope': 'Chuyển đổi từ định dạng XLS cũ sang XLSX'}
    before = semantic_sheets(original)
    after = semantic_sheets(result, only_sheets=set(before))
    changed = []
    addresses = []
    for name, before_cells in before.items():
        after_cells = after.get(name, {})
        sheet_changed = False
        all_keys = set(before_cells) | set(after_cells)
        for address in all_keys:
            val_before = before_cells.get(address)
            val_after = after_cells.get(address)
            if val_before == val_after:
                continue
            # If both are numbers, check numeric tolerance (for Excel float normalization, e.g. 3E-12 on Google Forms timestamps)
            if (val_before and val_after and
                val_before[0] == 'number' and val_after[0] == 'number'):
                diff = abs(val_before[1] - val_after[1])
                if diff <= Decimal('0.00001'):
                    continue
            sheet_changed = True
            addresses.append(f'{name}!{address}')
        if sheet_changed:
            changed.append(name)
    return {'original_sheets': len(before), 'unchanged': not changed, 'changed_sheets': changed, 'changed_addresses': addresses[:10], 'scope': 'Giá trị và công thức của sheet gốc; chưa chứng minh mọi đối tượng/định dạng'}


def ai_plan(prompt, source, reference=None, allow_clarify=False, provider=None, api_key=None, model=None):
    plan = ai_client.request_plan(prompt, source['headers'], reference['headers'] if reference else (), provider=provider, api_key=api_key, model=model)
    return validate_plan(plan, source, reference, allow_clarify)


def confirm_cloud_preview(prompt, source, reference=None, provider=None, parent=None, ask=None, api_key=None):
    """Show the exact masked prompt/columns before a cloud request, on the Tk main thread.

    Returns ``(approved, preview)``. When the router would stay local, no dialog
    is shown and no data can leave the machine. ``ask`` is injectable for tests.
    """
    preview = ai_client.cloud_preview(
        prompt,
        source.get('headers', ()) if source else (),
        reference.get('headers', ()) if reference else (),
        provider=provider,
        api_key=api_key,
    )
    if not preview['will_send']:
        return True, preview

    ask = ask or messagebox.askokcancel
    targets = ', '.join(preview['providers']) or (provider or 'Cloud').upper()
    body = (
        f'Đích: {targets}\n\n'
        'Nội dung chính xác sẽ gửi lên cloud (đã che dữ liệu nhận diện):\n\n'
        f"{preview['prompt']}"
    )
    if preview['columns']:
        body += '\n\nTên cột gửi kèm: ' + ', '.join(preview['columns'])
    body += '\n\nBấm OK để gửi; Cancel để hủy. Nếu hủy, không có dữ liệu nào rời khỏi máy.'
    return bool(ask('☁ Xem trước nội dung gửi Cloud', body, parent=parent)), preview


class _ToolTip:
    """Minimal hover tooltip (stdlib Tk only); shows a small label near the widget."""

    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.tip = None
        widget.bind('<Enter>', self._show, add='+')
        widget.bind('<Leave>', self._hide, add='+')

    def _show(self, _event=None):
        import tkinter as tk  # local import: app.py imports Tk lazily inside gui()
        if self.tip is not None:
            return
        try:
            x = self.widget.winfo_rootx() + 12
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
            self.tip = tk.Toplevel(self.widget)
            self.tip.wm_overrideredirect(True)
            self.tip.wm_geometry(f'+{x}+{y}')
            tk.Label(self.tip, text=self.text, justify='left', background='#ffffe0',
                     relief='solid', borderwidth=1, font=('Segoe UI', 8), wraplength=380).pack()
        except tk.TclError:
            self.tip = None

    def _hide(self, _event=None):
        import tkinter as tk  # local import: app.py imports Tk lazily inside gui()
        if self.tip is not None:
            try: self.tip.destroy()
            except tk.TclError: pass
            self.tip = None


def open_ai_settings_dialog(app, tk, ttk, messagebox):
    """AI settings dialog, extracted from gui() in Cycle 2.

    Kept behaviour-identical: labels, sizing, save/test-connection logic and
    DPAPI handling are unchanged; only the closure variables are parameters.
    """
    cfg = ai_client.get_config()
    prov_keys = cfg.get('provider_keys', {})

    dlg = tk.Toplevel(app.window)
    dlg.title('Cài đặt AI & Smart Router (Luân phiên Model Miễn phí / Trả phí)')
    dlg.geometry('680x670')
    dlg.minsize(650, 620)
    dlg.transient(app.window)
    dlg.grab_set()

    f = ttk.Frame(dlg, padding=16)
    f.pack(fill='both', expand=True)

    ttk.Label(f, text='⚡ Cấu hình Smart Multi-Model Router', font=('Segoe UI', 13, 'bold'), foreground='#0d6efd').pack(anchor='w', pady=(0, 2))
    ttk.Label(f, text='🔒 Khóa API được mã hóa bằng Windows DPAPI (phạm vi người dùng hiện tại). Khi bạn BẬT chế độ cloud, hệ thống luân phiên giữa các model khi hết hạn mức (quota) hoặc sự cố kết nối, và chuyển về Ollama Offline khi mất mạng nếu bạn bật dự phòng. Mặc định chỉ chạy Ollama cục bộ.', font=('Segoe UI', 8, 'italic'), foreground='#198754', wraplength=610).pack(anchor='w', pady=(0, 8))

    top_frame = ttk.LabelFrame(f, text='Chế độ hoạt động', padding=8)
    top_frame.pack(fill='x', pady=(0, 8))

    row_top = ttk.Frame(top_frame)
    row_top.pack(fill='x', pady=2)
    ttk.Label(row_top, text='Động cơ ưu tiên:').pack(side='left', padx=(0, 8))

    prov_var = tk.StringVar(value=cfg.get('provider', 'ollama'))
    prov_cb = ttk.Combobox(row_top, textvariable=prov_var, values=['ollama', 'smart_local', 'smart', 'heuristic', 'gemini', 'groq', 'openai', 'openrouter'], state='readonly', width=16)
    prov_cb.pack(side='left', padx=(0, 16))

    fallback_var = tk.BooleanVar(value=cfg.get('auto_fallback', True))
    cb_fallback = ttk.Checkbutton(row_top, text='Tự động dự phòng Ollama khi mất mạng', variable=fallback_var)
    cb_fallback.pack(side='left')
    _ToolTip(cb_fallback, 'Khi các Cloud model lỗi/hết quota, tự chuyển xuống Ollama chạy trên máy của bạn (cần đã cài runtime và model).')

    row_num = ttk.Frame(top_frame)
    row_num.pack(fill='x', pady=2)
    dot_var = tk.BooleanVar(value=cfg.get('vn_dot_thousands', True))
    cb_dot = ttk.Checkbutton(row_num, text='Số dạng 500.000 hiểu là 500 nghìn (chế độ đọc số nới lỏng)', variable=dot_var)
    cb_dot.pack(side='left')
    _ToolTip(cb_dot, 'Quyết định 2026-10-30: khi BẬT, số có MỘT dấu chấm và đúng 3 chữ số sau dấu chấm (500.000, 12.345) được hiểu là phân nhóm nghìn kiểu VN. TẮT thì giữ nghĩa thập phân quốc tế (500.000 = 500). Số 0.xxx luôn là thập phân. Chỉ áp dụng khi kế hoạch bật đọc số nới lỏng (lenient).')

    keys_frame = ttk.LabelFrame(f, text='Quản lý Khóa API các Nhà cung cấp (Tự động xoay vòng)', padding=8)
    keys_frame.pack(fill='x', pady=(0, 8))

    grid = ttk.Frame(keys_frame)
    grid.pack(fill='x')

    # 1. Google Gemini
    ttk.Label(grid, text='Google Gemini Key (Free):', font=('Segoe UI', 9, 'bold')).grid(row=0, column=0, sticky='w', pady=3)
    gemini_key_var = tk.StringVar(value=prov_keys.get('gemini', ''))
    gemini_entry = ttk.Entry(grid, textvariable=gemini_key_var, width=34, show='*')
    gemini_entry.grid(row=0, column=1, sticky='ew', pady=3, padx=4)
    ttk.Label(grid, text='(aistudio.google.com)', font=('Segoe UI', 8, 'italic'), foreground='#6c757d').grid(row=0, column=2, sticky='w', padx=4)

    # 2. Groq Cloud
    ttk.Label(grid, text='Groq Cloud Key (Free 70B):', font=('Segoe UI', 9, 'bold')).grid(row=1, column=0, sticky='w', pady=3)
    groq_key_var = tk.StringVar(value=prov_keys.get('groq', ''))
    groq_entry = ttk.Entry(grid, textvariable=groq_key_var, width=34, show='*')
    groq_entry.grid(row=1, column=1, sticky='ew', pady=3, padx=4)
    ttk.Label(grid, text='(console.groq.com)', font=('Segoe UI', 8, 'italic'), foreground='#6c757d').grid(row=1, column=2, sticky='w', padx=4)

    # 3. OpenAI Official
    ttk.Label(grid, text='OpenAI API Key:').grid(row=2, column=0, sticky='w', pady=3)
    openai_key_var = tk.StringVar(value=prov_keys.get('openai', '') or cfg.get('openai_api_key', ''))
    openai_entry = ttk.Entry(grid, textvariable=openai_key_var, width=34, show='*')
    openai_entry.grid(row=2, column=1, sticky='ew', pady=3, padx=4)
    ttk.Label(grid, text='(platform.openai.com)', font=('Segoe UI', 8, 'italic'), foreground='#6c757d').grid(row=2, column=2, sticky='w', padx=4)

    # Toggle show keys
    show_keys_var = tk.BooleanVar(value=False)
    def toggle_show():
        sh = '' if show_keys_var.get() else '*'
        gemini_entry.configure(show=sh)
        groq_entry.configure(show=sh)
        openai_entry.configure(show=sh)
    ttk.Checkbutton(grid, text='Hiện mã khóa API', variable=show_keys_var, command=toggle_show).grid(row=3, column=1, sticky='w', pady=2, padx=4)

    grid.columnconfigure(1, weight=1)

    # Advanced Custom Endpoint (OpenAI-compatible)
    adv_frame = ttk.LabelFrame(f, text='Cổng Tùy chỉnh (OpenAI-compatible / Custom Base URL)', padding=8)
    adv_frame.pack(fill='x', pady=(0, 6))

    adv_grid = ttk.Frame(adv_frame)
    adv_grid.pack(fill='x')

    ttk.Label(adv_grid, text='Base URL:').grid(row=0, column=0, sticky='w', pady=2)
    url_var = tk.StringVar(value=cfg.get('openai_base_url', 'https://api.openai.com/v1'))
    ttk.Entry(adv_grid, textvariable=url_var, width=34).grid(row=0, column=1, sticky='ew', pady=2, padx=4)

    ttk.Label(adv_grid, text='Model:').grid(row=0, column=2, sticky='w', pady=2, padx=(6, 2))
    model_var = tk.StringVar(value=cfg.get('openai_model', 'gpt-4o-mini'))
    ttk.Entry(adv_grid, textvariable=model_var, width=16).grid(row=0, column=3, sticky='ew', pady=2)

    adv_grid.columnconfigure(1, weight=1)

    opt_frame = ttk.LabelFrame(f, text='Tùy chọn Nâng cao (Model cục bộ & Rust — mặc định TẮT)', padding=8)
    opt_frame.pack(fill='x', pady=(0, 6))
    knn_var = tk.BooleanVar(value=bool(cfg.get('knn_recovery_engine', False)))
    rf_var = tk.BooleanVar(value=bool(cfg.get('tree_recovery_engine', False)))
    rplan_var = tk.BooleanVar(value=bool(cfg.get('rust_plan_engine', False)))
    rver_var = tk.BooleanVar(value=bool(cfg.get('rust_verify_engine', False)))
    fb_var = tk.BooleanVar(value=bool(cfg.get('prompt_feedback_optin', False)))
    ttk.Checkbutton(opt_frame, text='Bật kNN recovery (Pass 2)', variable=knn_var).grid(row=0, column=0, sticky='w', padx=(0, 14), pady=2)
    ttk.Checkbutton(opt_frame, text='Bật Random Forest recovery (Pass 2)', variable=rf_var).grid(row=0, column=1, sticky='w', pady=2)
    ttk.Checkbutton(opt_frame, text='Bật Rust plan sidecar (Pass 1)', variable=rplan_var).grid(row=1, column=0, sticky='w', padx=(0, 14), pady=2)
    ttk.Checkbutton(opt_frame, text='Bật Rust verify sidecar (CSV)', variable=rver_var).grid(row=1, column=1, sticky='w', pady=2)
    ttk.Checkbutton(opt_frame, text='Ghi log học cải tiến prompt (Flywheel cục bộ, đã che PII)', variable=fb_var).grid(row=2, column=0, columnspan=2, sticky='w', pady=2)

    status_lbl = ttk.Label(f, text='', font=('Segoe UI', 9), wraplength=610)
    status_lbl.pack(fill='x', pady=4)

    btn_box = ttk.Frame(f)
    btn_box.pack(fill='x', pady=(6, 0))

    def test_conn():
        status_lbl.configure(text='Đang kiểm tra kết nối...', foreground='#0d6efd')
        dlg.update()
        p = prov_var.get()
        k = ''
        u = None
        if p == 'gemini':
            k = gemini_key_var.get().strip()
            u = ai_client.PROVIDER_PROFILES['gemini']['base_url']
        elif p == 'groq':
            k = groq_key_var.get().strip()
            u = ai_client.PROVIDER_PROFILES['groq']['base_url']
        elif p == 'openai':
            k = openai_key_var.get().strip()
            u = url_var.get().strip()
        elif p in ('smart', 'smart_local'):
            k = gemini_key_var.get().strip() or groq_key_var.get().strip() or openai_key_var.get().strip()
            if gemini_key_var.get().strip():
                u = ai_client.PROVIDER_PROFILES['gemini']['base_url']
            elif groq_key_var.get().strip():
                u = ai_client.PROVIDER_PROFILES['groq']['base_url']
            else:
                u = url_var.get().strip()
        ok, msg = ai_client.test_ai_connection(p, api_key=k, base_url=u)
        status_lbl.configure(text=msg, foreground='#198754' if ok else '#dc3545')

    def save_settings():
        g_key = gemini_key_var.get().strip()
        gr_key = groq_key_var.get().strip()
        o_key = openai_key_var.get().strip()
        try:
            ai_client.save_config({
                'provider': prov_var.get(),
                'auto_fallback': fallback_var.get(),
                'vn_dot_thousands': dot_var.get(),
                'knn_recovery_engine': knn_var.get(),
                'tree_recovery_engine': rf_var.get(),
                'rust_plan_engine': rplan_var.get(),
                'rust_verify_engine': rver_var.get(),
                'prompt_feedback_optin': fb_var.get(),
                'openai_api_key': o_key,
                'openai_model': model_var.get().strip(),
                'openai_base_url': url_var.get().strip(),
                'provider_keys': {
                    'gemini': g_key,
                    'groq': gr_key,
                    'openai': o_key,
                }
            })
        except RuntimeError as exc:
            messagebox.showerror('Không lưu được cấu hình', str(exc), parent=dlg)
            return
        app.ai_provider.set(prov_var.get())
        app.update_engine_badge()
        dlg.destroy()
        app.note('Đã lưu cấu hình Smart Router & mã hóa DPAPI an toàn.')

    ttk.Button(btn_box, text='Kiểm tra kết nối', command=test_conn).pack(side='left')
    ttk.Button(btn_box, text='Lưu cấu hình', style='Highlight.TButton', command=save_settings).pack(side='right')
    ttk.Button(btn_box, text='Hủy', command=dlg.destroy).pack(side='right', padx=6)

    # Size to the real content so the action buttons are never clipped
    # (Cycle 0 UI-02: fixed 650x550 cut the bottom row on 100% scaling).
    dlg.update_idletasks()
    width = min(max(650, dlg.winfo_reqwidth()), dlg.winfo_screenwidth() - 40)
    height = min(max(550, dlg.winfo_reqheight()), dlg.winfo_screenheight() - 80)
    dlg.geometry(f'{width}x{height}')


def review_plan_dialog(app, source, reference, plan, preview, export_pdf,
                       tk, ttk, messagebox, filedialog):
    """Review/approve dialog, extracted from gui() in Cycle 3.

    Behaviour is unchanged: same badges, table, token re-check and buttons.
    """
    dialog = tk.Toplevel(app.window)
    dialog.title('Kiểm tra kết quả dự kiến · Chưa thực hiện')
    dialog.transient(app.window)
    dialog.geometry(f'{min(1080, app.window.winfo_screenwidth() - 60)}x{min(680, app.window.winfo_screenheight() - 80)}')
    dialog.grab_set()

    frame = ttk.Frame(dialog, padding=16)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='Kiểm tra trước khi chấp nhận và thực thi', font=('Segoe UI', 15, 'bold'), foreground='#0d6efd').pack(anchor='w')

    # Summary Badges
    stats = preview.get('stats', {})
    badge_bar = ttk.Frame(frame)
    badge_bar.pack(fill='x', pady=(6, 4))

    def add_badge(parent, label, val, bg='#e9ecef', fg='#212529'):
        card = tk.Label(parent, text=f"{label}: {val}", font=('Segoe UI', 9, 'bold'), bg=bg, fg=fg, padx=8, pady=3, relief='solid', borderwidth=1)
        card.pack(side='left', padx=(0, 8))

    if plan['action'] == 'lookup':
        add_badge(badge_bar, '✓ Khớp', stats.get('matched', 0), bg='#d1e7dd', fg='#0f5132')
        add_badge(badge_bar, '⚠ Thiếu / Trống', stats.get('missing', 0), bg='#fff3cd', fg='#664d03')
        add_badge(badge_bar, '⚡ Khóa trùng', stats.get('duplicate', 0), bg='#f8d7da', fg='#842029')
    elif plan['action'] == 'summary':
        add_badge(badge_bar, '📊 Số nhóm', stats.get('groups', 0), bg='#cfe2ff', fg='#084298')
        add_badge(badge_bar, '💰 Tổng dự kiến', stats.get('independent_total', 0), bg='#d1e7dd', fg='#0f5132')
    elif plan['action'] == 'clean':
        add_badge(badge_bar, '🧹 Ô làm sạch', stats.get('changed_cells', 0), bg='#d1e7dd', fg='#0f5132')
    elif plan['action'] == 'filter':
        add_badge(badge_bar, '🎯 Dòng trích xuất', f"{stats.get('filtered_rows', 0)} / {stats.get('source_rows', 0)} dòng", bg='#d1e7dd', fg='#0f5132')
        add_badge(badge_bar, '🔍 Tiêu chí', stats.get('criteria', ''), bg='#cfe2ff', fg='#084298')
    elif plan['action'] == 'verify':
        add_badge(badge_bar, '✓ Dòng khớp', stats.get('matched_rows', 0), bg='#d1e7dd', fg='#0f5132')
        add_badge(badge_bar, '❌ Dòng lệch', stats.get('mismatch_rows', 0), bg='#f8d7da', fg='#842029')
        add_badge(badge_bar, '⚠ Thiếu ở file đối chiếu', stats.get('missing_rows', 0), bg='#fff3cd', fg='#664d03')
    if plan['action'] != 'verify':
        add_badge(badge_bar, '🔍 Công thức đối soát', preview.get('formula_checks', 0), bg='#e2e3e5', fg='#41464b')

    labels = {'source_rows': 'Dòng nguồn', 'filtered_rows': 'Dòng trích xuất', 'criteria': 'Tiêu chí lọc', 'matched': 'Khớp', 'missing': 'Thiếu / khóa trống', 'duplicate': 'Khóa trùng trên nguồn', 'reference_duplicate_keys': 'Khóa trùng trong danh mục', 'blank_keys': 'Khóa trống', 'groups': 'Số nhóm', 'independent_total': 'Tổng dự kiến', 'changed_cells': 'Ô được làm sạch', 'reference_rows': 'Dòng file đối chiếu', 'compared_columns': 'Số cột kiểm chứng', 'matched_rows': 'Dòng khớp hoàn toàn', 'mismatch_rows': 'Dòng có lệch', 'missing_rows': 'Dòng thiếu trong file đối chiếu', 'duplicate_ref_rows': 'Dòng khóa trùng phía đối chiếu', 'blank_key_rows': 'Dòng khóa trống', 'extra_ref_rows': 'Khóa chỉ có ở file đối chiếu', 'cells_compared': 'Ô đã so', 'cells_mismatch': 'Ô lệch'}
    details = [plan.get('message', ''), f'Nguồn: {source["path"]} · Sheet {source["sheet"]}', f'Thao tác: {ACTION_LABELS.get(plan["action"], plan["action"])}; Cột nguồn: {plan["key"]}']
    if plan['action'] == 'lookup':
        details.append(f'Danh mục: {plan["ref_key"]}; Trả về: {plan["ref_value"]}')
    if plan['action'] == 'verify':
        details.append(f'Khóa file đối chiếu: {plan["ref_key"]}; Cột kiểm chứng: {plan.get("selected_columns", "")}')
    if plan['action'] == 'summary':
        details.append('Cột cộng: ' + plan['value'])
    if plan['action'] == 'filter':
        details.append('Tiêu chí lọc: ' + str(plan.get('value', '')))
    details += [f'{labels.get(key, key)}: {value}' for key, value in preview['stats'].items() if key != 'action']
    details += [f'Công thức sẽ đối soát: {preview["formula_checks"]}; Xuất PDF: {"Có" if export_pdf else "Không"}', preview['scope'], preview['status']]

    text = tk.Text(frame, height=5, wrap='word', font=('Segoe UI', 9))
    text.pack(fill='x', pady=6)
    text.insert('1.0', '\n'.join(filter(None, details)))
    text.configure(state='disabled')

    ttk.Label(frame, text='Mẫu kết quả dự kiến (Tối đa 10 dòng đầu):', font=('Segoe UI', 9, 'bold')).pack(anchor='w')
    table_frame = ttk.Frame(frame)
    table_frame.pack(fill='both', expand=True, pady=6)
    ids = [f'c{i}' for i in range(len(preview['columns']))]
    table = ttk.Treeview(table_frame, columns=ids, show='headings', height=8)
    for column, label in zip(ids, preview['columns']):
        table.heading(column, text=label)
        table.column(column, width=150, minwidth=100, stretch=False)
    for row in preview['sample_rows']:
        table.insert('', 'end', values=['' if value is None else str(value)[:200] for value in row])
    horizontal = ttk.Scrollbar(table_frame, orient='horizontal', command=table.xview)
    vertical = ttk.Scrollbar(table_frame, orient='vertical', command=table.yview)
    table.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
    table.grid(row=0, column=0, sticky='nsew')
    horizontal.grid(row=1, column=0, sticky='ew')
    vertical.grid(row=0, column=1, sticky='ns')
    table_frame.rowconfigure(0, weight=1)
    table_frame.columnconfigure(0, weight=1)

    buttons = ttk.Frame(frame)
    buttons.pack(fill='x', pady=(6, 0))
    def cancel():
        dialog.destroy()
        app.status.set('Chưa chấp nhận. Bạn có thể sửa yêu cầu hoặc các cột.')
        app.set_step(2)
    def accept():
        try:
            app.current('source', source)
            app.current('reference', reference)
            if not _token_matches(source, reference, plan, preview['approval_token'], export_pdf):
                raise ValueError('Kết quả dự kiến đã đổi; cần kiểm tra lại.')
        except (ValueError, OSError) as error:
            dialog.destroy()
            messagebox.showerror('Bản xem trước hết hiệu lực', str(error))
            return
        dialog.destroy()
        app.perform(source, reference, plan, export_pdf, preview['approval_token'])
    def apply_batch():
        b_dir = filedialog.askdirectory(title='Chọn thư mục chứa các file cần chạy hàng loạt theo kế hoạch này')
        if not b_dir:
            return
        dialog.destroy()
        ref_path = reference['path'] if reference else None
        app.start_batch_run(b_dir, ref_path, plan, export_pdf)

    ttk.Button(buttons, name='cancel', text='Chưa chấp nhận · Sửa yêu cầu', command=cancel).pack(side='left')
    ttk.Button(buttons, name='approve', text='Chấp nhận và thực hiện', style='Highlight.TButton', command=accept).pack(side='right')
    ttk.Button(buttons, text='📂 Áp dụng hàng loạt cho Thư mục…', command=apply_batch).pack(side='right', padx=8)
    dialog.protocol('WM_DELETE_WINDOW', cancel)
    app.status.set('Đang chờ chấp nhận; chưa tạo workbook hoặc PDF.')


def _build_app_class(tk, ttk, filedialog, messagebox):
    """Build the Tk App class with the Tk modules from gui()."""
    class App:
        def __init__(self, window):
            cleanup_stale_work_dirs()
            self.window = window
            self.source = None
            self.reference = None
            self.jobs = queue.Queue()
            self.busy = False
            self.abort_requested = False
            self.current_worker_id = None
            self.last_output = None
            self.last_action = None
            self.current_step = 1

            cfg = ai_client.get_config()
            self.ai_provider = tk.StringVar(value=cfg.get('provider', 'ollama'))

            self._build_ui(window)


        def _build_ui(self, window):
            window.title('Excel Local Lazy · Trợ Lý Bảng Tính Cục Bộ & AI v0.7.1')
            window.protocol('WM_DELETE_WINDOW', self.close)
            width = min(1340, window.winfo_screenwidth() - 40)
            height = min(920, window.winfo_screenheight() - 60)
            window.geometry(f'{width}x{height}+{max(0, (window.winfo_screenwidth() - width) // 2)}+12')
            window.minsize(min(1180, width), min(800, height))

            style = ttk.Style()
            style.theme_use('vista')
            style.configure('Title.TLabel', font=('Segoe UI', 18, 'bold'), foreground='#0d6efd')
            style.configure('Sub.TLabel', font=('Segoe UI', 9), foreground='#495057')
            style.configure('StepActive.TLabel', font=('Segoe UI', 10, 'bold'), foreground='#0d6efd')
            style.configure('StepDone.TLabel', font=('Segoe UI', 10, 'bold'), foreground='#198754')
            style.configure('StepPending.TLabel', font=('Segoe UI', 10), foreground='#adb5bd')
            style.configure('Highlight.TButton', font=('Segoe UI', 10, 'bold'))
            # Keep the app background plainly white regardless of theme
            # (product decision 2026-11-04: white background stays).
            style.configure('TFrame', background='#ffffff')
            style.configure('TLabel', background='#ffffff')
            style.configure('TLabelframe', background='#ffffff')
            style.configure('TLabelframe.Label', background='#ffffff')
            style.configure('TNotebook', background='#ffffff')

            outer = ttk.Frame(window, padding=0)
            outer.pack(fill='both', expand=True)

            # App shell: sidebar navigation + pages (mockup layout, 2026-11-04)
            self._build_shell(outer)

            # Stepper Bar
            self.stepper_frame = ttk.Frame(self.pages['ops'], padding=6)
            self.stepper_frame.pack(fill='x', pady=(0, 8))
            self.step_labels = []
            steps = ['① Nạp Dữ Liệu', '② AI & Thiết Lập', '③ Xem Trước Dự Kiến', '④ Thực Thi & Hoàn Thành']
            for i, st in enumerate(steps):
                lbl = ttk.Label(self.stepper_frame, text=st, style='StepActive.TLabel' if i == 0 else 'StepPending.TLabel')
                lbl.pack(side='left', padx=10)
                self.step_labels.append(lbl)
                if i < len(steps) - 1:
                    ttk.Label(self.stepper_frame, text='➔', foreground='#ced4da').pack(side='left')

            outer = self.pages['ops']

            # Data Section
            self.fields = {}
            files = ttk.LabelFrame(outer, text='1. Dữ liệu đầu vào (Tự động nhận diện tiêu đề & ô gộp)', padding=8)
            files.pack(fill='x', pady=(0, 6))
            for row, kind, label in ((0, 'source', 'File nguồn:'), (1, 'reference', 'Danh mục:')):
                ttk.Label(files, text=label).grid(row=row, column=0, sticky='w', padx=(0, 6), pady=3)
                path = tk.StringVar()
                sheet = tk.StringVar()
                header = tk.IntVar(value=1)
                self.fields[kind] = (path, sheet, header)
                ttk.Entry(files, textvariable=path, width=50).grid(row=row, column=1, sticky='ew')
                ttk.Button(files, text='Chọn…', command=lambda k=kind: self.choose(k)).grid(row=row, column=2, padx=4)
                combo = ttk.Combobox(files, textvariable=sheet, state='readonly', width=16)
                combo.grid(row=row, column=3, padx=4)
                combo.bind('<<ComboboxSelected>>', lambda event, k=kind: self.load(k))
                setattr(self, kind + '_sheet', combo)
                ttk.Label(files, text='Dòng tiêu đề:').grid(row=row, column=4, padx=4)
                ttk.Spinbox(files, from_=1, to=20000, textvariable=header, width=4).grid(row=row, column=5)
                ttk.Button(files, text='Đọc', command=lambda k=kind: self.load(k)).grid(row=row, column=6, padx=(4, 2))
                ttk.Button(files, text='🔍 Tự tìm dòng', command=lambda k=kind: self.auto_detect(k)).grid(row=row, column=7, padx=(2, 0))
            files.columnconfigure(1, weight=1)

            # AI & Controls Section
            controls = ttk.LabelFrame(outer, text='2. Lập kế hoạch thao tác & Hỗ trợ AI thông minh', padding=8)
            controls.pack(fill='x', pady=(0, 6))

            engine_box = ttk.Frame(controls)
            engine_box.pack(fill='x', pady=(0, 4))
            ttk.Label(engine_box, text='Động cơ AI:').grid(row=0, column=0, rowspan=2, sticky='w', padx=(0, 8))
            rb_ollama = ttk.Radiobutton(engine_box, text='🦙 Ollama Cục bộ (Mặc định)', variable=self.ai_provider, value='ollama', command=self.save_engine_choice)
            rb_ollama.grid(row=0, column=1, sticky='w', padx=(0, 16), pady=1)
            _ToolTip(rb_ollama, 'Động cơ mặc định theo quyết định 2026-10-30: chỉ chạy Ollama trên máy của bạn, không gửi gì lên cloud. Cloud là tùy chọn bạn tự bật ở các nút bên cạnh hoặc trong Cài đặt AI.')
            rb_local_first = ttk.Radiobutton(engine_box, text='⚡ Siêu tốc 0-Token (Cục bộ ➔ Cloud khi cần)', variable=self.ai_provider, value='smart_local', command=self.save_engine_choice)
            rb_local_first.grid(row=0, column=2, sticky='w', padx=(0, 16), pady=1)
            _ToolTip(rb_local_first, 'Ưu tiên xử lý ngay trên máy (không tốn token). Chỉ khi yêu cầu phức tạp mới gọi Cloud bằng khóa bạn đã cấu hình.')
            rb_smart = ttk.Radiobutton(engine_box, text='🌐 Smart Router (Cloud Cascade)', variable=self.ai_provider, value='smart', command=self.save_engine_choice)
            rb_smart.grid(row=1, column=1, sticky='w', padx=(0, 16), pady=1)
            _ToolTip(rb_smart, 'Gửi tên cột và yêu cầu (đã che PII) tới lần lượt Gemini → Groq → OpenAI/OpenRouter theo khóa đã cấu hình; lỗi thì dự phòng Ollama trên máy. Dữ liệu ô tính không được gửi.')
            rb_offline = ttk.Radiobutton(engine_box, text='🏠 100% Cục bộ (Offline)', variable=self.ai_provider, value='heuristic', command=self.save_engine_choice)
            rb_offline.grid(row=1, column=2, sticky='w', padx=(0, 16), pady=1)
            _ToolTip(rb_offline, 'Chỉ dùng thuật toán nội bộ trên máy: không internet, không Ollama, không token.')

            op_box = ttk.Frame(controls)
            op_box.pack(fill='x', pady=2)
            self.action = tk.StringVar(value='lookup')
            ttk.Label(op_box, text='Thao tác:').grid(row=0, column=0, rowspan=2, sticky='nw', padx=(0, 8), pady=1)
            actions = (('Đối chiếu (Lookup)', 'lookup'), ('Tổng hợp (Summary)', 'summary'), ('Làm sạch (Clean)', 'clean'), ('🎯 Lọc & Trích xuất (Filter)', 'filter'), ('✅ Kiểm chứng đối chiếu (Verify)', 'verify'), ('🔍 Quét chất lượng (Scan)', 'scan'), ('✂️ Tách file (Split)', 'split'), ('🔁 Nghi trùng (Dedupe)', 'dedupe'))
            for idx, (label, value) in enumerate(actions):
                r, c = divmod(idx, 4)
                ttk.Radiobutton(op_box, text=label, variable=self.action, value=value, command=self.labels).grid(row=r, column=c + 1, sticky='w', padx=(0, 12), pady=1)
            agg_box = ttk.Frame(op_box)
            agg_box.grid(row=0, column=5, rowspan=2, sticky='e', padx=(8, 0))
            ttk.Label(agg_box, text='Phép tính:').pack(side='left', padx=(0, 4))
            self.agg_display = tk.StringVar(value='Tổng')
            self.agg_combo = ttk.Combobox(agg_box, textvariable=self.agg_display, values=tuple(AGG_TO_LABEL.values()), state='disabled', width=12)
            self.agg_combo.pack(side='left')
            op_box.columnconfigure(5, weight=1)

            config = ttk.Frame(controls)
            config.pack(fill='x', pady=4)
            self.vars = {key: tk.StringVar() for key in ('key', 'value', 'ref_key', 'ref_value')}
            self.combos = {}
            self.config_labels = {}
            for i, (key, label) in enumerate((('key', 'Khóa nguồn'), ('value', 'Cột cần cộng'), ('ref_key', 'Khóa danh mục'), ('ref_value', 'Giá trị trả về'))):
                col = i * 2
                self.config_labels[key] = ttk.Label(config, text=label)
                self.config_labels[key].grid(row=0, column=col, sticky='w', padx=(0, 4))
                combo = ttk.Combobox(config, textvariable=self.vars[key], state='readonly', width=16)
                combo.grid(row=0, column=col + 1, sticky='ew', padx=(0, 8))
                self.combos[key] = combo
                config.columnconfigure(col + 1, weight=1)

            # Quick suggestions (two rows so they never get clipped at 980px)
            chip_box = ttk.Frame(controls)
            chip_box.pack(fill='x', pady=(2, 4))
            ttk.Label(chip_box, text='Gợi ý nhanh:', font=('Segoe UI', 8, 'italic'), foreground='#6c757d').grid(row=0, column=0, rowspan=2, sticky='nw', padx=(0, 6), pady=1)

            def set_prompt_template(text, act):
                self.prompt.delete('1.0', 'end')
                self.prompt.insert('1.0', text)
                self.action.set(act)
                self.labels()

            chips = (
                ('🎯 Lọc Ban Cán Sự (Lớp trưởng, Bí thư...)', 'Lọc danh sách các cán sự, lớp trưởng, tổ trưởng, bí thư', 'filter'),
                ('⭐ Lọc Điểm cao (>= 8.0)', 'Lọc danh sách sinh viên có Điểm lớn hơn hoặc bằng 8.0', 'filter'),
                ('🎓 Đối chiếu Sinh viên', 'Đối chiếu theo Mã sinh viên để lấy thông tin từ danh mục', 'lookup'),
                ('💰 Tổng hợp Học phí/Tiền', 'Tính tổng số tiền hoặc học phí theo từng nhóm/lớp', 'summary'),
                ('🧹 Chuẩn hóa Họ tên & Chuỗi', 'Làm sạch khoảng trắng thừa và chuẩn hóa Unicode cột Họ tên', 'clean'),
            )
            for index, (label, text, act) in enumerate(chips):
                row, column = divmod(index, 3)
                ttk.Button(chip_box, text=label, command=lambda t=text, a=act: set_prompt_template(t, a)).grid(
                    row=row, column=column + 1, sticky='w', padx=2, pady=1)

            # Prompt
            ttk.Label(controls, text='🔒 PII trong yêu cầu được che bằng regex trước khi gọi AI · Chỉ tên cột + yêu cầu được gửi tới động cơ bạn chọn · Dữ liệu ô tính không đưa vào prompt', font=('Segoe UI', 8, 'italic'), foreground='#198754').pack(anchor='w', pady=(2, 2))
            self.prompt = tk.Text(controls, height=2, font=('Segoe UI', 10), wrap='word')
            self.prompt.pack(fill='x', pady=(2, 6))
            self.prompt.insert('1.0', 'Ví dụ: Đối chiếu cột Mã sinh viên với danh mục để lấy Họ tên và Quê quán.')
            self.prompt.bind('<Control-Return>', lambda _e: (self.plan(), 'break')[1])

            actions = ttk.Frame(controls)
            actions.pack(fill='x')
            actions.columnconfigure(1, weight=1)
            ttk.Button(actions, text='✨ AI Phân tích & Lập đề xuất', command=self.plan).grid(row=0, column=0, sticky='w')
            # Checkboxes sit on their own row; together with the action buttons
            # they are wider than a 980px window (Cycle 0 UI-04).
            options = ttk.Frame(actions)
            options.grid(row=1, column=0, columnspan=2, sticky='w', pady=(4, 0))
            self.pdf = tk.BooleanVar(value=False)
            cb_pdf = ttk.Checkbutton(options, text='Xuất PDF của sheet kết quả', variable=self.pdf)
            cb_pdf.pack(side='left')
            _ToolTip(cb_pdf, 'Sau khi thực thi và đối soát xong, Excel sẽ xuất thêm PDF của sheet kết quả. PDF chưa được kiểm tra bố cục trực quan.')
            self.auto_heal = tk.BooleanVar(value=True)
            cb_heal = ttk.Checkbutton(options, text='Tự chữa lành ô gộp & khoảng trắng', variable=self.auto_heal)
            cb_heal.pack(side='left', padx=12)
            _ToolTip(cb_heal, 'Khi đọc file: tự xử lý ô gộp (merged cells) và cột trùng tên/thiếu tên để tìm đúng dòng tiêu đề và cột dữ liệu.')
            self.clean_output = tk.BooleanVar(value=True)
            cb_clean = ttk.Checkbutton(options, text='Xuất bảng gọn gàng (Không chèn cột trạng thái thừa)', variable=self.clean_output)
            cb_clean.pack(side='left', padx=12)
            _ToolTip(cb_clean, 'Bật: sheet kết quả chỉ gồm dữ liệu, không thêm cột trạng thái đối chiếu (KHOP/KHONG_TIM_THAY...). Tắt nếu bạn muốn xem cột trạng thái để rà soát.')
            self.run_button = ttk.Button(actions, text='3. Kiểm tra kết quả dự kiến (Preview)', style='Highlight.TButton', command=self.run)
            _ToolTip(self.run_button, 'Chỉ tính thử và hiển thị kết quả dự kiến, chưa ghi file. Muốn thực thi phải bấm Chấp nhận ở hộp thoại xem trước.')
            self.run_button.grid(row=0, column=1, sticky='e')

            # Preview treeview
            preview_frame = ttk.LabelFrame(outer, text='Xem trước bảng dữ liệu (Tối đa 20 dòng / 10 cột)', padding=4)
            self.preview = ttk.Treeview(preview_frame, show='headings', height=6)
            h_scroll = ttk.Scrollbar(preview_frame, orient='horizontal', command=self.preview.xview)
            v_scroll = ttk.Scrollbar(preview_frame, orient='vertical', command=self.preview.yview)
            self.preview.configure(xscrollcommand=h_scroll.set, yscrollcommand=v_scroll.set)
            self.preview.grid(row=0, column=0, sticky='nsew')
            h_scroll.grid(row=1, column=0, sticky='ew')
            v_scroll.grid(row=0, column=1, sticky='ns')
            preview_frame.rowconfigure(0, weight=1)
            preview_frame.columnconfigure(0, weight=1)

            # Live Progress & Status
            progress_frame = ttk.Frame(outer)
            self.status = tk.StringVar(value='Sẵn sàng. Chọn file nguồn để bắt đầu.')
            ttk.Label(progress_frame, textvariable=self.status, font=('Segoe UI', 9, 'bold')).pack(side='left')
            self.stop_button = tk.Button(progress_frame, text='⏹ Dừng lại', command=self.stop_current_work, bg='#dc3545', fg='white', activebackground='#bb2d3b', activeforeground='white', font=('Segoe UI', 9, 'bold'), relief='flat', padx=10, pady=1, cursor='hand2')
            self.progress = ttk.Progressbar(progress_frame, mode='indeterminate', length=160)
            self.progress.pack(side='right')

            self.log = tk.Text(outer, height=3, font=('Consolas', 9), wrap='word', state='disabled')

            # Bottom Actions
            bottom = ttk.Frame(outer)
            ttk.Button(bottom, text='📂 Mở workbook kết quả', command=self.open_result).pack(side='left')
            ttk.Button(bottom, text='📁 Mở thư mục kết quả', command=lambda: os.startfile(str(OUTPUT))).pack(side='left', padx=6)
            ttk.Button(bottom, text='⚡ Xử lý hàng loạt (Batch)', command=self.open_batch_dialog).pack(side='left', padx=6)
            ttk.Button(bottom, text='🔄 Làm mới phiên', command=self.reset_session).pack(side='left')
            self.engine_badge = ttk.Label(bottom, text='', foreground='#0d6efd', font=('Segoe UI', 9, 'bold'))
            self.engine_badge.pack(side='right')

            # Pack the fixed footer first so a short window squeezes only the
            # preview table, never the status/progress bars or the buttons
            # (Cycle 0 UI-03: the footer was clipped at the default height).
            bottom.pack(side='bottom', fill='x')
            self.log.pack(side='bottom', fill='x', pady=(0, 6))
            progress_frame.pack(side='bottom', fill='x', pady=(0, 4))
            preview_frame.pack(fill='both', expand=True, pady=(0, 6))

            OUTPUT.mkdir(exist_ok=True)
            self.labels()
            self.update_engine_badge()
            window.after(150, self.poll)

        def set_step(self, step):
            self.current_step = step
            for i, lbl in enumerate(self.step_labels):
                if i + 1 < step:
                    lbl.configure(style='StepDone.TLabel')
                elif i + 1 == step:
                    lbl.configure(style='StepActive.TLabel')
                else:
                    lbl.configure(style='StepPending.TLabel')

        def update_engine_badge(self):
            prov = self.ai_provider.get()
            cfg = ai_client.get_config()
            if prov in ('smart_local', 'local_first'):
                status_text = "Động cơ: ⚡ Siêu Tốc 0-Token (Cục bộ 0ms ➔ Cloud khi cần)"
            elif prov == 'heuristic':
                status_text = "Động cơ: 🏠 100% Cục Bộ Nội Bộ (0 Token, Offline 0ms)"
            elif prov == 'smart':
                cands = ai_client.get_active_candidates(cfg)
                if cands:
                    cand_names = [c['name'].split('(')[0].strip() for c in cands]
                    status_text = f"Động cơ: ⚡ Smart Router ({' ➔ '.join(cand_names)} ➔ Ollama)"
                else:
                    status_text = "Động cơ: ⚡ Smart Router (Chưa cấu hình Cloud Key · Tự dùng Ollama & Heuristic)"
            elif prov == 'ollama':
                status_text = "Động cơ: 🏠 Ollama Cục bộ (100% Offline)"
            elif prov in ai_client.PROVIDER_PROFILES:
                prof = ai_client.PROVIDER_PROFILES[prov]
                k = cfg.get('provider_keys', {}).get(prov) or (cfg.get('openai_api_key') if prov == 'openai' else '')
                status_text = f"Động cơ: {prof['name']} · {'Đã có Key (DPAPI)' if k else 'Chưa có Key'}"
            else:
                has_key = bool(cfg.get('openai_api_key') or os.environ.get('OPENAI_API_KEY'))
                status_text = f"Động cơ: OpenAI API ({cfg.get('openai_model', 'gpt-4o-mini')}) · {'Đã có Key (DPAPI)' if has_key else 'Chưa có Key'}"
            self.engine_badge.configure(text=status_text)

        def save_engine_choice(self):
            ai_client.save_config({'provider': self.ai_provider.get()})
            self.update_engine_badge()
            self.note(f"Đã chuyển động cơ AI sang: {self.ai_provider.get().upper()}")

        # ---------- App shell: sidebar + pages (mockup layout) ----------
        _GREEN = '#16a34a'
        _GREEN_BRIGHT = '#22c55e'
        _GREEN_DARK = '#14532d'
        _GREEN_BG = '#eef7f1'
        _INK = '#0f172a'
        _MUT = '#64748b'
        _LINE = '#e2e8f0'
        _RED = '#dc2626'
        _ACTION_NAMES = {'lookup': 'Đối chiếu', 'summary': 'Tổng hợp', 'clean': 'Làm sạch', 'filter': 'Lọc & trích xuất', 'verify': 'Kiểm chứng đối chiếu', 'scan': 'Quét chất lượng', 'split': 'Tách file', 'dedupe': 'Nghi trùng'}
        _ACTION_COLORS = {'lookup': '#22c55e', 'summary': '#14b8a6', 'clean': '#86efac', 'filter': '#f59e0b', 'verify': '#0ea5e9', 'scan': '#8b5cf6', 'split': '#ec4899', 'dedupe': '#f97316'}

        def _build_shell(self, outer):
            prefs = load_dashboard_prefs()
            self._dash_days_val = prefs['days']
            self._stats_mode = prefs['mode']
            self._hist_query = tk.StringVar()
            self._hist_status = tk.StringVar(value='Tất cả')
            self._current_page = 'ops'
            shell = ttk.Frame(outer)
            shell.pack(fill='both', expand=True)
            self._build_sidebar(shell)
            host = ttk.Frame(shell)
            host.pack(side='left', fill='both', expand=True)
            self.pages = {}
            for name in ('overview', 'stats', 'history', 'ops', 'engines', 'reports', 'settings'):
                frame = ttk.Frame(host, padding=14)
                self.pages[name] = frame
            self._page_bodies = {}
            for name in ('overview', 'stats', 'history', 'engines', 'reports', 'settings'):
                body = ttk.Frame(self.pages[name])
                body.pack(fill='both', expand=True)
                self._page_bodies[name] = body
            self.show_page('ops')

        def _build_sidebar(self, shell):
            bar = tk.Frame(shell, bg='#ffffff', width=216, highlightbackground=self._LINE, highlightthickness=1)
            bar.pack(side='left', fill='y')
            bar.pack_propagate(False)
            logo = tk.Frame(bar, bg='#ffffff')
            logo.pack(fill='x', padx=14, pady=(14, 6))
            icon = tk.Frame(logo, bg=self._GREEN_BRIGHT, width=38, height=38)
            icon.pack(side='left')
            icon.pack_propagate(False)
            tk.Label(icon, text='▦', bg=self._GREEN_BRIGHT, fg='white', font=('Segoe UI', 15, 'bold')).place(relx=0.5, rely=0.5, anchor='center')
            tk.Label(logo, text='Excel Local Lazy', bg='#ffffff', fg=self._INK, font=('Segoe UI', 11, 'bold')).pack(side='left', padx=(8, 0), anchor='w')
            tk.Label(bar, text='Bản nội bộ · v0.7.1', bg='#ffffff', fg=self._MUT, font=('Segoe UI', 8)).pack(anchor='w', padx=14, pady=(0, 8))
            self._nav_items = {}
            self._nav_badge = None
            groups = [('MENU CHÍNH', [('overview', '▦', 'Tổng quan'), ('stats', '📊', 'Thống kê'), ('history', '🕘', 'Lịch sử chạy'), ('ops', '☰', 'Thao tác')]),
                      ('HỆ THỐNG', [('engines', '⚙', 'Động cơ AI'), ('reports', '🗎', 'Báo cáo'), ('settings', '⚙', 'Cài đặt')])]
            for caption, items in groups:
                tk.Label(bar, text=caption, bg='#ffffff', fg=self._MUT, font=('Segoe UI', 8, 'bold')).pack(anchor='w', padx=14, pady=(10, 4))
                for name, glyph, text in items:
                    row = tk.Frame(bar, bg='#ffffff')
                    row.pack(fill='x', padx=8, pady=1)
                    lbl = tk.Label(row, text=f'  {glyph}  {text}', bg='#ffffff', fg='#334155', font=('Segoe UI', 10), anchor='w')
                    lbl.pack(side='left', fill='x', expand=True, ipady=5)
                    badge = None
                    if name == 'stats':
                        badge = tk.Label(row, text='', bg=self._GREEN_BG, fg=self._GREEN_DARK, font=('Segoe UI', 8, 'bold'))
                        badge.pack(side='right', padx=(0, 6))
                        self._nav_badge = badge
                    for widget in (row, lbl):
                        widget.bind('<Button-1>', lambda _e, n=name: self.show_page(n))
                    self._nav_items[name] = (row, lbl)
            card = tk.Frame(bar, bg=self._GREEN_BG, highlightbackground=self._LINE, highlightthickness=1)
            card.pack(fill='x', padx=12, pady=(16, 6))
            tk.Label(card, text='Động cơ cục bộ', bg=self._GREEN_BG, fg=self._GREEN_DARK, font=('Segoe UI', 9, 'bold')).pack(anchor='w', padx=10, pady=(8, 2))
            tk.Label(card, text='Ollama là động cơ mặc định. Cloud chỉ chạy khi bạn tự bật trong Cài đặt.', bg=self._GREEN_BG, fg='#334155', font=('Segoe UI', 8), wraplength=180, justify='left').pack(anchor='w', padx=10)
            self._engine_card_status = tk.Label(card, text='● sẵn sàng', bg=self._GREEN_BG, fg=self._GREEN, font=('Segoe UI', 8, 'bold'))
            self._engine_card_status.pack(anchor='w', padx=10, pady=(4, 8))
            tk.Label(bar, text='Dữ liệu thống kê lưu trên máy này.', bg='#ffffff', fg=self._MUT, font=('Segoe UI', 8)).pack(anchor='w', padx=14, pady=(8, 0))

        def show_page(self, name):
            if not hasattr(self, 'pages'):
                return
            self._current_page = name
            for key, frame in self.pages.items():
                if key == name:
                    frame.pack(fill='both', expand=True)
                else:
                    frame.pack_forget()
            for key, (row, lbl) in self._nav_items.items():
                active = key == name
                row.configure(bg=self._GREEN if active else '#ffffff')
                lbl.configure(bg=self._GREEN if active else '#ffffff', fg='white' if active else '#334155',
                              font=('Segoe UI', 10, 'bold') if active else ('Segoe UI', 10))
            self._refresh_engine_card()
            if name == 'overview':
                self._render_overview()
            elif name == 'stats':
                self._render_stats()
            elif name == 'history':
                self._render_history()
            elif name == 'engines':
                self._render_engines()
            elif name == 'reports':
                self._render_reports()
            elif name == 'settings':
                self._render_settings()

        def show_dashboard(self):
            self.show_page('stats')

        def _refresh_engine_card(self):
            if hasattr(self, '_engine_card_status'):
                names = {'ollama': 'Ollama · cục bộ', 'smart_local': 'Siêu tốc 0-Token', 'smart': 'Smart Router · Cloud', 'heuristic': '100% Cục bộ (Offline)'}
                self._engine_card_status.configure(text=f"● {names.get(self.ai_provider.get(), self.ai_provider.get())} · sẵn sàng")

        def _update_nav_badge(self, stats):
            if self._nav_badge is not None:
                self._nav_badge.configure(text=str(stats['total_period']))

        def _clear_body(self, name):
            body = self._page_bodies[name]
            for child in body.winfo_children():
                child.destroy()
            return body

        def _page_header(self, body, title, subtitle=''):
            head = ttk.Frame(body)
            head.pack(fill='x')
            ttk.Label(head, text=title, style='Title.TLabel').pack(side='left')
            if subtitle:
                ttk.Label(head, text=subtitle, style='Sub.TLabel').pack(side='left', padx=10, pady=6)
            return head

        def _delta_chip(self, parent, cur, prev, invert=False, points=False):
            if prev in (0, 0.0) and cur in (0, 0.0):
                text, good = '— 0%', True
            elif prev in (0, 0.0):
                text, good = '▲ mới', True
            else:
                delta = (cur - prev) if points else (cur - prev) / abs(prev) * 100
                up = delta >= 0
                arrow = '▲' if up else '▼'
                text = f'{arrow} {abs(delta):.1f}' + (' điểm' if points else '%')
                good = up != invert
            chip = tk.Label(parent, text=text, bg='#dcfce7' if good else '#fee2e2', fg='#166534' if good else '#991b1b', font=('Segoe UI', 8, 'bold'))
            chip.pack(anchor='w', padx=10, pady=(2, 0))
            return chip

        def _kpi_row(self, parent, stats, prev, days):
            cards = ttk.Frame(parent)
            cards.pack(fill='x', pady=(10, 4))
            items = [
                ('Tổng lượt sử dụng', f"{stats['total_period']}", stats['total_period'], prev['total_period'], f'so với {days} ngày trước đó', False, False),
                ('Lượt chạy hôm nay', f"{stats['today']}", stats['today'], prev['today'], 'so với ngày cuối của kỳ trước', False, False),
                ('Tỷ lệ thành công', f"{stats['success_rate']:.1f}%", stats['success_rate'], prev['success_rate'], 'kế hoạch đúng ngay lần đầu', False, True),
                ('Thời gian xử lý TB', f"{stats['avg_duration']:.1f}s", stats['avg_duration'], prev['avg_duration'], 'mỗi lượt chạy, gồm cả Excel', True, False),
            ]
            for title, value, cur, prv, sub, invert, points in items:
                card = tk.Frame(cards, bg='#ffffff', highlightbackground=self._LINE, highlightthickness=1)
                card.pack(side='left', fill='x', expand=True, padx=4)
                tk.Label(card, text=title, bg='#ffffff', fg=self._MUT, font=('Segoe UI', 9)).pack(anchor='w', padx=10, pady=(8, 0))
                tk.Label(card, text=value, bg='#ffffff', fg=self._INK, font=('Segoe UI', 20, 'bold')).pack(anchor='w', padx=10)
                self._delta_chip(card, cur, prv, invert=invert, points=points)
                tk.Label(card, text=sub, bg='#ffffff', fg=self._MUT, font=('Segoe UI', 8)).pack(anchor='w', padx=10, pady=(2, 8))
            return cards

        def _chart_buckets(self, stats, mode):
            per_day = sorted(stats['per_day'].items())
            if mode == 'week':
                buckets = []
                for i in range(0, len(per_day), 7):
                    chunk = per_day[i:i + 7]
                    buckets.append((chunk[0][0][5:], sum(c for _, c in chunk)))
                return buckets
            return [(d[5:], c) for d, c in per_day]

        def _draw_freq_chart(self, chart, buckets, total):
            max_count = max([c for _, c in buckets] + [1])
            avg = total / max(len(buckets), 1)
            width = 760
            slot = width / max(len(buckets), 1)
            avg_y = 128 - (avg / max_count) * 104 if max_count else 128
            chart.create_line(8, avg_y, width - 8, avg_y, fill='#f59e0b', dash=(4, 3))
            chart.create_text(12, 12, text=f'Trung bình {avg:.1f} lượt/ngày', anchor='w', font=('Segoe UI', 7), fill='#b45309')
            for i, (label, count) in enumerate(buckets):
                x0 = 10 + i * slot + 3
                x1 = 10 + (i + 1) * slot - 3
                bar_h = (count / max_count) * 104 if count else 2
                chart.create_rectangle(x0, 128 - bar_h, x1, 128, fill=self._GREEN_BRIGHT if count else '#e2e8f0', outline='')
                if count:
                    chart.create_text((x0 + x1) / 2, 118 - bar_h, text=str(count), font=('Segoe UI', 8, 'bold'), fill=self._GREEN_DARK)
                if len(buckets) <= 14 or i % 2 == 0:
                    chart.create_text((x0 + x1) / 2, 142, text=label, font=('Segoe UI', 7), fill='#666666')

        def _draw_donut(self, canvas, data, total):
            colors = self._ACTION_COLORS
            start = 90
            for key, count in sorted(data.items(), key=lambda kv: -kv[1]):
                if not count or not total:
                    continue
                extent = count / total * 360
                canvas.create_arc(10, 10, 130, 130, start=-start, extent=-extent, style='arc', width=16, outline=colors.get(key, '#94a3b8'))
                start += extent
            canvas.create_text(70, 62, text=str(total), font=('Segoe UI', 16, 'bold'), fill=self._INK)
            canvas.create_text(70, 82, text='lượt trong kỳ', font=('Segoe UI', 7), fill=self._MUT)

        def _range_pills(self, parent):
            for label, val in (('90 ngày', 90), ('30 ngày', 30), ('7 ngày', 7)):
                b = ttk.Button(parent, text=label, command=lambda v=val: self._dash_set_days(v))
                b.pack(side='right', padx=(4, 0))
                if val == self._dash_days_val:
                    b.state(['disabled'])

        def _dash_set_days(self, days):
            self._dash_days_val = days
            save_dashboard_prefs(days, self._stats_mode)
            if self._current_page == 'stats':
                self._render_stats()
            elif self._current_page == 'history':
                self._render_history()
            elif self._current_page == 'overview':
                self._render_overview()

        def _stats_set_mode(self, mode):
            self._stats_mode = mode
            save_dashboard_prefs(self._dash_days_val, mode)
            self._render_stats()

        # ---------- Overview page ----------
        def _render_overview(self):
            trim_usage_log()
            body = self._clear_body('overview')
            events = load_usage_events()
            stats, prev = compute_usage_pair(events, days=30)
            self._update_nav_badge(compute_usage_stats(events, days=self._dash_days_val))
            self._page_header(body, 'Tổng quan', 'Nhìn nhanh hoạt động 30 ngày gần nhất')
            self._kpi_row(body, stats, prev, 30)
            ttk.Label(body, text='Tần suất theo ngày (14 ngày gần nhất)', style='Sub.TLabel').pack(anchor='w', pady=(8, 2))
            chart = tk.Canvas(body, height=158, bg='white', highlightthickness=1, highlightbackground=self._LINE)
            chart.pack(fill='x')
            buckets = self._chart_buckets(stats, 'day')[-14:]
            self._draw_freq_chart(chart, buckets, sum(c for _, c in buckets))
            row = ttk.Frame(body)
            row.pack(fill='x', pady=(10, 0))
            left = ttk.Frame(row)
            left.pack(side='left', fill='both', expand=True)
            ttk.Label(left, text='Hoạt động gần đây', style='Sub.TLabel').pack(anchor='w')
            for e in stats['recent'][:5]:
                line = f"{str(e.get('ts', ''))[:16].replace('T', ' ')} · {e.get('source', '')} · {self._ACTION_NAMES.get(e.get('action', ''), e.get('action', ''))} · {'Thành công' if e.get('status') == 'success' else 'Lỗi'}"
                ttk.Label(left, text=line, style='Sub.TLabel').pack(anchor='w', pady=1)
            right = ttk.Frame(row)
            right.pack(side='left', padx=(16, 0))
            ttk.Label(right, text='Bắt đầu nhanh', style='Sub.TLabel').pack(anchor='w')
            ttk.Button(right, text='☰  Đi tới Thao tác', command=lambda: self.show_page('ops')).pack(fill='x', pady=2)
            ttk.Button(right, text='📊  Xem Thống kê', command=lambda: self.show_page('stats')).pack(fill='x', pady=2)
            ttk.Button(right, text='🕘  Lịch sử chạy', command=lambda: self.show_page('history')).pack(fill='x', pady=2)

        # ---------- Stats page ----------
        def _render_stats(self):
            trim_usage_log()
            body = self._clear_body('stats')
            days = self._dash_days_val
            events = load_usage_events()
            stats, prev = compute_usage_pair(events, days=days)
            self._update_nav_badge(stats)
            head = self._page_header(body, 'Thống kê sử dụng', f'Lượt chạy, tần suất và hiệu quả xử lý — {days} ngày gần nhất')
            ttk.Button(head, text='⬇ Xuất báo cáo', command=self.export_usage_csv).pack(side='right')
            self._range_pills(head)
            if stats['total_all'] == 0:
                ttk.Label(body, text='Chưa có dữ liệu sử dụng. Nhật ký sẽ tự ghi sau mỗi lần thực thi thành công hoặc thất bại.', style='Sub.TLabel').pack(anchor='w', pady=14)
                ttk.Label(body, text='Dữ liệu chỉ lưu cục bộ tại .work/usage-log.jsonl (chỉ siêu dữ liệu: thời gian, thao tác, động cơ, số dòng, trạng thái — không có nội dung bảng hay câu lệnh).', wraplength=980).pack(anchor='w')
                return
            self._kpi_row(body, stats, prev, days)
            main = ttk.Frame(body)
            main.pack(fill='x', pady=(8, 0))
            chart_box = ttk.Frame(main)
            chart_box.pack(side='left', fill='x', expand=True)
            chart_head = ttk.Frame(chart_box)
            chart_head.pack(fill='x')
            ttk.Label(chart_head, text='Tần suất sử dụng', style='Sub.TLabel').pack(side='left')
            for label, mode in (('Theo tuần', 'week'), ('Theo ngày', 'day')):
                b = ttk.Button(chart_head, text=label, command=lambda m=mode: self._stats_set_mode(m))
                b.pack(side='right', padx=(4, 0))
                if self._stats_mode == mode:
                    b.state(['disabled'])
            chart = tk.Canvas(chart_box, height=158, bg='white', highlightthickness=1, highlightbackground=self._LINE)
            chart.pack(fill='x', pady=(2, 0))
            self._draw_freq_chart(chart, self._chart_buckets(stats, self._stats_mode), stats['total_period'])
            side = ttk.Frame(main)
            side.pack(side='left', fill='y', padx=(12, 0))
            ttk.Label(side, text='Theo thao tác · Tỷ trọng lượt chạy', style='Sub.TLabel').pack(anchor='w')
            donut = tk.Canvas(side, width=140, height=140, bg='white', highlightthickness=0)
            donut.pack(anchor='w')
            self._draw_donut(donut, stats['per_action'], stats['total_period'])
            total = max(stats['total_period'], 1)
            top_action = max(stats['per_action'].items(), key=lambda kv: kv[1]) if stats['per_action'] else ('', 0)
            ttk.Label(side, text=f"Thao tác dùng nhiều nhất: {self._ACTION_NAMES.get(top_action[0], top_action[0])}", style='Sub.TLabel').pack(anchor='w', pady=(0, 4))
            for key, count in sorted(stats['per_action'].items(), key=lambda kv: -kv[1]):
                r = ttk.Frame(side)
                r.pack(fill='x', pady=1)
                tk.Label(r, text='●', fg=self._ACTION_COLORS.get(key, '#94a3b8'), bg='white', font=('Segoe UI', 8)).pack(side='left')
                ttk.Label(r, text=f"{self._ACTION_NAMES.get(key, key)} ({key})", width=22).pack(side='left')
                ttk.Label(r, text=f'{count}  {count / total * 100:.1f}%').pack(side='left')
            ttk.Label(body, text='Tần suất theo giờ trong ngày (giờ nào hay dùng nhất)', style='Sub.TLabel').pack(anchor='w', pady=(10, 2))
            heat = ttk.Frame(body)
            heat.pack(fill='x')
            max_hour = max(stats['per_hour'] + [1])
            for h in range(24):
                v = stats['per_hour'][h] / max_hour
                color = '#14532d' if v > 0.66 else '#16a34a' if v > 0.33 else '#bbf7d0' if v > 0 else '#f1f5f9'
                cell = tk.Frame(heat, bg=color, width=40, height=30)
                cell.pack(side='left', fill='x', expand=True, padx=1)
                fg = 'white' if v > 0.33 else '#64748b'
                tk.Label(cell, text=f'{h}', bg=color, fg=fg, font=('Segoe UI', 7)).place(relx=0.5, rely=0.32, anchor='center')
                tk.Label(cell, text=f"{stats['per_hour'][h]}", bg=color, fg=fg, font=('Segoe UI', 7, 'bold')).place(relx=0.5, rely=0.72, anchor='center')
            mid = ttk.Frame(body)
            mid.pack(fill='x', pady=(10, 2))
            box = ttk.Frame(mid)
            box.pack(side='left', fill='x', expand=True, padx=4)
            ttk.Label(box, text='Theo động cơ AI', style='Sub.TLabel').pack(anchor='w')
            total_e = max(sum(stats['per_engine'].values()), 1)
            for key, count in sorted(stats['per_engine'].items(), key=lambda kv: -kv[1]):
                r = ttk.Frame(box)
                r.pack(fill='x', pady=1)
                ttk.Label(r, text=key, width=18).pack(side='left')
                ttk.Progressbar(r, maximum=total_e, value=count, length=220).pack(side='left', padx=4)
                ttk.Label(r, text=f'{count} ({count / total_e * 100:.0f}%)').pack(side='left')
            ttk.Label(body, text='Dữ liệu chỉ lưu cục bộ tại .work/usage-log.jsonl — chỉ siêu dữ liệu, không có nội dung bảng hay câu lệnh.', style='Sub.TLabel').pack(anchor='w', pady=(8, 0))

        # ---------- History page ----------
        def _render_history(self):
            trim_usage_log()
            body = self._clear_body('history')
            days = self._dash_days_val
            head = self._page_header(body, 'Lịch sử chạy', f'Mọi lần thực thi trong {days} ngày gần nhất')
            ttk.Button(head, text='⬇ Xuất CSV', command=self.export_usage_csv).pack(side='right', padx=(4, 0))
            ttk.Button(head, text='🗑 Xoá nhật ký', command=self.clear_usage_log).pack(side='right')
            self._range_pills(head)
            controls = ttk.Frame(body)
            controls.pack(fill='x', pady=(10, 4))
            ttk.Label(controls, text='Tìm kiếm:').pack(side='left')
            entry = ttk.Entry(controls, textvariable=self._hist_query, width=36)
            entry.pack(side='left', padx=(4, 10))
            entry.bind('<KeyRelease>', lambda _e: self._fill_history_rows())
            ttk.Label(controls, text='Trạng thái:').pack(side='left')
            combo = ttk.Combobox(controls, textvariable=self._hist_status, values=('Tất cả', 'Thành công', 'Lỗi'), state='readonly', width=12)
            combo.pack(side='left', padx=(4, 0))
            combo.bind('<<ComboboxSelected>>', lambda _e: self._fill_history_rows())
            self._hist_count = ttk.Label(controls, text='')
            self._hist_count.pack(side='left', padx=12)
            tree = ttk.Treeview(body, columns=('ts', 'source', 'action', 'engine', 'rows', 'dur', 'status'), show='headings', height=16)
            for col, title, w in (('ts', 'Thời gian', 140), ('source', 'File nguồn', 300), ('action', 'Thao tác', 120), ('engine', 'Động cơ', 110), ('rows', 'Dòng', 60), ('dur', 'Thời lượng', 90), ('status', 'Trạng thái', 100)):
                tree.heading(col, text=title)
                tree.column(col, width=w)
            tree.pack(fill='both', expand=True)
            self._hist_tree = tree
            self._fill_history_rows()

        def _fill_history_rows(self):
            if not hasattr(self, '_hist_tree'):
                return
            tree = self._hist_tree
            for item in tree.get_children():
                tree.delete(item)
            events = load_usage_events()
            stats = compute_usage_stats(events, days=self._dash_days_val)
            cutoff = datetime.datetime.now() - datetime.timedelta(days=self._dash_days_val)
            query = self._hist_query.get().strip().lower()
            status = self._hist_status.get()
            shown = 0
            total_in_period = 0
            for e in reversed(events):
                try:
                    ts = datetime.datetime.fromisoformat(str(e.get('ts', '')))
                except ValueError:
                    continue
                if ts < cutoff:
                    continue
                total_in_period += 1
                action_name = self._ACTION_NAMES.get(e.get('action', ''), e.get('action', ''))
                status_text = 'Thành công' if e.get('status') == 'success' else 'Lỗi'
                if status != 'Tất cả' and status_text != status:
                    continue
                haystack = f"{e.get('source', '')} {action_name} {e.get('engine', '')}".lower()
                if query and query not in haystack:
                    continue
                tree.insert('', 'end', values=(str(e.get('ts', '')).replace('T', ' '), e.get('source', ''), action_name, e.get('engine', ''), e.get('rows', 0), f"{e.get('duration_seconds', 0)}s", status_text))
                shown += 1
                if shown >= 300:
                    break
            self._hist_count.configure(text=f'Hiển thị {shown} / {total_in_period} sự kiện')
            self._update_nav_badge(stats)

        def clear_usage_log(self):
            if not messagebox.askyesno('Xoá nhật ký sử dụng', 'Xoá toàn bộ nhật ký sử dụng (.work/usage-log.jsonl)? Thống kê sẽ bắt đầu lại từ đầu.'):
                return
            try:
                (WORK / 'usage-log.jsonl').unlink(missing_ok=True)
            except OSError as exc:
                messagebox.showerror('Xoá nhật ký', f'Không xoá được: {exc}')
                return
            if self._current_page == 'history':
                self._render_history()
            elif self._current_page == 'stats':
                self._render_stats()
            elif self._current_page == 'settings':
                self._render_settings()

        # ---------- Engines / Reports / Settings pages ----------
        def _render_engines(self):
            body = self._clear_body('engines')
            self._page_header(body, 'Động cơ AI', 'Động cơ đang dùng và cách đổi')
            current = {'ollama': 'Ollama Cục bộ (Mặc định)', 'smart_local': 'Siêu tốc 0-Token (Cục bộ ➔ Cloud khi cần)', 'smart': 'Smart Router (Cloud Cascade)', 'heuristic': '100% Cục bộ (Offline)'}.get(self.ai_provider.get(), self.ai_provider.get())
            ttk.Label(body, text=f'Đang chọn: {current}', style='Sub.TLabel').pack(anchor='w', pady=(10, 4))
            ttk.Label(body, text='Đổi động cơ ngay tại trang Thao tác (mục "Động cơ AI") hoặc mở Cài đặt để nhập API Key cho các động cơ Cloud. Cloud là tuỳ chọn bạn tự bật — mặc định chỉ chạy cục bộ, dữ liệu ô tính không rời khỏi máy.', wraplength=900, justify='left').pack(anchor='w', pady=2)
            row = ttk.Frame(body)
            row.pack(anchor='w', pady=10)
            ttk.Button(row, text='⚙ Mở Cài đặt AI & API Key', command=self.open_ai_settings).pack(side='left')
            ttk.Button(row, text='☰ Đi tới Thao tác', command=lambda: self.show_page('ops')).pack(side='left', padx=8)

        def _render_reports(self):
            body = self._clear_body('reports')
            self._page_header(body, 'Báo cáo', 'Báo cáo sử dụng và các file kết quả gần đây')
            row = ttk.Frame(body)
            row.pack(anchor='w', pady=(10, 6))
            ttk.Button(row, text='⬇ Xuất báo cáo sử dụng (CSV)', command=self.export_usage_csv).pack(side='left')
            ttk.Button(row, text='📂 Mở thư mục kết quả', command=self.open_output_folder).pack(side='left', padx=8)
            ttk.Label(body, text='File trong thư mục output (mới nhất trước):', style='Sub.TLabel').pack(anchor='w', pady=(6, 2))
            tree = ttk.Treeview(body, columns=('name', 'mtime', 'size'), show='headings', height=14)
            for col, title, w in (('name', 'Tên file', 520), ('mtime', 'Sửa đổi lúc', 160), ('size', 'Kích thước', 110)):
                tree.heading(col, text=title)
                tree.column(col, width=w)
            files = []
            try:
                files = sorted((f for f in OUTPUT.iterdir() if f.is_file()), key=lambda f: f.stat().st_mtime, reverse=True)[:40]
            except OSError:
                files = []
            for f in files:
                st = f.stat()
                tree.insert('', 'end', values=(f.name, datetime.datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M'), f'{st.st_size / 1024:.1f} KB'))
            tree.pack(fill='both', expand=True)

        def open_output_folder(self):
            try:
                OUTPUT.mkdir(exist_ok=True)
                os.startfile(str(OUTPUT))
            except (OSError, AttributeError):
                messagebox.showinfo('Thư mục kết quả', f'Thư mục kết quả:\n{OUTPUT}')

        def _render_settings(self):
            body = self._clear_body('settings')
            self._page_header(body, 'Cài đặt', 'Nhật ký sử dụng và tuỳ chọn hiển thị')
            events = load_usage_events()
            log_path = WORK / 'usage-log.jsonl'
            size_kb = (log_path.stat().st_size / 1024) if log_path.exists() else 0
            ttk.Label(body, text=f'Nhật ký sử dụng: {len(events)} sự kiện · {size_kb:.1f} KB · tại .work/usage-log.jsonl', style='Sub.TLabel').pack(anchor='w', pady=(10, 2))
            ttk.Label(body, text='Nhật ký chỉ chứa siêu dữ liệu (thời gian, thao tác, động cơ, số dòng, trạng thái), tự cắt bỏ phần quá 365 ngày, không chứa nội dung bảng hay câu lệnh.', wraplength=900, justify='left').pack(anchor='w')
            row = ttk.Frame(body)
            row.pack(anchor='w', pady=10)
            ttk.Button(row, text='🗑 Xoá nhật ký', command=self.clear_usage_log).pack(side='left')
            ttk.Label(row, text='Khoảng ngày mặc định cho Thống kê/Lịch sử:').pack(side='left', padx=(16, 4))
            for label, val in (('7', 7), ('30', 30), ('90', 90)):
                b = ttk.Button(row, text=label, command=lambda v=val: self._dash_set_days(v))
                b.pack(side='left', padx=2)
                if val == self._dash_days_val:
                    b.state(['disabled'])
            ttk.Label(body, text='Excel Local Lazy v0.7.1 · Dual-Engine AI · Tự chữa lành ô gộp & dòng tiêu đề · Đối soát độc lập', style='Sub.TLabel').pack(anchor='w', pady=(8, 0))

        def export_usage_csv(self):
            import csv as _csv
            path = filedialog.asksaveasfilename(title='Xuất báo cáo sử dụng', defaultextension='.csv',
                                                filetypes=[('CSV', '*.csv')], initialfile='bao-cao-su-dung.csv')
            if not path:
                return
            events = load_usage_events()
            try:
                with open(path, 'w', encoding='utf-8-sig', newline='') as fh:
                    writer = _csv.writer(fh)
                    writer.writerow(['thoi_gian', 'file_nguon', 'thao_tac', 'dong_co', 'so_dong', 'thoi_luong_giay', 'hang_loat', 'trang_thai'])
                    for e in events:
                        writer.writerow([
                            e.get('ts', ''),
                            _neutralize_verify_csv_cell(str(e.get('source', ''))),
                            e.get('action', ''),
                            e.get('engine', ''),
                            e.get('rows', 0),
                            e.get('duration_seconds', 0),
                            'có' if e.get('batch') else 'không',
                            e.get('status', ''),
                        ])
                messagebox.showinfo('Xuất báo cáo', f'Đã xuất {len(events)} dòng vào:\n{path}')
            except OSError as exc:
                messagebox.showerror('Xuất báo cáo', f'Không ghi được file: {exc}')

        def open_ai_settings(self):
            open_ai_settings_dialog(self, tk, ttk, messagebox)

        def close(self):
            if self.busy:
                messagebox.showinfo('Đang xử lý', 'Hãy đợi tác vụ hoàn thành trước khi đóng để Excel và file tạm được dọn sạch.')
            else:
                self.window.destroy()

        def current(self, kind, snapshot):
            if not snapshot:
                return
            path, sheet, header = self.fields[kind]
            try:
                resolved = Path(path.get()).resolve()
                matches = (resolved == Path(snapshot['path']) and sheet.get() == snapshot['sheet'] and int(header.get()) == snapshot['header_row'])
            except (ValueError, tk.TclError, OSError):
                matches = False
            if not matches:
                raise ValueError('File, sheet hoặc hàng tiêu đề đã đổi. Bấm Đọc trước khi tiếp tục.')
            try:
                if file_hash(resolved) != snapshot.get('hash'):
                    raise ValueError('Nội dung file trên đĩa đã thay đổi sau khi đọc. Hãy bấm Đọc lại trước khi thực hiện.')
            except OSError:
                raise ValueError('Không đọc lại được file trên đĩa. Hãy kiểm tra và bấm Đọc lại.')

        def labels(self):
            action = self.action.get()
            self.config_labels['key'].configure(text={'lookup': 'Khóa nguồn', 'summary': 'Cột nhóm', 'clean': 'Cột làm sạch', 'filter': 'Cột cần lọc', 'verify': 'Khóa file gốc'}.get(action, 'Cột nguồn'))
            self.config_labels['value'].configure(text='Cột cần cộng' if action == 'summary' else ('Từ khóa / Tiêu chí lọc' if action == 'filter' else ''))
            self.config_labels['ref_key'].configure(text='Cột trích xuất (Tùy chọn)' if action == 'filter' else ('Khóa file đối chiếu' if action == 'verify' else 'Khóa danh mục'))
            self.config_labels['ref_value'].configure(text='' if action == 'filter' else ('Cột cần so (cách nhau bằng dấu phẩy)' if action == 'verify' else 'Giá trị trả về'))
            for key, combo in self.combos.items():
                enabled = key == 'key' or (key == 'value' and action in ('summary', 'filter')) or (key == 'ref_key' and action in ('lookup', 'filter', 'verify')) or (key == 'ref_value' and action in ('lookup', 'verify'))
                combo.configure(state='normal' if (key in ('value', 'ref_key') and action == 'filter') or (key == 'ref_value' and action == 'verify') else ('readonly' if enabled else 'disabled'))
            if hasattr(self, 'agg_combo'):
                self.agg_combo.configure(state='readonly' if action == 'summary' else 'disabled')

        def note(self, text):
            self.log.configure(state='normal')
            ts = time.strftime('%H:%M:%S')
            self.log.insert('end', f'[{ts}] {text}\n')
            self.log.see('end')
            self.log.configure(state='disabled')

        def stop_current_work(self):
            if not self.busy:
                return
            self.abort_requested = True
            self.current_worker_id = None
            terminate_active_bridges()
            self.busy = False
            self.progress.stop()
            try:
                self.stop_button.pack_forget()
            except tk.TclError:
                pass
            self.run_button.configure(state='normal')
            self.status.set('⏹ Đã dừng thao tác.')
            self.note('⏹ Đã dừng tác vụ đọc/xử lý file theo yêu cầu của bạn.')

        def work(self, title, function, callback):
            if self.busy:
                messagebox.showinfo('Đang xử lý', 'Hãy đợi thao tác hiện tại hoàn thành hoặc bấm "⏹ Dừng lại".')
                return
            self.busy = True
            self.abort_requested = False
            self.status.set(title)
            self.progress.start()
            try:
                self.stop_button.pack(side='right', padx=(0, 8))
            except tk.TclError:
                pass
            self.run_button.configure(state='disabled')
            worker_id = uuid.uuid4().hex
            self.current_worker_id = worker_id

            def worker():
                try:
                    res = function()
                    if self.abort_requested or self.current_worker_id != worker_id:
                        return
                    self.jobs.put((callback, res, None, worker_id))
                except Exception as error:
                    if self.abort_requested or self.current_worker_id != worker_id:
                        return
                    self.jobs.put((callback, None, str(error), worker_id))

            threading.Thread(target=worker, daemon=True).start()

        def poll(self):
            try:
                item = self.jobs.get_nowait()
                if len(item) == 4:
                    callback, value, error, worker_id = item
                    if self.current_worker_id != worker_id or self.abort_requested:
                        return
                else:
                    callback, value, error = item
                self.busy = False
                self.progress.stop()
                try:
                    self.stop_button.pack_forget()
                except tk.TclError:
                    pass
                self.run_button.configure(state='normal')
                if error:
                    self.status.set('Chưa hoàn thành.')
                    self.note(error)
                    messagebox.showerror('Không thể hoàn thành', error)
                else:
                    callback(value)
            except queue.Empty:
                pass
            except Exception as error:
                self.busy = False
                self.progress.stop()
                try:
                    self.stop_button.pack_forget()
                except tk.TclError:
                    pass
                self.run_button.configure(state='normal')
                self.status.set('Không thể hiển thị kết quả; hãy kiểm tra lại.')
                self.note(str(error))
                messagebox.showerror('Giao diện', str(error))
            finally:
                self.window.after(150, self.poll)

        def choose(self, kind):
            if self.busy:
                return
            path = filedialog.askopenfilename(title='Chọn bảng tính local', filetypes=[('Bảng tính Excel & CSV', '*.xlsx *.xls *.csv'), ('Excel Workbook (*.xlsx)', '*.xlsx'), ('Excel 97-2003 (*.xls)', '*.xls'), ('Tệp CSV (*.csv)', '*.csv'), ('Tất cả tệp', '*.*')])
            if path:
                self.fields[kind][0].set(path)
                self.fields[kind][1].set('')
                self.fields[kind][2].set('1')
                self.load(kind, auto_detect=True)

        def auto_detect(self, kind):
            path = self.fields[kind][0].get()
            if not path or not Path(path).exists():
                messagebox.showinfo('Thiếu file', 'Vui lòng chọn file trước khi dò tìm dòng tiêu đề.')
                return
            self.load(kind, auto_detect=True)

        def load(self, kind, auto_detect=False):
            if self.busy:
                messagebox.showinfo('Đang xử lý', 'Hãy đợi thao tác hiện tại hoàn thành.')
                return
            path, sheet, header = self.fields[kind]
            try:
                header_raw = str(header.get()).strip() if header.get() is not None else '1'
                header_val = 0 if auto_detect else int(header_raw)
                args = (path.get(), sheet.get(), header_val)
            except Exception as error:
                messagebox.showerror('Hàng tiêu đề', str(error))
                return
            if not args[0]:
                return
            setattr(self, kind, None)
            auto_heal_val = self.auto_heal.get()

            def loaded(snapshot):
                failure = snapshot if isinstance(snapshot, HeaderValidationError) else None
                if failure:
                    snapshot = failure.snapshot
                else:
                    setattr(self, kind, snapshot)
                    self.set_step(2)
                self.fields[kind][1].set(snapshot['sheet'])
                getattr(self, kind + '_sheet').configure(values=snapshot['sheets'])
                if snapshot.get('header_row'):
                    self.fields[kind][2].set(str(snapshot['header_row']))
                    if auto_detect and snapshot['header_row'] > 1:
                        self.note(f"🔍 Tự động phát hiện dòng tiêu đề bảng: Dòng {snapshot['header_row']} (đã bỏ qua các dòng banner phía trên).")
                if kind == 'source':
                    self.combos['ref_key'].configure(values=[] if failure else snapshot['headers'])
                cols = ('key', 'value') if kind == 'source' else ('ref_key', 'ref_value')
                for key in cols:
                    self.combos[key].configure(values=[] if failure else snapshot['headers'])
                    if failure:
                        self.vars[key].set('')
                    elif self.vars[key].get() not in snapshot['headers']:
                        self.vars[key].set(snapshot['headers'][0])
                if failure:
                    columns = ['Dòng Excel'] + [column_name(c + 1) for c in range(min(9, len(snapshot['rows'][0])))]
                    start = min(max(0, args[2] - 5), max(0, len(snapshot['rows']) - 20))
                    preview_rows = [[r + 1] + snapshot['rows'][r][:9] for r in range(start, min(start + 20, len(snapshot['rows'])))]
                else:
                    columns = snapshot['headers'][:10]
                    preview_rows = snapshot['data'][:20]
                self.preview.delete(*self.preview.get_children())
                ids = [f'c{i}' for i in range(len(columns))]
                self.preview.configure(columns=ids)
                for column, label in zip(ids, columns):
                    self.preview.heading(column, text=label)
                    self.preview.column(column, width=120, minwidth=70)
                for row in preview_rows:
                    self.preview.insert('', 'end', values=[str(value)[:90] if value is not None else '' for value in row[:10]])
                if failure:
                    self.status.set('Đã đọc file. Chọn đúng sheet và Dòng tên cột rồi bấm Đọc.')
                    self.note(str(failure))
                    messagebox.showerror('Chọn lại dòng tên cột', str(failure))
                    return
                heal_info = ' (Đã tự chữa lành ô gộp/cột khuyết)' if snapshot.get('auto_healed') else ''
                self.status.set(f'Đã đọc {len(snapshot["data"])} dòng · Sheet {snapshot["sheet"]}{heal_info}')
                self.note(f'Đã kiểm tra và đọc {kind}: {len(snapshot["data"])} dòng, {len(snapshot["headers"])} cột{heal_info}.')

            def inspect():
                try:
                    return inspect_file(args[0], args[1], args[2], lenient=True, auto_heal=auto_heal_val)
                except HeaderValidationError as error:
                    return error

            self.work('Đang kiểm tra bảo mật file và nạp dữ liệu…', inspect, loaded)

        def plan(self):
            if self.busy:
                return
            if not self.source:
                messagebox.showinfo('Thiếu nguồn', 'Nạp file nguồn trước.')
                return
            try:
                self.current('source', self.source)
                self.current('reference', self.reference)
            except ValueError as error:
                messagebox.showerror('Cần nạp lại', str(error))
                return
            prompt = self.prompt.get('1.0', 'end').strip()
            source, reference = self.source, self.reference
            prov = self.ai_provider.get()
            cfg = ai_client.get_config()
            if prov == 'openai' and not cfg.get('openai_api_key'):
                self.note('💡 Gợi ý: Chưa có OpenAI API Key. Hệ thống đang dùng Ollama Cục bộ. Để đạt độ chính xác >95% và hiểu tiếng Việt sâu sắc nhất, hãy nhập key tại "⚙ Cài đặt AI & API Key".')
            elif prov == 'smart':
                cands = ai_client.get_active_candidates(cfg)
                if not cands:
                    self.note('💡 Gợi ý Smart Router: Chưa cấu hình Cloud Key (Gemini, Groq, OpenAI). Hệ thống sẽ dùng Ollama Cục bộ hoặc Bộ suy luận ngữ nghĩa.')

            clean_test = ai_client.PrivacyGuard.anonymize_prompt(prompt)
            if clean_test != prompt:
                self.note('🔒 Zero-Leakage: Đã nhận diện và khử định danh dữ liệu nhạy cảm (PII) trong yêu cầu trước khi gửi AI.')

            approved, preview = True, None
            if prompt and len(prompt) <= 8000:  # length/empty errors are reported by the worker as before
                approved, preview = confirm_cloud_preview(prompt, source, reference, prov, parent=self.window)
            if not approved:
                self.status.set('Đã hủy gửi Cloud trước khi gửi.')
                self.note('☁ Đã hủy gửi Cloud theo yêu cầu. Không có dữ liệu nào rời khỏi máy.')
                return

            def proposed(plan):
                if self.prompt.get('1.0', 'end').strip() != prompt:
                    self.status.set('Yêu cầu đã đổi. Bấm AI đề xuất lại.')
                    return
                engine_name = plan.get('engine_used', prov.upper())
                if plan['action'] == 'clarify':
                    self.status.set('Yêu cầu cần bổ sung: ' + plan.get('message', 'Yêu cầu chưa đủ rõ.'))
                    self.note(f'💬 Trợ lý AI ({engine_name}) phản hồi:\n' + plan.get('message', 'Yêu cầu chưa đủ rõ.'))
                    messagebox.showinfo('💬 Trợ lý AI Giải Đáp & Hướng Dẫn', f'[{engine_name}]\n\n' + plan.get('message', 'Yêu cầu chưa đủ rõ.'))
                    return
                self.action.set(plan['action'])
                self._last_ai_proposal = (
                    prompt,
                    plan['action'],
                    list(source['headers']),
                    list(reference['headers']) if reference else [],
                )
                for key in self.vars:
                    self.vars[key].set(plan.get(key, ''))
                if plan['action'] == 'verify':
                    self.vars['ref_value'].set(plan.get('selected_columns', ''))
                self.labels()
                self.status.set(f'AI ({engine_name}) đã đề xuất kế hoạch. Đang chờ bạn kiểm tra và chấp nhận.')
                action_label = ACTION_LABELS.get(plan['action'], plan['action'])
                self.note(f'[{engine_name}] ' + plan.get('message', '') + f'\nĐề xuất: {action_label}; cột nguồn: {plan["key"]}. Hãy bấm "Kiểm tra kết quả dự kiến".')
                self.set_step(2)
                self.run(plan)

            self.work(f'AI ({prov.upper()}) đang phân tích yêu cầu tiếng Việt…', lambda: ai_plan(prompt, source, reference, allow_clarify=True, provider=prov), proposed)

        def run(self, proposal=None):
            if self.busy:
                return
            if not self.source:
                messagebox.showinfo('Thiếu nguồn', 'Nạp file nguồn trước.')
                return
            plan = proposal or {'action': self.action.get(), **{key: value.get() for key, value in self.vars.items()}, 'message': ''}
            if proposal is None:
                last_ai = getattr(self, '_last_ai_proposal', None)
                if last_ai and self.prompt.get('1.0', 'end').strip() == last_ai[0] and plan['action'] != last_ai[1]:
                    ai_client.record_correction(last_ai[0], last_ai[1], plan['action'], last_ai[2], last_ai[3])
                    self._last_ai_proposal = None
            if plan.get('action') == 'verify' and proposal is None:
                plan['selected_columns'] = self.vars['ref_value'].get()
            if plan.get('action') == 'summary':
                if proposal is None:
                    plan['agg'] = LABEL_TO_AGG.get(self.agg_display.get(), 'sum')
                else:
                    self.agg_display.set(AGG_TO_LABEL.get(plan.get('agg', 'sum'), 'Tổng'))
            plan['lenient_numbers'] = True
            plan['allow_dates'] = True
            plan['clean_output'] = self.clean_output.get()
            source = self.source
            reference = self.reference if plan['action'] in ('lookup', 'verify') else None
            export_pdf = self.pdf.get()
            try:
                self.current('source', source)
                self.current('reference', reference)
                preview = preview_plan(source, reference, plan, export_pdf)
            except (ValueError, OSError) as error:
                messagebox.showerror('Tham số', str(error))
                return
            self.set_step(3)
            self.review(source, reference, plan, preview, export_pdf)

        def review(self, source, reference, plan, preview, export_pdf):
            review_plan_dialog(app=self, source=source, reference=reference, plan=plan,
                               preview=preview, export_pdf=export_pdf,
                               tk=tk, ttk=ttk, messagebox=messagebox, filedialog=filedialog)

        def open_batch_dialog(self):
            b_dir = filedialog.askdirectory(title='Chọn thư mục chứa các bảng tính cần xử lý hàng loạt')
            if not b_dir:
                return
            plan = {'action': self.action.get(), **{key: value.get() for key, value in self.vars.items()}, 'message': ''}
            if plan.get('action') == 'summary':
                plan['agg'] = LABEL_TO_AGG.get(self.agg_display.get(), 'sum')
            plan['lenient_numbers'] = True
            plan['allow_dates'] = True
            plan['clean_output'] = self.clean_output.get()
            ref_path = self.reference['path'] if self.reference else None
            if not plan.get('key'):
                messagebox.showinfo('Thiếu kế hoạch', 'Hãy nạp file mẫu và chọn thao tác/cột hoặc để AI đề xuất trước, sau đó bấm Chạy hàng loạt.')
                return
            self.start_batch_run(b_dir, ref_path, plan, self.pdf.get())

        def start_batch_run(self, b_dir, ref_path, plan, export_pdf):
            self.set_step(4)
            b_path = Path(b_dir)
            files = [f for f in b_path.iterdir() if f.is_file() and f.suffix.lower() in ('.xlsx', '.xls', '.csv') and not f.name.startswith(('~', '.'))]
            if not files:
                messagebox.showinfo('Không có file', f'Không tìm thấy file XLSX/CSV nào trong thư mục {b_path.name}.')
                return

            b_dlg = tk.Toplevel(self.window)
            b_dlg.title(f'Xử lý Hàng loạt (Batch Mode) · {len(files)} file · 0 Token')
            b_dlg.geometry('820x540')
            b_dlg.transient(self.window)
            b_dlg.grab_set()

            b_frame = ttk.Frame(b_dlg, padding=16)
            b_frame.pack(fill='both', expand=True)

            ttk.Label(b_frame, text=f'📂 Đang xử lý hàng loạt ({len(files)} file)', font=('Segoe UI', 13, 'bold'), foreground='#0d6efd').pack(anchor='w')
            action_label = {'lookup': 'Đối chiếu', 'summary': 'Tổng hợp', 'clean': 'Làm sạch', 'filter': 'Lọc & trích xuất', 'verify': 'Kiểm chứng đối chiếu'}.get(plan.get('action'), str(plan.get('action', '')).upper())
            ttk.Label(b_frame, text=f'Áp dụng kế hoạch: {action_label} | Cột: {plan.get("key", "")} | Thư mục: {b_path.name}\n💡 0 AI Token tiêu tốn · Đối soát độc lập 100% từng file.', font=('Segoe UI', 9), foreground='#495057').pack(anchor='w', pady=(0, 6))

            b_progress = ttk.Progressbar(b_frame, maximum=len(files), value=0)
            b_progress.pack(fill='x', pady=6)
            b_status_lbl = ttk.Label(b_frame, text='Đang chuẩn bị...', font=('Segoe UI', 9, 'italic'))
            b_status_lbl.pack(anchor='w', pady=(0, 6))

            tbl_f = ttk.Frame(b_frame)
            tbl_f.pack(fill='both', expand=True, pady=4)
            b_tree = ttk.Treeview(tbl_f, columns=('idx', 'file', 'status', 'rows', 'detail'), show='headings', height=10)
            b_tree.heading('idx', text='#')
            b_tree.column('idx', width=40, anchor='center')
            b_tree.heading('file', text='Tên file')
            b_tree.column('file', width=220)
            b_tree.heading('status', text='Trạng thái')
            b_tree.column('status', width=110, anchor='center')
            b_tree.heading('rows', text='Số dòng')
            b_tree.column('rows', width=80, anchor='center')
            b_tree.heading('detail', text='Chi tiết')
            b_tree.column('detail', width=320)
            b_scroll = ttk.Scrollbar(tbl_f, orient='vertical', command=b_tree.yview)
            b_tree.configure(yscrollcommand=b_scroll.set)
            b_tree.pack(side='left', fill='both', expand=True)
            b_scroll.pack(side='right', fill='y')

            b_btn_box = ttk.Frame(b_frame)
            b_btn_box.pack(fill='x', pady=(8, 0))
            close_btn = ttk.Button(b_btn_box, text='Đóng', state='disabled', command=b_dlg.destroy)
            close_btn.pack(side='right')
            open_folder_btn = ttk.Button(b_btn_box, text='📁 Mở thư mục kết quả', command=lambda: os.startfile(str(OUTPUT)))
            open_folder_btn.pack(side='right', padx=8)

            # Same sizing rule as the AI settings dialog: never squeeze the footer.
            b_dlg.update_idletasks()
            b_width = min(max(820, b_dlg.winfo_reqwidth()), b_dlg.winfo_screenwidth() - 40)
            b_height = min(max(540, b_dlg.winfo_reqheight()), b_dlg.winfo_screenheight() - 80)
            b_dlg.geometry(f'{b_width}x{b_height}')

            def on_prog(cur, total, item):
                self.window.after(0, lambda: _update_row(cur, total, item))

            def _update_row(cur, total, item):
                b_progress.configure(value=cur)
                b_status_lbl.configure(text=f"Đang xử lý [{cur}/{total}]: {item['file']}...")
                st_text = '✓ Thành công' if item['status'] == 'success' else '✗ Lỗi'
                det_text = Path(item['output']).name if item['output'] else (item['error'] or '')
                b_tree.insert('', 'end', values=(item['index'], item['file'], st_text, item['rows'], det_text))
                b_tree.yview_moveto(1.0)

            def run_worker():
                try:
                    summary = execute_batch(b_path, reference_path=ref_path, plan=plan, export_pdf=export_pdf, on_progress=on_prog)
                    self.window.after(0, lambda: _done(summary, None))
                except Exception as exc:
                    # Bind the message NOW: Python deletes the except target
                    # when the block ends (PEP 3110), so a late-running lambda
                    # referencing exc would raise NameError and the batch
                    # error would never be shown (VD-17).
                    msg = str(exc)
                    self.window.after(0, lambda msg=msg: _done(None, msg))

            def _done(summary, err):
                close_btn.configure(state='normal')
                if err:
                    b_status_lbl.configure(text=f"Lỗi: {err}", foreground='#dc3545')
                    messagebox.showerror('Lỗi xử lý hàng loạt', err)
                else:
                    b_status_lbl.configure(text=f"Hoàn thành: {summary['succeeded']}/{summary['total_files']} file thành công trong {summary['duration_seconds']}s (0 token)!", foreground='#198754')
                    self.note(f"Xử lý hàng loạt hoàn tất: {summary['succeeded']}/{summary['total_files']} file thành công. Báo cáo: {summary['report_file']}")
                    messagebox.showinfo('Hoàn thành hàng loạt', f"Đã xử lý xong {summary['total_files']} file!\nThành công: {summary['succeeded']}\nLỗi: {summary['failed']}\nThời gian: {summary['duration_seconds']}s\n0 token tiêu tốn.")

            threading.Thread(target=run_worker, daemon=True).start()

        def perform(self, source, reference, plan, export_pdf, approval_token):
            self.set_step(4)
            self.note('Đã chấp nhận bản xem trước ' + approval_token[:12] + '. Bắt đầu thực thi và đối soát Excel Desktop.')
            def finished(report):
                self.last_output = report['output']
                self.last_action = report.get('action')
                if report.get('action') == 'verify':
                    self.status.set('Đã kiểm chứng xong! Bấm "Mở workbook kết quả" để mở bản CSV an toàn.')
                    self.note(f'Báo cáo kiểm chứng (bản gốc đối chiếu): {report["output"]}\n'
                              f'Dòng khớp: {report["matched_rows"]}; Dòng lệch: {report["mismatch_rows"]} ({report["cells_mismatch"]} ô); '
                              f'Thiếu trong file đối chiếu: {report["missing_rows"]}; Khóa trùng phía đối chiếu: {report["duplicate_ref_rows"]}; '
                              f'Khóa chỉ có ở file đối chiếu: {report["extra_ref_rows"]}. File gốc không bị sửa.\n'
                              'Khi mở từ nút "Mở workbook kết quả", ứng dụng tạo bản CSV an toàn riêng trong .work/run-verify-open.')
                    messagebox.showinfo(
                        'Hoàn thành',
                        f'Đã xuất báo cáo kiểm chứng (bản gốc đối chiếu):\n{report["output"]}\n\n'
                        'Bấm "Mở workbook kết quả" để mở bản CSV an toàn cho bảng tính (giữ nguyên file gốc và hash).',
                    )
                    return
                if report.get('action') == 'scan':
                    self.status.set('Đã quét chất lượng xong! Bấm "Mở workbook kết quả" để mở bản CSV an toàn.')
                    self.note(f'Báo cáo quét chất lượng (bản gốc): {report["output"]}\n'
                              f'Tổng vấn đề: {report["issues_total"]} (Khóa trùng: {report["duplicate_rows"]}; '
                              f'Khóa trống: {report["blank_key_rows"]}; Ô trống: {report["blank_cells"]}; '
                              f'Ô lỗi Excel: {report["error_cells"]}; Thừa khoảng trắng: {report["whitespace_cells"]}). File gốc không bị sửa.\n'
                              'Khi mở từ nút "Mở workbook kết quả", ứng dụng tạo bản CSV an toàn riêng trong .work/run-scan-open.')
                    messagebox.showinfo(
                        'Hoàn thành',
                        f'Đã xuất báo cáo quét chất lượng (bản gốc):\n{report["output"]}\n\n'
                        'Bấm "Mở workbook kết quả" để mở bản CSV an toàn cho bảng tính (giữ nguyên file gốc và hash).',
                    )
                    return
                if report.get('action') == 'dedupe':
                    self.status.set('Đã phân tích nghi trùng xong! Bấm "Mở workbook kết quả" để mở bản CSV an toàn.')
                    self.note(f'Báo cáo nghi trùng (bản gốc): {report["output"]}\n'
                              f'Số nhóm nghi trùng: {report["groups_total"]} ({report["rows_in_groups"]} dòng; '
                              f'có xung đột cột ngoài: {report["conflict_groups"]}). File gốc không bị sửa.\n'
                              'Khi mở từ nút "Mở workbook kết quả", ứng dụng tạo bản CSV an toàn riêng trong .work/run-dedupe-open.')
                    messagebox.showinfo(
                        'Hoàn thành',
                        f'Đã xuất báo cáo nghi trùng (bản gốc):\n{report["output"]}\n\n'
                        'Bấm "Mở workbook kết quả" để mở bản CSV an toàn cho bảng tính (giữ nguyên file gốc và hash).',
                    )
                    return
                if report.get('action') == 'split':
                    self.status.set('Đã tách file xong! Bấm "Mở workbook kết quả" để mở bản thư mục an toàn.')
                    self.note(f'Thư mục tách file (bản gốc): {report["output"]}\n'
                              f'Số file con: {len(report.get("files", []))}. File gốc không bị sửa.\n'
                              'Khi mở từ nút "Mở workbook kết quả", ứng dụng tạo bản sao CSV an toàn trong .work/run-split-open.')
                    messagebox.showinfo(
                        'Hoàn thành',
                        f'Đã tách file (bản gốc):\n{report["output"]}\n\n'
                        'Bấm "Mở workbook kết quả" để mở thư mục CSV an toàn cho bảng tính (giữ nguyên bản gốc và hash).',
                    )
                    return
                self.status.set('Đã tạo workbook và đối soát thành công!')
                self.note(f'Kết quả: {report["output"]}\nCông thức đối soát: {report["formula_checks"]}; file nguồn nguyên vẹn.\nPDF: {report["pdf_layout"]}')
                if report['action'] == 'lookup':
                    self.note(f'Khớp: {report["matched"]}; Thiếu/Trống: {report["missing"]}; Khóa trùng: {report["duplicate"]}.')
                if report['action'] == 'summary':
                    self.note(f'Nhóm: {report["groups"]}; Tổng độc lập: {report["independent_total"]}.')
                if report['action'] == 'clean':
                    self.note(f'Đã làm sạch {report["changed_cells"]} ô trên sheet kết quả.')
                messagebox.showinfo('Hoàn thành', f'Đã xuất bản bảng tính thành công:\n{report["output"]}')
            work_title = {'verify': 'Đang kiểm chứng đối chiếu…',
                          'scan': 'Đang quét chất lượng dữ liệu…',
                          'dedupe': 'Đang phân tích các nhóm nghi trùng…'}.get(
                              plan.get('action'), 'Đang tạo workbook, tính lại và đối soát trong Excel…')
            self.work(work_title, lambda: execute(source, reference, plan, export_pdf, approval_token=approval_token), finished)

        def open_result(self):
            if self.last_output and Path(self.last_output).exists():
                try:
                    target = resolve_gui_open_path(self.last_output, self.last_action)
                    os.startfile(str(target))
                except (OSError, ValueError) as exc:
                    messagebox.showerror('Mở kết quả', f'Không mở được tệp kết quả: {exc}')
            else:
                messagebox.showinfo('Kết quả', 'Chưa có workbook kết quả.')

        def reset_session(self):
            self.source = None
            self.reference = None
            for kind in ('source', 'reference'):
                self.fields[kind][0].set('')
                self.fields[kind][1].set('')
                self.fields[kind][2].set(1)
                getattr(self, kind + '_sheet').configure(values=[])
            for key in self.vars:
                self.vars[key].set('')
                self.combos[key].configure(values=[])
            self.preview.delete(*self.preview.get_children())
            self.preview.configure(columns=[])
            self.status.set('Đã làm mới phiên làm việc. Hãy chọn file để bắt đầu.')
            self.set_step(1)
            self.note('Đã làm mới phiên làm việc.')

    return App


def gui(smoke=False, on_ready=None):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    App = _build_app_class(tk, ttk, filedialog, messagebox)

    window = tk.Tk()
    window.controller = App(window)
    if on_ready:
        def ready():
            try:
                on_ready(window)
            except Exception:
                window.destroy()
                raise
        window.after(300, ready)
    if smoke:
        window.update()
        outer = window.winfo_children()[0]
        clipped = [str(widget) for widget in outer.winfo_children() if widget.winfo_height() <= 1 or widget.winfo_y() + widget.winfo_height() > outer.winfo_height()]
        print(json.dumps({'title': window.title(), 'width': window.winfo_width(), 'height': window.winfo_height(), 'clipped_sections': clipped, 'status': 'GUI constructed'}, ensure_ascii=False))
        window.after(300, window.destroy)
    window.mainloop()


def main():
    cleanup_stale_work_dirs()
    parser = argparse.ArgumentParser(description='Excel Local Lazy')
    parser.add_argument('--source')
    parser.add_argument('--sheet', default='')
    parser.add_argument('--reference')
    parser.add_argument('--ref-sheet', default='')
    parser.add_argument('--ref-header-row', type=int, default=1)
    parser.add_argument('--header-row', type=int, default=1)
    parser.add_argument('--plan', help='JSON file with fixed action/column names')
    parser.add_argument('--pdf', action='store_true')
    parser.add_argument('--ai-prompt')
    parser.add_argument('--provider', choices=['smart_local', 'smart', 'heuristic', 'gemini', 'groq', 'openai', 'openrouter', 'ollama'], help='Chọn AI Provider')
    parser.add_argument('--api-key', help='OpenAI API Key')
    parser.add_argument('--approve', metavar='TOKEN', help='Token của bản xem trước đã được người dùng kiểm tra và chấp nhận')
    parser.add_argument('--full-audit-columns', action='store_true', help='Chèn thêm các cột trạng thái KHOP và khóa chuẩn hóa vào sheet kết quả')
    parser.add_argument('--batch-dir', help='Thư mục chứa các bảng tính nguồn để xử lý hàng loạt theo kế hoạch')
    parser.add_argument('--pattern', default=None, help='Mẫu lọc tên file trong thư mục batch (VD: *.xlsx, lop_*.xlsx)')
    parser.add_argument('--gui-smoke', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.batch_dir:
        if not args.plan and not args.ai_prompt:
            parser.error('--batch-dir cần kèm theo --plan hoặc --ai-prompt để xác định kế hoạch xử lý.')
        reference = inspect_file(args.reference, args.ref_sheet, args.ref_header_row, lenient=True, auto_heal=True) if args.reference else None
        if args.plan:
            plan = json.loads(Path(args.plan).read_text(encoding='utf-8-sig'))
        else:
            b_src = Path(args.batch_dir).resolve(strict=True)
            valid_exts = ('.xlsx', '.xls', '.csv')
            candidates = [f for f in sorted(b_src.iterdir()) if f.is_file() and f.suffix.lower() in valid_exts and not f.name.startswith(('~', '.'))]
            if not candidates:
                parser.error(f'Không tìm thấy file bảng tính nào trong thư mục {b_src}')
            sample_src = inspect_file(candidates[0], args.sheet, args.header_row, lenient=True, auto_heal=True)
            plan = ai_plan(args.ai_prompt, sample_src, reference, provider=args.provider, api_key=args.api_key)
        batch_report = execute_batch(args.batch_dir, reference_path=args.reference, plan=plan, export_pdf=args.pdf, file_pattern=args.pattern)
        print(json.dumps(batch_report, ensure_ascii=False, indent=2))
        return

    if not args.source:
        gui(args.gui_smoke)
        return
    if not args.plan and not args.ai_prompt:
        parser.error('--source cần --plan hoặc --ai-prompt')
    source = inspect_file(args.source, args.sheet, args.header_row, lenient=True, auto_heal=True)
    reference = inspect_file(args.reference, args.ref_sheet, args.ref_header_row, lenient=True, auto_heal=True) if args.reference else None
    plan = ai_plan(args.ai_prompt, source, reference, provider=args.provider, api_key=args.api_key) if args.ai_prompt else json.loads(Path(args.plan).read_text(encoding='utf-8-sig'))
    if 'clean_output' not in plan:
        plan['clean_output'] = not args.full_audit_columns
    preview = preview_plan(source, reference, plan, args.pdf)
    if not args.approve:
        print(json.dumps({'status': 'awaiting_approval', 'preview': preview}, ensure_ascii=False, indent=2))
        return
    if args.approve != preview['approval_token']:
        parser.error('Bản xem trước đã đổi hoặc token không khớp; hãy kiểm tra lại trước khi chấp nhận.')
    print(json.dumps(execute(source, reference, plan, args.pdf, approval_token=args.approve), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
