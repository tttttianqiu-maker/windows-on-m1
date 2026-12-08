"""`j613 usbio` switch and the ADT tunable inventory of the guest USB port.

firmware/usbio (written by scripts/j613) or J613_USBIO in the environment, words separated
by spaces or commas:
  absent       -> off (the default; nothing changes)
  "diag" / ""  -> read-only "usb: diag:" lines: the guest port's USB2 PHY (SIG with its
                  HOSTDISCONNECT bit) before/after the ordered reset (`j613 usb reset`) and,
                  with `j613 usb hotplug watch|on`, PHY + xHCI PORTSC at every cable event
  "gblhost"    -> with `j613 usb tunables`: also the ADT host-role DWC3 globals list
                  (tunable_DRD_USB31_GBL_HOST) right after the default one, if the ADT has it
  "bt"         -> after the Wi-Fi probe (`j613 wifi probe|boot`): read-only probe of the
                  BCM4388 Bluetooth PCIe function 01:00.1 ("bt:" lines)
  "off"        -> off
m1n1: P_HV_USBIO 0xc29 (src/hv_usbio.h). docs/J613-GLASS-R3-usbio.md.

`python3 -m tools.j613.usbio runs/adt-....bin` prints the tunable inventory of an ADT dump.
"""

import sys
from dataclasses import dataclass
from pathlib import Path

DIAG, GBL_HOST = 1, 2          # m1n1 HV_USBIO_DIAG / HV_USBIO_GBL_HOST
OP_MODE, OP_BT_PROBE = 0, 1    # m1n1 HV_USBIO_OP_*

_BITS = {"diag": DIAG, "gblhost": GBL_HOST, "gbl-host": GBL_HOST}


@dataclass(frozen=True)
class Mode:
    bits: int = 0
    bt: bool = False

    def __bool__(self):
        return bool(self.bits or self.bt)


def parse(text):
    """Mode for the contents of the switch; ValueError for anything else."""
    words = (text or "").replace(",", " ").lower().split()
    if not words:
        return Mode(DIAG, False)
    if words == ["off"] or words == ["0"]:
        return Mode()
    bits, bt = 0, False
    for w in words:
        if w in _BITS:
            bits |= _BITS[w]
        elif w == "bt":
            bt = True
        else:
            raise ValueError(f"usbio: unknown word {w!r} (diag, gblhost, bt or off)")
    return Mode(bits, bt)


def mode_from(env, firmware_dir):
    """The mode a run uses: the environment wins over firmware/usbio."""
    if env.get("J613_USBIO") is not None:
        return parse(env["J613_USBIO"])
    switch = Path(firmware_dir) / "usbio"
    if not switch.exists():
        return Mode()
    return parse(switch.read_text())


def describe(mode):
    parts = []
    if mode.bits & DIAG:
        parts.append("diag")
    if mode.bits & GBL_HOST:
        parts.append("gblhost")
    if mode.bt:
        parts.append("bt")
    return " ".join(parts) or "off"


# ---- ADT tunables of the guest port (usb-drd1 / atc-phy1) ----

# m1n1 usb_guest_reset_seq.c: name -> (block offset in the DWC3 window, block size)
DRD_BLOCKS = {
    "tunable_DRD_USB31_GBL_DEFAULT": (0xc100, 0x600),
    "tunable_DRD_USB31_GBL_HOST": (0xc100, 0x600),
    "tunable_DRD_USB31_DBG_DEFAULT": (0xd800, 0x800),
    "tunable_LINK_REGS_DEFAULT": (0xd000, 0x800),
}
# what `j613 usb tunables` (+ gblhost) uses; anything else is listed for the record only
APPLIED = {"tunable_DRD_USB31_GBL_DEFAULT": "usb tunables",
           "tunable_DRD_USB31_DBG_DEFAULT": "usb tunables",
           "tunable_LINK_REGS_DEFAULT": "usb tunables",
           "tunable_DRD_USB31_GBL_HOST": "usbio gblhost"}


def check_drd(raw, block_size):
    """Entries of a DRD tunable list as m1n1 usb_drd_tunables_check() accepts it, else None.

    12-byte little-endian entries: (offset | size << 24, mask, value), 32-bit only, aligned,
    inside the block.
    """
    if not raw or len(raw) % 12:
        return None
    out = []
    for i in range(0, len(raw), 12):
        word = int.from_bytes(raw[i:i + 4], "little")
        offset, size = word & 0xffffff, word >> 24
        if size != 32 or offset % 4 or offset > block_size - 4:
            return None
        out.append((offset, int.from_bytes(raw[i + 4:i + 8], "little"),
                    int.from_bytes(raw[i + 8:i + 12], "little")))
    return out


@dataclass(frozen=True)
class Row:
    node: str
    name: str
    size: int
    entries: object  # int, or None when malformed / format not known here
    max_offset: object
    note: str


def inventory(nodes):
    """Rows for {node path: {prop name: bytes}}; only tunable* properties are looked at."""
    rows = []
    for path, props in nodes.items():
        for name in sorted(props):
            if not name.startswith("tunable"):
                continue
            raw = bytes(props[name])
            if name in DRD_BLOCKS:
                ents = check_drd(raw, DRD_BLOCKS[name][1])
                if ents is None:
                    rows.append(Row(path, name, len(raw), None, None,
                                    "MALFORMED for m1n1 (skipped as a whole)"))
                else:
                    rows.append(Row(path, name, len(raw), len(ents),
                                    max(o for o, _, _ in ents),
                                    f"used by `j613 {APPLIED[name]}`"))
            else:
                rows.append(Row(path, name, len(raw), None, None, "not used by m1n1"))
    for name in DRD_BLOCKS:
        drd = [p for p in nodes if "usb-drd" in p]
        if drd and not any(name in nodes[p] for p in drd):
            rows.append(Row(drd[0], name, 0, None, None,
                            f"ABSENT (`j613 {APPLIED[name]}` logs it as missing)"))
    return rows


def format_rows(rows):
    lines = []
    for r in rows:
        ents = "-" if r.entries is None else str(r.entries)
        top = "-" if r.max_offset is None else f"0x{r.max_offset:x}"
        lines.append(f"{r.node} {r.name}: {r.size} bytes, entries {ents}, max offset {top}: "
                     f"{r.note}")
    return lines


PORT_NODES = ("/arm-io/usb-drd1", "/arm-io/atc-phy1")


def props_from_adt(adt, paths=PORT_NODES):
    """{path: {tunable prop: bytes}} from an m1n1.adt tree (missing nodes left out)."""
    from tools.j613.wifi_fw import raw_prop
    nodes = {}
    for path in paths:
        try:
            node = adt[path]
        except Exception:
            continue
        nodes[path] = {n: raw_prop(node, n) for n in node._properties
                       if n.startswith("tunable")}
    return nodes


def main(argv):
    if len(argv) != 2:
        print("usage: python3 -m tools.j613.usbio <adt dump .bin>", file=sys.stderr)
        return 2
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "m1n1_windows" / "proxyclient"))
    from m1n1.adt import load_adt
    adt = load_adt(Path(argv[1]).read_bytes())
    for line in format_rows(inventory(props_from_adt(adt))):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
