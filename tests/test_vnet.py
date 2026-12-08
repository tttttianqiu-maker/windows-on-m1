"""Builds and runs the host C test of m1n1's virtio-net device model (hv_vnet.c), driven
the way NetKVM drives a modern virtio-pci device: caps, BAR, negotiation, queues, RX/TX,
ISR/INTx, link status, NEEDS_RESET, reset, BAR moves."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "m1n1_windows/src"
DSDT = ROOT / "mu/Platform/MacBookAirM3J613Pkg/AcpiTables/DSDT.asl"


@pytest.mark.skipif(shutil.which("cc") is None, reason="no C compiler")
def test_vnet_device_model(tmp_path):
    exe = tmp_path / "test_vnet"
    subprocess.run(
        ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-DVNET_HOST_TEST",
         "-I", str(ROOT / "tests/c"), "-I", str(SRC),
         str(ROOT / "tests/c/test_vnet.c"), str(SRC / "hv_vnet.c"), str(SRC / "hv_guest_ram.c"), str(SRC / "hv_pci_state.c"),
         "-o", str(exe)],
        check=True)
    out = subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=60)
    assert "all tests passed" in out.stdout



@pytest.mark.skipif(shutil.which("cc") is None, reason="no C compiler")
def test_vnet_device_model_under_sanitizers(tmp_path):
    """Same test under ASan/UBSan: a guest-controlled length that overruns one of hv_vnet.c's
    static buffers fails here even when the plain build happens not to crash."""
    exe = tmp_path / "test_vnet_asan"
    build = subprocess.run(
        ["cc", "-std=c11", "-g", "-DVNET_HOST_TEST", "-fsanitize=address,undefined",
         "-fno-sanitize-recover=all",
         "-I", str(ROOT / "tests/c"), "-I", str(SRC),
         str(ROOT / "tests/c/test_vnet.c"), str(SRC / "hv_vnet.c"), str(SRC / "hv_guest_ram.c"), str(SRC / "hv_pci_state.c"),
         "-o", str(exe)],
        capture_output=True, text=True)
    if build.returncode:
        pytest.skip("compiler has no ASan/UBSan: " + build.stderr[-200:])
    out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-3000:]
    assert "all tests passed" in out.stdout

def test_vnet_interrupt_routing_matches_the_dsdt():
    """hv_vnet.c injects HV_IRQ_SYNTHETIC_VNET_VINTID for 00:01.0 INTA; the DSDT _PRT must
    route device 1 INTA to the same GSIV, and it must not collide with the other synthetic
    lines."""
    routes = (SRC / "hv_irq_routes.h").read_text()
    vintid = int(re.search(r"HV_IRQ_SYNTHETIC_VNET_VINTID (\d+)u", routes).group(1))
    others = {int(v) for v in re.findall(r"HV_IRQ_SYNTHETIC_\w+_VINTID (\d+)u", routes)}
    assert sorted(others).count(vintid) == 1
    prt = re.search(r"Name\(_PRT, Package\(\) \{(.*?)\n\s*\}\)", DSDT.read_text(), re.S).group(1)
    entries = re.findall(r"Package\(\) \{ (0x[0-9A-Fa-f]+), (\d+), Zero, (\d+) \}", prt)
    assert ("0x0001FFFF", "0", str(vintid)) in entries
    assert ("0x0000FFFF", "0", "64") in entries


def test_vnet_bar_window_matches_mu_and_nvme():
    """hv_vnet.c refuses a BAR outside the PCI window or over the NVMe BAR
    (hv_pci_bar_placement_ok); its two sizes must match Mu's window and hv_pci.c."""
    hdr = (SRC / "hv_pci_state.h").read_text()
    window = int(re.search(r"#define HV_PCI_BAR_WINDOW_SIZE\s+(0x[0-9a-fA-F]+)", hdr).group(1), 16)
    nvme = int(re.search(r"#define HV_PCI_NVME_BAR0_SIZE\s+(0x[0-9a-fA-F]+)", hdr).group(1), 16)
    bar0 = int(re.search(r"#define BAR0_SIZE\s+(0x[0-9a-fA-F]+)", (SRC / "hv_pci.c").read_text()).group(1), 16)
    assert nvme == bar0
    dsc = (ROOT / "mu/Silicon/Apple/T8122FamilyPkg/T8122FamilyPkg.dsc.inc").read_text()
    sizes = {int(v, 16) for v in re.findall(r"PcdPciMmio64Size\|(0x[0-9a-fA-F]+)", dsc)}
    assert sizes == {window}
