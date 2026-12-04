"""Local FastAPI + SQLite workspace server for Excel Local Lazy.

Stores users, sessions, uploaded files, run history, plan templates, and
PII-masked prompt feedback in SQLite on disk (default: D:\\Excel_update\\server_data),
keeping all data 100% local with scrypt authentication and IDOR isolation.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

import ai_client
import app as excel_app

ROOT = Path(__file__).resolve().parent
SESSION_COOKIE = 'excel_session'
SESSION_TTL_SECONDS = 86400
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
ALLOWED_EXTS = {'.csv', '.xlsx', '.xls'}
USERNAME_RE = re.compile(r'^[a-zA-Z0-9_.-]{3,40}$')


def _now_iso() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S')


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


def _init_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA foreign_keys=ON')
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at REAL NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS uploaded_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                orig_name TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                sheets_json TEXT NOT NULL,
                headers_json TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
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
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS plan_templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                plan_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(user_id, name)
            );
            CREATE TABLE IF NOT EXISTS prompt_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                prompt_masked TEXT NOT NULL,
                predicted_action TEXT NOT NULL,
                corrected_action TEXT NOT NULL,
                columns_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


class RegisterReq(BaseModel):
    username: str
    password: str
    role: str = 'user'


class LoginReq(BaseModel):
    username: str
    password: str


class ProposeReq(BaseModel):
    source_file_id: int
    ref_file_id: int | None = None
    prompt: str
    sheet: str = ''
    header_row: int = 1
    ref_sheet: str = ''
    ref_header_row: int = 1


class PreviewReq(BaseModel):
    source_file_id: int
    ref_file_id: int | None = None
    prompt: str = ''
    plan: dict[str, Any]
    sheet: str = ''
    header_row: int = 1
    ref_sheet: str = ''
    ref_header_row: int = 1


class ExecuteReq(BaseModel):
    run_id: int
    approval_token: str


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

    def db_conn() -> sqlite3.Connection:
        conn = sqlite3.connect(db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        return conn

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

    api = FastAPI(title='Excel Local Lazy — Private Server', version='1.0.0')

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
        conn = db_conn()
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
            conn.commit()
        finally:
            conn.close()
        if raw_token:
            response.set_cookie(SESSION_COOKIE, raw_token, httponly=True, samesite='lax', max_age=SESSION_TTL_SECONDS)
        return {'user': {'id': user_id, 'username': uname, 'role': role}, 'token': raw_token}

    @api.post('/api/auth/login')
    def login(req: LoginReq, response: Response):
        uname = req.username.strip()
        conn = db_conn()
        try:
            row = conn.execute('SELECT * FROM users WHERE username = ?', (uname,)).fetchone()
            if not row or not verify_password(req.password, row['password_hash']):
                raise HTTPException(status_code=401, detail='Sai tên đăng nhập hoặc mật khẩu.')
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

    @api.post('/api/files/upload')
    async def upload_file(file: UploadFile = File(...), user: dict = Depends(require_user)):
        orig_name = Path(file.filename or 'upload.csv').name
        ext = Path(orig_name).suffix.lower()
        if ext not in ALLOWED_EXTS:
            raise HTTPException(status_code=400, detail='Chỉ hỗ trợ file .csv, .xlsx hoặc .xls.')
        safe_stem = re.sub(r'[^A-Za-z0-9_.-]+', '_', Path(orig_name).stem).strip('._') or 'data'
        user_up_dir = uploads_dir / str(user['id'])
        user_up_dir.mkdir(parents=True, exist_ok=True)
        dest = user_up_dir / f'{int(time.time())}_{secrets.token_hex(4)}_{safe_stem}{ext}'
        raw = await file.read()
        if len(raw) == 0:
            raise HTTPException(status_code=400, detail='File tải lên đang rỗng.')
        if len(raw) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail='File vượt quá giới hạn 25 MB.')
        dest.write_bytes(raw)
        try:
            snap = excel_app.inspect_file(dest)
        except Exception as exc:
            dest.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=f'File không hợp lệ: {exc}')
        file_sha = excel_app.file_hash(dest)
        conn = db_conn()
        try:
            cur = conn.execute(
                """
                INSERT INTO uploaded_files (user_id, orig_name, stored_path, sha256, sheets_json, headers_json, row_count, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user['id'], orig_name, str(dest), file_sha,
                    json.dumps(snap.get('sheets', []), ensure_ascii=False),
                    json.dumps(snap.get('headers', []), ensure_ascii=False),
                    len(snap.get('data', [])), _now_iso(),
                ),
            )
            file_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        return {
            'id': file_id, 'orig_name': orig_name, 'sha256': file_sha,
            'sheets': snap.get('sheets', []), 'headers': snap.get('headers', []),
            'row_count': len(snap.get('data', [])),
        }

    @api.get('/api/files')
    def list_files(user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            rows = conn.execute(
                'SELECT id, orig_name, sha256, sheets_json, headers_json, row_count, created_at '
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
                    'row_count': r['row_count'], 'created_at': r['created_at'],
                }
                for r in rows
            ]
        }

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
        try:
            src_snap = excel_app.inspect_file(Path(src_row['stored_path']), req.sheet, req.header_row)
            ref_snap = excel_app.inspect_file(Path(ref_row['stored_path']), req.ref_sheet, req.ref_header_row) if ref_row else None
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
        try:
            src_snap = excel_app.inspect_file(Path(src_row['stored_path']), req.sheet, req.header_row)
            ref_snap = excel_app.inspect_file(Path(ref_row['stored_path']), req.ref_sheet, req.ref_header_row) if ref_row else None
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
                    json.dumps(dict(req.plan, sheet=req.sheet, header_row=req.header_row,
                                    ref_sheet=req.ref_sheet, ref_header_row=req.ref_header_row), ensure_ascii=False),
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

    @api.post('/api/jobs/execute')
    def jobs_execute(req: ExecuteReq, user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            run_row = conn.execute(
                'SELECT * FROM run_history WHERE id = ? AND user_id = ?',
                (req.run_id, user['id']),
            ).fetchone()
            if not run_row:
                raise HTTPException(status_code=404, detail='Không tìm thấy phiên xem trước thuộc tài khoản hiện tại.')
            if not hmac.compare_digest(run_row['approval_token'], req.approval_token.strip()):
                raise HTTPException(status_code=400, detail='Mã duyệt không khớp bản xem trước.')
            src_row = _owned_file(conn, run_row['source_file_id'], user['id'])
            ref_row = _owned_file(conn, run_row['ref_file_id'], user['id']) if run_row['ref_file_id'] else None
        finally:
            conn.close()

        meta = json.loads(run_row['plan_json'])
        sheet = meta.pop('sheet', '')
        header_row = meta.pop('header_row', 1)
        ref_sheet = meta.pop('ref_sheet', '')
        ref_header_row = meta.pop('ref_header_row', 1)
        user_out_dir = outputs_dir / str(user['id'])
        user_out_dir.mkdir(parents=True, exist_ok=True)
        try:
            src_snap = excel_app.inspect_file(Path(src_row['stored_path']), sheet, header_row)
            ref_snap = excel_app.inspect_file(Path(ref_row['stored_path']), ref_sheet, ref_header_row) if ref_row else None
            report = excel_app.execute(
                src_snap, ref_snap, meta,
                output_dir=user_out_dir, approval_token=req.approval_token.strip(),
            )
        except Exception as exc:
            conn = db_conn()
            try:
                conn.execute('UPDATE run_history SET status = ?, error = ? WHERE id = ?', ('failed', str(exc), req.run_id))
                conn.commit()
            finally:
                conn.close()
            raise HTTPException(status_code=400, detail=str(exc))

        out_path = str(report.get('output', ''))
        stats = report.get('stats', {})
        conn = db_conn()
        try:
            conn.execute(
                'UPDATE run_history SET status = ?, stats_json = ?, output_path = ?, error = ? WHERE id = ?',
                ('completed', json.dumps(stats, ensure_ascii=False), out_path, '', req.run_id),
            )
            conn.commit()
        finally:
            conn.close()
        return {'run_id': req.run_id, 'status': 'completed', 'output_path': Path(out_path).name if out_path else '', 'stats': stats}

    @api.get('/api/runs')
    def list_runs(user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            rows = conn.execute(
                'SELECT id, action, prompt_masked, status, stats_json, output_path, error, created_at '
                'FROM run_history WHERE user_id = ? ORDER BY id DESC LIMIT 100',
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
                }
                for r in rows
            ]
        }

    @api.get('/api/runs/{run_id}/download')
    def download_run_output(run_id: int, user: dict = Depends(require_user)):
        conn = db_conn()
        try:
            row = conn.execute(
                'SELECT output_path, status FROM run_history WHERE id = ? AND user_id = ?',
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
            zip_path = tmp_dir / f'run_{run_id}_{target.name}.zip'
            with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(target.rglob('*')):
                    if p.is_file():
                        zf.write(p, arcname=p.relative_to(target))
            return FileResponse(zip_path, filename=f'{target.name}.zip', media_type='application/zip')
        return FileResponse(target, filename=target.name)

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
    <div class="card">
      <h2>1. Nạp bảng tính & Phân tích AI cục bộ</h2>
      <div class="row">
        <div class="col"><label>Tải file (.csv / .xlsx)</label><input id="fileInput" type="file" /></div>
        <div><button onclick="uploadFile()">Tải lên</button></div>
      </div>
      <div class="row" style="margin-top:10px;">
        <div class="col"><label>File nguồn</label><select id="srcSelect"></select></div>
        <div class="col"><label>File đối chiếu (tuỳ chọn)</label><select id="refSelect"></select></div>
      </div>
      <label>Yêu cầu tiếng Việt</label>
      <textarea id="promptBox" rows="2" placeholder="VD: tổng hợp Điểm theo Lớp / kiểm chứng dữ liệu với file đối chiếu"></textarea>
      <div class="row" style="margin-top:10px;">
        <button onclick="proposePlan()">AI đề xuất cục bộ</button>
        <button class="sec" onclick="previewJob()">Xem trước & Cấp token</button>
        <button onclick="executeJob()">Thực thi theo token</button>
        <button class="sec" onclick="saveAsTemplate()">Lưu làm Template</button>
      </div>
      <div id="jobMsg" class="msg"></div>
      <label>Kế hoạch JSON</label>
      <textarea id="planJson" rows="5"></textarea>
      <div id="tokenBox" class="msg"></div>
    </div>

    <div class="card">
      <div class="tabs">
        <button class="active" onclick="showTab('runs', this)">Lịch sử chạy (SQL)</button>
        <button onclick="showTab('templates', this)">Templates (SQL)</button>
        <button onclick="showTab('feedback', this)">Flywheel Log (SQL)</button>
        <button id="adminTabBtn" class="hidden" onclick="showTab('admin', this)">Tạo tài khoản</button>
      </div>
      <div id="tab-runs"></div>
      <div id="tab-templates" class="hidden"></div>
      <div id="tab-feedback" class="hidden"></div>
      <div id="tab-admin" class="hidden">
        <div class="row">
          <div class="col"><label>Tên người dùng mới</label><input id="newU" /></div>
          <div class="col"><label>Mật khẩu (>= 8 ký tự)</label><input id="newP" type="password" /></div>
          <div class="col"><label>Quyền</label><select id="newR"><option value="user">user</option><option value="admin">admin</option></select></div>
          <div><button onclick="createUser()">Tạo user</button></div>
        </div>
        <div id="adminMsg" class="msg"></div>
      </div>
    </div>
  </div>
</div>

<script>
let hasUsers = true, lastPreview = null;
async function api(url, opts={}) {
  const r = await fetch(url, { credentials: 'same-origin', ...opts });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || r.statusText);
  return data;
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
  document.getElementById('authCard').classList.add('hidden');
  document.getElementById('appCard').classList.remove('hidden');
  document.getElementById('userBar').classList.remove('hidden');
  document.getElementById('userLabel').textContent = `${user.username} (${user.role})`;
  if (user.role === 'admin') document.getElementById('adminTabBtn').classList.remove('hidden');
  refreshAll();
}
async function logout() {
  await api('/api/auth/logout', { method:'POST' });
  location.reload();
}
async function refreshAll() {
  await Promise.all([loadFiles(), loadRuns(), loadTemplates(), loadFeedback()]);
}
async function uploadFile() {
  const f = document.getElementById('fileInput').files[0];
  if (!f) return;
  const fd = new FormData(); fd.append('file', f);
  try {
    const r = await api('/api/files/upload', { method:'POST', body: fd });
    document.getElementById('jobMsg').textContent = `Đã nạp ${r.orig_name} (${r.row_count} dòng)`;
    await loadFiles();
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi nạp: ' + e.message; }
}
async function loadFiles() {
  const res = await api('/api/files');
  const s = document.getElementById('srcSelect'), r = document.getElementById('refSelect');
  s.innerHTML = ''; r.innerHTML = '<option value="">-- Không dùng --</option>';
  res.files.forEach(f => {
    const opt = `<option value="${f.id}">#${f.id} ${f.orig_name} (${f.row_count} dòng)</option>`;
    s.innerHTML += opt; r.innerHTML += opt;
  });
}
async function proposePlan() {
  const source_file_id = Number(document.getElementById('srcSelect').value);
  const refVal = document.getElementById('refSelect').value;
  const prompt = document.getElementById('promptBox').value;
  try {
    const res = await api('/api/ai/propose', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ source_file_id, ref_file_id: refVal ? Number(refVal) : null, prompt })
    });
    document.getElementById('planJson').value = JSON.stringify(res.plan, null, 2);
    document.getElementById('jobMsg').textContent = `Đề xuất (${res.engine}): ${res.plan.action}`;
    await loadFeedback();
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi AI: ' + e.message; }
}
async function previewJob() {
  const source_file_id = Number(document.getElementById('srcSelect').value);
  const refVal = document.getElementById('refSelect').value;
  try {
    const plan = JSON.parse(document.getElementById('planJson').value);
    const res = await api('/api/jobs/preview', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ source_file_id, ref_file_id: refVal ? Number(refVal) : null, prompt: document.getElementById('promptBox').value, plan })
    });
    lastPreview = res;
    document.getElementById('tokenBox').textContent = `Run #${res.run_id} · Approval token: ${res.approval_token}`;
    await loadRuns();
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi preview: ' + e.message; }
}
async function executeJob() {
  if (!lastPreview) return alert('Hãy bấm Xem trước trước.');
  try {
    const res = await api('/api/jobs/execute', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ run_id: lastPreview.run_id, approval_token: lastPreview.approval_token })
    });
    document.getElementById('jobMsg').textContent = `Hoàn tất Run #${res.run_id}: ${res.output_path}`;
    await loadRuns();
  } catch (e) { document.getElementById('jobMsg').textContent = 'Lỗi thực thi: ' + e.message; }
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
  const rows = res.runs.map(r => `<tr><td>#${r.id}</td><td>${r.action}</td><td>${r.status}</td><td>${r.prompt_masked}</td><td>${r.has_output ? `<a href="/api/runs/${r.id}/download">Tải về</a>` : (r.error || '')}</td></tr>`).join('');
  document.getElementById('tab-runs').innerHTML = `<table><tr><th>ID</th><th>Thao tác</th><th>Trạng thái</th><th>Prompt (đã che PII)</th><th>Kết quả</th></tr>${rows}</table>`;
}
async function loadTemplates() {
  const res = await api('/api/templates');
  const rows = res.templates.map(t => `<tr><td>${t.name}</td><td>${t.plan.action}</td><td><button class="sec" onclick='document.getElementById("planJson").value=${JSON.stringify(JSON.stringify(t.plan,null,2))}'>Nạp</button> <button class="danger" onclick="delTpl(${t.id})">Xóa</button></td></tr>`).join('');
  document.getElementById('tab-templates').innerHTML = `<table><tr><th>Tên</th><th>Thao tác</th><th>Hành động</th></tr>${rows}</table>`;
}
async function delTpl(id) { await api('/api/templates/' + id, {method:'DELETE'}); loadTemplates(); }
async function loadFeedback() {
  const res = await api('/api/feedback');
  const rows = res.records.map(r => `<tr><td>#${r.id}</td><td>${r.kind}</td><td>${r.prompt_masked}</td><td>${r.predicted_action} -> ${r.corrected_action}</td><td><button class="danger" onclick="delFb(${r.id})">Xóa</button></td></tr>`).join('');
  document.getElementById('tab-feedback').innerHTML = `<table><tr><th>ID</th><th>Loại</th><th>Prompt (đã che PII)</th><th>Nhãn</th><th></th></tr>${rows}</table>`;
}
async function delFb(id) { await api('/api/feedback/' + id, {method:'DELETE'}); loadFeedback(); }
async function createUser() {
  try {
    await api('/api/auth/register', { method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ username: document.getElementById('newU').value, password: document.getElementById('newP').value, role: document.getElementById('newR').value }) });
    document.getElementById('adminMsg').textContent = 'Đã tạo tài khoản thành công.';
  } catch (e) { document.getElementById('adminMsg').textContent = 'Lỗi: ' + e.message; }
}
function showTab(name, btn) {
  ['runs','templates','feedback','admin'].forEach(t => document.getElementById('tab-' + t).classList.add('hidden'));
  document.getElementById('tab-' + name).classList.remove('hidden');
  document.querySelectorAll('.tabs button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
}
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
