"""`j613 m3` switch: opt-in T8122 (M3) CPU tuning, one piece at a time.

firmware/m3-tune (written by scripts/j613) or J613_M3_TUNE in the environment holds one
name (or several, comma/space separated; one at a time is the point):
  absent / "off"  -> 0 (the default: T8122 runs with features_t8122 as before)
  p-chickens      -> T8122 Everest (P-core) chicken bits (src/chickens_everest.c)
  e-chickens      -> T8122 Sawtooth (E-core) chicken bits (src/chickens_sawtooth.c)
  dc-mva          -> HID4/EHID4 DISABLE_DC_MVA + DISABLE_DC_SW_L2_OPS (guest set/way ops)
  siq             -> SIQ_CFG_EL1 = 2
  cntrdir         -> AGTCNTRDIR_EL1/EL12 = 0, copied to the guest CPUs (counter_redirect)
  wfi-ret         -> clear CYC_OVRD_DISABLE_WFI_RET
  nex-pg          -> HID13 reset cycles 12 + HID14 NEX power gating (P cores)
  acc-bp          -> ACC_CFG BP_SLEEP(3)
The bit values match M3_TUNE_* in m1n1_windows/src/mcc_check.h. m1n1: P_HV_M3_TUNE
(0xc2c, src/chickens.c m3_tune_set). The bundle of all of them reset the Air in
EXP-20261107-024. docs/J613-GLASS-R3-mcc.md.
"""

import re
from pathlib import Path

BITS = {
    "p-chickens": 1 << 0,
    "e-chickens": 1 << 1,
    "dc-mva": 1 << 2,
    "siq": 1 << 3,
    "cntrdir": 1 << 4,
    "wfi-ret": 1 << 5,
    "nex-pg": 1 << 6,
    "acc-bp": 1 << 7,
}
ALL = 0xFF


def parse(text):
    """Mask for the contents of the switch; ValueError for an unknown name."""
    mask = 0
    for word in re.split(r"[\s,]+", (text or "").strip().lower()):
        if word in ("", "0", "off"):
            continue
        if word not in BITS:
            raise ValueError(f"m3: unknown tuning {word!r} ({', '.join(BITS)} or off)")
        mask |= BITS[word]
    return mask


def mask_from(env, firmware_dir):
    """The mask a run uses: the environment wins over firmware/m3-tune."""
    if env.get("J613_M3_TUNE") is not None:
        return parse(env["J613_M3_TUNE"])
    switch = Path(firmware_dir) / "m3-tune"
    if not switch.exists():
        return 0
    return parse(switch.read_text())


def describe(mask):
    if not mask:
        return "off"
    return " + ".join(name for name, bit in BITS.items() if mask & bit)
