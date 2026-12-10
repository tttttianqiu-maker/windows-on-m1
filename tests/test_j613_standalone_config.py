"""J613 standalone switches: the shipped example parses in m1n1 and keeps standalone off.

m1n1 reads m1n1/j613-standalone.conf from the stub ESP (hv_j613_config.c) instead of the
Hackintosh's firmware/ folder. The example must stay valid for that parser, must not
turn standalone on, and must name every switch the parser knows.

The wall clock settings (clock=, tz=, utc_offset_minutes=; hv_j613_rtc.c) are checked
against the assisted path's tools/j613/guest_clock.py and against the system tz
database (zoneinfo), whose TZif footers are the POSIX TZ strings tz= takes.
"""
import calendar
import datetime
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "m1n1_windows/src"
EXAMPLE = ROOT / "config/j613-standalone.conf.example"

HARNESS = r"""
#include <stdio.h>
#include <string.h>
#include "hv_j613_config.h"
int main(int argc, char **argv) {
    static char text[HV_J613_CONFIG_MAX_SIZE + 1];
    struct hv_j613_config c;
    if (argc == 3 && !strcmp(argv[1], "clock")) {
        struct hv_j613_clock_setting s;
        if (!hv_j613_clock_parse(argv[2], strlen(argv[2]), &s))
            puts("invalid");
        else if (s.mode == HV_J613_CLOCK_FIXED)
            printf("fixed %lld\n", (long long)s.fixed_local);
        else
            puts(s.mode == HV_J613_CLOCK_ON ? "on" : "off");
        return 0;
    }
    if (argc == 3 && !strcmp(argv[1], "tz")) {
        struct hv_j613_tz tz;
        long long t;
        if (!hv_j613_tz_parse(argv[2], strlen(argv[2]), &tz)) {
            puts("invalid");
            return 0;
        }
        while (scanf("%lld", &t) == 1)
            printf("%d\n", hv_j613_tz_offset_at(&tz, t));
        return 0;
    }
    if (argc == 3 && !strcmp(argv[1], "switches")) {
        /* the assisted switches added in round 4: one line, fixed order */
        FILE *g = fopen(argv[2], "rb");
        size_t m = fread(text, 1, sizeof(text), g);
        fclose(g);
        if (!hv_j613_config_parse(text, m, &c)) {
            puts("invalid");
            return 0;
        }
        printf("%u %u %u %d %u %u %d %u %d %d %d %d\n", c.cpu, c.m3, c.usbio, c.usbio_bt,
               c.usb_hotplug, c.lid, c.sensors, c.pmp, c.display_notch, c.display_probe,
               c.gpu_probe, c.poweroff);
        return 0;
    }
    if (argc != 2)
        return 1;
    FILE *f = fopen(argv[1], "rb");
    size_t n = fread(text, 1, sizeof(text), f);
    fclose(f);
    if (!hv_j613_config_parse(text, n, &c))
        return 2;
    printf("%d %d %d %d %u %d %d %d %u %d %d %d %d %d\n", c.standalone, c.mtp, c.trackpad, c.screen,
           c.screen_rows, c.battery, c.kbdlight == HV_J613_KBDLIGHT_OFF ? -1 : (int)c.kbdlight,
           c.usb_reset, c.unknown_keys, (int)c.clock.mode, c.tz.set, c.tz.std_offset,
           c.tz.has_dst ? c.tz.dst_offset : 0, c.log_esp);
    return 0;
}
"""


@pytest.fixture(scope="module")
def parser(tmp_path_factory):
    if shutil.which("cc") is None:
        pytest.skip("no C compiler")
    d = tmp_path_factory.mktemp("conf")
    (d / "p.c").write_text(HARNESS)
    exe = d / "p"
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(SRC),
                    str(d / "p.c"), str(SRC / "hv_j613_config.c"), str(SRC / "hv_j613_rtc.c"),
                    str(SRC / "hv_adt_edit.c"), "-o", str(exe)], check=True)
    return exe


def run(parser, path):
    return subprocess.run([str(parser), str(path)], capture_output=True, text=True)


