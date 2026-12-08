"""J613 static ACPI tables (MADT, PPTT, GTDT, FADT, MCFG, DBG2) against the DSDT, the DSC
PCDs they are built from, and what m1n1 emulates (vGIC frames, timer vINTIDs, PCIe ECAM,
vUART PL011 page, xHCI route).

Two layers:
- source contracts that always run (regexes over the .aslc/.dsc/.asl and m1n1 sources);
- a binary check that compiles the .aslc tables with the host C compiler and walks the bytes
  the way an OS does. It needs the Mu headers (MU_BASECORE, Common/TIANO, Silicon/ARM/TIANO):
  mu/ with its submodules checked out, or J613_MU_HEADERS=<a Mu checkout that has them>.

Spec references: ACPI 6.5 5.2.9 (FADT), 5.2.12.14-18 (MADT GICC/GICD/GICR/ITS),
5.2.25 (GTDT), 5.2.30 (PPTT); PCI Firmware 3.3 4.1.2 (MCFG); Microsoft DBG2.
"""
import json
import os
import pathlib
import re
import shutil
import struct
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MU = ROOT / "mu"
M1N1 = ROOT / "m1n1_windows/src"
T8122 = MU / "Silicon/Apple/T8122FamilyPkg"
J613 = MU / "Platform/MacBookAirM3J613Pkg"
MADT = T8122 / "AcpiTables/MADT_Static.aslc"
PPTT = T8122 / "AcpiTables/PPTT.aslc"
GTDT = MU / "Silicon/Apple/AppleSiliconPkg/AcpiTables/GTDT.aslc"
FADT = MU / "Platform/MacBookAirFamilyPkg/AcpiTables/FADT.aslc"
MCFG = J613 / "AcpiTables/MCFG.aslc"
DBG2 = J613 / "AcpiTables/DBG2.aslc"
DSDT = J613 / "AcpiTables/DSDT.asl"
LAYOUT = json.loads((ROOT / "config/j613-guest-layout.json").read_text())


def _pcds():
    """FixedAtBuild PCDs of the J613 build, as build-standalone.sh builds it (AIC_BUILD FALSE)."""
    pcds = {}
    for path in (T8122 / "T8122FamilyPkg.dsc.inc", J613 / "J613GuestLayout.dsc.inc"):
        skip = []
        for line in path.read_text().splitlines():
            line = line.split("#")[0].strip()
            if line.startswith("!if"):
                skip.append(line.replace(" ", "") == "!if$(AIC_BUILD)==TRUE")
            elif line.startswith("!else"):
                skip[-1] = not skip[-1]
            elif line.startswith("!endif"):
                skip.pop()
            elif not any(skip):
                m = re.match(r"g\w+\.(Pcd\w+)\|(0x[0-9A-Fa-f]+|\d+)", line)
                if m:
                    pcds[m.group(1)] = int(m.group(2), 0)
    return pcds


def _define(path, name):
    m = re.search(rf"#define\s+{name}\s+(0x[0-9A-Fa-f]+|\d+)", path.read_text())
    assert m, f"{name} not found in {path}"
    return int(m.group(1), 0)


def _block(text, start):
    i = text.index("{", text.index(start))
    depth = 0
    for j in range(i, len(text)):
        depth += {"{": 1, "}": -1}.get(text[j], 0)
        if depth == 0:
            return text[text.index(start):j + 1]
    raise AssertionError(start)


def _gicc_entries():
    """(GicId, Uid, Mpidr, enabled, Efficiency) of every MADT GICC, in table order."""
    out = []
    for m in re.finditer(r"EFI_ACPI_6_3_GICC_STRUCTURE_INIT\(\s*//[^\n]*\n(.*?)\),\s*\n\s*(?=EFI_ACPI_6_3_GICC|\})",
                         MADT.read_text(), re.S):
        body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
        mp = re.search(r"GET_MPIDR\(([^)]*)\)", body)
        aff = [int(x, 0) for x in mp.group(1).split(",")]
        args = [a.strip() for a in (body[:mp.start()] + "MPIDR" + body[mp.end():]).split(",")]
        mpidr = (aff[0] << 32) | (aff[1] << 16) | (aff[2] << 8) | aff[3]
        out.append((int(args[0], 0), int(args[1], 0), mpidr,
                    args[3] == "EFI_ACPI_6_3_GIC_ENABLED", int(args[10], 0)))
    return out


