"""scripts/j613-perf.sh (macOS on the Air) and its one-shot Windows job: the PIN serves the
same job files as this tree, the markers the reader parses are the ones the job writes, and
the read verdict follows the 21 GB/s no-floor figure."""
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[1]
SH = ROOT / "scripts/j613-perf.sh"
AUTO = ROOT / "tools/j613/autoinstall"


def test_pin_serves_these_job_files():
    text = SH.read_text()
    pin = re.findall(r"^PIN=(\S+)$", text, re.M)[0]
    if subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", pin + "^{commit}"],
                      capture_output=True).returncode:
        return  # shallow clone without the pinned commit
    files = re.findall(r"^fetch (j613-[a-z-]+\.(?:cmd|ps1))", text, re.M)
    assert sorted(files) == ["j613-perf-run.ps1", "j613-perf-snapshot.cmd"]
    for f in files:
        old = subprocess.run(["git", "-C", str(ROOT), "show", f"{pin}:tools/j613/autoinstall/{f}"],
                             capture_output=True, check=True).stdout
        assert old == (AUTO / f).read_bytes(), f"bump PIN in {SH.name}: {f} changed"


def test_job_is_ascii_read_only_and_writes_the_parsed_markers():
    cmd = (AUTO / "j613-perf-snapshot.cmd").read_text(encoding="ascii")
    ps1 = (AUTO / "j613-perf-run.ps1").read_text(encoding="ascii")
    assert "J613 perf snapshot" in cmd and "J613 perf run" in ps1  # the grep checks in the .sh
    assert "lib\\j613-perf-run.ps1" in cmd and "schtasks /create /tn J613PerfRun /sc once" in cmd
    assert "schtasks /delete /tn J613PerfRun /f" in ps1
    for marker in ("WINSAT-MEM-MBPS", "PS-COPY-MBPS"):
        assert marker in ps1
    assert "WINSAT-MEM-MBPS" in SH.read_text()
    for risky in ("bcdedit /set", "reg add", "shutdown", "pnputil", "Set-ItemProperty", "powercfg /set"):
        assert risky not in cmd + ps1, risky


def _read(tmp_path, body):
    j = tmp_path / "j613-jobs"
    j.mkdir(parents=True, exist_ok=True)
    if body is not None:
        (j / "perf-snapshot.txt").write_text(body.replace("\n", "\r\n"))
    return subprocess.run(["bash", str(SH), "--read"], env={"PATH": "/usr/bin:/bin",
                          "J613_WINSRC": str(tmp_path)}, capture_output=True, text=True)


def test_read_verdicts(tmp_path):
    low = _read(tmp_path, "==== J613 perf run\nWINSAT-MEM-MBPS 20500\n")
    assert low.returncode == 0 and "pmp on" in low.stdout
    high = _read(tmp_path, "WINSAT-MEM-MBPS 71000\n")
    assert "not the bottleneck" in high.stdout
    assert "no perf-snapshot.txt" in _read(tmp_path / "empty", None).stdout


def test_missing_winsrc_stops(tmp_path):
    res = subprocess.run(["bash", str(SH), "--read"], env={"PATH": "/usr/bin:/bin",
                         "J613_WINSRC": str(tmp_path / "nope")}, capture_output=True, text=True)
    assert res.returncode == 1 and "not mounted" in res.stderr
