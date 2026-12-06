#Requires -Version 5.1
<#
    server.ps1 — script vận hành cục bộ cho Excel Local Lazy (local_server.py).

    Lệnh hỗ trợ:
      .\server.ps1 status                   Kiểm tra tiến trình, /api/health và DB.
      .\server.ps1 start [-Foreground]      Bật server (mặc định chạy nền + kiểm /api/health).
      .\server.ps1 stop                     Dừng tiến trình Python đang nghe cổng chỉ định.
      .\server.ps1 restart                  Dừng rồi bật lại server.
      .\server.ps1 backup                   Sao lưu online SQLite (an toàn với WAL) + PRAGMA quick_check.
      .\server.ps1 cleanup [-OlderThanDays 14] [-Apply]
                                            Quét tệp rác tmp/outputs không còn trong DB (mặc định chạy khô).

    Luôn khóa --data-dir về <repo>\server_data (trừ khi truyền -DataDir) và TEMP/TMP về <repo>\.work.
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet('status', 'start', 'stop', 'restart', 'backup', 'cleanup')]
    [string]$Action = 'status',
    [string]$HostAddr = '127.0.0.1',
    [int]$Port = 8787,
    [string]$DataDir = '',
    [switch]$Foreground,
    [int]$OlderThanDays = 14,
    [switch]$Apply
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) } catch {}
$root = $PSScriptRoot
if (-not $root) { $root = Split-Path -Parent $MyInvocation.MyCommand.Path }
if (-not $DataDir) { $DataDir = Join-Path $root 'server_data' }
$workDir = Join-Path $root '.work'
New-Item -ItemType Directory -Force -Path $workDir | Out-Null
$serverScript = Join-Path $root 'local_server.py'
$healthUrl = "http://${HostAddr}:${Port}/api/health"

function Get-PythonPath {
    foreach ($name in @('python', 'py')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    throw 'Không tìm thấy python trên PATH.'
}

function Get-ListenerProcess {
    # Some Windows builds report State=0/blank on loopback listeners; RemotePort=0 reliably identifies a listening socket.
    $conns = @(Get-NetTCPConnection -LocalPort $Port -ErrorAction SilentlyContinue |
        Where-Object { $_.State -eq 'Listen' -or ($_.RemotePort -eq 0 -and $_.OwningProcess -gt 0) })
    foreach ($pidVal in ($conns | Select-Object -ExpandProperty OwningProcess -Unique)) {
        $proc = Get-Process -Id $pidVal -ErrorAction SilentlyContinue
        if ($proc) { return $proc }
    }
    return $null
}

function Get-Health {
    try {
        return Invoke-RestMethod -Uri $healthUrl -TimeoutSec 3
    } catch {
        return $null
    }
}

function Show-Status {
    $proc = Get-ListenerProcess
    $health = Get-Health
    $dbPath = Join-Path $DataDir 'excel_server.db'
    Write-Host "DataDir : $DataDir"
    Write-Host "Endpoint: http://${HostAddr}:${Port}"
    if ($proc) {
        Write-Host ("Process : RUNNING (PID {0}, {1})" -f $proc.Id, $proc.ProcessName)
    } else {
        Write-Host "Process : STOPPED"
    }
    if ($health) {
        Write-Host ("Health  : " + ($health | ConvertTo-Json -Compress))
    } else {
        Write-Host "Health  : UNREACHABLE"
    }
    if (Test-Path -LiteralPath $dbPath) {
        $sizeKb = [math]::Round((Get-Item -LiteralPath $dbPath).Length / 1KB, 1)
        Write-Host "SQLite  : $dbPath (${sizeKb} KB)"
    } else {
        Write-Host "SQLite  : chưa khởi tạo ($dbPath)"
    }
}

function Stop-Server {
    $proc = Get-ListenerProcess
    if (-not $proc) {
        Write-Host "Server trên cổng $Port chưa chạy."
        return
    }
    if ($proc.ProcessName -notmatch '^(python|py)') {
        throw "Cổng $Port đang bị chiếm bởi tiến trình khác ($($proc.ProcessName), PID $($proc.Id)); từ chối tự dừng."
    }
    Stop-Process -Id $proc.Id -Force
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 150
        if (-not (Get-ListenerProcess)) { break }
    }
    Write-Host "Đã dừng server (PID $($proc.Id), cổng $Port)."
}

function Start-Server {
    $existing = Get-ListenerProcess
    if ($existing) {
        $h = Get-Health
        Write-Host "Server đã đang chạy trên cổng $Port (PID $($existing.Id))."
        if ($h) { Write-Host ("Health: " + ($h | ConvertTo-Json -Compress)) }
        return
    }
    $py = Get-PythonPath
    $env:TEMP = $workDir
    $env:TMP = $workDir
    $argsList = @('-X', 'utf8', $serverScript, '--host', $HostAddr, '--port', "$Port", '--data-dir', $DataDir)
    if ($Foreground) {
        Write-Host "Đang chạy server trực tiếp tại http://${HostAddr}:${Port} (DataDir: $DataDir)..."
        & $py @argsList
        exit $LASTEXITCODE
    }
    $logOut = Join-Path $workDir "server-$Port.out.log"
    $logErr = Join-Path $workDir "server-$Port.err.log"
    # Spawn via Python with close_fds=True + DETACHED_PROCESS so child never inherits parent stdout/stderr pipes.
    $spawnCode = @'
import os, subprocess, sys
py, script, host, port, data_dir, log_out, log_err, work_dir = sys.argv[1:9]
env = os.environ.copy()
env['TEMP'] = work_dir
env['TMP'] = work_dir
flags = getattr(subprocess, 'DETACHED_PROCESS', 0x00000008) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x00000200)
with open(log_out, 'wb') as out_f, open(log_err, 'wb') as err_f:
    p = subprocess.Popen(
        [py, '-X', 'utf8', script, '--host', host, '--port', port, '--data-dir', data_dir],
        stdin=subprocess.DEVNULL, stdout=out_f, stderr=err_f,
        close_fds=True, creationflags=flags, env=env, cwd=os.path.dirname(script),
    )