def _dsdt_containers():
    """{container _UID: [processor _UID, ...]} of the clusters under \\_SB.SOC."""
    soc = _block(DSDT.read_text(), "Device(SOC)")
    out = {}
    for name in re.findall(r"Device\((CLU\d)\)", soc):
        clu = _block(soc, f"Device({name})")
        uid = int(re.search(r"Name\(_UID, (0x[0-9A-Fa-f]+|\d+)\)", clu).group(1), 0)
        out[uid] = [int(u, 0) for u in re.findall(
            r"Device\(CPU\d\)\s*\{\s*Name\(_HID, \"ACPI0007\"\)\s*Name\(_UID, (0x[0-9A-Fa-f]+|\d+)\)", clu)]
    return out


# ---------------------------------------------------------------- source contracts


def test_build_selects_the_vgic_and_madt_frames_match_m1n1():
    assert re.search(r"^\s*AIC_BUILD\s*=\s*FALSE", (J613 / "MacBookAirM3J613.dsc").read_text(), re.M)
    assert "BLD_*_AIC_BUILD=FALSE" in (ROOT / "scripts/build-standalone.sh").read_text()
    p = _pcds()
    vgic = M1N1 / "hv_vgic.c"
    assert p["PcdGicDistributorBase"] == _define(vgic, "DIST_BASE_42_BIT")
    assert p["PcdGicRedistributorsBase"] == _define(vgic, "REDIST_BASE_42_BIT")
    t8122 = vgic.read_text()
    t8122 = t8122[t8122.index("case T8122:"):]
    t8122 = t8122[:t8122.index("break;")]
    assert "DIST_BASE_42_BIT" in t8122 and "ITS_BASE_42_BIT" in t8122
    num_cpus = int(re.search(r"num_cpus = (\d+);", t8122).group(1))
    assert p["PcdCoreCount"] == num_cpus == 8

    madt = MADT.read_text()
    # GICR discovery range = one 128 KiB frame (RD + SGI) per vCPU, as hv_vgic maps them
    assert "0x20000 * FixedPcdGet32(PcdCoreCount)" in madt
    assert _define(M1N1 / "hv_vgic_redist.h", "HV_VGIC_REDIST_STRIDE") == 0x20000
    assert "EFI_ACPI_6_0_GIC_DISTRIBUTOR_INIT(0, FixedPcdGet64 (PcdGicDistributorBase), 0, 3)" in madt
    its = int(re.search(r"MADT_GIC_ITS_INIT\(0, (0x[0-9A-Fa-f]+)\)", madt).group(1), 16)
    assert its == _define(vgic, "ITS_BASE_42_BIT")

    # and UEFI maps the frames ArmGicDxe touches
    mm = (T8122 / "Include/Library/T8122FamilyVirtualMemoryMapDefines.h").read_text()
    for base in (p["PcdGicDistributorBase"], p["PcdGicRedistributorsBase"], its):
        assert re.search(rf"0x{base:X}ULL", mm), hex(base)


def test_madt_gicc_topology_is_the_m3():
    gicc = _gicc_entries()
    assert len(gicc) == 8 and all(e[3] for e in gicc)
    assert sorted(e[1] for e in gicc) == list(range(8))
    assert all(gid == uid for gid, uid, *_ in gicc)
    # ACPI 6.5 5.2.12.14: the boot CPU first; iBoot starts the M3 on P-core 0x10100
    assert gicc[0][2] == 0x10100
    by_mpidr = {e[2]: e[4] for e in gicc}
    assert by_mpidr == {**{m: 0 for m in range(4)}, **{0x10100 + m: 1 for m in range(4)}}


def test_dsdt_processor_containers_match_the_madt_clusters():
    gicc = {uid: (mpidr, eff) for _, uid, mpidr, _, eff in _gicc_entries()}
    clusters = _dsdt_containers()
    assert sorted(u for cpus in clusters.values() for u in cpus) == list(range(8))
    for cpus in clusters.values():
        assert len({gicc[u][0] >> 8 for u in cpus}) == 1  # one MPIDR Aff1 cluster each
    soc_uid = re.search(r"Device\(SOC\)\s*\{[^}]*?Name\(_UID, (\w+)\)", DSDT.read_text()).group(1)
    soc_uid = {"Zero": 0, "One": 1}[soc_uid] if soc_uid in ("Zero", "One") else int(soc_uid, 0)
    # the PPTT cluster IDs name CLU0/CLU1, so their _UIDs must differ from the SoC container's
    assert soc_uid not in clusters


