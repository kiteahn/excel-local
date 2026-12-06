"""Real headless Chromium E2E UI test for Excel Local Lazy Web Server (v2.6-v3.1).

Uses Python stdlib + Chrome DevTools Protocol (CDP) directly against a locally
installed Chromium/Edge/Chrome binary (including Playwright's cached Chromium)
so zero extra pip/npm packages are required.

Verifies real user clicks, file uploads, and zero console/page errors on both
desktop (1280x800) and mobile (390x844) viewports:
  - Bootstrap Admin registration & login UI
  - Real multi-file XLSX/CSV upload via <input type="file">
  - Filter + Sort + Top-N -> "Dùng làm nguồn" (promoteRunToFile) -> chained summary
  - Multi-XLSX Merge + #mergeSrcCol (Nguon_tep)
  - #batchActionSel + Batch XLSX (summary, clean, filter, lookup + ref invalidation)
  - Admin AI Settings form (GET/POST /api/admin/ai-settings + key save/clear)
  - Optional read-only live server probe (--probe-live http://127.0.0.1:8787)
"""
from __future__ import annotations

import argparse
import base64
import glob
import json
import os
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if _stream and hasattr(_stream, 'reconfigure'):
        try:
            _stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, OSError, ValueError):
            pass

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import app as excel_app  # noqa: E402
import local_server  # noqa: E402

CHECKS: list[str] = []


def ok(name: str, cond: bool, detail: str = '') -> None:
    assert cond, f'FAIL: {name}' + (f' :: {detail}' if detail else '')
    CHECKS.append(name)
    print(f'  [PASS] {name}')


def find_chromium() -> Path | None:
    """Locate an already-installed Chromium/Chrome/Edge executable without hardcoded user paths."""
    for env_key in ('CHROME_BIN', 'PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH'):
        val = os.environ.get(env_key, '').strip()
        if val and Path(val).is_file():
            return Path(val)
    local_app = os.environ.get('LOCALAPPDATA', '')
    if local_app:
        pw_root = Path(local_app) / 'ms-playwright'
        for pattern in (
            str(pw_root / 'chromium-*' / 'chrome-win64' / 'chrome.exe'),
            str(pw_root / 'chromium_headless_shell-*' / 'chrome-headless-shell-win64' / 'chrome-headless-shell.exe'),
        ):
            hits = sorted(glob.glob(pattern), reverse=True)
            if hits:
                return Path(hits[0])
    for base_env in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'):
        base = os.environ.get(base_env, '')
        if not base:
            continue
        for rel in (
            Path('Google') / 'Chrome' / 'Application' / 'chrome.exe',
            Path('Microsoft') / 'Edge' / 'Application' / 'msedge.exe',
        ):
            cand = Path(base) / rel
            if cand.is_file():
                return cand
    for name in ('chromium', 'chromium-browser', 'google-chrome', 'msedge', 'chrome'):
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return int(s.getsockname()[1])


