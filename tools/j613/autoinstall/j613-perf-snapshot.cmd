@echo off
rem J613 performance snapshot, staged by scripts/j613-perf.sh. Runs ONCE at boot as SYSTEM
rem from the j613-jobs mailbox (j613-jobs.cmd). Read-only: it changes no setting.
rem It schedules lib\j613-perf-run.ps1 once, 4 minutes later (after sign-in settles, so
rem boot work does not skew the numbers); that writes <WINSRC>\j613-jobs\perf-snapshot.txt
rem (CPU clocks as Windows sees them, winsat mem / cpu, a PowerShell copy benchmark) and
rem deletes its own task. Question it answers: is Windows' memory bandwidth near the
rem ~21 GB/s Aurora measured on J613 without the PMP memory floor (docs/J613-GLASS-2026-12-07.md)?
setlocal
set J=%~dp0
set J=%J:~0,-1%
set O=%J%\perf-snapshot.txt
echo ==== J613 perf snapshot scheduled %date% %time% > "%O%"
if not exist "%J%\lib\j613-perf-run.ps1" (
  echo ERROR: %J%\lib\j613-perf-run.ps1 missing >> "%O%"
  exit /b 0
)
set T=
for /f %%t in ('powershell -NoProfile -Command "(Get-Date).AddMinutes(4).ToString('HH:mm')"') do set T=%%t
if not defined T (
  echo ERROR: no start time from PowerShell >> "%O%"
  exit /b 0
)
schtasks /create /tn J613PerfRun /sc once /st %T% /ru SYSTEM /rl HIGHEST /f /tr "powershell -NoProfile -ExecutionPolicy Bypass -File %J%\lib\j613-perf-run.ps1" >> "%O%" 2>&1
echo task J613PerfRun at %T% >> "%O%"
exit /b 0