def test_pptt_cluster_ids_are_the_dsdt_container_uids():
    """ACPI 6.5 5.2.30.1: a processor hierarchy node with a valid ACPI Processor ID that
    stands for a group of processors carries the _UID of the matching processor container."""
    src = PPTT.read_text()
    m = re.search(r"#define PPTT_CLUSTER_UID\(DieId, ClusterId\)\s+(.+)", src)
    assert m, "cluster IDs must come from PPTT_CLUSTER_UID"
    cluster_uid = eval("lambda DieId, ClusterId: " + m.group(1))
    m = re.search(r"#define PPTT_CPU_UID\(DieId, ClusterId, CpuId\)\s+(.+)", src)
    cpu_uid = eval("lambda DieId, ClusterId, CpuId: " + m.group(1).replace("CLUSTER_CORE_COUNT", "4"))
    want = {cluster_uid(0, c): [cpu_uid(0, c, i) for i in range(4)] for c in range(2)}
    assert want == _dsdt_containers()
    die = _block(src, "#define DIE_INIT")
    assert "PPTT_PROCESSOR_HETEROGENEOUS_PACKAGE_FLAGS" in die
    flags = _block(src, "#define PPTT_PROCESSOR_HETEROGENEOUS_PACKAGE_FLAGS")
    assert "IMPLEMENTATION_NOT_IDENTICAL" in flags and "PACKAGE_PHYSICAL" in flags


def test_gtdt_timer_gsivs_are_the_ppis_m1n1_injects():
    p = _pcds()
    gtdt = GTDT.read_text()
    assert "FixedPcdGet32 (PcdArmArchTimerIntrNum),                              // UINT32  NonSecurePL1TimerGSIV" in gtdt
    assert "FixedPcdGet32 (PcdArmArchTimerVirtIntrNum),                                     // UINT32  VirtualTimerGSIV" in gtdt
    exc = (M1N1 / "hv_exc.c").read_text()
    injected = sorted(int(v) for v in re.findall(r"\.vintid = (\d+),", exc))
    assert injected == sorted([p["PcdArmArchTimerIntrNum"], p["PcdArmArchTimerVirtIntrNum"]]) == [17, 18]


def test_pci_root_ecam_and_window_match_m1n1():
    p = _pcds()
    ecam = int(re.search(r"(0x[0-9A-Fa-f]+), // BaseAddress", MCFG.read_text()).group(1), 16)
    assert ecam == p["PcdPciExpressBaseAddress"] == int(LAYOUT["pci_ecam"], 16)
    assert f".pci_ecam_base = 0x{ecam:x}ULL" in (M1N1 / "hv_launch_golden_j613.c").read_text()
    assert re.search(r"0x00,\s+// EndBusNumber", MCFG.read_text())
    asl = DSDT.read_text()
    res0 = _block(asl, "Device(RES0)")
    assert f"0x{ecam:016X}, // Min" in res0 and f"0x{ecam + 0xFFFFF:016X}, // Max" in res0
    acpi_dxe = (MU / "Silicon/Apple/AppleSiliconPkg/Drivers/AcpiPlatformDxe/AcpiPlatform.c").read_text()
    assert f"0x{ecam:x}, 0x100000, EFI_MEMORY_UC" in acpi_dxe
    pci0 = _block(asl, "Device(PCI0)")
    assert re.search(r"0x0000,\s+// Max bus", pci0)  # MCFG covers bus 0 only
    win = int(LAYOUT["pci_bar_window"], 16)
    assert win == p["PcdPciMmio64Base"]
    assert f"0x{win:016X}, // Min" in pci0
    assert f"0x{win + p['PcdPciMmio64Size'] - 1:016X}, // Max" in pci0


def test_dbg2_is_the_m1n1_pl011_page_and_com0_the_uart():
    p = _pcds()
    dbg2 = DBG2.read_text()
    assert re.search(r"0x3, /\* ARM PL011", dbg2)
    assert "(FixedPcdGet64 (PcdAppleUartBase) + 0x1000)" in dbg2
    vuart = (M1N1 / "hv_vuart.c").read_text()
    assert "if (addr & 0x1000)\n        return pl011_reg(addr & 0xfff, val, write);" in vuart
    com0 = _block(DSDT.read_text(), "Device(COM0)")
    assert f"0x{p['PcdAppleUartBase']:016X},   // AddressMinimum" in com0


