"""`j613 cpu` switch: which m1n1 CPU clock mode a run asks for.

firmware/cpu (written by scripts/j613) or J613_CPU in the environment:
  absent          -> 0 off (the default: m1n1 leaves the T8122 clusters at iBoot's clocks)
  "fixed" / empty -> 1 cpufreq_init() sets E 5 = 2268 MHz and P 6 = 2172 MHz once
                       (the behaviour of m1n1 364e33d)
  "auto"          -> 2 fixed, then m1n1's governor: each cluster's P-state follows the
                       guest load (time in WFI), capped by the SMC CPU die temperatures
                       (>= 95 C steps down, >= 105 C lowest state; read-only)
m1n1: P_HV_CPUFREQ_MODE 0xc26 (src/hv_cpufreq.c, src/cpufreq_gov.c), set before run_uefi.py's
cpufreq_init(). docs/J613-GLASS-R3-cpufreq.md.
"""

from pathlib import Path

OFF, FIXED, AUTO = 0, 1, 2

_WORDS = {"": FIXED, "1": FIXED, "fixed": FIXED, "2": AUTO, "auto": AUTO,
          "0": OFF, "off": OFF}


def parse(text):
    """Mode for the contents of the switch; ValueError for anything else."""
    word = (text or "").strip().lower()
    if word not in _WORDS:
        raise ValueError(f"cpu: unknown mode {text!r} (fixed, auto or off)")
    return _WORDS[word]


def mode_from(env, firmware_dir):
    """The mode a run uses: the environment wins over firmware/cpu."""
    if env.get("J613_CPU") is not None:
        return parse(env["J613_CPU"])
    switch = Path(firmware_dir) / "cpu"
    if not switch.exists():
        return OFF
    return parse(switch.read_text())


def describe(mode):
    return {OFF: "off (iBoot's clocks)",
            FIXED: "fixed (E 2268 MHz, P 2172 MHz)",
            AUTO: "auto (governor: guest load + SMC die temperatures)"}[mode]
