"""`j613 pmp` switch: whether a run asks m1n1 to start the T8122 PMP.

firmware/pmp (written by scripts/j613) or J613_PMP in the environment:
  absent             -> 0 off (the default: m1n1 does not touch the PMP)
  "probe"            -> 1 read-only checks + memcpy benchmark, nothing written
  "start"            -> 2 checks, then start the PMP (one-way until the Air reboots)
  "on" / "floor" / empty
                     -> 3 start + the CPU memory floor (the reason to start it)
m1n1: P_HV_PMP_MODE 0xc27 (src/hv_pmp.c). docs/J613-GLASS-R3-pmp.md.
"""

from pathlib import Path

OFF, PROBE, START, FLOOR = 0, 1, 2, 3

_WORDS = {"0": OFF, "off": OFF, "1": PROBE, "probe": PROBE, "2": START, "start": START,
          "": FLOOR, "3": FLOOR, "on": FLOOR, "floor": FLOOR}


def parse(text):
    """Mode for the contents of the switch; ValueError for anything else."""
    word = (text or "").strip().lower()
    if word not in _WORDS:
        raise ValueError(f"pmp: unknown mode {text!r} (probe, start, on or off)")
    return _WORDS[word]


def mode_from(env, firmware_dir):
    """The mode a run uses: the environment wins over firmware/pmp."""
    if env.get("J613_PMP") is not None:
        return parse(env["J613_PMP"])
    switch = Path(firmware_dir) / "pmp"
    if not switch.exists():
        return OFF
    return parse(switch.read_text())


def describe(mode):
    return {OFF: "off", PROBE: "probe (read-only checks + memcpy benchmark)",
            START: "start (one-way until reboot)",
            FLOOR: "start + CPU memory floor (one-way until reboot)"}[mode]
