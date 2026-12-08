"""`j613 display`: the J613 internal display switches and the m1n1 calls behind them.

Switch files in firmware/ (written by scripts/j613), or the environment:
  display-notch / J613_DISPLAY_NOTCH=1  Windows gets a 16:10 surface (2560x1600 on the J613's
        2560x1664 panel) and m1n1 mirrors it below the 64 notch rows (P_HV_DISPLAY op 3);
        only visible with `j613 screen on`. Off: 2560x1664 from the top row, as before.
  display-probe / J613_DISPLAY_PROBE=1  m1n1 also reads the DCP CPU state, the dart-dcp /
        dart-disp0 lock and streams and walks the dart-dcp tables (op 2, guarded, read only,
        only with the display power domain on).
Every run asks m1n1 for the ADT-only report (op 1): no MMIO, no state change.
m1n1: src/hv_display.c, src/display_facts.c. docs/J613-GLASS-R3-display.md.
"""

from pathlib import Path

OP_REPORT, OP_REGS, OP_PLACEMENT = 1, 2, 3
PLACE_TOP, PLACE_BELOW_NOTCH = 0, 1

# HV_DISPLAY_F_* (m1n1 src/hv_display.h)
FLAGS = {
    0: "report ran",
    1: "DCP image known",
    2: "DCP image speaks m1n1's iBoot interface",
    3: "ADT says DCP pre-loaded and running",
    4: "DCP __OS_LOG IN GUEST RAM",
    5: "DCP __OS_LOG IN M1N1",
    6: "DCP segment in guest RAM",
    7: "boot framebuffer in guest RAM",
    8: "notch",
    16: "display power on",
    17: "DCP CPU running",
    18: "dart-dcp locked",
    19: "dart-disp0 locked",
    20: "DCP SEGMENT NOT MAPPED in dart-dcp",
    21: "GUARDED READ FAULTED",
}


def _on(env, name, path):
    value = env.get(name)
    if value is not None:
        return value.strip().lower() in ("1", "on", "yes", "true")
    return path.exists()


def switches(env, firmware_dir):
    """(notch, probe) for a run: the environment wins over the files in firmware/."""
    fw = Path(firmware_dir)
    return (_on(env, "J613_DISPLAY_NOTCH", fw / "display-notch"),
            _on(env, "J613_DISPLAY_PROBE", fw / "display-probe"))


def notch_safe_height(width, height):
    """m1n1 display_notch_safe_height(): the largest 16:x height that fits (2560x1664 -> 1600)."""
    if not (0 < width <= 0xFFFF and 0 < height <= 0xFFFF):
        return height
    safe = width * (height * 16 // width) // 16
    return safe if 0 < safe < height else height


def describe(flags):
    return ", ".join(text for bit, text in FLAGS.items() if flags & (1 << bit)) or "none"


def run(p, notch, probe, guest_base, guest_end, log=print):
    """The m1n1 calls, before the mirror is configured. Older m1n1 without P_HV_DISPLAY: a
    warning, never an error (the report is diagnostics only)."""
    call = getattr(p, "hv_display", None)
    if call is None:
        log("WARNING: this proxyclient has no hv_display (j613 display)")
        return None
    results = {}
    try:
        results["report"] = call(OP_REPORT, guest_base, guest_end)
        log(f"display report: {describe(results['report'])} (hv.log 'display:' / 'gpu:')")
        if probe:
            results["probe"] = call(OP_REGS)
            log(f"display probe: {describe(results['probe'])}")
        if notch:
            results["placement"] = call(OP_PLACEMENT, PLACE_BELOW_NOTCH)
            log("Air screen mirror placed below the notch" if results["placement"] == 1 else
                "WARNING: m1n1 refused the notch-safe placement")
    except Exception as e:  # older m1n1 without P_HV_DISPLAY
        log(f"WARNING: this m1n1 has no j613 display support ({e})")
    return results