def test_example_is_valid_and_off(parser):
    res = run(parser, EXAMPLE)
    assert res.returncode == 0
    fields = tuple(map(int, res.stdout.split()))
    # standalone mtp trackpad screen rows battery kbdlight usb unknown | clock tz std dst | log
    assert fields[:9] == (0, 1, 1, 1, 0, 0, -1, 0, 0)
    # clock=on (the RTC) in the Windows install's zone, W. Europe Standard Time
    # (tools/j613/autoinstall/oobe-unattend.xml): CET/CEST
    assert fields[9:13] == (0, 1, 3600, 7200)
    assert fields[13] == 1  # log=esp


def test_example_names_every_switch_the_parser_knows():
    source = (SRC / "hv_j613_config.c").read_text()
    known = set(re.findall(r'equals\(k, kn, "([a-z0-9_]+)"\)', source))
    text = EXAMPLE.read_text()
    named = set(re.findall(r"^([a-z0-9_]+)=", text, re.M))
    # alternatives that cannot be active together are shown commented out
    alternatives = set(re.findall(r"^#([a-z0-9_]+)=", text, re.M))
    assert known == named | alternatives
    assert not named & alternatives


def test_turning_it_on_and_a_typo(parser, tmp_path):
    on = tmp_path / "on.conf"
    on.write_text(EXAMPLE.read_text().replace("standalone=off", "standalone=on"))
    assert run(parser, on).stdout.split()[0] == "1"
    typo = tmp_path / "typo.conf"
    typo.write_text("standalone=on\nkbdlight=bright\n")
    assert run(parser, typo).returncode == 2  # invalid file: never launches


def test_example_alternative_zone_line_is_valid(parser, tmp_path):
    """Swapping tz= for the commented utc_offset_minutes= line keeps the file valid."""
    text = EXAMPLE.read_text()
    alt = re.search(r"^#(utc_offset_minutes=.*)$", text, re.M)
    assert alt
    conf = tmp_path / "alt.conf"
    conf.write_text(re.sub(r"^tz=.*$", alt[1], text, flags=re.M))
    res = run(parser, conf)
    assert res.returncode == 0
    assert res.stdout.split()[10:13] == ["1", "3600", "0"]
    both = tmp_path / "both.conf"
    both.write_text(text + alt[1] + "\n")
    assert run(parser, both).returncode == 2  # two zone sources: invalid


def _clock(parser, value):
    return subprocess.run([str(parser), "clock", value], capture_output=True, text=True,
                          check=True).stdout.strip()


@pytest.mark.parametrize("value", [
    "on", "ON", "real", "host", "off", "OFF", "2024-04-02", "2024-04-02T08:30",
    "2024-04-02 08:30", "2024-02-29", "2019-06-01", "2100-01-01T00:00",
    "yesterday", "2024-13-01", "2024-02-30", "2024-4-2", "2023-02-29", "2024-04-02T24:00",
])
def test_clock_setting_matches_guest_clock_py(parser, value):
    """clock= takes what firmware/clock takes (except the empty file = on)."""
    sys.path.insert(0, str(ROOT))
    try:
        from tools.j613 import guest_clock as g
    finally:
        sys.path.remove(str(ROOT))
    got = _clock(parser, value)
    try:
        want = g.parse_setting(value)
    except ValueError:
        assert got == "invalid"
        return
    if want in ("on", "off"):
        assert got == want
        return
    assert got == "fixed %d" % calendar.timegm(want + (0,))
    # out of Mu's window: guest_clock leaves the property out; the C side does the same
    # in hv_j613_clock_compute (HV_J613_CLOCK_OUT_OF_RANGE, host test hv_j613_rtc_test)
    secs = int(got.split()[1])
    assert (g.wall_seconds(want, 0, 0) is None) == (not g.MU_MIN <= secs < g.MU_MAX)


ZONES = ["Europe/Berlin", "America/New_York", "Australia/Sydney", "Australia/Lord_Howe",
         "America/Nuuk", "Asia/Jerusalem", "America/Santiago", "Pacific/Chatham",
         "Asia/Kolkata", "America/St_Johns", "Europe/Dublin", "Pacific/Auckland",
         "America/Havana", "Asia/Tehran", "Europe/Chisinau", "UTC"]


def _footer(zone):
    for base in __import__("zoneinfo").TZPATH:
        path = os.path.join(base, zone)
        if os.path.exists(path):
            data = open(path, "rb").read()
            if data[:4] == b"TZif" and data.endswith(b"\n"):
                return data.rstrip(b"\n").rsplit(b"\n", 1)[-1].decode()
    return None


