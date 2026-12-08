"""`j613 sensors`: read-only SMC temperatures/power for Windows on the J613 (Glass round 3).

Switch wiring (scripts/j613 -> firmware/sensors -> run_uefi.py -> m1n1 P_HV_SENSORS 0xc2b),
the AVHD block at +0x200 (sensor_proto.h, below the cpufreq block at +0x280), SMC access
being read-only, and m1n1's host test (tests/sensor_proto_test.c). docs/J613-GLASS-R3-input.md.
"""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
M1N1 = ROOT / "m1n1_windows"
SRC = M1N1 / "src"

needs_m1n1 = pytest.mark.skipif(not (SRC / "sensor_proto.h").exists(),
                                reason="m1n1_windows submodule not checked out")


@needs_m1n1
def test_proxy_opcode_matches_m1n1():
    proxy_h = (SRC / "proxy.h").read_text()
    assert re.search(r"P_HV_SENSORS = 0xc2b,", proxy_h)
    assert len(re.findall(r"= 0xc2b\b", proxy_h)) == 1
    py_src = (M1N1 / "proxyclient" / "m1n1" / "proxy.py").read_text()
    assert "P_HV_SENSORS = 0xc2b\n" in py_src and "def hv_sensors_mode(self, mode)" in py_src
    proxy_c = (SRC / "proxy.c").read_text()
    assert "case P_HV_SENSORS:" in proxy_c
    assert "hv_sensors_set_mode(request->args[0])" in proxy_c


@needs_m1n1
def test_m1n1_wiring_and_block():
    assert "hv_sensors_poll();" in (SRC / "hv.c").read_text()
    assert "hv_sensors_reg(off - DCHID_SENS_BASE)" in (SRC / "hv_dchid.c").read_text()
    mk = (M1N1 / "Makefile").read_text()
    assert "hv_sensors.o" in mk and "sensor_proto.o" in mk
    h = (SRC / "sensor_proto.h").read_text()
    assert "#define DCHID_SENS_BASE  0x200" in h
    # T0 = 8 registers, 14 keys: 22 u32 = 0x58 bytes, inside 0x200..0x280
    assert "DCHID_SENS_NREGS = DCHID_SENS_T0 + 14" in h
    assert 0x200 + 4 * (8 + 14) <= 0x280


@needs_m1n1
def test_smc_access_is_read_only():
    src = (SRC / "hv_sensors.c").read_text()
    assert "smc_write" not in src and "smc_keep_open" not in src
    assert "smc_get_key_info(" in src and "smc_read_exact(" in src
    assert "smc_shutdown(smc);" in src


def test_run_uefi_asks_m1n1_only_when_switched_on():
    src = (ROOT / "run_uefi.py").read_text()
    block = src[src.index("# `j613 sensors on`"):]
    block = block[:block.index("\n\n")]
    assert 'firmware" / "sensors").exists()' in block and "p.hv_sensors_mode(1)" in block
    assert "except Exception" in block  # an old m1n1 without the opcode must not stop the run


def test_j613_sensors_switch(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "j613", repo / "scripts" / "j613")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "pgrep").write_text("#!/bin/sh\nexit 1\n")
    (bin_dir / "pgrep").chmod(0o755)
    env = dict(os.environ, HOME=str(tmp_path), PATH=f"{bin_dir}:{os.environ['PATH']}")

    def run(*args):
        return subprocess.run(["sh", str(repo / "scripts" / "j613"), *args], cwd=repo, env=env,
                              capture_output=True, text=True, timeout=30)

    sw = repo / "firmware" / "sensors"
    assert run("sensors").stdout.strip() == "sensors: off"
    r = run("sensors", "on")
    assert r.returncode == 0 and sw.exists()
    assert run("sensors").stdout.strip() == "sensors: on"
    assert run("sensors", "maybe").returncode != 0 and sw.exists()
    assert run("sensors", "off").returncode == 0 and not sw.exists()
    assert "j613 sensors on|off" in run("help").stdout


@pytest.mark.skipif(shutil.which(os.environ.get("CC", "cc")) is None, reason="no host C compiler")
@needs_m1n1
def test_m1n1_host_test_for_the_sensor_block():
    r = subprocess.run(["sh", str(M1N1 / "tests" / "run_host_tests.sh"), "sensor_proto_test"],
                       cwd=M1N1, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "sensor_proto_test: OK" in r.stdout
