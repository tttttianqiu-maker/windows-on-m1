"""`j613 gpu probe`: the read-only J613 GPU identity report (round 4, docs/J613-R4-gpu.md).

Switch wiring (scripts/j613 -> firmware/gpu-probe -> run_uefi.py -> m1n1 P_HV_GPU 0xc2d), the
flag table shared by m1n1 (src/gpu_facts.h) and tools/j613/gpu.py, that hv_gpu.c stays
read-only, and m1n1's host test (tests/gpu_facts_test.c).
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
M1N1 = ROOT / "m1n1_windows"
SRC = M1N1 / "src"

sys.path.insert(0, str(ROOT))
from tools.j613 import gpu  # noqa: E402

needs_m1n1 = pytest.mark.skipif(not (SRC / "hv_gpu.c").exists(),
                                reason="m1n1_windows submodule not checked out")


@needs_m1n1
def test_proxy_opcode_matches_m1n1():
    proxy_h = (SRC / "proxy.h").read_text()
    assert re.search(r"P_HV_GPU = 0xc2d,", proxy_h)
    assert len(re.findall(r"= 0xc2d\b", proxy_h)) == 1
    py_src = (M1N1 / "proxyclient" / "m1n1" / "proxy.py").read_text()
    assert "P_HV_GPU = 0xc2d\n" in py_src and "def hv_gpu(self, op, arg1=0, arg2=0)" in py_src
    proxy_c = (SRC / "proxy.c").read_text()
    assert "case P_HV_GPU:" in proxy_c and '#include "hv_gpu.h"' in proxy_c
    assert "hv_gpu_call(request->args[0], request->args[1], request->args[2])" in proxy_c
    mk = (M1N1 / "Makefile").read_text()
    assert "hv_gpu.o" in mk and "gpu_facts.o" in mk


@needs_m1n1
def test_flag_table_matches_m1n1():
    h = (SRC / "gpu_facts.h").read_text()
    bits = {int(b): name for name, b in re.findall(r"#define (HV_GPU_F_\w+)\s+\(1u << (\d+)\)", h)}
    assert bits and set(bits) == set(gpu.FLAGS)
    assert bits[8] == "HV_GPU_F_POWER_ON" and bits[10] == "HV_GPU_F_FW_IN_GUEST"
    assert gpu.describe(0).startswith("none")
    assert gpu.describe(1 | 1 << 8) == "report ran, GPU POWERED"


@needs_m1n1
def test_report_is_read_only():
    src = (SRC / "hv_gpu.c").read_text()
    code = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    for forbidden in ("write32", "write64", "write8", "set32", "clear32", "mask32",
                      "pmgr_adt_power_enable", "pmgr_adt_power_disable", "pmgr_reset",
                      "pmgr_power_on", "adt_setprop", "mmu_add_mapping", "hv_map"):
        assert forbidden not in code, forbidden
    assert "pmgr_adt_power_is_on(" in code
    # every DRAM read goes through the carveout/DRAM check and the exception guard
    assert code.count("gpu_range_readable(") == 2 and code.count("guarded_read_words(") == 3
    assert "GUARD_MARK | GUARD_SILENT" in code and "if (!npairs)" in code


def test_run_uefi_asks_m1n1_only_when_switched_on():
    src = (ROOT / "run_uefi.py").read_text()
    block = src[src.index("# `j613 gpu probe on`"):]
    block = block[:block.index("\n# `j613 pmp")]
    assert "_gpu.enabled(os.environ" in block
    assert "p.hv_gpu(_gpu.OP_REPORT, hv.phys_base, mem_top)" in block
    assert "except Exception" in block  # an old m1n1 without the opcode must not stop the run
    assert src.index("hv.load_raw(") < src.index("# `j613 gpu probe on`") < src.index("\nhv.start()")


def test_switch_reader(tmp_path):
    assert not gpu.enabled({}, tmp_path)
    (tmp_path / "gpu-probe").touch()
    assert gpu.enabled({}, tmp_path)
    assert not gpu.enabled({"J613_GPU_PROBE": "0"}, tmp_path)
    assert gpu.enabled({"J613_GPU_PROBE": "1"}, tmp_path / "nowhere")


def test_j613_gpu_switch(tmp_path):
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

    sw = repo / "firmware" / "gpu-probe"
    assert run("gpu").stdout.strip() == "gpu probe: off"
    assert run("gpu", "probe", "on").returncode == 0 and sw.exists()
    assert run("gpu").stdout.strip() == "gpu probe: on"
    assert run("gpu", "probe", "maybe").returncode != 0 and sw.exists()
    assert run("gpu", "probe", "off").returncode == 0 and not sw.exists()
    (repo / "hv.log").write_text("x\ngpu: sgx compatible gpu,t8122\ndisplay: y\n")
    assert run("gpu", "log").stdout.strip() == "gpu: sgx compatible gpu,t8122"
    assert "j613 gpu probe on|off" in run("help").stdout


@pytest.mark.skipif(shutil.which(os.environ.get("CC", "cc")) is None, reason="no host C compiler")
@needs_m1n1
def test_m1n1_host_test_for_the_gpu_facts():
    r = subprocess.run(["sh", str(M1N1 / "tests" / "run_host_tests.sh"), "gpu_facts_test"],
                       cwd=M1N1, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "gpu_facts_test: ok" in r.stdout