def _footer_only_zone(zoneinfo, footer):
    """A ZoneInfo ruled by the POSIX footer alone (TZif v2 with no transitions), so the C
    parser is compared with CPython's reading of the same rule, not with whatever explicit
    years the host's tzdata carries (Havana's differ from its footer in some 2026 builds)."""
    import io

    def header(version):
        # isutc isstd leap time type char counts: one type, its name
        return b"TZif" + version + b"\0" * 15 + struct.pack(">6l", 0, 0, 0, 0, 1, 4)
    block = struct.pack(">lBB", 0, 0, 0) + b"UTC\0"
    data = header(b"2") + block + header(b"2") + block + b"\n" + footer.encode() + b"\n"
    return zoneinfo.ZoneInfo.from_file(io.BytesIO(data), key=footer)


@pytest.mark.parametrize("zone", ZONES)
def test_tz_offsets_match_the_tz_database(parser, zone):
    """tz=<the zone's POSIX footer> gives CPython's offset for that same rule, hour by hour, 2026-2033."""
    zoneinfo = pytest.importorskip("zoneinfo")
    footer = _footer(zone)
    if not footer:
        pytest.skip(f"no TZif file with a footer for {zone}")
    tz = _footer_only_zone(zoneinfo, footer)
    start = calendar.timegm((2026, 1, 1, 0, 0, 0))
    stamps = list(range(start, calendar.timegm((2034, 1, 1, 0, 0, 0)), 3600 - 7))
    res = subprocess.run([str(parser), "tz", footer], input="\n".join(map(str, stamps)),
                         capture_output=True, text=True, check=True)
    got = res.stdout.split()
    assert got and got[0] != "invalid", footer
    want = [int(datetime.datetime.fromtimestamp(t, tz).utcoffset().total_seconds())
            for t in stamps]
    bad = [(datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat(), g, w)
           for t, g, w in zip(stamps, map(int, got), want) if g != w]
    assert not bad, (footer, bad[:5])


def test_log_switch(parser, tmp_path):
    """log=esp|off (hv_j613_log.c): esp by default, off turns the ESP write off, nothing else."""
    off = tmp_path / "off.conf"
    off.write_text(EXAMPLE.read_text().replace("log=esp", "log=off"))
    assert run(parser, off).stdout.split()[-1] == "0"
    default = tmp_path / "default.conf"
    default.write_text("standalone=on\n")
    assert run(parser, default).stdout.split()[-1] == "1"
    bad = tmp_path / "bad.conf"
    bad.write_text("log=on\n")
    assert run(parser, bad).returncode == 2


# ---- round 4: the assisted switches (run_uefi.py / scripts/j613) in the standalone conf ----

def _tool(name):
    sys.path.insert(0, str(ROOT))
    try:
        return __import__(f"tools.j613.{name}", fromlist=["parse"])
    finally:
        sys.path.remove(str(ROOT))


def _switches(parser, tmp_path, text):
    conf = tmp_path / "s.conf"
    conf.write_text(text)
    out = subprocess.run([str(parser), "switches", str(conf)], capture_output=True, text=True,
                         check=True).stdout.split()
    return None if out == ["invalid"] else tuple(map(int, out))


def test_example_keeps_every_assisted_switch_off(parser):
    """cpu m3 usbio bt usb_hotplug lid sensors pmp display_notch display_probe gpu_probe poweroff: all off."""
    res = subprocess.run([str(parser), "switches", str(EXAMPLE)], capture_output=True, text=True,
                         check=True)
    assert tuple(map(int, res.stdout.split())) == (0,) * 12


# key, tools/j613 module, field index in the "switches" line, words to try
WORD_SWITCHES = [
    ("cpu", "cpu", 0, ["off", "0", "fixed", "1", "auto", "2", "turbo", "3", "AUTO"]),
    ("lid", "lid", 5, ["off", "0", "on", "1", "events", "poll", "2", "3", "yes"]),
    ("pmp", "pmp", 7, ["off", "0", "probe", "1", "start", "2", "on", "floor", "3", "4", "go"]),
    ("usb_hotplug", "usb_hotplug", 4,
     ["off", "0", "on", "1", "hotplug", "watch", "2", "3", "plug"]),
]


