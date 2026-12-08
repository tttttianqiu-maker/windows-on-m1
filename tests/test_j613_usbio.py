"""`j613 usbio`: opt-in USB diagnostics, the ADT host-role DWC3 list, the Bluetooth probe.

Switch wiring (scripts/j613 -> firmware/usbio -> run_uefi.py -> m1n1 P_HV_USBIO 0xc29), the
mode bits shared with m1n1 (src/hv_usbio.h), the tunable blocks shared with
src/usb_guest_reset_seq.c, and the ADT tunable inventory. docs/J613-GLASS-R3-usbio.md.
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
sys.path.insert(0, str(ROOT))

from tools.j613 import usbio  # noqa: E402

needs_m1n1 = pytest.mark.skipif(not (SRC / "hv_usbio.h").exists(),
                                reason="m1n1_windows submodule not checked out")


def _entry(offset, mask, value, size=32):
    return ((size << 24) | offset).to_bytes(4, "little") + mask.to_bytes(4, "little") + \
        value.to_bytes(4, "little")


# --- switch ---------------------------------------------------------------------------

def test_parse():
    assert usbio.parse("") == usbio.Mode(usbio.DIAG, False)  # a bare `touch firmware/usbio`
    assert usbio.parse("diag\n") == usbio.Mode(usbio.DIAG, False)
    assert usbio.parse("diag gblhost bt") == usbio.Mode(usbio.DIAG | usbio.GBL_HOST, True)
    assert usbio.parse("bt,gblhost") == usbio.Mode(usbio.GBL_HOST, True)
    assert usbio.parse("bt") == usbio.Mode(0, True)
    assert not usbio.parse("off")
    with pytest.raises(ValueError):
        usbio.parse("diag reset")
    assert usbio.describe(usbio.parse("bt diag")) == "diag bt"
    assert usbio.describe(usbio.Mode()) == "off"


def test_mode_from_file_and_environment(tmp_path):
    assert not usbio.mode_from({}, tmp_path)  # default: off
    (tmp_path / "usbio").write_text("gblhost\n")
    assert usbio.mode_from({}, tmp_path) == usbio.Mode(usbio.GBL_HOST, False)
    assert usbio.mode_from({"J613_USBIO": "bt"}, tmp_path) == usbio.Mode(0, True)
    assert not usbio.mode_from({"J613_USBIO": "off"}, tmp_path)


# --- ADT inventory --------------------------------------------------------------------

def test_check_drd_matches_m1n1_rules():
    good = _entry(0x10, 0xff00, 0x1200) + _entry(0x5fc, 0xffffffff, 1)
    assert usbio.check_drd(good, 0x600) == [(0x10, 0xff00, 0x1200), (0x5fc, 0xffffffff, 1)]
    assert usbio.check_drd(good[:-1], 0x600) is None           # not whole entries
    assert usbio.check_drd(b"", 0x600) is None
    assert usbio.check_drd(_entry(0x600, 1, 1), 0x600) is None  # past the block
    assert usbio.check_drd(_entry(0x12, 1, 1), 0x600) is None   # unaligned
    assert usbio.check_drd(_entry(0x10, 1, 1, 16), 0x600) is None  # not 32-bit
    assert usbio.check_drd(_entry(0x7fc, 1, 1), 0x800) == [(0x7fc, 1, 1)]


def test_inventory():
    nodes = {
        "/arm-io/usb-drd1": {
            "tunable_DRD_USB31_GBL_DEFAULT": _entry(0x10, 0xff00, 0x1200),
            "tunable_DRD_USB31_DBG_DEFAULT": _entry(0x4, 1, 1) + _entry(0x7fc, 1, 1),
            "tunable_LINK_REGS_DEFAULT": b"\x01\x02\x03",
            "tunable_AUSBC": _entry(0, 1, 1),
            "reg": b"\0" * 16,
        },
        "/arm-io/atc-phy1": {"tunable_ATC0AXI2AF": b"\0" * 40},
    }
    rows = {(r.node, r.name): r for r in usbio.inventory(nodes)}
    gd = rows["/arm-io/usb-drd1", "tunable_DRD_USB31_GBL_DEFAULT"]
    assert (gd.entries, gd.max_offset) == (1, 0x10) and "usb tunables" in gd.note
    dbg = rows["/arm-io/usb-drd1", "tunable_DRD_USB31_DBG_DEFAULT"]
    assert (dbg.entries, dbg.max_offset) == (2, 0x7fc)
    assert "MALFORMED" in rows["/arm-io/usb-drd1", "tunable_LINK_REGS_DEFAULT"].note
    assert "ABSENT" in rows["/arm-io/usb-drd1", "tunable_DRD_USB31_GBL_HOST"].note
    assert "not used" in rows["/arm-io/usb-drd1", "tunable_AUSBC"].note
    assert "not used" in rows["/arm-io/atc-phy1", "tunable_ATC0AXI2AF"].note
    assert ("/arm-io/usb-drd1", "reg") not in rows
    lines = usbio.format_rows(usbio.inventory(nodes))
    assert any("GBL_DEFAULT: 12 bytes, entries 1, max offset 0x10" in line for line in lines)


class _Node:
    def __init__(self, path, props):
        self._path, self._properties, self._types = path, props, {}


class _Adt:
    def __init__(self, nodes):
        self.nodes = nodes

    def __getitem__(self, path):
        return self.nodes[path]


def test_props_from_adt_reads_raw_bytes_and_skips_missing_nodes():
    pytest.importorskip("construct")
    sys.path.insert(0, str(M1N1 / "proxyclient"))
    adt = _Adt({"/arm-io/usb-drd1": _Node("/arm-io/usb-drd1", {
        "tunable_DRD_USB31_GBL_HOST": _entry(0x10, 1, 1), "compatible": b"x"})})
    nodes = usbio.props_from_adt(adt)
    assert nodes == {"/arm-io/usb-drd1": {"tunable_DRD_USB31_GBL_HOST": _entry(0x10, 1, 1)}}


# --- m1n1 contract ----------------------------------------------------------------------

def _define(path, name):
    text = path.read_text()
    m = re.search(rf"#define\s+{name}\s+(?:BIT\((\d+)\)|(0x[0-9A-Fa-f]+|\d+))", text)
    assert m, f"{name} not found in {path}"
    return 1 << int(m.group(1)) if m.group(1) else int(m.group(2), 0)


@needs_m1n1
def test_proxy_opcode_and_bits_match_m1n1():
    proxy_h = (SRC / "proxy.h").read_text()
    m = re.search(r"P_HV_USBIO = (0x[0-9a-f]+),", proxy_h)
    assert m and int(m.group(1), 16) == 0xc29  # assigned to this work
    assert len(re.findall(r"= 0xc29\b", proxy_h)) == 1
    py_src = (M1N1 / "proxyclient" / "m1n1" / "proxy.py").read_text()
    assert "P_HV_USBIO = 0xc29\n" in py_src and "def hv_usbio(self, op, arg=0)" in py_src
    proxy_c = (SRC / "proxy.c").read_text()
    assert "case P_HV_USBIO:" in proxy_c
    h = SRC / "hv_usbio.h"
    assert _define(h, "HV_USBIO_DIAG") == usbio.DIAG
    assert _define(h, "HV_USBIO_GBL_HOST") == usbio.GBL_HOST
    assert _define(h, "HV_USBIO_OP_MODE") == usbio.OP_MODE
    assert _define(h, "HV_USBIO_OP_BT_PROBE") == usbio.OP_BT_PROBE
    mk = (M1N1 / "Makefile").read_text()
    assert "hv_usbio.o" in mk and "bt_pci_probe.o" in mk


@needs_m1n1
def test_tunable_blocks_match_m1n1():
    seq = (SRC / "usb_guest_reset_seq.c").read_text()
    found = {name: (int(base, 16), int(size, 16)) for name, base, size in
             re.findall(r'\{\s*"(tunable_\w+)",\s*(0x[0-9a-f]+),\s*(0x[0-9a-f]+)\s*\}', seq)}
    assert found == usbio.DRD_BLOCKS


def test_run_uefi_asks_m1n1_only_when_switched_on():
    src = (ROOT / "run_uefi.py").read_text()
    block = src[src.index("_usbio_mode = _usbio.mode_from"):]
    block = block[:block.index("\n\n")]
    assert "if _usbio_mode:" in block and "p.hv_usbio(_usbio.OP_MODE" in block
    assert "except Exception" in block
    bt = src[src.index("if _usbio_mode and _usbio_mode.bt:"):]
    bt = bt[:bt.index("\n\n")]
    assert "p.hv_usbio(_usbio.OP_BT_PROBE)" in bt and "except Exception" in bt
    # the probe runs after the Wi-Fi bring-up (the function sits behind its link)
    assert src.index("_wifi_call(0, _info, 30)") < src.index("_usbio.OP_BT_PROBE")


# --- scripts/j613 -------------------------------------------------------------------------

@pytest.fixture
def helper():
    tmp = Path(tempfile.mkdtemp())
    repo = tmp / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "j613", repo / "scripts" / "j613")
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    (bin_dir / "pgrep").write_text("#!/bin/sh\nexit 1\n")
    (bin_dir / "pgrep").chmod(0o755)
    env = dict(os.environ, HOME=str(tmp), PATH=f"{bin_dir}:{os.environ['PATH']}")

    def run(*args):
        return subprocess.run(["sh", str(repo / "scripts" / "j613"), *args], cwd=repo,
                              env=env, capture_output=True, text=True, timeout=30)
    run.repo = repo
    yield run
    shutil.rmtree(tmp, ignore_errors=True)


def test_j613_usbio_switch(helper):
    sw = helper.repo / "firmware" / "usbio"
    assert helper("usbio").stdout.strip() == "usbio: off"
    r = helper("usbio", "diag", "bt")
    assert r.returncode == 0 and "note: bt needs: j613 wifi probe" in r.stdout
    assert usbio.mode_from({}, sw.parent) == usbio.Mode(usbio.DIAG, True)
    assert helper("usbio").stdout.strip() == "usbio: diag bt"
    r = helper("usbio", "gblhost")
    assert "note: gblhost acts only with: j613 usb tunables" in r.stdout
    bad = helper("usbio", "diag", "reset")
    assert bad.returncode != 0 and sw.read_text().strip() == "gblhost"
    assert helper("usbio", "off").returncode == 0 and not sw.exists()
    assert "j613 usbio diag|gblhost|bt [...]|off" in helper("help").stdout