class _MiniWS:
    """Minimal RFC 6455 loopback client over stdlib socket for Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, timeout: float = 20.0):
        parsed = urllib.parse.urlparse(ws_url)
        host = parsed.hostname or '127.0.0.1'
        port = parsed.port or 80
        path = parsed.path + (f'?{parsed.query}' if parsed.query else '')
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(secrets.token_bytes(16)).decode('ascii')
        req = (
            f'GET {path} HTTP/1.1\r\n'
            f'Host: {host}:{port}\r\n'
            'Upgrade: websocket\r\n'
            'Connection: Upgrade\r\n'
            f'Sec-WebSocket-Key: {key}\r\n'
            'Sec-WebSocket-Version: 13\r\n\r\n'
        ).encode('ascii')
        self.sock.sendall(req)
        self._buf = bytearray()
        while b'\r\n\r\n' not in self._buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError('WebSocket handshake closed unexpectedly')
            self._buf.extend(chunk)
        sep = self._buf.index(b'\r\n\r\n') + 4
        hdr = bytes(self._buf[:sep]).decode('latin1')
        del self._buf[:sep]
        if ' 101 ' not in hdr.splitlines()[0]:
            raise RuntimeError(f'WebSocket upgrade rejected: {hdr.splitlines()[0]}')

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise EOFError('CDP WebSocket closed')
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode('utf-8'))

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = secrets.token_bytes(4)
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack('!H', length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack('!Q', length))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def recv_text(self, timeout: float | None = None) -> str | None:
        if timeout is not None:
            self.sock.settimeout(timeout)
        chunks: list[bytes] = []
        while True:
            try:
                b0, b1 = self._read_exact(2)
            except socket.timeout:
                return None
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack('!H', self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack('!Q', self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b''
            payload = self._read_exact(length)
            if masked:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
            if opcode == 0x9:  # ping
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode == 0x8:  # close
                raise EOFError('CDP WebSocket closed by browser')
            chunks.append(payload)
            if fin:
                return b''.join(chunks).decode('utf-8', errors='replace')

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class CDPPage:
    """Thin headless Chromium page controller over CDP."""

    def __init__(self, browser_bin: Path, profile_dir: Path):
        self._port = _free_port()
        args = [
            str(browser_bin),
            '--headless=new',
            '--disable-gpu',
            '--no-first-run',
            '--no-default-browser-check',
            '--disable-extensions',
            '--disable-background-networking',
            f'--remote-debugging-port={self._port}',
            f'--user-data-dir={profile_dir}',
            'about:blank',
        ]
        if sys.platform != 'win32':
            args.insert(1, '--no-sandbox')
        self._proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        ws_url = self._wait_ws_url()
        self._ws = _MiniWS(ws_url, timeout=20.0)
        self._seq = 0
        self.console_errors: list[str] = []
        self.page_exceptions: list[str] = []
        self.dialogs: list[str] = []
        for domain in ('Page', 'Runtime', 'DOM', 'Log'):
            self.call(f'{domain}.enable')

    def _wait_ws_url(self) -> str:
        deadline = time.monotonic() + 20.0
        url = f'http://127.0.0.1:{self._port}/json/list'
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise RuntimeError(f'Chromium exited early with code {self._proc.returncode}')
            try:
                with urllib.request.urlopen(url, timeout=1.5) as resp:
                    targets = json.loads(resp.read().decode('utf-8'))
                for t in targets:
                    if t.get('type') == 'page' and t.get('webSocketDebuggerUrl'):
                        return str(t['webSocketDebuggerUrl'])
            except Exception:
                pass
            time.sleep(0.15)
        raise RuntimeError('Timed out waiting for Chromium CDP endpoint')

    def _handle_event(self, msg: dict) -> None:
        method = msg.get('method', '')
        params = msg.get('params') or {}
        if method == 'Runtime.consoleAPICalled' and params.get('type') == 'error':
            parts = [str(a.get('value', a.get('description', ''))) for a in params.get('args', [])]
            self.console_errors.append(' '.join(parts).strip() or 'console.error')
        elif method == 'Log.entryAdded':
            entry = params.get('entry') or {}
            if entry.get('level') == 'error':
                self.console_errors.append(str(entry.get('text') or 'log.error'))
        elif method == 'Runtime.exceptionThrown':
            det = params.get('exceptionDetails') or {}
            exc_obj = det.get('exception') or {}
            self.page_exceptions.append(str(exc_obj.get('description') or det.get('text') or 'uncaught exception'))
        elif method == 'Page.javascriptDialogOpening':
            self.dialogs.append(str(params.get('message') or ''))
            self._seq += 1
            self._ws.send_text(json.dumps({
                'id': self._seq,
                'method': 'Page.handleJavaScriptDialog',
                'params': {'accept': True},
            }))

    def call(self, method: str, params: dict | None = None, timeout: float = 20.0) -> dict:
        self._seq += 1
        req_id = self._seq
        self._ws.send_text(json.dumps({'id': req_id, 'method': method, 'params': params or {}}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = self._ws.recv_text(timeout=max(0.1, deadline - time.monotonic()))
            if raw is None:
                break
            msg = json.loads(raw)
            if msg.get('id') == req_id:
                if 'error' in msg:
                    raise RuntimeError(f'CDP {method} error: {msg["error"]}')
                return msg.get('result') or {}
            if 'method' in msg:
                self._handle_event(msg)
        raise TimeoutError(f'CDP call {method} timed out after {timeout}s')

    def drain_events(self, wait_s: float = 0.15) -> None:
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            raw = self._ws.recv_text(timeout=0.05)
            if raw is None:
                break
            msg = json.loads(raw)
            if 'method' in msg:
                self._handle_event(msg)

    def set_viewport(self, width: int, height: int, *, mobile: bool = False, dpr: float = 1.0) -> None:
        self.call('Emulation.setDeviceMetricsOverride', {
            'width': width, 'height': height, 'deviceScaleFactor': dpr, 'mobile': mobile,
        })

    def goto(self, url: str) -> None:
        self.call('Page.navigate', {'url': url})
        self.wait_for("document.readyState === 'complete'", f'page load {url}', timeout=15.0)
        self.drain_events(0.15)

    def eval_js(self, expr: str, *, await_promise: bool = True):
        res = self.call('Runtime.evaluate', {
            'expression': expr,
            'awaitPromise': await_promise,
            'returnByValue': True,
        })
        if 'exceptionDetails' in res:
            det = res['exceptionDetails']
            exc_obj = det.get('exception') or {}
            raise RuntimeError(f'JS eval error: {exc_obj.get("description") or det.get("text")}')
        return (res.get('result') or {}).get('value')

    def wait_for(self, js_expr: str, desc: str, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.eval_js(f'Boolean({js_expr})'):
                return
            self.drain_events(0.06)
        raise TimeoutError(f'Timed out waiting for: {desc}')

    def click(self, selector: str) -> None:
        sel_js = json.dumps(selector)
        self.wait_for(f'Boolean(document.querySelector({sel_js}))', f'element {selector}')
        rect = self.eval_js(f"""(() => {{
            const el = document.querySelector({sel_js});
            if (!el) return null;
            el.scrollIntoView({{ block: 'center', inline: 'center' }});
            const r = el.getBoundingClientRect();
            return {{ x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height, disabled: !!el.disabled }};
        }})()""")
        if not rect or rect['w'] <= 0 or rect['h'] <= 0:
            raise RuntimeError(f'Element not visible for click: {selector} ({rect})')
        if rect['disabled']:
            raise RuntimeError(f'Element is disabled: {selector}')
        x, y = float(rect['x']), float(rect['y'])
        self.call('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y})
        self.call('Input.dispatchMouseEvent', {'type': 'mousePressed', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
        self.call('Input.dispatchMouseEvent', {'type': 'mouseReleased', 'x': x, 'y': y, 'button': 'left', 'clickCount': 1})
        self.drain_events(0.08)

    def fill(self, selector: str, value: str) -> None:
        sel_js, val_js = json.dumps(selector), json.dumps(value)
        self.wait_for(f'Boolean(document.querySelector({sel_js}))', f'input {selector}')
        self.eval_js(f"""(() => {{
            const el = document.querySelector({sel_js});
            el.focus();
            el.value = {val_js};
            el.dispatchEvent(new Event('input', {{ bubbles: true }}));
            el.dispatchEvent(new Event('change', {{ bubbles: true }}));
        }})()""")

    def select_value(self, selector: str, value: str) -> None:
        sel_js, val_js = json.dumps(selector), json.dumps(value)
        self.wait_for(
            f'(() => {{ const el = document.querySelector({sel_js}); return el && Array.from(el.options).some(o => o.value === {val_js}); }})()',
            f'option {value} in {selector}',
        )
        self.eval_js(f"""(() => {{
            const el = document.querySelector({sel_js});
            el.value = {val_js};
            el.dispatchEvent(new Event('change', {{ bubbles: true }}));
        }})()""")

    def set_files(self, selector: str, paths: list[Path]) -> None:
        doc = self.call('DOM.getDocument', {'depth': 1})
        root_id = doc['root']['nodeId']
        node = self.call('DOM.querySelector', {'nodeId': root_id, 'selector': selector})
        node_id = node.get('nodeId')
        if not node_id:
            raise RuntimeError(f'File input not found: {selector}')
        self.call('DOM.setFileInputFiles', {'nodeId': node_id, 'files': [str(p.resolve()) for p in paths]})

    def close(self) -> None:
        try:
            self.call('Browser.close', timeout=3.0)
        except Exception:
            pass
        try:
            self._ws.close()
        except Exception:
            pass
        if self._proc.poll() is None:
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                if sys.platform == 'win32':
                    subprocess.run(
                        ['taskkill', '/PID', str(self._proc.pid), '/T', '/F'],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                    )
                else:
                    self._proc.kill()
                try:
                    self._proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        # Allow Chromium helper processes on Windows a brief moment to release profile file locks.
        time.sleep(0.25)


def _start_test_server(data_dir: Path) -> tuple[str, object, threading.Thread]:
    import uvicorn

    port = _free_port()
    api = local_server.create_app(data_dir)
    config = uvicorn.Config(api, host='127.0.0.1', port=port, log_level='warning', access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f'http://127.0.0.1:{port}'
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f'{url}/api/health', timeout=1.0) as r:
                if r.status == 200:
                    return url, server, thread
        except Exception:
            pass
        time.sleep(0.1)
    raise RuntimeError('Test local_server failed to start')


def _make_xlsx(path: Path, title_banner: str, rows: list[list[object]]) -> Path:
    import openpyxl

    wb = openpyxl.Workbook()
    try:
        ws = wb.active
        ws.title = 'BanHang'
        ws.append([title_banner])
        for row in rows:
            ws.append(row)
        wb.save(path)
    finally:
        wb.close()
    return path


def _wait_exec_complete(page: CDPPage, expected_action: str, prev_count: int) -> dict:
    page.wait_for(
        f"(() => Array.isArray(loadedRuns) && loadedRuns.filter(r => r.action === {json.dumps(expected_action)} && r.status === 'completed').length > {prev_count})()",
        f'completed run for {expected_action}',
        timeout=25.0,
    )
    return page.eval_js(
        f"loadedRuns.find(r => r.action === {json.dumps(expected_action)} && r.status === 'completed')"
    )


def _probe_live_readonly(page: CDPPage, live_url: str) -> None:
    try:
        with urllib.request.urlopen(f'{live_url.rstrip("/")}/api/health', timeout=2.0) as resp:
            if resp.status != 200:
                print(f'  [SKIP] Live server {live_url} returned HTTP {resp.status}.')
                return
    except Exception:
        print(f'  [SKIP] Live server {live_url} not reachable.')
        return
    before_err = len(page.console_errors) + len(page.page_exceptions)
    page.set_viewport(1280, 800, mobile=False, dpr=1.0)
    page.goto(live_url)
    page.wait_for("document.getElementById('authTitle') && document.getElementById('authTitle').textContent.trim().length > 0", 'live authTitle desktop')
    page.set_viewport(390, 844, mobile=True, dpr=2.0)
    page.goto(live_url)
    page.wait_for("document.getElementById('authBtn') && !document.getElementById('authCard').classList.contains('hidden')", 'live authCard mobile')
    after_err = len(page.console_errors) + len(page.page_exceptions)
    ok(f'B-10 read-only probe of live {live_url} (desktop + mobile) renders cleanly with 0 errors',
       after_err == before_err,
       f'console={page.console_errors} exc={page.page_exceptions}')


def run(probe_live: str = '') -> None:
    browser_bin = find_chromium()
    if browser_bin is None:
        print('[SKIP] Khong tim thay Chromium/Edge/Chrome tren may - bo qua test UI trinh duyet that.')
        return
    print(f'Using headless browser: {browser_bin.name}')

    excel_app.WORK.mkdir(exist_ok=True)
    orig_work = excel_app.WORK
    orig_cfg_file = local_server.ai_client.CONFIG_FILE
    orig_dpapi = local_server.ai_client.dpapi_protect
    orig_unprotect = local_server.ai_client.dpapi_unprotect

    tmp_root = Path(tempfile.mkdtemp(prefix='webui-e2e-', dir=orig_work))
    try:
        base = tmp_root
        data_dir = base / 'server_data'
        profile_dir = base / 'chrome_profile'
        fix_dir = base / 'fixtures'
        fix_dir.mkdir(parents=True, exist_ok=True)

        local_server.ai_client.CONFIG_FILE = base / 'isolated_config.json'
        if os.name != 'nt':
            local_server.ai_client.dpapi_protect = lambda p: f'dpapi:TEST:{p}'
            local_server.ai_client.dpapi_unprotect = lambda v: v.removeprefix('dpapi:TEST:')

        f_xlsx1 = _make_xlsx(fix_dir / 'ban_hang_1.xlsx', 'BAO CAO BAN HANG THANG 1', [
            ['Ma', 'Ten', 'Khu_vuc', 'Doanh_thu'],
            ['M1', '  Nguyen An  ', 'HN', 500],
            ['M2', 'Tran Binh', 'HN', 300],
            ['M3', 'Le Chi', 'HCM', 900],
        ])
        f_xlsx2 = _make_xlsx(fix_dir / 'ban_hang_2.xlsx', 'BAO CAO BAN HANG THANG 2', [
            ['Ma', 'Ten', 'Khu_vuc', 'Doanh_thu'],
            ['M1', '  Pham Dung  ', 'HN', 400],
            ['M2', 'Vo Em', 'HCM', 250],
        ])
        f_ref = fix_dir / 'danh_muc.csv'
        f_ref.write_text('Ma,Nhom\nM1,VIP\nM2,STD\nM3,VIP\n', encoding='utf-8-sig')

        url, server, thread = _start_test_server(data_dir)
        page = CDPPage(browser_bin, profile_dir)
        try:
            # B-01: Desktop bootstrap Admin via real UI
            page.set_viewport(1280, 800, mobile=False, dpr=1.0)
            page.goto(url)
            page.wait_for("document.getElementById('authBtn').textContent.includes('Admin')", 'bootstrap mode')
            page.fill('#uName', 'admin_ui')
            page.fill('#uPass', 'TestPass1234!')
            page.click('#authBtn')
            page.wait_for("!document.getElementById('appCard').classList.contains('hidden')", 'appCard visible')
            page.wait_for("!document.getElementById('adminTabBtn').classList.contains('hidden')", 'adminTabBtn visible')
            ok('B-01 desktop bootstrap admin via real UI unlocks workspace & Admin tab',
               page.eval_js("document.getElementById('userLabel').textContent") == 'admin_ui (admin)')

            # B-02: Real multi-file upload via <input id="fileInput">
            page.set_files('#fileInput', [f_xlsx1, f_xlsx2, f_ref])
            page.click('button[onclick="uploadFile()"]')
            page.wait_for('Array.isArray(loadedFiles) && loadedFiles.length === 3', '3 uploaded files')
            files_map = page.eval_js("Object.fromEntries(loadedFiles.map(f => [f.orig_name, String(f.id)]))")
            ok('B-02 real multi-file upload ingests 2 banner XLSX + 1 CSV reference',
               set(files_map.keys()) == {'ban_hang_1.xlsx', 'ban_hang_2.xlsx', 'danh_muc.csv'})

            # B-03: Filter + F5 (multi-filter + sort + Top-N) preview -> execute -> promoteRunToFile ("Dùng làm nguồn")
            page.select_value('#srcSelect', files_map['ban_hang_1.xlsx'])
            page.select_value('#pbAction', 'filter')
            page.select_value('#pbKey', 'Khu_vuc')
            page.fill('#pbFilterVal', 'HN')
            page.select_value('#pbFilter2Col', 'Doanh_thu')
            page.fill('#pbFilter2Val', '>= 200')
            page.select_value('#pbSortBy', 'Doanh_thu')
            page.select_value('#pbSortOrder', 'desc')
            page.fill('#pbLimit', '2')
            page.click('button[onclick="previewJob()"]')
            page.wait_for("document.getElementById('tokenBox').textContent.includes('Approval token:')", 'filter preview token')
            page.click('#execBtn')
            flt_run = _wait_exec_complete(page, 'filter', 0)
            flt_id = int(flt_run['id'])
            ok('B-03 F5 multi-filter + sort + Top-N executes end-to-end from UI',
               flt_id > 0 and page.eval_js(f"Boolean(document.querySelector('button[data-run-promote=\"{flt_id}\"]'))"))

            # B-04: Click "Dùng làm nguồn" -> verify source & result sheet headers update -> chain summary
            page.click(f'button[data-run-promote="{flt_id}"]')
            page.wait_for('loadedFiles.length === 4', 'promoted file added')
            page.wait_for(
                "document.getElementById('srcMeta').textContent.includes('Ket_qua_') && document.getElementById('srcMeta').textContent.includes('Doanh_thu')",
                'promoted result sheet metadata loaded',
            )
            promoted_sheet = page.eval_js("document.getElementById('srcSheet').value")
            page.select_value('#pbAction', 'summary')
            page.select_value('#pbKey', 'Khu_vuc')
            page.select_value('#pbValue', 'Doanh_thu')
            page.select_value('#pbAgg', 'sum')
            page.click('button[onclick="previewJob()"]')
            page.wait_for("document.getElementById('tokenBox').textContent.includes('Approval token:')", 'chained summary preview')
            page.click('#execBtn')
            chain_run = _wait_exec_complete(page, 'summary', 0)
            ok('B-04 "Dùng làm nguồn" (promoteRunToFile) switches to result sheet headers & chains summary',
               promoted_sheet.startswith('Ket_qua_') and int(chain_run['id']) > flt_id)

            # B-05: Multi-XLSX Merge + #mergeSrcCol (Nguon_tep)
            page.click('button[onclick*="showTab(\'files\'"]')
            page.wait_for("!document.getElementById('tab-files').classList.contains('hidden')", 'files tab visible')
            for fname in ('ban_hang_1.xlsx', 'ban_hang_2.xlsx'):
                page.click(f'#tab-files input.mergeChk[value="{files_map[fname]}"]')
            page.click('#mergeSrcCol')
            page.click('button[onclick="previewMerge()"]')
            page.wait_for(
                "document.getElementById('tokenBox').textContent.includes('(Merge)') && document.getElementById('previewBox').textContent.includes('Nguon_tep')",
                'merge preview with Nguon_tep',
            )
            page.click('#execBtn')
            merge_run = _wait_exec_complete(page, 'merge', 0)
            ok('B-05 Multi-XLSX Merge with #mergeSrcCol checked previews Nguon_tep & completes',
               int(merge_run['id']) > 0 and page.eval_js("document.getElementById('mergeSrcCol').checked === true"))

            # B-06: #batchActionSel + Batch XLSX for summary, clean, filter, lookup (+ ref invalidation check)
            batch_configs = [
                ('summary', {'key': 'Khu_vuc', 'value': 'Doanh_thu', 'agg': 'sum'}),
                ('clean', {'key': 'Ten'}),
                ('filter', {'key': 'Khu_vuc', 'value': 'HN'}),
                ('lookup', {'key': 'Ma', 'ref_key': 'Ma', 'ref_value': 'Nhom'}),
            ]
            batch_ok = {}
            for act, cfg in batch_configs:
                page.select_value('#srcSelect', files_map['ban_hang_1.xlsx'])
                if act == 'lookup':
                    page.select_value('#refSelect', files_map['danh_muc.csv'])
                else:
                    page.select_value('#refSelect', '')
                page.select_value('#pbAction', act)
                page.select_value('#pbKey', cfg['key'])
                if act == 'summary':
                    page.select_value('#pbValue', cfg['value'])
                    page.select_value('#pbAgg', cfg['agg'])
                elif act == 'filter':
                    page.fill('#pbFilterVal', cfg['value'])
                    page.select_value('#pbFilter2Col', '')
                    page.fill('#pbFilter2Val', '')
                    page.select_value('#pbSortBy', '')
                    page.fill('#pbLimit', '')
                elif act == 'lookup':
                    page.select_value('#pbRefKey', cfg['ref_key'])
                    page.select_value('#pbRefValue', cfg['ref_value'])

                # Re-ensure the 2 XLSX files are checked in files tab
                page.eval_js("document.querySelectorAll('#tab-files .mergeChk').forEach(el => { el.checked = false; }); updateSelectedFilesCount();")
                for fname in ('ban_hang_1.xlsx', 'ban_hang_2.xlsx'):
                    page.click(f'#tab-files input.mergeChk[value="{files_map[fname]}"]')
                page.select_value('#batchActionSel', act)
                page.click('button[onclick*="previewBatch(document.getElementById(\'batchActionSel\').value)"]')
                page.wait_for(
                    f"document.getElementById('tokenBox').textContent.includes('(Batch {act})')",
                    f'batch {act} preview token',
                )
                if act == 'lookup':
                    # Changing refSelect must invalidate stale batch lookup preview (regression guard)
                    page.select_value('#refSelect', '')
                    stale_cleared = page.eval_js("document.getElementById('tokenBox').textContent === ''")
                    assert stale_cleared, 'Batch lookup preview was not invalidated when refSelect changed'
                    page.select_value('#refSelect', files_map['danh_muc.csv'])
                    page.select_value('#pbRefKey', cfg['ref_key'])
                    page.select_value('#pbRefValue', cfg['ref_value'])
                    page.click('button[onclick*="previewBatch(document.getElementById(\'batchActionSel\').value)"]')
                    page.wait_for("document.getElementById('tokenBox').textContent.includes('(Batch lookup)')", 'batch lookup re-preview')
                page.click('#execBtn')
                brun = _wait_exec_complete(page, f'batch_{act}', 0)
                batch_ok[act] = brun.get('stats') or {}
            ok('B-06 #batchActionSel + Batch XLSX executes summary, clean, filter, lookup (2/2 OK each)',
               all(batch_ok[a].get('succeeded') == 2 and batch_ok[a].get('failed') == 0 for a in ('summary', 'clean', 'filter', 'lookup')),
               str(batch_ok))

            # B-07: Admin AI Settings UI (GET + POST save + key encryption badge + clear key)
            page.click('#adminTabBtn')
            page.wait_for("!document.getElementById('tab-admin').classList.contains('hidden')", 'admin tab visible')
            page.wait_for("document.getElementById('admBadgeGemini').textContent.trim().length > 0", 'admin AI settings loaded')
            page.select_value('#admAiProvider', 'smart_local')
            page.fill('#admOpenaiModel', 'gpt-4o-mini')
            page.click('#admVnDot')
            page.fill('#admKeyGemini', 'dummy-test-gemini-placeholder-9999')
            page.click('button[onclick="saveAdminAiSettings()"]')
            page.wait_for("document.getElementById('admAiMsg').textContent.includes('Đã lưu cấu hình AI')", 'admin AI saved')
            badge_after_save = page.eval_js("document.getElementById('admBadgeGemini').textContent.trim()")
            input_cleared = page.eval_js("document.getElementById('admKeyGemini').value === ''")
            page.click('button[onclick="clearAdminAiKey(\'gemini\')"]')
            page.wait_for("document.getElementById('admAiMsg').textContent.includes('Đã xóa khóa gemini')", 'admin key cleared')
            badge_after_clear = page.eval_js("document.getElementById('admBadgeGemini').textContent.trim()")
            ok('B-07 Admin AI Settings UI saves provider/key safely, clears input & deletes key',
               badge_after_save == 'Đã cấu hình' and input_cleared and badge_after_clear == 'Chưa có',
               f'save={badge_after_save} cleared={input_cleared} after_clear={badge_after_clear}')

            # B-08: Mobile viewport (390x844) reload & interactive check across key tabs
            page.set_viewport(390, 844, mobile=True, dpr=2.0)
            page.goto(url)
            page.wait_for("!document.getElementById('appCard').classList.contains('hidden')", 'mobile session restored')
            page.wait_for("Boolean(document.querySelector('button[data-run-promote]'))", 'mobile promote button visible')
            page.click('button[onclick*="showTab(\'files\'"]')
            page.wait_for("Boolean(document.getElementById('mergeSrcCol')) && Boolean(document.getElementById('batchActionSel'))", 'mobile files controls')
            page.click('#adminTabBtn')
            page.wait_for("document.getElementById('admAiProvider').value === 'smart_local'", 'mobile persisted admin AI provider')
            page.drain_events(0.25)
            ok('B-08 Mobile viewport (390x844) renders Runs/Files/Admin tabs & preserves persisted settings', True)

            # B-09: Zero console errors & zero uncaught exceptions across entire desktop + mobile E2E run
            ok('B-09 Zero console errors and zero uncaught JS exceptions across Desktop & Mobile',
               len(page.console_errors) == 0 and len(page.page_exceptions) == 0,
               f'console_errors={page.console_errors} page_exceptions={page.page_exceptions}')

            if probe_live:
                _probe_live_readonly(page, probe_live)
        finally:
            page.close()
            server.should_exit = True
            thread.join(timeout=5.0)
            local_server.ai_client.CONFIG_FILE = orig_cfg_file
            local_server.ai_client.dpapi_protect = orig_dpapi
            local_server.ai_client.dpapi_unprotect = orig_unprotect
            excel_app.WORK = orig_work
    finally:
        for _attempt in range(10):
            try:
                shutil.rmtree(tmp_root)
                break
            except OSError:
                time.sleep(0.2)
        else:
            shutil.rmtree(tmp_root, ignore_errors=True)

    print(f'\nAll {len(CHECKS)} real-browser UI checks passed.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Headless Chromium E2E UI test for Excel Local Lazy')
    parser.add_argument('--probe-live', default='', help='Optional live server URL for read-only desktop+mobile check')
    cli_args = parser.parse_args()
    run(probe_live=cli_args.probe_live)