print(p.pid)
'@
    $spawnPidText = ($spawnCode | & $py -X utf8 - $py $serverScript $HostAddr "$Port" $DataDir $logOut $logErr $workDir | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not ($spawnPidText -match '^\d+$')) {
        throw "Không khởi chạy được tiến trình server nền: $spawnPidText"
    }
    $spawnPid = [int]$spawnPidText
    $health = $null
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 250
        $alive = Get-Process -Id $spawnPid -ErrorAction SilentlyContinue
        if (-not $alive) {
            $errText = if (Test-Path -LiteralPath $logErr) { (Get-Content -LiteralPath $logErr -Tail 20) -join "`n" } else { '' }
            throw "Server thoát sớm (PID $spawnPid). Log: $logErr`n$errText"
        }
        $health = Get-Health
        if ($health) { break }
    }
    if (-not $health) {
        throw "Server đã khởi chạy (PID $spawnPid) nhưng $healthUrl không phản hồi sau 10 giây. Xem: $logErr"
    }
    Write-Host ("Server đã sẵn sàng (PID {0}) tại http://{1}:{2} :: {3}" -f $spawnPid, $HostAddr, $Port, ($health | ConvertTo-Json -Compress))
}

function Invoke-Backup {
    $dbPath = Join-Path $DataDir 'excel_server.db'
    if (-not (Test-Path -LiteralPath $dbPath)) {
        throw "Không tìm thấy DB để sao lưu: $dbPath"
    }
    $backupDir = Join-Path $DataDir 'backups'
    New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
    $stamp = (Get-Date).ToString('yyyyMMdd-HHmmss')
    $dstPath = Join-Path $backupDir "excel_server_$stamp.db"
    $py = Get-PythonPath
    $code = @'
import sqlite3, sys
src_path, dst_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(src_path, timeout=30.0)
dst = sqlite3.connect(dst_path)
try:
    src.backup(dst)
    chk = dst.execute('PRAGMA quick_check').fetchone()[0]
    if chk != 'ok':
        raise RuntimeError(f'PRAGMA quick_check failed: {chk}')
    print(f'OK: {dst_path} (quick_check={chk})')
finally:
    dst.close()
    src.close()
'@
    $code | & $py -X utf8 - $dbPath $dstPath
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

function Invoke-Cleanup {
    $py = Get-PythonPath
    $applyFlag = if ($Apply) { '1' } else { '0' }
    $code = @'
import os, shutil, sqlite3, sys, time
from pathlib import Path

data_dir = Path(sys.argv[1]).resolve()
days = max(0, int(sys.argv[2]))
apply = sys.argv[3] == '1'
cutoff = time.time() - days * 86400
db_path = data_dir / 'excel_server.db'

referenced = set()
if db_path.is_file():
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        for (p,) in conn.execute("SELECT output_path FROM run_history WHERE output_path IS NOT NULL AND output_path != ''"):
            rp = Path(p).resolve()
            referenced.add(rp)
            if rp.is_dir():
                referenced.add(rp.parent / (rp.name + '.json'))
            else:
                referenced.add(rp.with_suffix('.json'))
        for (p,) in conn.execute("SELECT stored_path FROM uploaded_files WHERE stored_path IS NOT NULL AND stored_path != ''"):
            referenced.add(Path(p).resolve())
    finally:
        conn.close()

candidates = []
tmp_dir = data_dir / 'tmp'
if tmp_dir.is_dir():
    for entry in sorted(tmp_dir.iterdir()):
        if entry.stat().st_mtime <= cutoff:
            candidates.append(entry.resolve())

out_root = data_dir / 'outputs'
if out_root.is_dir():
    for user_dir in sorted(out_root.iterdir()):
        if not user_dir.is_dir():
            continue
        for entry in sorted(user_dir.iterdir()):
            rp = entry.resolve()
            if rp in referenced:
                continue
            if entry.stat().st_mtime <= cutoff:
                candidates.append(rp)

mode = 'APPLY' if apply else 'DRY-RUN'
print(f'[{mode}] DataDir={data_dir} older_than_days={days} candidates={len(candidates)}')
for item in candidates:
    print(' -', item)
    if apply:
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
        else:
            item.unlink(missing_ok=True)
'@
    $code | & $py -X utf8 - $DataDir "$OlderThanDays" $applyFlag
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

switch ($Action) {
    'status'  { Show-Status }
    'start'   { Start-Server }
    'stop'    { Stop-Server }
    'restart' { Stop-Server; Start-Server }
    'backup'  { Invoke-Backup }
    'cleanup' { Invoke-Cleanup }
}
