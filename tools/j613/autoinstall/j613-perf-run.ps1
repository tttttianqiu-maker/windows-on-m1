# J613 performance snapshot (task J613PerfRun, scheduled once by j613-perf-snapshot.cmd).
# Read-only measurements into <WINSRC>\j613-jobs\perf-snapshot.txt, then the task removes
# itself. Staged by scripts/j613-perf.sh; read the result there with --read.
$ErrorActionPreference = 'Continue'
$J = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$O = Join-Path $J 'perf-snapshot.txt'
function Out([string]$s) { Add-Content -Path $O -Value $s -Encoding ascii }

Out ("==== J613 perf run " + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
Out ("uptime minutes: " + [int]((Get-Date) - (Get-CimInstance Win32_OperatingSystem).LastBootUpTime).TotalMinutes)
Out "---- processor"
Get-CimInstance Win32_Processor | ForEach-Object {
    Out ("{0}: {1} logical, current {2} MHz, max {3} MHz" -f $_.Name, $_.NumberOfLogicalProcessors, $_.CurrentClockSpeed, $_.MaxClockSpeed)
}
Out ("memory GiB: " + [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 1))

# One thread copying 256 MiB eight times: a floor, not a peak (winsat below is the number
# to compare with Aurora's 4-thread 21 GB/s).
try {
    $n = 256MB
    $a = New-Object byte[] $n; $b = New-Object byte[] $n
    [Array]::Copy($a, $b, $n)
    $sw = [Diagnostics.Stopwatch]::StartNew()
    for ($i = 0; $i -lt 8; $i++) { [Array]::Copy($a, $b, $n) }
    $sw.Stop()
    Out ("PS-COPY-MBPS {0}" -f [int](8 * $n / 1MB / $sw.Elapsed.TotalSeconds))
} catch { Out ("PS-COPY failed: " + $_) }

$w = Join-Path $env:SystemRoot 'System32\winsat.exe'
if (Test-Path $w) {
    foreach ($wa in @('mem', 'cpu -compression')) {
        Out ("---- winsat " + $wa)
        $r = & $w ($wa -split ' ') 2>&1 | Out-String
        Out $r
        $m = [regex]::Match($r, 'Memory Performance\s+([0-9.]+) MB/s')
        if ($m.Success) { Out ("WINSAT-MEM-MBPS " + [int][double]$m.Groups[1].Value) }
    }
} else {
    Out "winsat.exe not present"
}
Out ("==== done " + (Get-Date -Format 'HH:mm:ss'))
schtasks /delete /tn J613PerfRun /f | Out-Null
