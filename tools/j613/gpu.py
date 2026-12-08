"""`j613 gpu probe`: the read-only J613 GPU (T8122, AGX G15G) identity report.

Switch file firmware/gpu-probe (written by scripts/j613) or J613_GPU_PROBE=1. run_uefi.py then
asks m1n1 for op 1 of P_HV_GPU (0xc2d): ADT, the loaded GPU firmware's image-info header and
RTKit string (guarded reads of plain DRAM only), and the PMGR power state (read-only).
No GPU/ASC MMIO, no power change. m1n1: src/hv_gpu.c, src/gpu_facts.c. docs/J613-R4-gpu.md.
"""

from pathlib import Path

OP_REPORT = 1

# HV_GPU_F_* (m1n1 src/gpu_facts.h)
FLAGS = {
    0: "report ran",
    1: "sgx node",
    2: "gfx-asc node",
    3: "firmware pre-loaded by iBoot",
    4: "image header read",
    5: "image known (14.8.3 g15g build c0)",
    6: "27.2 segment layout",
    7: "RTKit version read",
    8: "GPU POWERED",
    9: "GPU powered off",
    10: "FIRMWARE IN WINDOWS RAM",
    11: "UAT REGION IN WINDOWS RAM",
    12: "header not readable (not plain DRAM)",
    13: "GUARDED READ FAULTED",
    14: "14.x/26.x segment layout",
}


def enabled(env, firmware_dir):
    value = env.get("J613_GPU_PROBE")
    if value is not None:
        return value.strip().lower() in ("1", "on", "yes", "true")
    return (Path(firmware_dir) / "gpu-probe").exists()


def describe(flags):
    return ", ".join(text for bit, text in FLAGS.items() if flags & (1 << bit)) or "none (old m1n1?)"
