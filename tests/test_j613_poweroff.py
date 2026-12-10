"""`j613 poweroff`: opt-in real power-off for Windows Shut down on the J613.

Switch wiring scripts/j613 -> firmware/poweroff -> run_uefi.py -> m1n1 P_HV_POWEROFF_MODE
(src/hv_poweroff.c, host test tests/poweroff_proto_test.c in m1n1).
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
M1N1 = ROOT / "m1n1_windows"
sys.path.insert(0, str(ROOT))

from tools.j613 import poweroff  # noqa: E402

needs_m1n1 = pytest.mark.skipif(not (M1N1 / "src" / "hv_poweroff.c").exists(),
                                reason="m1n1_windows submodule not checked out")


def test_parse_words():
    assert poweroff.parse("on\n") == poweroff.ON
    assert poweroff.parse("") == poweroff.ON
    assert poweroff.parse("OFF") == poweroff.OFF
    with pytest.raises(ValueError):
        poweroff.parse("maybe")


def test_mode_from_env_wins(tmp_path):
    assert poweroff.mode_from({}, tmp_path) == poweroff.OFF
    (tmp_path / "poweroff").write_text("on\n")
    assert poweroff.mode_from({}, tmp_path) == poweroff.ON
    assert poweroff.mode_from({"J613_POWEROFF": "off"}, tmp_path) == poweroff.OFF


@needs_m1n1
def test_opcode_matches_proxy_and_is_unique():
    proxy_h = (M1N1 / "src" / "proxy.h").read_text()
    m = re.search(r"P_HV_POWEROFF_MODE = (0x[0-9a-f]+),", proxy_h)
    assert m and int(m.group(1), 16) == 0xc2e
    assert len(re.findall(r"= 0xc2e\b", proxy_h)) == 1
    py_src = (M1N1 / "proxyclient" / "m1n1" / "proxy.py").read_text()
    assert re.search(r"P_HV_POWEROFF_MODE = 0xc2e\n", py_src)
    assert "def hv_poweroff_mode(self, enable)" in py_src
    assert "case P_HV_POWEROFF_MODE:" in (M1N1 / "src" / "proxy.c").read_text()


def test_run_uefi_calls_m1n1_only_when_on():
    src = (ROOT / "run_uefi.py").read_text()
    block = src[src.index("_poweroff_mode = _poweroff.mode_from"):]
    block = block[:block.index("# `j613 kbdlight")]
    assert "if _poweroff_mode:" in block and "p.hv_poweroff_mode(_poweroff_mode)" in block


def test_j613_script_switch(tmp_path):
    work = tmp_path / "repo"
    (work / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "j613", work / "scripts" / "j613")
    run = lambda *a: subprocess.run(["sh", str(work / "scripts" / "j613"), *a],
                                    capture_output=True, text=True)
    r = run("poweroff", "on")
    assert r.returncode == 0 and (work / "firmware" / "poweroff").read_text().strip() == "on"
    assert poweroff.mode_from({}, work / "firmware") == poweroff.ON
    assert run("poweroff").stdout.strip() == "poweroff: on"
    assert run("poweroff", "off").returncode == 0 and not (work / "firmware" / "poweroff").exists()
    assert run("poweroff", "bogus").returncode == 1
    assert "j613 poweroff on|off" in run("help").stdout