@pytest.mark.parametrize("key,module,index,words", WORD_SWITCHES)
def test_word_switches_match_the_assisted_parsers(parser, tmp_path, key, module, index, words):
    """The conf takes the words tools/j613/<switch>.py takes (lower case, not empty)."""
    tool = _tool(module)
    for word in words:
        got = _switches(parser, tmp_path, f"{key}={word}\n")
        try:
            want = tool.parse(word)
        except ValueError:
            assert got is None, word
            continue
        if word != word.lower():  # the conf is lower case only, like wifi= and log=
            assert got is None, word
            continue
        assert got is not None and got[index] == want, word


@pytest.mark.parametrize("value", [
    "off", "0", "siq", "p-chickens", "p-chickens,acc-bp", "dc-mva cntrdir", "off,siq",
    "e-chickens, wfi-ret ,nex-pg", "p-chickens,e-chickens,dc-mva,siq,cntrdir,wfi-ret,nex-pg,acc-bp",
    "all", "siq,bogus", "chickens",
])
def test_m3_matches_m3tune_py(parser, tmp_path, value):
    tool = _tool("m3tune")
    got = _switches(parser, tmp_path, f"m3={value}\n")
    try:
        want = tool.parse(value)
    except ValueError:
        assert got is None
        return
    assert got is not None and got[1] == want


def test_m3_names_are_m3tune_py_bits():
    tool = _tool("m3tune")
    source = (SRC / "hv_j613_config.c").read_text()
    table = re.search(r"hv_j613_m3_names\[HV_J613_M3_COUNT\] = \{(.*?)\};", source, re.S)[1]
    names = re.findall(r'"([a-z0-9-]+)"', table)
    assert {n: 1 << i for i, n in enumerate(names)} == tool.BITS
    mcc = (SRC / "mcc_check.c").read_text()
    assert re.findall(r'"([a-z0-9-]+)"', re.search(r"m3_tune_names\[M3_TUNE_COUNT\] = \{(.*?)\};",
                                                   mcc, re.S)[1]) == names


@pytest.mark.parametrize("value", [
    "off", "0", "diag", "gblhost", "gbl-host", "bt", "diag,bt", "diag gblhost bt", "diag,,bt",
    "off,diag", "usb", "diag,usb",
])
def test_usbio_matches_usbio_py(parser, tmp_path, value):
    tool = _tool("usbio")
    got = _switches(parser, tmp_path, f"usbio={value}\n")
    try:
        want = tool.parse(value)
    except ValueError:
        assert got is None
        return
    assert got is not None and (got[2], bool(got[3])) == (want.bits, want.bt)


def test_empty_values_are_invalid(parser, tmp_path):
    """An empty file means on/fixed/diag to run_uefi.py; in the conf an empty value is a typo."""
    for key in ("cpu", "m3", "usbio", "usb_hotplug", "lid", "sensors", "pmp", "display_notch",
                "display_probe", "gpu_probe", "poweroff"):
        assert _switches(parser, tmp_path, f"{key}=\n") is None, key


def test_bool_switches(parser, tmp_path):
    assert _switches(parser, tmp_path, "sensors=on\ndisplay_notch=yes\ndisplay_probe=1\n")[6:] \
        == (1, 0, 1, 1, 0, 0)
    assert _switches(parser, tmp_path, "gpu_probe=on\n")[6:] == (0, 0, 0, 0, 1, 0)
    assert _switches(parser, tmp_path, "poweroff=on\n")[6:] == (0, 0, 0, 0, 0, 1)
    assert _switches(parser, tmp_path, "sensors=maybe\n") is None


def _positions(text, needles):
    pos = []
    for n in needles:
        i = text.find(n)
        assert i >= 0, n
        pos.append(i)
    return pos