def test_xhc1_matches_the_m1n1_route_and_layout():
    xhc = _block(DSDT.read_text(), "Device(XHC1)")
    base = int(LAYOUT["xhci_base"], 16)
    assert f"0x{base:016X}, // Min" in xhc
    gsiv = int(re.search(r"Interrupt\(ResourceConsumer, Level, ActiveHigh, Exclusive\) \{ (\d+) \}", xhc).group(1))
    routes = (M1N1 / "hv_irq_routes.c").read_text()
    t8122 = routes[routes.index("routes_t8122[]"):]
    assert re.search(rf"\{{\.hw_irq = 1030, \.vintid = {gsiv}, \.level = true\}}", t8122[:t8122.index("};")])


def test_fadt_is_hw_reduced_psci_over_smc_with_the_right_minor_version():
    fadt = FADT.read_text()
    assert "EFI_ACPI_6_4_FIXED_ACPI_DESCRIPTION_TABLE_MINOR_REVISION, //Minor revision" in fadt
    assert "EFI_ACPI_6_4_HW_REDUCED_ACPI" in fadt
    assert "((EFI_ACPI_6_4_ARM_PSCI_COMPLIANT))," in fadt  # no PSCI_USE_HVC: SMC conduit
    dsc = (MU / "Silicon/Apple/AppleSiliconPkg/AppleSiliconPkg.dsc.inc").read_text()
    assert "PcdMonitorConduitHvc|TRUE" not in dsc  # UEFI's own PSCI calls use SMC too
    psci = (M1N1 / "hv_psci.c").read_text()
    assert "case PSCI_SYSTEM_RESET_FUNCTION_ID:" in psci


# ---------------------------------------------------------------- binary check


def _headers():
    for base in filter(None, (os.environ.get("J613_MU_HEADERS"), str(MU))):
        base = pathlib.Path(base)
        need = [base / "MU_BASECORE/MdePkg/Include/Base.h",
                base / "Common/TIANO/EmbeddedPkg/Include/Library/AcpiLib.h"]
        if all(n.exists() for n in need):
            return base
    return None


