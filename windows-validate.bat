@echo off
chcp 65001 >nul
rem R3 Windows validation for the Rust sidecar (branch rust-migration).
rem Run from anywhere: the script moves to its own folder (repo root),
rem captures the FULL run into windows-validation.log (CTO evidence rule:
rem keep the whole log, not just the final PASS line).
cd /d %~dp0
if "%~1"=="__run" goto main
call "%~f0" __run > windows-validation.log 2>&1
set RC=%ERRORLEVEL%
type windows-validation.log
echo EXIT CODE: %RC% >> windows-validation.log
echo.
echo Log day du da luu tai windows-validation.log (exit code %RC%) - giu file nay lam bang chung.
pause
exit /b %RC%

:main
setlocal enabledelayedexpansion
set FAIL=0
echo === Environment ===
git rev-parse HEAD
cargo --version
rustc --version
python --version
echo.

echo === [1/17] cargo build --release ===
pushd rust-core
cargo build --release
if errorlevel 1 set FAIL=1
echo === [2/17] cargo test --release ===
cargo test --release
if errorlevel 1 set FAIL=1
popd

echo === [3/17] R0 verify equivalence (62 checks) ===
python -X utf8 rust-core\equivalence.py
if errorlevel 1 set FAIL=1

echo === [4/17] R2 plan equivalence (3072 checks) ===
python -X utf8 rust-core\plan_equivalence.py
if errorlevel 1 set FAIL=1

echo === [5/17] R1 integration: test_rust_engine.py ===
python -X utf8 test_rust_engine.py
if errorlevel 1 set FAIL=1

echo === [6/17] R2 integration: test_plan_engine.py ===
python -X utf8 test_plan_engine.py
if errorlevel 1 set FAIL=1

echo === [7/17] Python batch verify regression: test_batch_verify.py ===
python -X utf8 test_batch_verify.py
if errorlevel 1 set FAIL=1

echo === [8/17] R4.1 CRLF delimiter regression: test_csv_delimiter.py ===
python -X utf8 test_csv_delimiter.py
if errorlevel 1 set FAIL=1

echo === [9/17] Differential fuzz Python vs Rust: qa\diff_fuzz.py ===
python -X utf8 qa\diff_fuzz.py --cases 300 --seed 20261127
if errorlevel 1 set FAIL=1

echo === [10/17] F1 dialect propagation: test_dialect_propagation.py ===
python -X utf8 test_dialect_propagation.py
if errorlevel 1 set FAIL=1

echo === [11/17] R4.3 failure injection + recovery: test_sidecar_recovery.py ===
python -X utf8 test_sidecar_recovery.py
if errorlevel 1 set FAIL=1

echo === [12/17] P1-a token recheck: test_token_recheck.py ===
python -X utf8 test_token_recheck.py
if errorlevel 1 set FAIL=1

echo === [13/17] P1-b verify cache: test_verify_cache.py ===
python -X utf8 test_verify_cache.py
if errorlevel 1 set FAIL=1

echo === [14/17] E2E-FUZZ R1 chain invariants: qa\e2e_fuzz.py ===
python -X utf8 qa\e2e_fuzz.py --cases 24 --seed 20261127
if errorlevel 1 set FAIL=1

echo === [15/17] Workstream B Windows checks W-B01/W-B02/W-B03: qa\windows_wb_checks.py ===
python -X utf8 qa\windows_wb_checks.py
if errorlevel 1 set FAIL=1

echo === [16/17] Full Python suite (all test_*.py) ===
set SUITE_FAIL=0
for %%f in (test_*.py) do (
  echo --- %%f
  python -X utf8 %%f
  if errorlevel 1 ( echo SUITE FAIL: %%f & set SUITE_FAIL=1 )
)
if "%SUITE_FAIL%"=="1" set FAIL=1

echo === [17/17] INTEL evidence: intel_report + weird battery + ext3 ===
python -X utf8 qa\intel_report.py
python -X utf8 test_weird_prompts.py
if errorlevel 1 set FAIL=1
python -X utf8 qa\intel_eval_ext3.py

echo.
if "%FAIL%"=="0" (
  echo WINDOWS VALIDATION: ALL PASS
) else (
  echo WINDOWS VALIDATION: SOME STEPS FAILED - keep the full log and report before fixing.
)
endlocal & exit /b %FAIL%
