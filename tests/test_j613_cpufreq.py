"""`j613 cpu`: CPU clocks for Windows on the J613 (m1n1 cpufreq opt-in + governor).

Switch wiring (scripts/j613 -> firmware/cpu -> run_uefi.py -> m1n1 P_HV_CPUFREQ_MODE 0xc26,
before cpufreq_init()), the off-by-default gate in m1n1 cpufreq.c, the governor wiring
(WFI idle accounting, hypervisor tick, AVHD status block +0x280) and the OPP ladders. The
decision logic itself is host-tested in m1n1_windows/tests/cpufreq_gov_test.c.
docs/J613-GLASS-R3-cpufreq.md.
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

from tools.j613 import cpu  # noqa: E402

needs_m1n1 = pytest.mark.skipif(not (SRC / "cpufreq_gov.h").exists(),
                                reason="m1n1_windows submodule not checked out")

# t8122.dtsi (Asahi/Aurora, GPL-2.0+ OR MIT; mu Silicon/Apple/AppleSiliconPkg/DeviceTree)
# sawtooth_opp / everest_opp opp-hz in MHz by opp-level 1..n
E_MHZ = (744, 1044, 1476, 2004, 2268, 2556, 2748)
P_MHZ = (696, 1092, 1356, 1596, 1884, 2172, 2424, 2616, 2808, 2988, 3144, 3288, 3420, 3540,
         3636, 3720, 3780, 3864, 3960, 4056)


def _define(path, name):
    text = path.read_text()
    m = re.search(rf"#define\s+{name}\s+\(1u << (\d+)\)", text)
    if m:
        return 1 << int(m.group(1))
    m = re.search(rf"#define\s+{name}\s+(0x[0-9A-Fa-f]+|\d+)[uUlL]*\b", text)
    assert m, f"{name} not found in {path}"
    return int(m.group(1), 0)


def _opcode(text, pattern):
    m = re.search(pattern, text)
    assert m, pattern
    return int(m.group(1), 16)


# --- switch ---------------------------------------------------------------------------

def test_mode_parsing():
    assert cpu.parse("fixed\n") == cpu.FIXED
    assert cpu.parse("") == cpu.FIXED  # a bare `touch firmware/cpu`: the gentler mode
    assert cpu.parse("AUTO") == cpu.AUTO
    assert cpu.parse("off") == cpu.OFF
    for bad in ("on", "max", "turbo", "3"):
        with pytest.raises(ValueError):
            cpu.parse(bad)


def test_mode_from_file_and_environment(tmp_path):
    assert cpu.mode_from({}, tmp_path) == cpu.OFF  # default: off
    (tmp_path / "cpu").write_text("auto\n")
    assert cpu.mode_from({}, tmp_path) == cpu.AUTO
    assert cpu.mode_from({"J613_CPU": "fixed"}, tmp_path) == cpu.FIXED
    assert cpu.mode_from({"J613_CPU": "0"}, tmp_path) == cpu.OFF
    assert "2268" in cpu.describe(cpu.FIXED) and "2172" in cpu.describe(cpu.FIXED)


# --- m1n1 side ------------------------------------------------------------------------

@needs_m1n1
def test_proxy_opcode_matches_m1n1():
    proxy_h = (SRC / "proxy.h").read_text()
    c = _opcode(proxy_h, r"P_HV_CPUFREQ_MODE = (0x[0-9a-f]+),")
    assert c == 0xc26  # assigned to this feature
    assert len(re.findall(r"= 0xc26\b", proxy_h)) == 1
    py_src = (M1N1 / "proxyclient" / "m1n1" / "proxy.py").read_text()
    assert _opcode(py_src, r"P_HV_CPUFREQ_MODE = (0x[0-9a-f]+)\n") == c
    assert "def hv_cpufreq_mode(self, mode)" in py_src
    proxy_c = (SRC / "proxy.c").read_text()
    assert "case P_HV_CPUFREQ_MODE:" in proxy_c
    assert "hv_cpufreq_set_mode(request->args[0])" in proxy_c
    h = SRC / "hv_cpufreq.h"
    assert (_define(h, "HV_CPUFREQ_OFF"), _define(h, "HV_CPUFREQ_FIXED"),
            _define(h, "HV_CPUFREQ_AUTO")) == (cpu.OFF, cpu.FIXED, cpu.AUTO)


@needs_m1n1
def test_t8122_is_opt_in():
    src = (SRC / "cpufreq.c").read_text()
    init = src[src.index("int cpufreq_init(void)"):]
    init = init[:init.index("\n}\n")]
    # the gate comes before any cluster is touched
    gate = init.index("chip_id == T8122 && !t8122_opt_in")
    assert gate < init.index("cpufreq_get_clusters()")
    assert "return -1;" in init[gate:init.index("cpufreq_get_clusters()")]
    # only hv_cpufreq_set_mode() opens it
    users = [p.name for p in SRC.glob("*.c") if "cpufreq_set_t8122_opt_in(" in p.read_text()]
    assert sorted(users) == ["cpufreq.c", "hv_cpufreq.c"]
    # 364e33d's tables: E 5 / P 6 at the upstream cluster bases, no APSC snooze write
    assert '{"ECPU0", 0x210e00000, false, 1, 5}' in src
    assert '{"PCPU0", 0x211e00000, true, 1, 6}' in src
    state = (SRC / "cpufreq_state.c").read_text()
    snooze = state[state.index("cpufreq_init_sets_apsc_snooze"):]
    assert "T8122" not in snooze[:snooze.index("default:")]


@needs_m1n1
def test_governor_wiring():
    assert "hv_cpufreq_poll();" in (SRC / "hv.c").read_text()
    exc = (SRC / "hv_exc.c").read_text()
    assert re.search(r"hv_cpufreq_idle_enter\(\);[^\n]*\n\s*sysop\(\"wfi\"\);\n\s*"
                     r"hv_cpufreq_idle_exit\(\);", exc)
    psci = (SRC / "hv_psci.c").read_text()
    assert len(re.findall(r"hv_cpufreq_idle_enter\(\);\n\s*__asm__ \(\"wfi\"\);\n\s*"
                          r"hv_cpufreq_idle_exit\(\);", psci)) == 2
    off = psci[psci.index("int hv_psci_turn_off_cpu(void)"):]
    # recorded before the power-down maintenance turns this CPU's caches off
    assert off.index("hv_cpufreq_idle_enter();") < off.index("hv_psci_power_down_cpu_maintenance(")
    mk = (M1N1 / "Makefile").read_text()
    assert "hv_cpufreq.o" in mk and "cpufreq_gov.o" in mk
    tests = (M1N1 / "tests" / "run_host_tests.sh").read_text()
    assert "\ncpufreq_gov_test\n" in tests and "src/cpufreq_gov.c" in tests
    # SMC: read-only, one kept session (shared with `j613 lid on`) held for the governor's
    # lifetime and released on the next mode change; no per-read boot
    hv = (SRC / "hv_cpufreq.c").read_text()
    assert "smc_write" not in hv and "smc_init(" not in hv and "smc_shutdown(" not in hv
    assert "cf_smc = smc_keep_open();" in hv
    reset = hv[hv.index("static void cf_reset(void)"):]
    reset = reset[:reset.index("\n}\n")]
    assert "smc_close_kept();" in reset
    # only the key reads are timed; a stop pauses the reads, it is not for good
    assert "no_sensors = true" not in hv
    assert "cpufreq_gov_read_due(&gov)" in hv and "cpufreq_gov_read_done(&gov" in hv


@needs_m1n1
def test_smc_session_lock_and_shared_keep():
    smc = (SRC / "smc.c").read_text()
    assert "static DECLARE_SPINLOCK(smc_lock);" in smc
    assert "smc_kept_refs" in smc

    def body(name):
        start = smc.index(name)
        return smc[start:smc.index("\n}\n", start)]

    # a session holds the lock from smc_init() to smc_shutdown()
    assert body("smc_dev_t *smc_init(void)").count("spin_lock(&smc_lock);") == 1
    assert "spin_unlock(&smc_lock);" in body("void smc_shutdown(smc_dev_t *smc)")
    # commands, key reads/writes and polls on a kept pointer take it per call
    for fn in ("static int smc_cmd_result(smc_dev_t", "int smc_write(smc_dev_t",
               "int smc_read_exact(smc_dev_t", "int smc_poll(smc_dev_t"):
        b = body(fn)
        assert b.count("spin_lock(&smc_lock);") == 1
        assert b.count("spin_unlock(&smc_lock);") >= 1, fn
    keep = body("smc_dev_t *smc_keep_open(void)")
    assert "smc_kept_refs++" in keep
    close = body("void smc_close_kept(void)")
    assert "!--smc_kept_refs" in close and "smc_free(smc_kept)" in close


@needs_m1n1
def test_avhd_status_block():
    h = SRC / "hv_cpufreq.h"
    base = _define(h, "HV_CPUFREQ_AVHD_BASE")
    assert base == 0x280  # assigned to cpufreq (input has 0x200)
    text = h.read_text()
    enum = text[text.index("HV_CPUFREQ_R_MAGIC = 0"):text.index("HV_CPUFREQ_NREGS,")]
    nregs = len(re.findall(r"^\s*HV_CPUFREQ_R_\w+(?: = 0)?,", enum, re.M)) + 5  # T1..T5
    assert base + 4 * nregs <= 0x300  # stays in its 128-byte block
    dchid = (SRC / "hv_dchid.c").read_text()
    assert "hv_cpufreq_reg(off - HV_CPUFREQ_AVHD_BASE)" in dchid
    assert _define(SRC / "hv_dchid.h", "HV_AVHD_VERSION") == 2  # AppleMtpInput checks it
    assert _define(h, "HV_CPUFREQ_MAGIC") == int.from_bytes(b"CPUF", "little")


@needs_m1n1
def test_opp_ladders_and_sensor_keys():
    gov = (SRC / "cpufreq_gov.c").read_text()

    def table(name):
        m = re.search(rf"{name}\[\d+\] = \{{([^}}]+)\}}", gov)
        assert m, name
        return tuple(int(x) for x in m.group(1).replace("\n", " ").split(",") if x.strip())

    assert table("cpufreq_gov_t8122_e_mhz") == (0,) + E_MHZ
    assert table("cpufreq_gov_t8122_p_mhz") == (0,) + P_MHZ
    keys = re.search(r"cpufreq_gov_t8122_keys\[CPUFREQ_GOV_SENSORS\]\[5\] = \{([^}]+)\}", gov)
    assert re.findall(r'"(\w{4})"', keys.group(1)) == ["Te05", "Te0P", "Tp05", "Tp0L", "Tp0b",
                                                         "Tp0r"]
    h = SRC / "cpufreq_gov.h"
    assert _define(h, "CPUFREQ_GOV_CONTROL_DC") == 950
    assert _define(h, "CPUFREQ_GOV_CRITICAL_DC") == 1050
    assert _define(h, "CPUFREQ_GOV_E_CONTROL_CAP") == 3


def test_run_uefi_sets_the_mode_before_cpufreq_init():
    src = (ROOT / "run_uefi.py").read_text()
    assert "_cpu.mode_from(os.environ" in src
    assert src.index("p.hv_cpufreq_mode(_cpu_mode)") < src.index("p.cpufreq_init()")
    block = src[src.index("_cpu_mode = _cpu.mode_from"):src.index("cpufreq_result = p.cpufreq_init()")]
    assert "if _cpu_mode:" in block
    # an old m1n1 without the opcode must not stop the run
    assert "except Exception" in block


# --- scripts/j613 ---------------------------------------------------------------------

@pytest.fixture
def repo():
    tmp = Path(tempfile.mkdtemp())
    r = tmp / "repo"
    (r / "scripts").mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "j613", r / "scripts" / "j613")
    yield r
    shutil.rmtree(tmp, ignore_errors=True)


def _run(repo, *args):
    return subprocess.run(["sh", str(repo / "scripts" / "j613"), *args], cwd=repo,
                          env=dict(os.environ, HOME=str(repo.parent)), capture_output=True,
                          text=True, timeout=30)


def test_j613_cpu_switch(repo):
    sw = repo / "firmware" / "cpu"
    assert _run(repo, "cpu").stdout.strip() == "cpu: off"
    r = _run(repo, "cpu", "fixed")
    assert r.returncode == 0 and "2172" in r.stdout
    assert cpu.mode_from({}, sw.parent) == cpu.FIXED
    r = _run(repo, "cpu", "auto")
    assert r.returncode == 0 and "cpufreq:" in r.stdout
    assert cpu.mode_from({}, sw.parent) == cpu.AUTO
    assert _run(repo, "cpu").stdout.strip() == "cpu: auto"
    bad = _run(repo, "cpu", "turbo")
    assert bad.returncode != 0 and cpu.mode_from({}, sw.parent) == cpu.AUTO
    assert _run(repo, "cpu", "off").returncode == 0
    assert not sw.exists() and cpu.mode_from({}, sw.parent) == cpu.OFF
    assert "j613 cpu fixed|auto|off" in _run(repo, "help").stdout
