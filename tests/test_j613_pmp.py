"""`j613 pmp`: the opt-in T8122 PMP start (m1n1 src/hv_pmp.c, P_HV_PMP_MODE 0xc27).

Switch wiring (scripts/j613 -> firmware/pmp -> run_uefi.py -> m1n1), modes that agree between
host and m1n1, the default-off contract, and m1n1's host test of the parsing and checks
(m1n1_windows/tests/pmp_t8122_test.c). docs/J613-GLASS-R3-pmp.md.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
M1N1 = ROOT / "m1n1_windows"
SRC = M1N1 / "src"
DOC = ROOT / "docs" / "J613-GLASS-R3-pmp.md"
sys.path.insert(0, str(ROOT))

from tools.j613 import pmp  # noqa: E402

needs_m1n1 = pytest.mark.skipif(not (SRC / "hv_pmp.c").exists(),
                                reason="m1n1_windows submodule not checked out")


def _define(path, name):
    m = re.search(rf"#define\s+{name}\s+(0x[0-9A-Fa-f]+|\d+)[uUlL]*\b", path.read_text())
    assert m, f"{name} not found in {path}"
    return int(m.group(1), 0)


def test_mode_parsing():
    assert pmp.parse("probe\n") == pmp.PROBE
    assert pmp.parse("start") == pmp.START
    assert pmp.parse("on") == pmp.FLOOR
    assert pmp.parse("") == pmp.FLOOR  # a bare `touch firmware/pmp`
    assert pmp.parse("off") == pmp.OFF
    with pytest.raises(ValueError):
        pmp.parse("maybe")
    for mode in (pmp.OFF, pmp.PROBE, pmp.START, pmp.FLOOR):
        assert pmp.describe(mode)


def test_mode_from_file_and_environment(tmp_path):
    assert pmp.mode_from({}, tmp_path) == pmp.OFF  # default: off
    (tmp_path / "pmp").write_text("probe\n")
    assert pmp.mode_from({}, tmp_path) == pmp.PROBE
    assert pmp.mode_from({"J613_PMP": "on"}, tmp_path) == pmp.FLOOR
    assert pmp.mode_from({"J613_PMP": "0"}, tmp_path) == pmp.OFF


@needs_m1n1
def test_proxy_opcode_matches_m1n1():
    proxy_h = (SRC / "proxy.h").read_text()
    m = re.search(r"P_HV_PMP_MODE = (0x[0-9a-f]+),", proxy_h)
    assert m and int(m.group(1), 16) == 0xc27  # assigned to this feature
    assert len(re.findall(r"= 0xc27\b", proxy_h)) == 1
    py_src = (M1N1 / "proxyclient" / "m1n1" / "proxy.py").read_text()
    assert re.search(r"P_HV_PMP_MODE = 0xc27\n", py_src)
    assert "def hv_pmp_mode(self, mode)" in py_src
    proxy_c = (SRC / "proxy.c").read_text()
    assert "case P_HV_PMP_MODE:" in proxy_c
    assert "hv_pmp_set_mode(request->args[0])" in proxy_c
    h = SRC / "pmp_t8122.h"
    assert (_define(h, "PMP_MODE_OFF"), _define(h, "PMP_MODE_PROBE"), _define(h, "PMP_MODE_START"),
            _define(h, "PMP_MODE_FLOOR")) == (pmp.OFF, pmp.PROBE, pmp.START, pmp.FLOOR)


@needs_m1n1
def test_m1n1_wiring_and_default_off():
    hv = (SRC / "hv.c").read_text()
    assert "hv_pmp_poll();" in hv
    # the start runs in hv_start before the MTP and the guest
    assert hv.index("hv_pmp_start();") < hv.index("hv_mtp_init();")
    mk = (M1N1 / "Makefile").read_text()
    assert "hv_pmp.o" in mk and "pmp_t8122.o" in mk
    src = (SRC / "hv_pmp.c").read_text()
    # off unless the proxy set a mode; probe writes nothing
    assert "static u32 pmp_mode;" in src
    assert "if (!pmp_mode || pmp_state != PMP_IDLE)" in src
    start = src[src.index("void hv_pmp_start(void)"):]
    probe = start.index("PMP_MODE_PROBE")
    assert probe < start.index("set_floors()") < start.index("rtkit_boot_timeout(pmp_rtk, PMP_BOOT_US)")
    # the display power state floors (DCP CPU first) come before the requests and the boot
    assert start.index("set_floors()") < start.index("seed_requests()") < start.index(
        "patch_bootargs()")
    floors = src[src.index("static bool set_floors(void)"):]
    assert floors.index("PMP_PS_DISP_CPU") < floors.index("PMP_PS_DISP_SYS")
    tests = (M1N1 / "tests" / "run_host_tests.sh").read_text()
    assert "pmp_t8122_test" in tests and "-DPMP_T8122_HOST_TEST" in tests


def test_run_uefi_asks_m1n1_only_when_switched_on():
    src = (ROOT / "run_uefi.py").read_text()
    assert "_pmp.mode_from(os.environ" in src
    block = src[src.index("_pmp_mode = _pmp.mode_from"):]
    block = block[:block.index("\n\n")]
    assert "if _pmp_mode:" in block and "p.hv_pmp_mode(_pmp_mode)" in block
    assert "except Exception" in block  # an old m1n1 without the opcode must not stop the run
    assert src.index("p.hv_pmp_mode(") < src.index("\nhv.start()")


class _Helper:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        (self.repo / "scripts").mkdir(parents=True)
        shutil.copy2(ROOT / "scripts" / "j613", self.repo / "scripts" / "j613")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "pgrep").write_text("#!/bin/sh\nexit 1\n")
        (bin_dir / "pgrep").chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.tmp), PATH=f"{bin_dir}:{os.environ['PATH']}")

    def run(self, *args):
        return subprocess.run(["sh", str(self.repo / "scripts" / "j613"), *args], cwd=self.repo,
                              env=self.env, capture_output=True, text=True, timeout=30)


def test_j613_pmp_switch():
    h = _Helper()
    try:
        sw = h.repo / "firmware" / "pmp"
        assert h.run("pmp").stdout.strip() == "pmp: off"
        r = h.run("pmp", "probe")
        assert r.returncode == 0 and sw.read_text().strip() == "probe"
        assert pmp.mode_from({}, sw.parent) == pmp.PROBE
        assert h.run("pmp").stdout.strip() == "pmp: probe"
        assert h.run("pmp", "start").returncode == 0
        assert pmp.mode_from({}, sw.parent) == pmp.START
        r = h.run("pmp", "on")
        assert r.returncode == 0 and "one-way" in r.stdout
        assert pmp.mode_from({}, sw.parent) == pmp.FLOOR
        bad = h.run("pmp", "maybe")
        assert bad.returncode != 0 and sw.read_text().strip() == "on"
        assert h.run("pmp", "off").returncode == 0
        assert not sw.exists() and pmp.mode_from({}, sw.parent) == pmp.OFF
        assert "j613 pmp" in h.run("help").stdout
    finally:
        shutil.rmtree(h.tmp, ignore_errors=True)


def test_doc_names_the_switch_and_the_hardware_check():
    text = DOC.read_text()
    for needle in ("j613 pmp probe", "0xc27", "winsat mem", "DCP", "unverified", "pmp: READY"):
        assert needle in text, needle
