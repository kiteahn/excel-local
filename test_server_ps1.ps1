#Requires -Version 5.1
<#
    test_server_ps1.ps1 — kiểm thử tự động cho server.ps1 (status/start/backup/cleanup/stop)
    trên cổng loopback trống và thư mục DataDir tạm trong .work/ (không chạm 8787 hay server_data/).
#>
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) } catch {}
$root = $PSScriptRoot
if (-not $root) { $root = Split-Path -Parent $MyInvocation.MyCommand.Path }
$workDir = Join-Path $root '.work'
New-Item -ItemType Directory -Force -Path $workDir | Out-Null
$serverPs1 = Join-Path $root 'server.ps1'

$listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
$listener.Start()
$port = ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port
$listener.Stop()

$td = Join-Path $workDir ('srv-ps1-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $td | Out-Null
$passed = 0

function Assert-Check([string]$name, [bool]$cond) {
    if (-not $cond) { throw "FAIL: $name" }
    $script:passed++
    Write-Host "  [PASS] $name"
}

try {
    # 1. status before start
    $st0 = (& powershell -NoProfile -ExecutionPolicy Bypass -File $serverPs1 status -Port $port -DataDir $td | Out-String)
    Assert-Check 'PS-01 status reports STOPPED & UNREACHABLE on idle port' ($LASTEXITCODE -eq 0 -and $st0 -match 'Process\s*:\s*STOPPED' -and $st0 -match 'Health\s*:\s*UNREACHABLE')

    # 2. start background server & verify status + health
    $startOut = (& powershell -NoProfile -ExecutionPolicy Bypass -File $serverPs1 start -Port $port -DataDir $td | Out-String)
    Assert-Check 'PS-02 start boots server and reports healthy JSON' ($LASTEXITCODE -eq 0 -and $startOut -match '"status":"ok"')
    $st1 = (& powershell -NoProfile -ExecutionPolicy Bypass -File $serverPs1 status -Port $port -DataDir $td | Out-String)
    Assert-Check 'PS-03 status reports RUNNING PID & healthy /api/health' ($LASTEXITCODE -eq 0 -and $st1 -match 'Process\s*:\s*RUNNING \(PID \d+' -and $st1 -match '"status":"ok"')

    # 3. Seed referenced + unreferenced stale artifacts and verify backup + cleanup
    @'
import os, sqlite3, sys, time
from pathlib import Path

td = Path(sys.argv[1])
out_u = td / 'outputs' / '1'
up_u = td / 'uploads' / '1'
out_u.mkdir(parents=True, exist_ok=True)
up_u.mkdir(parents=True, exist_ok=True)
kept_csv = out_u / 'kept.csv'
kept_json = out_u / 'kept.json'
kept_up = up_u / 'src.csv'
orphan_csv = out_u / 'orphan.csv'
tmp_stale = td / 'tmp' / 'stale.tmp'
for p, txt in ((kept_csv, 'a,b\n1,2\n'), (kept_json, '{}'), (kept_up, 'a\n1\n'), (orphan_csv, 'old'), (tmp_stale, 'junk')):
    p.write_text(txt, encoding='utf-8')
old_t = time.time() - 30 * 86400
for p in (kept_csv, kept_json, kept_up, orphan_csv, tmp_stale):
    os.utime(p, (old_t, old_t))
conn = sqlite3.connect(str(td / 'excel_server.db'), timeout=30.0)
conn.execute(
    "INSERT INTO run_history(user_id, action, prompt_masked, plan_json, stats_json, approval_token, status, output_path, error, created_at) "
    "VALUES (1, 'verify', '', '{}', '{}', 'tok1', 'completed', ?, '', '2026-01-01')",
    (str(kept_csv),)
)
conn.execute(
    "INSERT INTO uploaded_files(user_id, orig_name, stored_path, sha256, sheets_json, headers_json, row_count, header_row, created_at) "
    "VALUES (1, 'src.csv', ?, 'h1', '[\"CSV\"]', '[\"a\"]', 1, 1, '2026-01-01')",
    (str(kept_up),)
)
conn.commit()
conn.close()
'@ | python -X utf8 - $td
    if ($LASTEXITCODE -ne 0) { throw "Seed DB failed (exit $LASTEXITCODE)" }

    $bakOut = (& powershell -NoProfile -ExecutionPolicy Bypass -File $serverPs1 backup -DataDir $td | Out-String)
    $baks = @(Get-ChildItem -LiteralPath (Join-Path $td 'backups') -Filter 'excel_server_*.db' -ErrorAction SilentlyContinue)
    Assert-Check 'PS-04 online backup creates verified SQLite copy (quick_check=ok)' ($LASTEXITCODE -eq 0 -and $bakOut -match 'quick_check=ok' -and $baks.Count -eq 1)

    $dryOut = (& powershell -NoProfile -ExecutionPolicy Bypass -File $serverPs1 cleanup -DataDir $td -OlderThanDays 7 | Out-String)
    Assert-Check 'PS-05 cleanup dry-run reports 2 stale candidates without deleting' (
        $LASTEXITCODE -eq 0 -and $dryOut -match '\[DRY-RUN\].*candidates=2' -and
        (Test-Path (Join-Path $td 'outputs\1\orphan.csv')) -and (Test-Path (Join-Path $td 'tmp\stale.tmp'))
    )

    $applyOut = (& powershell -NoProfile -ExecutionPolicy Bypass -File $serverPs1 cleanup -DataDir $td -OlderThanDays 7 -Apply | Out-String)
    Assert-Check 'PS-06 cleanup -Apply deletes orphans only and keeps DB-referenced CSV/JSON/upload' (
        $LASTEXITCODE -eq 0 -and $applyOut -match '\[APPLY\].*candidates=2' -and
        (Test-Path (Join-Path $td 'outputs\1\kept.csv')) -and
        (Test-Path (Join-Path $td 'outputs\1\kept.json')) -and
        (Test-Path (Join-Path $td 'uploads\1\src.csv')) -and
        (-not (Test-Path (Join-Path $td 'outputs\1\orphan.csv'))) -and
        (-not (Test-Path (Join-Path $td 'tmp\stale.tmp')))
    )

    # 4. stop background server and verify STOPPED
    $stopOut = (& powershell -NoProfile -ExecutionPolicy Bypass -File $serverPs1 stop -Port $port -DataDir $td | Out-String)
    $st2 = (& powershell -NoProfile -ExecutionPolicy Bypass -File $serverPs1 status -Port $port -DataDir $td | Out-String)
    Assert-Check 'PS-07 stop terminates ephemeral server cleanly' ($LASTEXITCODE -eq 0 -and $stopOut -match 'PID \d+' -and $st2 -match 'Process\s*:\s*STOPPED' -and $st2 -match 'Health\s*:\s*UNREACHABLE')

    Write-Host ("All {0} server.ps1 checks passed." -f $passed)
} finally {
    try { & powershell -NoProfile -ExecutionPolicy Bypass -File $serverPs1 stop -Port $port -DataDir $td | Out-Null } catch {}
    Remove-Item -LiteralPath $td -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $workDir "server-$port.out.log") -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $workDir "server-$port.err.log") -Force -ErrorAction SilentlyContinue
}