@pytest.fixture(scope="module")
def tables(tmp_path_factory):
    hdr = _headers()
    cc, objcopy = shutil.which("gcc") or shutil.which("cc"), shutil.which("objcopy")
    if hdr is None or cc is None or objcopy is None:
        pytest.skip("Mu headers (MU_BASECORE etc.) or gcc/objcopy not available")
    p = _pcds()
    defs = [f"-D_PCD_VALUE_{k}={v:#x}ULL" for k, v in p.items()]
    defs += ["-D_PCD_VALUE_PcdAcpiDefaultOemRevision=0x8122U",
             "-D_PCD_VALUE_PcdAcpiDefaultCreatorRevision=1U"]
    inc = [f"-I{hdr / d}" for d in ("MU_BASECORE/MdePkg/Include", "MU_BASECORE/MdePkg/Include/AArch64",
                                    "MU_BASECORE/MdeModulePkg/Include", "Common/TIANO/EmbeddedPkg/Include",
                                    "Silicon/ARM/TIANO/ArmPkg/Include")]
    inc.append(f"-I{MU / 'Silicon/Apple/AppleSiliconPkg/Include'}")
    out = tmp_path_factory.mktemp("acpi")
    blobs = {}
    for src in (MADT, PPTT, GTDT, FADT, MCFG, DBG2):
        obj = out / (src.stem + ".o")
        raw = out / (src.stem + ".bin")
        res = subprocess.run([cc, "-x", "c", "-c", "-w", "-fshort-wchar", "-fno-common", *inc, *defs,
                              "-include", "Uefi.h", "-include", "Library/PcdLib.h",
                              "-o", str(obj), str(src)], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr
        subprocess.run([objcopy, "-O", "binary", "-j", ".data", "-j", ".rodata", str(obj), str(raw)],
                       check=True)
        data = raw.read_bytes()
        sig, length, rev = struct.unpack_from("<4sIB", data)
        assert length <= len(data), src.name
        blobs[sig.decode()] = (rev, data[:length])
    return blobs


def _subtables(data, start):
    off = start
    while off < len(data):
        typ, ln = data[off], data[off + 1]
        assert ln >= 2 and off + ln <= len(data), f"bad subtable at {off:#x}"
        yield off, typ, data[off:off + ln]
        off += ln


def test_binary_madt(tables):
    rev, madt = tables["APIC"]
    assert rev == 5  # ACPI 6.3 MADT: 80-byte GICC
    gicc, other = [], {}
    for _, typ, st in _subtables(madt, 44):
        if typ == 0x0B:
            assert len(st) == 80
            # ACPI 6.5 Table 5.37: GICC structure, 80 bytes
            (_, _, _, cpuif, uid, flags, _, pmu, _, base, _, _, vgic, gicr, mpidr, eff, _, _) = \
                struct.unpack_from("<BBHIIIIIQQQQIQQBBH", st)
            assert base == 0 and gicr == 0  # GICv3: frames via GICD/GICR structures
            gicc.append((uid, mpidr, flags & 1, eff))
        else:
            other.setdefault(typ, []).append(st)
    assert [g[1] for g in gicc][0] == 0x10100
    assert sorted(g[0] for g in gicc) == list(range(8)) and all(g[2] for g in gicc)
    (gicd,) = other[0x0C]
    assert struct.unpack_from("<Q", gicd, 8)[0] == _define(M1N1 / "hv_vgic.c", "DIST_BASE_42_BIT")
    assert gicd[20] == 3  # GIC version
    (gicr,) = other[0x0E]
    base, length = struct.unpack_from("<QI", gicr, 4)
    assert base == _define(M1N1 / "hv_vgic.c", "REDIST_BASE_42_BIT")
    assert length == _define(M1N1 / "hv_vgic_redist.h", "HV_VGIC_REDIST_STRIDE") * 8
    (its,) = other[0x0F]
    assert struct.unpack_from("<Q", its, 8)[0] == _define(M1N1 / "hv_vgic.c", "ITS_BASE_42_BIT")
    assert set(other) == {0x0C, 0x0E, 0x0F}


def _pptt_nodes(pptt):
    """{offset: ('proc', flags, parent, acpi_id, [resources]) | ('cache', fields...)}"""
    nodes = {}
    for off, typ, st in _subtables(pptt, 36):
        if typ == 0:
            _, ln, _, flags, parent, acpi_id, nres = struct.unpack_from("<BBHIIII", st)
            assert ln == 20 + 4 * nres
            res = list(struct.unpack_from(f"<{nres}I", st, 20))
            nodes[off] = ("proc", flags, parent, acpi_id, res)
        else:
            assert typ == 1 and len(st) == 28  # ACPI 6.5 Table 5.160, revision 3 (Cache ID)
            _, _, _, flags, nxt, size, sets, ways, attr, line, cid = struct.unpack_from("<BBHIIIIBBHI", st)
            nodes[off] = ("cache", flags, nxt, size, sets, ways, attr, line, cid)
    return nodes


def test_binary_pptt(tables):
    _, madt = tables["APIC"]
    eff = {}
    for _, typ, st in _subtables(madt, 44):
        if typ == 0x0B:
            uid = struct.unpack_from("<I", st, 8)[0]
            eff[uid] = st[76]  # Processor Power Efficiency Class
    rev, pptt = tables["PPTT"]
    assert rev == 3
    all_nodes = _pptt_nodes(pptt)
    nodes = {o: n[1:4] for o, n in all_nodes.items() if n[0] == "proc"}
    leaves = {o: n for o, n in nodes.items() if n[0] & 0x8}
    assert sorted(n[2] for n in leaves.values()) == list(range(8))
    groups = {}
    for _, parent, uid in leaves.values():
        groups.setdefault(parent, []).append(uid)
    containers = _dsdt_containers()
    for parent, uids in groups.items():
        flags, grand, acpi_id = nodes[parent]
        assert flags & 0x2, "cluster ACPI Processor ID must be valid"
        assert sorted(containers[acpi_id]) == sorted(uids), (acpi_id, uids)
        assert bool(flags & 0x10) == (len({eff[u] for u in uids}) == 1)
        pflags, pparent, _ = nodes[grand]
        assert pflags & 0x1 and pparent == 0
        assert not pflags & 0x10, "M3 package mixes P and E cores: not identical"


# Asahi Linux t8122.dtsi (GPL-2.0+ OR MIT, facts only): per-core L1 and per-cluster L2 sizes.
T8122_CACHES = {0: {"L1I": 0x20000, "L1D": 0x10000, "L2": 0x400000},     # Sawtooth E (eff 0)
                1: {"L1I": 0x30000, "L1D": 0x20000, "L2": 0x1000000}}    # Everest P (eff 1)


def test_binary_pptt_caches_are_the_t8122_hierarchy(tables):
    """ACPI 6.5 5.2.30.2: each core owns an L1I and an L1D whose next level is its cluster's
    unified L2; the L2 is a private resource of the cluster node and the last level here.
    Only size, type and cache ID are claimed valid (flags 0x1 | 0x10 | 0x80)."""
    _, madt = tables["APIC"]
    eff = {}
    for _, typ, st in _subtables(madt, 44):
        if typ == 0x0B:
            eff[struct.unpack_from("<I", st, 8)[0]] = st[76]
    _, pptt = tables["PPTT"]
    nodes = _pptt_nodes(pptt)
    caches = {o: n for o, n in nodes.items() if n[0] == "cache"}
    assert len(caches) == 2 + 8 * 2
    ids = [n[8] for n in caches.values()]
    assert 0 not in ids and len(set(ids)) == len(ids)
    referenced = []
    for off, n in nodes.items():
        if n[0] != "proc":
            continue
        _, flags, parent, uid, res = n
        referenced += res
        if flags & 0x8:  # core
            kinds = {}
            for r in res:
                c = caches[r]
                kinds[(c[6] >> 2) & 3] = c
            assert set(kinds) == {0, 1}, "one L1D (type 0) and one L1I (type 1) per core"
            want = T8122_CACHES[eff[uid]]
            assert kinds[1][3] == want["L1I"] and kinds[0][3] == want["L1D"]
            l2s = {c[2] for c in kinds.values()}
            assert len(l2s) == 1
            (l2,) = l2s
            assert nodes[parent][4] == [l2], "the L1s lead to the cluster's own L2"
            assert caches[l2][3] == want["L2"] and caches[l2][2] == 0
            assert (caches[l2][6] >> 2) & 3 == 2  # unified
        elif flags & 0x2 and parent:  # cluster
            assert len(res) == 1
        else:  # package
            assert res == []
    assert sorted(referenced) == sorted(caches), "every cache node is somebody's private resource"
    for c in caches.values():
        flags, nxt, size, sets, ways, attr, line = c[1:8]
        assert flags == 0x91
        assert sets * ways * line == size  # placeholders stay self-consistent


def test_binary_gtdt(tables):
    rev, gtdt = tables["GTDT"]
    assert rev == 3 and len(gtdt) == 104  # ACPI 6.5 GTDT
    cnt_ctl, _, s_gsiv, _, ns_gsiv, ns_flags, v_gsiv, v_flags = struct.unpack_from("<QIIIIIII", gtdt, 36)
    assert cnt_ctl == 0xFFFFFFFFFFFFFFFF
    assert (ns_gsiv, v_gsiv) == (17, 18) and ns_flags == v_flags == 0  # level, active high
    cnt_read, count, offset = struct.unpack_from("<QII", gtdt, 80)
    assert cnt_read == 0xFFFFFFFFFFFFFFFF and count == 0 and offset == len(gtdt)


def test_binary_fadt(tables):
    rev, fadt = tables["FACP"]
    assert rev == 6 and len(fadt) == 276
    flags = struct.unpack_from("<I", fadt, 112)[0]
    assert flags & (1 << 20) and flags & (1 << 21)  # HW_REDUCED_ACPI, LOW_POWER_S0_IDLE
    arm_boot = struct.unpack_from("<H", fadt, 129)[0]
    assert arm_boot == 0x1  # PSCI compliant, SMC conduit
    assert fadt[131] == 4  # FADT minor version: 6.4 layout


def test_binary_mcfg_and_dbg2(tables):
    _, mcfg = tables["MCFG"]
    base, seg, start, end = struct.unpack_from("<QHBB", mcfg, 44)
    assert (base, seg, start, end) == (int(LAYOUT["pci_ecam"], 16), 0, 0, 0)
    _, dbg2 = tables["DBG2"]
    info_off, count = struct.unpack_from("<II", dbg2, 36)
    assert count == 1
    dev = dbg2[info_off:]
    _, length, nregs, ns_len, ns_off, _, _, ptype, psub, _, bar_off, size_off = \
        struct.unpack_from("<BHBHHHHHHHHH", dev)
    assert (ptype, psub, nregs) == (0x8000, 0x3, 1)
    space, width, _, access, addr = struct.unpack_from("<BBBBQ", dev, bar_off)
    assert space == 0 and addr == _pcds()["PcdAppleUartBase"] + 0x1000
    assert struct.unpack_from("<I", dev, size_off)[0] == 0x1000
    assert dev[ns_off:ns_off + ns_len] == b"\\_SB.COM0\0"
    assert max(bar_off + 12, size_off + 4, ns_off + ns_len) <= length


# ---------------------------------------------------------------- AcpiPlatform.c host switch

ACPI_PLATFORM = MU / "Silicon/Apple/AppleSiliconPkg/Drivers/AcpiPlatformDxe/AcpiPlatform.c"
STUBS = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uint8_t UINT8; typedef size_t UINTN; typedef void VOID;
#define STATIC static
#define CONST const
#define IN
#define OUT
#define DEBUG(x) do { } while (0)
#define SIGNATURE_32(a, b, c, d) ((uint32_t)(a) | ((uint32_t)(b) << 8) | ((uint32_t)(c) << 16) | ((uint32_t)(d) << 24))
#define CompareMem memcmp
typedef struct { uint32_t Signature, Length; uint8_t Rest[28]; } EFI_ACPI_DESCRIPTION_HEADER;
typedef struct { int unused; } dt_node_t;
static dt_node_t chosen;
static dt_node_t *dt_get(const char *path) { return strcmp(path, "chosen") ? NULL : &chosen; }
static const void *dt_prop(dt_node_t *n, const char *name, size_t *len) {
  (void)n; *len = 0; return strcmp(name, "wom-avhd-off") ? NULL : "";
}
"""
MAIN = r"""
int main(int argc, char **argv) {
  FILE *f = fopen(argv[1], "rb"); static UINT8 buf[1 << 16];
  size_t n = fread(buf, 1, sizeof buf, f); fclose(f);
  AcpiPlatformApplyHostSwitches(buf, n);
  fwrite(buf, 1, n, stdout);
  return 0;
}
"""


@pytest.fixture(scope="module")
def avhd_switch(tmp_path_factory):
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        pytest.skip("no C compiler")
    src = ACPI_PLATFORM.read_text()
    start = src.index("STATIC\nVOID\nAcpiPlatformApplyHostSwitches (")
    body = _block(src, "STATIC\nVOID\nAcpiPlatformApplyHostSwitches (")
    out = tmp_path_factory.mktemp("avhd")
    (out / "t.c").write_text(STUBS + src[start:start + len(body)] + MAIN)
    res = subprocess.run([cc, "-w", "-o", str(out / "t"), str(out / "t.c")], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    def run(table):
        (out / "in.bin").write_bytes(table)
        return subprocess.run([str(out / "t"), str(out / "in.bin")], capture_output=True, check=True).stdout
    return run


STA_0F = bytes([0x08]) + b"_STA" + bytes([0x0A, 0x0F])


def _dsdt(aml):
    return b"DSDT" + struct.pack("<I", 36 + len(aml)) + bytes(28) + aml


def test_avhd_off_hides_the_apple0613_device(avhd_switch):
    aml = bytes(16) + b"\x08_HID\x0dAPPL0613\x00" + STA_0F + bytes(16) + STA_0F
    patched = avhd_switch(_dsdt(aml))
    i = 36 + 16 + 15
    assert patched[i:i + 7] == STA_0F[:-1] + b"\x00"
    assert patched[-7:] == STA_0F  # only the AVHD's _STA


def test_avhd_off_leaves_a_dsdt_without_the_device_alone(avhd_switch):
    """Regression: with no APPL0613 the HID scan ran off the end and the _STA scan then
    started at Size - 8, zeroing a Name(_STA, 0x0F) that ends the table (another device's)."""
    for tail in (STA_0F, STA_0F + b"\x00"):
        table = _dsdt(bytes(32) + tail)
        assert avhd_switch(table) == table


def test_rtc_resolution_is_one_hz():
    """UEFI 2.10 8.3.1: EFI_TIME_CAPABILITIES.Resolution is the clock's reporting rate in
    counts per second. The lib returns whole seconds (Nanosecond = 0), so it is 1, not the
    24 MHz counter frequency Windows would otherwise take as the RTC's resolution."""
    rtc = (MU / "Silicon/Apple/AppleSiliconPkg/Library/VirtualRealTimeClockLib/VirtualRealTimeClockLib.c").read_text()
    assert re.findall(r"Capabilities->Resolution\s*=\s*([^;]+);", rtc) == ["1"]


# ---------------------------------------------------------------- SMBIOS identity

SMBIOS_DXE = MU / "Silicon/Apple/AppleSiliconPkg/Drivers/SmbiosInfoDxe"
APPLE_DEC = MU / "Silicon/Apple/AppleSiliconPkg/AppleSiliconPkg.dec"


def _string_pcds(*paths):
    """Last value wins, in include order, of every VOID*/UINT16 PCD set in these DSC files."""
    out = {}
    for path in paths:
        for line in path.read_text().splitlines():
            m = re.match(r'\s*gAppleSiliconPkgTokenSpaceGuid\.(PcdSmbios\w+)\|("[^"]*"|\d+)', line)
            if m:
                out[m.group(1)] = m.group(2).strip('"') if m.group(2).startswith('"') else int(m.group(2))
    return out


def test_smbios_reads_every_identity_pcd_it_declares():
    src = (SMBIOS_DXE / "SmbiosInfoDxe.c").read_text()
    inf = (SMBIOS_DXE / "SmbiosInfoDxe.inf").read_text()
    dec = APPLE_DEC.read_text()
    used = set(re.findall(r"(?:PcdGetPtr|FixedPcdGet16) \((PcdSmbios\w+)\)", src))
    assert used == {"PcdSmbiosSystemModel", "PcdSmbiosSystemModelNumber", "PcdSmbiosSystemSku",
                    "PcdSmbiosSystemFamily", "PcdSmbiosCpuModel", "PcdSmbiosCpuIdentifier",
                    "PcdSmbiosCpuMaxSpeedMhz"}
    for pcd in used:
        assert f"gAppleSiliconPkgTokenSpaceGuid.{pcd}\n" in inf, pcd
        assert re.search(rf"gAppleSiliconPkgTokenSpaceGuid\.{pcd}\|", dec), pcd
    # string slots: Type 1 has six strings, Type 4 four; the code writes inside them
    t1 = re.search(r"CHAR8 \*mSysInfoType1Strings\[\] = \{(.*?)\};", src, re.S).group(1)
    t4 = re.search(r"CHAR8 \*mProcessorInfoType4Strings\[\] = \{(.*?)\};", src, re.S).group(1)
    assert t1.count('"') == 12 and t4.count('"') == 8
    assert max(int(i) for i in re.findall(r"mSysInfoType1Strings\[(\d)\] =", src)) <= 5
    assert max(int(i) for i in re.findall(r"mProcessorInfoType4Strings\[(\d)\] =", src)) <= 3
    # an empty PCD string must not end the string set early
    assert src.count("SmbiosPcdString (PcdGetPtr") == 6


def test_j613_smbios_identity_is_the_m3_air():
    pcds = _string_pcds(APPLE_DEC, MU / "Platform/MacBookAirFamilyPkg/MacBookAirFamily.dsc.inc",
                        T8122 / "T8122FamilyPkg.dsc.inc", J613 / "MacBookAirM3J613.dsc")
    assert pcds["PcdSmbiosSystemModel"] == "MacBook Air (13-inch, M3, 2024)"
    assert pcds["PcdSmbiosSystemModelNumber"] == "Mac15,12"  # m1n1 on this machine (EXP 2026-11-05)
    assert pcds["PcdSmbiosSystemFamily"] == "MacBook Air"
    assert pcds["PcdSmbiosSystemSku"] == "J613"
    assert (pcds["PcdSmbiosCpuModel"], pcds["PcdSmbiosCpuIdentifier"]) == ("Apple M3", "T8122")
    # Asahi t8122.dtsi everest_opp opp20 = 4056 MHz, the M3's top operating point
    assert pcds["PcdSmbiosCpuMaxSpeedMhz"] == 4056
    for v in pcds.values():
        assert v != "" and (not isinstance(v, str) or (v.isascii() and len(v) < 64))
    assert "Mac15,12" in (ROOT / "investigation/EXPERIMENTS.md").read_text()
