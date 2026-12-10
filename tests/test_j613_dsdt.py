"""J613 DSDT contract with m1n1 (AVHD page, battery registers, synthetic vINTIDs) and the
AppleMtpInput driver, plus an iasl compile of the real file when iasl is installed.

Everything Windows' acpi.sys hands AppleMtpInput comes from Device(AVHD)'s _CRS: the
driver (avhd_resources.c) looks for the memory resource that covers AI_AVHD_IPA (raw or
translated) and at most one interrupt; the page must also read the AVHD MAGIC, which is why
m1n1 must not map its EL2 ADT window over it (hv_start, tests/test_m1n1_adt_window.py).
"""
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DSDT = ROOT / "mu/Platform/MacBookAirM3J613Pkg/AcpiTables/DSDT.asl"
M1N1 = ROOT / "m1n1_windows/src"
DRIVER_AVHD_H = ROOT / "drivers/apple-input/windows/include/apple_input_avhd.h"


def _define(path, name):
    m = re.search(rf"#define\s+{name}\s+(0x[0-9A-Fa-f]+|\d+)", path.read_text())
    assert m, f"{name} not found in {path}"
    return int(m.group(1), 0)


def _device(asl, name):
    start = asl.index(f"Device({name})")
    depth = 0
    for i in range(asl.index("{", start), len(asl)):
        depth += {"{": 1, "}": -1}.get(asl[i], 0)
        if depth == 0:
            return asl[start:i + 1]
    raise AssertionError(name)


def _asl():
    return DSDT.read_text()


def test_avhd_crs_matches_m1n1_and_the_driver():
    dev = _device(_asl(), "AVHD")
    ipa = _define(M1N1 / "hv_dchid.h", "HV_AVHD_IPA")
    gsiv = _define(M1N1 / "hv_irq_routes.h", "HV_IRQ_SYNTHETIC_AVHD_VINTID")
    assert ipa == _define(DRIVER_AVHD_H, "AI_AVHD_IPA")
    size = _define(DRIVER_AVHD_H, "AI_AVHD_SIZE")

    mems = re.findall(r"(QWord|DWord|Word)?Memory(?:32)?(?:Fixed)?\s*\(([^)]*)\)", dev)
    assert len(mems) == 1, "the driver rejects anything but one memory resource"
    kind, args = mems[0]
    assert kind == "QWord"
    vals = [a.strip() for a in args.split(",")]
    assert vals[0] == "ResourceConsumer"
    gran, lo, hi, tra, ln = (int(v, 16) for v in vals[6:11])
    assert (lo, hi, tra, ln) == (ipa, ipa + size - 1, 0, size)

    irqs = re.findall(r"Interrupt\s*\(([^)]*)\)\s*\{\s*(\w+)\s*\}", dev)
    assert len(irqs) == 1, "the driver rejects anything but one interrupt"
    flags, num = irqs[0]
    assert int(num, 0) == gsiv
    assert [f.strip() for f in flags.split(",")][:2] == ["ResourceConsumer", "Edge"]
    assert "_PRS" not in dev and "_SRS" not in dev


def test_battery_region_is_the_m1n1_register_block():
    asl = _asl()
    proto = (M1N1 / "dchid_proto.h").read_text()
    ipa = _define(M1N1 / "hv_dchid.h", "HV_AVHD_IPA")
    base = _define(M1N1 / "dchid_proto.h", "DCHID_BATT_BASE")
    enum = proto[proto.index("DCHID_BATT_MAG,"):proto.index("DCHID_BATT_NREGS")]
    nregs = len(re.findall(r"DCHID_BATT_\w+\s*,", enum))

    m = re.search(r"OperationRegion\(BATR, SystemMemory, (0x[0-9A-Fa-f]+), (0x[0-9A-Fa-f]+)\)", asl)
    assert m and int(m.group(1), 16) == ipa + base and int(m.group(2), 16) == 4 * nregs
    field = asl[asl.index("Field(BATR"):]
    field = field[:field.index("}")]
    assert len(re.findall(r"^\s*B\w{3}, 32,", field, re.M)) == nregs
    # the region stays inside the one page the AVHD _CRS claims
    assert base + 4 * nregs <= _define(DRIVER_AVHD_H, "AI_AVHD_SIZE")


def test_battery_devices_need_the_batt_magic_not_just_bit0():
    """BFLG bit 0 alone is not proof of a battery: anything else mapped at the AVHD IPA
    (an m1n1 that maps its EL2 ADT there) would invent one from a stray bit."""
    asl = _asl()
    magic = _define(M1N1 / "dchid_proto.h", "DCHID_BATT_MAGIC")
    bprs = asl[asl.index("Method(BPRS"):]
    bprs = bprs[:bprs.index("Return (BFLG & 1)")]
    assert f"BMAG != 0x{magic:08X}" in bprs
    for name in ("BAT0", "ADP1", "BGED"):
        sta = _device(asl, name)
        sta = sta[sta.index("Method(_STA"):]
        sta = sta[:sta.index("Return (Zero)")]
        assert "If (BPRS())" in sta and "BFLG" not in sta, name


def test_synthetic_interrupts_match_m1n1():
    asl = _asl()
    routes = M1N1 / "hv_irq_routes.h"
    ged = _device(asl, "BGED")
    assert re.search(r"Interrupt\(ResourceConsumer, Edge, ActiveHigh, Exclusive\) \{ (\d+) \}", ged).group(1) \
        == str(_define(routes, "HV_IRQ_SYNTHETIC_BATT_VINTID"))
    prt = asl[asl.index("Name(_PRT"):]
    prt = prt[:prt.index("})")]
    entries = re.findall(r"Package\(\) \{ (0x[0-9A-Fa-f]+), 0, Zero, (\d+) \}", prt)
    assert entries == [("0x0000FFFF", str(_define(routes, "HV_IRQ_SYNTHETIC_NVME_VINTID"))),
                       ("0x0001FFFF", str(_define(routes, "HV_IRQ_SYNTHETIC_VNET_VINTID")))]


