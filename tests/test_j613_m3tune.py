"""`j613 m3`: opt-in T8122 CPU tuning, and the T8122 MCC / TZ carveout checks (glass r3 mcc).

Switch wiring (scripts/j613 -> firmware/m3-tune -> run_uefi.py -> m1n1 P_HV_M3_TUNE 0xc2c),
bit values shared with m1n1 (src/mcc_check.h), and m1n1's host test of the TZ carveout,
ADT count and live-log overlap helpers (tests/mcc_check_test.c). docs/J613-GLASS-R3-mcc.md.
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

from tools.j613 import m3tune  # noqa: E402

needs_m1n1 = pytest.mark.skipif(not (SRC / "mcc_check.h").exists(),
                                reason="m1n1_windows submodule not checked out")


def test_parse_and_mask_from(tmp_path):
    assert m3tune.parse("") == 0 and m3tune.parse("off") == 0
    assert m3tune.parse("dc-mva\n") == 1 << 2
    assert m3tune.parse("p-chickens, e-chickens") == 3
    with pytest.raises(ValueError):
        m3tune.parse("all")
    assert m3tune.mask_from({}, tmp_path) == 0
    (tmp_path / "m3-tune").write_text("siq\n")
    assert m3tune.mask_from({}, tmp_path) == 1 << 3
    assert m3tune.mask_from({"J613_M3_TUNE": "off"}, tmp_path) == 0
    assert m3tune.describe(0) == "off"
    assert m3tune.describe(0x14) == "dc-mva + cntrdir"
    assert sum(m3tune.BITS.values()) == m3tune.ALL


@needs_m1n1
def test_bits_match_m1n1():
    text = (SRC / "mcc_check.h").read_text()
    for name, bit in m3tune.BITS.items():
        macro = "M3_TUNE_" + name.upper().replace("-", "_")
        m = re.search(rf"#define\s+{macro}\s+BIT\((\d+)\)", text)
        assert m, macro
        assert 1 << int(m.group(1)) == bit, name
    names = re.findall(r'"([a-z0-9-]+)"', (SRC / "mcc_check.c").read_text())
    assert [n for n in names if n in m3tune.BITS] == list(m3tune.BITS)


@needs_m1n1
def test_opcode_wiring():
    assert re.search(r"P_HV_M3_TUNE\s*=\s*0xc2c", (SRC / "proxy.h").read_text())
    assert "P_HV_M3_TUNE = 0xc2c" in (M1N1 / "proxyclient/m1n1/proxy.py").read_text()
    assert "case P_HV_M3_TUNE:" in (SRC / "proxy.c").read_text()
    # every other proxy opcode keeps its own number
    ops = re.findall(r"(P_\w+)\s*=\s*(0x[0-9a-f]+)", (SRC / "proxy.h").read_text())
    values = [v for _, v in ops]
    assert len(values) == len(set(values))


def test_run_uefi_sends_mask_before_hv_init():
    src = (ROOT / "run_uefi.py").read_text()
    block = src[src.index("_m3_mask = _m3.mask_from"):]
    assert block.index("p.hv_m3_tune(_m3_mask)") < block.index("\nhv.init()")
    assert "if _m3_mask:" in block[:block.index("\nhv.init()")]
    assert "except Exception" in block[:block.index("\nhv.init()")]


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "scripts").mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "j613", r / "scripts" / "j613")
    return r


def _j613(repo, *args):
    env = dict(os.environ, HOME=str(repo.parent))
    return subprocess.run(["sh", str(repo / "scripts" / "j613"), *args], cwd=repo, env=env,
                          capture_output=True, text=True, timeout=30)


def test_j613_m3_switch(repo):
    sw = repo / "firmware" / "m3-tune"
    assert _j613(repo, "m3").stdout.strip() == "m3: off"
    for name in m3tune.BITS:
        r = _j613(repo, "m3", name)
        assert r.returncode == 0, r.stderr
        assert m3tune.mask_from({}, sw.parent) == m3tune.BITS[name]
    assert _j613(repo, "m3").stdout.strip() == "m3: acc-bp"
    bad = _j613(repo, "m3", "everything")
    assert bad.returncode != 0 and sw.read_text().strip() == "acc-bp"
    listed = _j613(repo, "m3", "list").stdout.split()
    assert all(n in listed for n in m3tune.BITS)
    assert _j613(repo, "m3", "off").returncode == 0 and not sw.exists()
    assert "j613 m3 <name>|off|list" in _j613(repo, "help").stdout


@pytest.mark.skipif(shutil.which(os.environ.get("CC", "cc")) is None, reason="no host C compiler")
@needs_m1n1
def test_m1n1_host_test_for_mcc_checks():
    r = subprocess.run(["sh", str(M1N1 / "tests" / "run_host_tests.sh"), "mcc_check_test"],
                       cwd=M1N1, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "mcc_check_test: OK" in r.stdout
