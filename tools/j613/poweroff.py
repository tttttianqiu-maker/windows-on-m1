"""`j613 poweroff` switch: what Windows "Shut down" (PSCI SYSTEM_OFF) does on the Air.

firmware/poweroff (written by scripts/j613) or J613_POWEROFF in the environment:
  absent / "off" -> 0 reboot (the default; m1n1 flush_and_reboot, the watcher restarts the run)
  "on" / empty   -> 1 real power-off: m1n1 writes SMC MBSE 'offw', PMU boot_stage 0,
                      PMU shutdown_flag, NTAP 0, MBSE 'off1' (Linux macsmc-reboot order) and
                      falls back to the reboot on any failure ("poweroff: failed at ...")
m1n1: P_HV_POWEROFF_MODE (src/hv_poweroff.c). With it on, follow mode does not restart
after a shutdown: the Air is off. docs/J613-LID.md.
"""

from pathlib import Path

OFF, ON = 0, 1

_WORDS = {"": ON, "1": ON, "on": ON, "0": OFF, "off": OFF}


def parse(text):
    """Mode for the contents of the switch; ValueError for anything else."""
    word = (text or "").strip().lower()
    if word not in _WORDS:
        raise ValueError(f"poweroff: unknown mode {text!r} (on or off)")
    return _WORDS[word]


def mode_from(env, firmware_dir):
    """The mode a run uses: the environment wins over firmware/poweroff."""
    if env.get("J613_POWEROFF") is not None:
        return parse(env["J613_POWEROFF"])
    switch = Path(firmware_dir) / "poweroff"
    if not switch.exists():
        return OFF
    return parse(switch.read_text())


def describe(mode):
    return {OFF: "off (Shut down reboots the Air)", ON: "on (Shut down turns the Air off)"}[mode]