def test_avhd_page_is_not_under_the_guest_adt_mapping():
    """The AVHD IPA equals ADT_EL2_42_BIT, where hv_start() used to map m1n1's EL2 ADT
    into the guest after hv_dchid_init() hooked the page: the map replaced the hook and
    AppleMtpInput read ADT bytes (Code 10, 0xC0000182). hv_start() must skip that map on
    T8122 (tests/test_m1n1_adt_window.py checks the helper itself)."""
    adt_ipa = _define(M1N1 / "smp.h", "ADT_EL2_42_BIT")
    avhd = _define(M1N1 / "hv_dchid.h", "HV_AVHD_IPA")
    hv = (M1N1 / "hv.c").read_text()
    if adt_ipa <= avhd < adt_ipa + (64 << 20):
        assert "hv_el2_adt_guest_map_ok(adt_base, adt_size, HV_AVHD_IPA, avhd_size)" in hv
        assert "chip_id == T8122 ? HV_AVHD_SIZE : 0" in hv
        assert hv.index("hv_dchid_init();") < hv.index("hv_el2_adt_guest_map_ok(")


@pytest.mark.skipif(shutil.which("iasl") is None, reason="iasl (acpica-tools) not installed")
def test_dsdt_compiles_and_avhd_has_exactly_one_memory_and_one_interrupt(tmp_path):
    # The EDK2 build runs Trim + cpp first; the only directive is the Acpi65.h include,
    # which the ASL does not use.
    src = "".join(l for l in _asl().splitlines(True) if not l.startswith("#include"))
    (tmp_path / "DSDT.asl").write_text(src)
    res = subprocess.run(["iasl", "-vw", "3133", "DSDT.asl"], cwd=tmp_path,
                         capture_output=True, text=True)
    out = res.stdout + res.stderr
    assert res.returncode == 0 and "0 Errors, 0 Warnings" in out, out
    res = subprocess.run(["iasl", "-d", "DSDT.aml"], cwd=tmp_path, capture_output=True, text=True)
    dsl = (tmp_path / "DSDT.dsl").read_text()
    dev = dsl[dsl.index("Device (AVHD)"):]
    dev = dev[:dev.index("Device (", 10)] if "Device (" in dev[10:] else dev
    assert len(re.findall(r"\b(?:QWord|DWord|Word|Extended)?Memory(?:32)?(?:Fixed)?\s\(", dev)) == 1
    assert len(re.findall(r"\bInterrupt\s\(", dev)) == 1
    assert "0x0000005300000000, // Range Minimum" in dev
    # the wom-avhd-off patch (AcpiPlatform.c) needs Name(_STA, 0x0F) as 08 '_STA' 0A 0F
    # within 64 bytes after the _HID string
    aml = (tmp_path / "DSDT.aml").read_bytes()
    hid = aml.index(b"APPL0613\0")
    assert aml.count(b"APPL0613\0") == 1
    assert 0 <= aml.find(b"\x08_STA\x0a\x0f", hid) - hid < 64


def test_battery_has_btp_and_the_windows_battery_dsm():
    """Microsoft's ACPI battery rules require _BTP; m1n1 notifies BAT0 0x80 on every remaining
    capacity change (dchid_batt_events), so _BTP only records the trip point. The CMBatt _DSM
    offers function 2 only (not user-serviceable)."""
    bat = _device(_asl(), "BAT0")
    assert re.search(r"Method\(_BTP, 1, Serialized\)", bat)
    assert "4c2067e3-887d-475c-9720-4af1d3ed602e" in bat
    assert "Buffer(One) { 0x05 }" in bat  # functions 0 and 2 only
    proto = (M1N1 / "dchid_proto.c").read_text()
    events = proto[proto.index("u32 dchid_batt_events"):]
    assert "old[DCHID_BATT_RCAP] != now[DCHID_BATT_RCAP]" in events.split("DCHID_BATT_EVT_BST")[0]


def test_thermal_zone_reads_the_m1n1_sensor_block_and_cannot_trip_without_it():
    asl = _asl()
    proto = (M1N1 / "sensor_proto.h").read_text()
    base = _define(M1N1 / "sensor_proto.h", "DCHID_SENS_BASE")
    m = re.search(r"OperationRegion\(SENR, SystemMemory, (0x[0-9A-Fa-f]+), 0x20\)", asl)
    assert m and int(m.group(1), 16) == 0x5300000000 + base
    regs = re.findall(r"DCHID_SENS_([A-Z0-9]+),", proto[proto.index("DCHID_SENS_MAG,"):])
    assert regs.index("HOT") == 6  # the seventh DWord of SENR: SHOT
    fields = re.findall(r"^\s+(S[A-Z]{3}), 32,", asl[asl.index("Field(SENR"):], re.M)[:8]
    assert fields[6] == "SHOT"
    assert "If (SMAG != 0x534E4553)" in asl and "DCHID_SENS_MAGIC 0x534e4553u" in proto
    tz = asl[asl.index("ThermalZone(TZ00)"):]
    assert "_CRT" not in tz and "_PSV" not in tz
    assert "Name(_TZP, 300)" in tz and "Name(_HOT, 3832)" in tz
    assert "Return (2732)" in tz  # 0 C when the block is absent or implausible