def test_runtime_applies_switches_in_run_uefi_order():
    """hv_autonomous_runtime_j613.c calls the setters behind the proxy opcodes in the order
    run_uefi.py sends them (docs/J613-STANDALONE.md, round 4)."""
    py = (ROOT / "run_uefi.py").read_text()
    c = (SRC / "hv_autonomous_runtime_j613.c").read_text()
    # before hv.init(): the CPU clock mode, cpufreq_init(), the M3 tuning
    py_pre = ["p.hv_cpufreq_mode(", "p.cpufreq_init()", "p.hv_m3_tune(", "\nhv.init()"]
    assert _positions(py, py_pre) == sorted(_positions(py, py_pre))
    # PLATFORM (the CPU clocks) runs before STAGE2 (map_stage2: the M3 tuning, hv_init)
    platform = c[c.index("case HV_AUTONOMOUS_STAGE_PLATFORM"):c.index("case HV_AUTONOMOUS_STAGE_DECOMPRESS")]
    pre = ["hv_cpufreq_set_mode(rt->config.cpu)", "= cpufreq_init()"]
    assert _positions(platform, pre) == sorted(_positions(platform, pre))
    stage2 = c[c.index("static bool map_stage2"):c.index("static bool map_vuart")]
    pre = ["hv_initialised = true", "m3_tune_set(", "if (!hv_init())"]
    assert _positions(stage2, pre) == sorted(_positions(stage2, pre))
    enum = (SRC / "hv_autonomous.h").read_text()
    assert enum.index("HV_AUTONOMOUS_STAGE_PLATFORM") < enum.index("HV_AUTONOMOUS_STAGE_STAGE2") \
        < enum.index("HV_AUTONOMOUS_STAGE_READY")
    # between load_raw() and hv.start(); configure_display_consumers runs inside hv.start()
    py_order = ["p.hv_mtp_firmware(", "p.hv_usbio(_usbio.OP_MODE", "p.hv_usb_reset_mode(",
                "p.hv_usb_hotplug_mode(", "p.hv_battery_mode(", "p.hv_lid_mode(",
                "p.hv_sensors_mode(", "p.hv_gpu(_gpu.OP_REPORT", "p.hv_pmp_mode(", "p.hv_poweroff_mode(", "p.hv_kbd_backlight(",
                "_wifi_call(0", "p.hv_usbio(_usbio.OP_BT_PROBE", "\nhv.start()"]
    c_body = c[c.index("static bool apply_switches"):]
    c_order = ["hv_dchid_set_mt_firmware(NULL", "hv_usbio_set_mode(", "hv_usb_ordered_reset =",
               "hv_usb_hotplug_set_mode(", "hv_battery_set_mode(", "hv_lid_set_mode(",
               "hv_sensors_set_mode(", "HV_GPU_OP_REPORT", "hv_pmp_set_mode(", "hv_poweroff_set_mode(", "hv_kbdlight_setup(",
               "hv_j613_wifi_start()", "hv_usbio_bt_probe()", "configure_display(rt)"]
    p_pos = _positions(py, py_order)
    assert p_pos == sorted(p_pos)
    c_pos = _positions(c_body, c_order)
    assert c_pos == sorted(c_pos)
    # inside the display hook: stream, `j613 display` (report, probe, notch), then the mirror
    hook = c[c.index("static void configure_display"):c.index("static bool apply_switches")]
    d = ["hv_configure_fb_stream(", "HV_DISPLAY_OP_REPORT", "HV_DISPLAY_OP_REGS",
         "HV_DISPLAY_OP_PLACEMENT", "hv_configure_fb_mirror("]
    assert _positions(hook, d) == sorted(_positions(hook, d))
    pyd = py[py.index("def configure_display_consumers"):]
    pd = ["p.hv_fb_stream_config(", "_display.run(", "mirror(fb.base"]
    assert _positions(pyd, pd) == sorted(_positions(pyd, pd))


def test_proxy_fallback_resets_the_cpu_mode():
    """`cpu=` is the one switch set before hv_init(): a fallback to the proxy undoes it, so
    the assisted session starts with run_uefi.py's default (it sends `j613 cpu` only when on)."""
    c = (SRC / "hv_autonomous_runtime_j613.c").read_text()
    failed = c[c.index("static void runtime_failed"):c.index("enum hv_autonomous_result")]
    reboot = failed.index("flush_and_reboot()")
    reset = failed.index("hv_cpufreq_set_mode(HV_CPUFREQ_OFF)")
    assert reboot < reset < failed.index("falling back to the proxy")
    for setter in ("hv_lid_set_mode(", "hv_sensors_set_mode(", "hv_pmp_set_mode(",
                   "hv_usb_hotplug_set_mode(", "hv_usbio_set_mode(", "m3_tune_set("):
        # all of these run after the hv_initialised marker: a failure reboots
        assert c.index(setter) > c.index("rt->setup.hv_initialised = true"), setter


def test_notch_height_matches_display_py():
    tool = _tool("display")
    lay = __import__("json").loads((ROOT / "config/j613-guest-layout.json").read_text())
    assert tool.notch_safe_height(lay["virtual_fb_width"], lay["virtual_fb_height"]) == 1600
