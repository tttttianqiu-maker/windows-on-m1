"""`j613 display`: notch-safe screen, DCP report/probe (m1n1 P_HV_DISPLAY 0xc28).

Switch wiring (scripts/j613 -> firmware/display-* -> run_uefi.py -> tools/j613/display.py ->
m1n1 hv_display.c), the opcode contract between proxy.h and proxy.py, and the notch-safe
height the Python side and m1n1's display_facts.c agree on. docs/J613-GLASS-R3-display.md.
"""
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
M1N1 = ROOT / "m1n1_windows"
sys.path.insert(0, str(ROOT))

from tools.j613 import display  # noqa: E402

needs_m1n1 = pytest.mark.skipif(not (M1N1 / "src" / "hv_display.h").exists(),
                                reason="m1n1_windows submodule not checked out")


def test_notch_safe_height_matches_the_panel_facts():
    # J613: 2560x1664 panel, 64 rows under the notch (Aurora J613 DT) -> 2560x1600
    assert display.notch_safe_height(2560, 1664) == 1600
    assert display.notch_safe_height(2560, 1600) == 1600
    assert display.notch_safe_height(3024, 1964) == 1890
    assert display.notch_safe_height(0, 1664) == 1664
    assert display.notch_safe_height(100, 5) == 5


@needs_m1n1
def test_notch_safe_height_same_cases_as_the_m1n1_host_test():
    c = (M1N1 / "tests" / "display_facts_test.c").read_text()
    cases = re.findall(r"display_notch_safe_height\((\d+), (\d+)\) == (\d+)", c)
    assert len(cases) >= 4
    for w, h, want in cases:
        assert display.notch_safe_height(int(w), int(h)) == int(want)


def test_switches(tmp_path):
    assert display.switches({}, tmp_path) == (False, False)
    (tmp_path / "display-notch").touch()
    assert display.switches({}, tmp_path) == (True, False)
    (tmp_path / "display-probe").touch()
    assert display.switches({}, tmp_path) == (True, True)
    assert display.switches({"J613_DISPLAY_NOTCH": "0"}, tmp_path) == (False, True)
    assert display.switches({"J613_DISPLAY_PROBE": "off", "J613_DISPLAY_NOTCH": "1"},
                            tmp_path) == (True, False)


class FakeProxy:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def hv_display(self, op, arg1=0, arg2=0):
        self.calls.append((op, arg1, arg2))
        if self.fail:
            raise RuntimeError("unknown opcode")
        return {1: 0x1 | 0x4 | 0x100, 2: 0x30001, 3: 1}[op]


def test_run_report_only_by_default():
    p, lines = FakeProxy(), []
    r = display.run(p, False, False, 0x10050000000, 0x103c0000000, lines.append)
    assert p.calls == [(1, 0x10050000000, 0x103c0000000)]
    assert r == {"report": 0x105}
    assert "notch" in lines[0] and "iBoot interface" in lines[0]


def test_run_probe_and_notch_in_order():
    p, lines = FakeProxy(), []
    display.run(p, True, True, 1, 2, lines.append)
    assert [c[0] for c in p.calls] == [1, 2, 3]
    assert p.calls[2] == (3, display.PLACE_BELOW_NOTCH, 0)
    assert any("below the notch" in line for line in lines)


def test_run_tolerates_an_older_m1n1():
    lines = []
    display.run(FakeProxy(fail=True), True, True, 1, 2, lines.append)
    assert lines and lines[-1].startswith("WARNING")
    display.run(object(), True, True, 1, 2, lines.append)
    assert lines[-1].startswith("WARNING")


@needs_m1n1
def test_opcode_contract():
    proxy_h = (M1N1 / "src" / "proxy.h").read_text()
    proxy_py = (M1N1 / "proxyclient" / "m1n1" / "proxy.py").read_text()
    assert re.search(r"P_HV_DISPLAY = 0xc28\b", proxy_h)
    assert len(re.findall(r"= 0xc28\b", proxy_h)) == 1  # assigned to this feature
    assert re.search(r"P_HV_DISPLAY = 0xc28\b", proxy_py)
    assert "case P_HV_DISPLAY:" in (M1N1 / "src" / "proxy.c").read_text()
    hdr = (M1N1 / "src" / "hv_display.h").read_text()
    ops = dict(re.findall(r"#define HV_DISPLAY_OP_(\w+)\s+(\d+)", hdr))
    assert (int(ops["REPORT"]), int(ops["REGS"]), int(ops["PLACEMENT"])) == (
        display.OP_REPORT, display.OP_REGS, display.OP_PLACEMENT)
    bits = {int(b) for b in re.findall(r"#define HV_DISPLAY_F_\w+\s+BIT\((\d+)\)", hdr)}
    assert bits == set(display.FLAGS)


def test_run_uefi_wiring():
    src = (ROOT / "run_uefi.py").read_text()
    assert "from tools.j613 import display as _display" in src
    # the notch height is chosen before the framebuffer contract is built, and only
    # when --fb-height was not given
    assert src.index("_display.notch_safe_height") < src.index("fb = VirtualDisplayConfig(")
    assert "if _disp_notch and args.fb_height is None:" in src
    # the calls run before the mirror is configured
    assert src.index("_display.run(p,") < src.index("mirror = getattr(p, \"hv_fb_mirror_config\"")


def test_j613_switch(tmp_path):
    script = (ROOT / "scripts" / "j613").read_text()
    assert "    display) " in script
    assert "#: display notch on|off" in script
    # run the arm in a scratch copy of the repo layout
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "j613").write_text(script)

    def j613(*a):
        return subprocess.run(["sh", str(tmp_path / "scripts" / "j613"), *a], cwd=tmp_path,
                              capture_output=True, text=True)

    assert "display notch: off" in j613("display").stdout
    out = j613("display", "notch", "on").stdout
    assert (tmp_path / "firmware" / "display-notch").exists() and "screen on" in out
    j613("display", "probe")
    assert (tmp_path / "firmware" / "display-probe").exists()
    assert "display probe: on" in j613("display").stdout
    j613("display", "notch", "off")
    assert not (tmp_path / "firmware" / "display-notch").exists()
    assert j613("display", "notch", "maybe").returncode == 1
