"""Mu reserves live coprocessor log segments (ADT segment-ranges flag 0xA, the DCP/DCPEXT
__OS_LOG rings a running coprocessor keeps writing) that lie in the RAM handed to Windows.

The parsing/clipping is a pure header (T8122FamilyPkg/Include/Library/LiveLogRanges.h),
compiled here against stdint shims; the MemoryInitPeiLib glue is checked by source contract.
"""
import pathlib
import re
import shutil
import struct
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
HDR = ROOT / "mu/Silicon/Apple/T8122FamilyPkg/Include/Library/LiveLogRanges.h"
PEI = ROOT / "mu/Silicon/Apple/T8122FamilyPkg/Library/MemoryInitPeiLib/MemoryInitPeiLib.c"
INF = PEI.with_suffix(".inf")
M1N1 = ROOT / "m1n1_windows/src"

HARNESS = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
typedef uint64_t UINT64; typedef uint32_t UINT32; typedef uint8_t UINT8; typedef size_t UINTN;
typedef unsigned char BOOLEAN;
#define TRUE 1
#define FALSE 0
#define STATIC static
#define CONST const
#define IN
#define OUT
#include "LiveLogRanges.h"
int main(int argc, char **argv) {
    /* stdin: hex bytes of a segment-ranges value; argv: window base, size */
    static UINT8 buf[4096]; size_t n = 0; unsigned v;
    while (n < sizeof(buf) && scanf("%2x", &v) == 1) buf[n++] = (UINT8)v;
    UINT64 wb = strtoull(argv[1], 0, 0), ws = strtoull(argv[2], 0, 0);
    for (UINTN i = 0; i < n / LIVE_LOG_ENTRY_SIZE + 1; i++) {
        UINT64 b, s, cb, cs;
        if (!LiveLogRange(buf, n, i, &b, &s)) continue;
        if (LiveLogClip(b, s, wb, ws, &cb, &cs)) printf("%zu 0x%llx 0x%llx\n", i, (unsigned long long)cb, (unsigned long long)cs);
        else printf("%zu out\n", i);
    }
    (void)argc; return 0;
}
"""

GUEST = (0x10050000000, 0x1F0000000)  # J613 guest layout phys_base and a 7.75 GiB window


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    if shutil.which("cc") is None:
        pytest.skip("no C compiler")
    d = tmp_path_factory.mktemp("livelog")
    (d / "t.c").write_text(HARNESS)
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(HDR.parent),
                    str(d / "t.c"), "-o", str(d / "t")], check=True)
    return d / "t"


def seg(phys, size, flags, iova=0x1000, remap=None):
    return struct.pack("<QQQII", phys, iova, phys if remap is None else remap, size, flags)


def run(exe, data, window=GUEST):
    out = subprocess.run([str(exe), hex(window[0]), hex(window[1])], input=data.hex(),
                         capture_output=True, text=True, check=True).stdout.split("\n")
    return [l for l in out if l]


def test_only_flag_0xa_entries_are_live_logs(exe):
    data = (seg(0x10060000000, 0x400000, 1)            # __TEXT
            + seg(0x10061000000, 0x24000, 0xA)         # __OS_LOG, 144 KiB
            + seg(0x10062000000, 0x100000, 3))         # __DATA
    assert run(exe, data) == ["1 0x10061000000 0x24000"]


def test_unaligned_log_is_widened_to_16k_pages(exe):
    assert run(exe, seg(0x10061001000, 0x1000, 0xA)) == ["0 0x10061000000 0x4000"]


def test_outside_and_partly_inside_the_window(exe):
    base, size = GUEST
    data = (seg(0x10000000000 + 0x120000, 0x24000, 0xA)   # below: m1n1 stage-1 area
            + seg(base - 0x4000, 0x8000, 0xA)             # straddles the window start
            + seg(base + size + 0x4000, 0x4000, 0xA))     # above
    assert run(exe, data) == ["0 out", f"1 {hex(base)} 0x4000", "2 out"]


def test_rejects_empty_huge_wrapping_and_truncated_entries(exe):
    data = (seg(0x10061000000, 0, 0xA) + seg(0x10061000000, 0x2000000, 0xA)
            + seg(0xFFFFFFFFFFFFC000, 0x4000, 0xA))
    assert run(exe, data) == []
    assert run(exe, seg(0x10061000000, 0x4000, 0xA)[:31]) == []


def test_flag_matches_m1n1_and_the_glue_reserves_inside_system_memory():
    assert re.search(r"#define DISPLAY_SEG_FLAGS_OSLOG 0xau", (M1N1 / "display_facts.h").read_text())
    assert "#define LIVE_LOG_FLAG        0xAu" in HDR.read_text()
    pei = PEI.read_text()
    assert '"segment-ranges"' in pei and "LiveLogScanProp" in pei
    body = pei[pei.index("LiveLogScanProp (\n"):]
    body = body[:body.index("\n}\n")]
    assert "LiveLogClip (Base, Size, Scan->MemoryBase, Scan->MemorySize" in body
    assert "ReserveMemoryRegion (ClipBase, (UINT32)ClipSize)" in body
    scan = pei.index("dt_parse ((dt_node_t *)FixedPcdGet64 (PcdAdtPointer), 0")
    # after the system memory HOBs exist, before the MMU tables are built
    assert pei.index("reserving framebuffer") < scan < pei.index("InitMmu (MemoryTable);")
    assert "gAppleSiliconPkgTokenSpaceGuid.PcdAdtPointer" in INF.read_text()
