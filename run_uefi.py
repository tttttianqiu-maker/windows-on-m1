#!/usr/bin/env python3
"""
Boot the Project Mu UEFI firmware as an m1n1 hypervisor guest at a FIXED address.

Why: PrePi.c uses the hardcoded PcdFdBaseAddress, so the image must be built for
the exact address it is loaded at. run_guest.py derives that address from
u.heap_top, which moves whenever m1n1 itself is loaded at a different base --
i.e. on every boot. Pinning heap_top makes the load address reproducible, so the
firmware can be built to match it.

  ./run_uefi.py --dry-run          validate and print the virtual display contract
  ./run_uefi.py firmware.fd        load and run

PHYS_BASE must sit above m1n1 + its 768 MB heap and below the top of RAM.
"""
import hashlib, os, sys, pathlib, argparse, signal

from guest_layout import DEFAULT_LAYOUT_PATH, load_layout
from launch_profile import parse_profile
from virtual_display import FrameReceiver, VirtualDisplayConfig
from hang_telemetry import TelemetryRecorder

ap = argparse.ArgumentParser()
ap.add_argument("payload", nargs="?", type=pathlib.Path)
ap.add_argument("--dry-run", action="store_true",
                help="validate and print the virtual framebuffer contract without USB")
ap.add_argument("--no-guest-gxf", action="store_true",
                help="do not enable SPRR/GXF before guest entry (SoCs whose cores m1n1 does not own GXF on, e.g. J613)")
ap.add_argument("--allow-unsupported-cpufreq", action="store_true",
                help="continue at boot clocks when m1n1 has no cpufreq table for this SoC (J613 bring-up)")
ap.add_argument("--layout", type=pathlib.Path, default=DEFAULT_LAYOUT_PATH,
                help="canonical J313 guest-layout JSON")
ap.add_argument("--device", default=os.environ.get("M1N1DEVICE"))
ap.add_argument("--display-mode", choices=("none", "physical", "virtual", "both"),
                default="virtual", help="guest framebuffer consumers")
ap.add_argument("--debug-mode", choices=("off", "uart", "full", "monitor"), default="uart",
                help="diagnostic work performed beside the guest")
ap.add_argument("--phys-base", type=lambda x: int(x, 0))
ap.add_argument("--ramdisk", type=pathlib.Path,
                help="disk image to preload into guest RAM at --ramdisk-base. Anything past a "
                     "few tens of MB cannot ride inside the firmware volume: FvMain is "
                     "decompressed whole during PrePi and dies there with Out of Resources.")
ap.add_argument("--ramdisk-base", type=lambda x: int(x, 0),
                help="must match PcdPreloadedRamdiskBase in T810XFamilyPkg.dsc.inc")
ap.add_argument("--ramdisk-max-size", type=lambda x: int(x, 0),
                help="must match PcdPreloadedRamdiskMaxSize")
ap.add_argument("--low-mem", action="store_true",
                help="alias a window of DRAM to a low guest-physical address. The Windows boot "
                     "manager asks for pages down there; Apple DRAM starts at 0x800000000. "
                     "Must match PcdLowMemoryWindow* in T810XFamilyPkg.dsc.inc.")
ap.add_argument("--low-mem-base", type=lambda x: int(x, 0))
ap.add_argument("--low-mem-size", type=lambda x: int(x, 0))
ap.add_argument("--low-mem-backing", type=lambda x: int(x, 0))
ap.add_argument("--fb-base", type=lambda x: int(x, 0),
                help="reserved guest framebuffer address")
ap.add_argument("--fb-width", type=int)
ap.add_argument("--fb-height", type=int)
ap.add_argument("--guest-ram-end", type=lambda x: int(x, 0),
                help="conservative RAM end used only by hardware-free preflight validation")
ap.add_argument("--no-pin", action="store_true",
                help="use m1n1's natural heap_top instead of a pinned base. Needed because "
                     "PcdBootArgsPointer/PcdAdtPointer are hardcoded to 0x840000000/0x840004000, "
                     "which only falls inside guest RAM with the natural layout.")
ap.add_argument("--wdt-cpu", type=int, choices=range(8), default=None,
                help="reserve one physical CPU for the hypervisor watchdog (0..7). Omit this "
                     "for an eight-core guest; a reserved CPU must not also be enabled in MADT.")
ap.add_argument("--mtp-firmware", type=pathlib.Path,
                default=os.environ.get("J613_MTP_FIRMWARE"),
                help="J613 trackpad firmware (asahi 'tpmtfw-j613.bin', HIDF container); "
                     "default: firmware/tpmtfw-j613.bin next to this script if present")
ap.add_argument("--contract-output", type=pathlib.Path,
                help="write four CRC-framed launch-contract checkpoints")
args = ap.parse_args()
profile = parse_profile("assisted", args.display_mode, args.debug_mode)

layout = load_layout(args.layout)
defaults = {
    "phys_base": layout.phys_base,
    "ramdisk_base": layout.ramdisk_base,
    "ramdisk_max_size": layout.ramdisk_max_size,
    "low_mem_base": layout.low_mem_ipa,
    "low_mem_size": layout.low_mem_size,
    "low_mem_backing": layout.low_mem_pa,
    "fb_base": layout.virtual_fb_base,
    "fb_width": layout.virtual_fb_width,
    "fb_height": layout.virtual_fb_height,
    "guest_ram_end": layout.ram_end,
}
# `j613 display notch|probe` (tools/j613/display.py): notch = a 16:10 guest surface that m1n1
# mirrors below the panel's notch rows (unless --fb-height says otherwise).
from tools.j613 import display as _display
_disp_notch, _disp_probe = _display.switches(os.environ, pathlib.Path(__file__).resolve().parent / "firmware")
if _disp_notch and args.fb_height is None:
    defaults["fb_height"] = _display.notch_safe_height(args.fb_width or layout.virtual_fb_width,
                                                       layout.virtual_fb_height)
for name, value in defaults.items():
    if getattr(args, name) is None:
        setattr(args, name, value)

fb_stride = layout.virtual_fb_stride
if args.fb_width != layout.virtual_fb_width:
    fb_stride = args.fb_width * 4
fb = VirtualDisplayConfig(
    base=args.fb_base,
    width=args.fb_width,
    height=args.fb_height,
    stride=fb_stride,
)
preflight_windows = {
    "ramdisk": (args.ramdisk_base, args.ramdisk_base + args.ramdisk_max_size),
}
if args.low_mem:
    preflight_windows["low-memory backing"] = (
        args.low_mem_backing,
        args.low_mem_backing + args.low_mem_size,
    )
fb.validate((args.phys_base, args.guest_ram_end), preflight_windows)

print("=" * 60)
print(f"virtual framebuffer       : 0x{fb.base:x}..0x{fb.end:x}")
print(f"geometry / stride / size  : {fb.width}x{fb.height} / {fb.stride} / 0x{fb.size:x}")
print(f"display mode             : {profile.display.value}")
print(f"debug mode               : {profile.debug.value}")
print(f"physical DCP             : {'enabled' if profile.physical_display else 'disabled'}")
print(f"USB framebuffer          : {'enabled' if profile.virtual_display else 'disabled'}")
print(f"telemetry                : {'enabled' if profile.telemetry else 'disabled'}")
print("preflight validation      : OK")
print("=" * 60)

# A dry run is deliberately hardware-free. Exact firmware placement is checked again after
# load_raw(), when the real ADT/TrustCache sizes and physical RAM end are known.
if args.dry_run or args.payload is None:
    sys.exit(0)

if not args.device:
    ap.error("--device or M1N1DEVICE is required for a hardware run")

os.environ.setdefault("M1N1DEVICE", args.device)
sys.path.insert(0, str(pathlib.Path(__file__).parent / "m1n1_windows" / "proxyclient"))

from m1n1.proxy import *
from m1n1.proxyutils import *
from m1n1.utils import *
from m1n1.hv import HV, TraceMode
from tools.j313_launch_descriptor import pack_descriptor
from tools.launch_contract import encode_record

iface = UartInterface()
p = M1N1Proxy(iface, debug=False)
bootstrap_port(iface, p)
# `j613 cpu fixed|auto`: m1n1 may set the T8122 clusters in cpufreq_init() below (fixed
# E 2268 / P 2172 MHz); auto also runs its governor (guest load + SMC die temperatures).
# Off by default: iBoot's clocks (tools/j613/cpu.py, docs/J613-GLASS-R3-cpufreq.md).
try:
    from tools.j613 import cpu as _cpu
    _cpu_mode = _cpu.mode_from(os.environ, pathlib.Path(__file__).resolve().parent / "firmware")
except ValueError as e:
    print(f"WARNING: {e}; CPU clocks stay at iBoot's")
    _cpu_mode = 0
if _cpu_mode:
    try:
        if p.hv_cpufreq_mode(_cpu_mode) == 1:
            print(f"CPU clocks: {_cpu.describe(_cpu_mode)} (hv.log 'cpufreq:')")
        else:
            print("WARNING: m1n1 refused the CPU clock mode (hv.log 'cpufreq:')")
    except Exception as e:  # older m1n1 without P_HV_CPUFREQ_MODE
        print(f"WARNING: this m1n1 cannot set the CPU clocks ({e})")
cpufreq_result = p.cpufreq_init()
if cpufreq_result != 0:
    if not args.allow_unsupported_cpufreq:
        raise RuntimeError(f"CPU frequency preflight failed: cpufreq_init={cpufreq_result}")
    print(f"WARNING: cpufreq_init={cpufreq_result:#x}: SoC unsupported, CPUs stay at boot clocks")
else:
    print("CPU frequency preflight: clusters raised to their configured performance states")
u = ProxyUtils(p, heap_size=768 * 1024 * 1024)
hv = HV(iface, p, u)
hv.enable_guest_gxf = not args.no_guest_gxf

# Pin the guest's physical base so the load address stops moving between boots.
natural = u.heap_top
if args.no_pin:
    args.phys_base = natural
else:
    u.heap_top = args.phys_base

# Mirror load_raw()'s arithmetic so we can predict the image base without loading.
tc_start, tc_size = u.adt["chosen"]["memory-map"].TrustCache
guest_base = args.phys_base + (16 << 20) + align(u.ba.devtree_size) + align(tc_size)

# Publish the same fixed-width descriptor used by autonomous Stage 1 before
# hv_init() mutates any state. The address arithmetic is deliberately copied
# from HV.load_raw(); the assertion below keeps both implementations locked.
payload_bytes = args.payload.read_bytes()
_, sepfw_size = u.adt["chosen"]["memory-map"].SEPFW
preoslog_size = 0
if hasattr(u.adt["chosen"]["memory-map"], "preoslog"):
    _, preoslog_size = u.adt["chosen"]["memory-map"].preoslog
bootargs_off = align(len(payload_bytes)) + align(sepfw_size) + preoslog_size
bootargs_base = guest_base + bootargs_off
mem_top = u.ba.phys_base + u.ba.mem_size
adt_blob = u.adt.build()
uart_base = u.adt["/arm-io/uart0"].get_reg(0)[0]
dart_base = u.adt["/arm-io/dart-usb1"].get_reg(0)[0]
descriptor = pack_descriptor(
    boot=(args.phys_base, mem_top - args.phys_base, guest_base,
          (bootargs_base, 0, 0, 0)),
    regions=(
        (0, 0, args.phys_base, mem_top - args.phys_base),
        (1, 0, args.phys_base, 16 << 20),
        (2, 0, guest_base, align(len(payload_bytes))),
        (3, 0, args.phys_base + (16 << 20), align(u.ba.devtree_size)),
        (4, 0, bootargs_base, 0x4000),
        (5, 0, fb.base, fb.size),
        (6, 0, args.low_mem_backing, args.low_mem_size if args.low_mem else 0),
        # A bounded getter for the dynamically allocated DART page tables is
        # still pending. Zero size + UNOBSERVED is explicit, never guessed.
        (7, 1, args.phys_base, 0),
    ),
    devices=(layout.pci_ecam, 0, layout.xhci_base, dart_base, uart_base,
             fb.base, fb.width, fb.height, fb.stride, 0),
    adt_size=len(adt_blob),
    adt_digest=hashlib.sha256(adt_blob).digest(),
)
launch_contract_available = True
try:
    launch_descriptor_accepted = p.hv_launch_publish(descriptor)
except ProxyCommandError:
    if os.environ.get("WOM1_ALLOW_LEGACY_LAUNCH_CONTRACT") != "1":
        raise
    # Frozen pre-public m1n1 images predate the launch-contract opcodes. This
    # escape hatch exists only for controlled binary A/B runs: normal public
    # launches stay fail-closed so a mismatched Stage 1 can never pass silently.
    launch_contract_available = False
    print("Compatibility: legacy launch-contract opcodes unavailable; "
          "checkpoint publication disabled for this A/B")
else:
    if not launch_descriptor_accepted:
        raise RuntimeError("m1n1 rejected the J313 launch descriptor")

if args.contract_output:
    args.contract_output.parent.mkdir(parents=True, exist_ok=True)
    args.contract_output.write_bytes(b"")

def capture_contract(checkpoint, sequence):
    if not launch_contract_available:
        print(f"LAUNCH_CONTRACT checkpoint={checkpoint} skipped for legacy A/B")
        return
    payload = p.hv_launch_capture(checkpoint, sequence)
    if payload is None:
        raise RuntimeError(f"launch contract checkpoint {checkpoint} failed")
    if args.contract_output:
        with args.contract_output.open("ab") as stream:
            stream.write(encode_record(payload))
            stream.flush()
            os.fsync(stream.fileno())
    print(f"LAUNCH_CONTRACT checkpoint={checkpoint} sequence={sequence} captured")

capture_contract(0, 1)

print("=" * 60)
print(f"m1n1 base (varies per boot) : 0x{u.base:x}")
print(f"natural heap_top           : 0x{natural:x}")
print(f"pinned phys_base           : 0x{args.phys_base:x}")
print(f"=> build the FD for        : 0x{guest_base:x}")
print("=" * 60)

#
# A watchdog consumes an entire physical CPU: HV.setup_adt() removes that CPU from the
# guest ADT and hv_wdt_start() keeps it in a host-side loop.  Therefore it is opt-in and
# must only be used with firmware whose MADT leaves the selected CPU disabled.  In
# particular, reserving CPU7 while an eight-core MADT advertises it makes Windows issue a
# PSCI CPU_ON for a core that can never enter the guest.
hv.wdt_cpu = args.wdt_cpu

snapshot_reboot_requested = False

def request_snapshot_reboot(signum, frame):
    global snapshot_reboot_requested
    snapshot_reboot_requested = True
    # Reuse m1n1's USER_INTERRUPT path so the C side publishes the same
    # pre-rendezvous lock-free records before the host chooses recovery policy.
    hv._handle_sigint(signum, frame)

signal.signal(signal.SIGTERM, request_snapshot_reboot)

def unattended_control(*_args, **_kwargs):
    # The C side prints lock-free per-vCPU records before attempting its SMP
    # rendezvous.  Do not issue nested proxy commands from this handler: a
    # partially wedged guest cannot service them reliably.  A diagnostic signal
    # is deliberately non-destructive; recovery/reboot is a separate explicit
    # operation so repeated snapshots can prove whether CPUs still advance.
    global snapshot_reboot_requested
    if snapshot_reboot_requested:
        snapshot_reboot_requested = False
        print("HOST CONTROL: diagnostic snapshot captured; rebooting Air")
        return EXC_RET.UNHANDLED
    print("HOST CONTROL: diagnostic snapshot captured; continuing guest")
    return EXC_RET.HANDLED

hv.run_shell = unattended_control

# `j613 m3 <name>`: opt-in T8122 CPU tuning, one piece at a time (tools/j613/m3tune.py,
# docs/J613-GLASS-R3-mcc.md). Sent before hv.init() so the secondaries take it at start.
try:
    from tools.j613 import m3tune as _m3
    _m3_mask = _m3.mask_from(os.environ, pathlib.Path(__file__).resolve().parent / "firmware")
except ValueError as e:
    print(f"WARNING: {e}; M3 tuning stays off")
    _m3_mask = 0
if _m3_mask:
    try:
        _ok = p.hv_m3_tune(_m3_mask) == 1
        print(f"M3 tuning: {_m3.describe(_m3_mask)} {'ON' if _ok else 'REFUSED'} (hv.log 'M3 tune:')")
    except Exception as e:  # older m1n1 without P_HV_M3_TUNE
        print(f"WARNING: this m1n1 cannot apply M3 tuning ({e})")

hv.init()
capture_contract(1, 2)
# hv_init() installs the in-hypervisor xHCI MMIO diagnostic hook.  Keep the final
# pt_update() from replacing its 16 KiB stage-2 entry with the broad /arm-io hardware
# pass-through mapping (the same ordering rule as the PCI ECAM C hook).
hv.add_tracer(irange(layout.xhci_base, 0x4000), "XHCI-C-HOOK", TraceMode.RESERVED)  # J313 0x502280000, J613 0xb02280000
hv.tba.video.base = fb.base
hv.tba.video.width = fb.width
hv.tba.video.height = fb.height
hv.tba.video.stride = fb.stride
hv.tba.video.depth = 32
hv.tba.video.display = 1
hv.load_raw(payload_bytes, entryoffset=0)
assert args.no_pin or hv.guest_base == guest_base, \
    f"predicted 0x{guest_base:x} but loader chose 0x{hv.guest_base:x}"
print("Firmware address matches the prediction.")

mem_top = u.ba.phys_base + u.ba.mem_size
occupied_windows = {
    "firmware": (hv.adt_base, hv.tba.top_of_kernel_data),
    "ramdisk": (args.ramdisk_base, args.ramdisk_base + args.ramdisk_max_size),
}
if args.low_mem:
    occupied_windows["low-memory backing"] = (
        args.low_mem_backing,
        args.low_mem_backing + args.low_mem_size,
    )
fb.validate((hv.phys_base, mem_top), occupied_windows)
print("Framebuffer validation against RAM/firmware/ramdisk: OK")

if args.ramdisk:
    # Layout must match PRELOADED_RAMDISK_HEADER in BootRamdiskHelperDxe.h: an 8-byte
    # magic and a 64-bit size, with the payload one page in so the image stays aligned.
    PAYLOAD_OFF = 0x1000
    blob = args.ramdisk.read_bytes()
    room = args.ramdisk_max_size - PAYLOAD_OFF
    if len(blob) > room:
        sys.exit(f"image size {len(blob)} does not fit in the {room}-byte window "
                 f"(increase PcdPreloadedRamdiskMaxSize and --ramdisk-max-size)")

    if not (args.phys_base <= args.ramdisk_base and
            args.ramdisk_base + args.ramdisk_max_size <= mem_top):
        sys.exit(f"window 0x{args.ramdisk_base:x}+0x{args.ramdisk_max_size:x} is outside "
                 f"guest RAM 0x{args.phys_base:x}..0x{mem_top:x}")

    header = b"ASIRAMDK" + len(blob).to_bytes(8, "little")
    print(f"Loading disk image: {len(blob)/(1<<20):.1f} MiB -> "
          f"0x{args.ramdisk_base + PAYLOAD_OFF:x}...")
    u.compressed_writemem(args.ramdisk_base + PAYLOAD_OFF, blob, True)
    iface.writemem(args.ramdisk_base, header.ljust(PAYLOAD_OFF, b"\0"))

if args.low_mem:
    if args.low_mem_backing + args.low_mem_size > mem_top:
        sys.exit(f"backing 0x{args.low_mem_backing:x}+0x{args.low_mem_size:x} is outside "
                 f"guest RAM (ending at 0x{mem_top:x})")
    print(f"Mapping low memory: 0x{args.low_mem_base:x} + 0x{args.low_mem_size:x} "
          f"-> 0x{args.low_mem_backing:x}")
    hv.map_hw(args.low_mem_base, args.low_mem_backing, args.low_mem_size)

# The ordinary proxy event loop is the only USB reader. EL2 opportunistically appends chunks
# to the USB IN ring and skips a tick under backpressure; it never interrupts or pauses Windows.
# This callback runs inside the only proxy/CDC reader. Publishing a complete
# 16 MiB frame includes fsync(), so doing it inline can stop serial draining
# long enough to lose framing under monitor-mode console load. Assembly stays
# ordered here; only complete-frame disk publication uses a bounded worker.
receiver = FrameReceiver(fb, asynchronous_publish=True) if profile.virtual_display else None
telemetry = TelemetryRecorder(p) if profile.telemetry else None
telemetry_inline = profile.telemetry and os.environ.get("HANG_TELEMETRY_INLINE") == "1"

def handle_framebuffer_event(data):
    assert receiver is not None
    receiver.accept(data)
    #
    # Do NOT issue proxy requests from here by default. A FRAMEBUFFER event is delivered from
    # inside UartInterface.reply() while an outer request is still awaiting its own reply, so
    # any transaction started here interleaves with it and desynchronises the stream - the boot
    # then dies with "Reply command mismatch: Expected 0x01aa55ff, got 0x02aa55ff" before the
    # guest ever starts. (Exception callbacks are different: by the time they run, m1n1 is back
    # in command mode, which is why the HV can safely talk to the proxy from those.)
    # Set HANG_TELEMETRY_INLINE=1 to restore the old in-handler polling for experiments.
    #
    if telemetry_inline:
        telemetry.maybe_poll()

def handle_telemetry_event(data):
    assert telemetry is not None
    telemetry.accept_event(data)

if profile.virtual_display:
    iface.set_event_handler(EVENT.FRAMEBUFFER, handle_framebuffer_event)
if profile.telemetry:
    iface.set_event_handler(EVENT.TELEMETRY, handle_telemetry_event)

def configure_display_consumers():
    # hv_fb_stream_config() validates the IPA through the live stage-2 tables.
    # HV.start() invokes this hook only after its final pt_update().
    p.memset32(fb.base, 0, fb.size)
    if profile.physical_display:
        prepare = getattr(p, "display_prepare_guest_surface", None)
        if prepare is None:
            raise RuntimeError("m1n1 does not implement physical guest display handoff")
        if prepare(fb.base, fb.size, fb.width, fb.height, fb.stride, 32) != 1:
            raise RuntimeError("m1n1 rejected physical guest display handoff")
        print("Internal DCP guest surface enabled")
    if profile.virtual_display:
        if p.hv_fb_stream_config(fb.base, fb.size, fb.width, fb.height, fb.stride) != 1:
            raise RuntimeError("m1n1 rejected the virtual framebuffer mapping")
        print(f"Asynchronous framebuffer stream enabled: {fb.size / (1 << 20):.2f} MiB/frame")
    _display.run(p, _disp_notch, _disp_probe, hv.phys_base, mem_top)  # `j613 display`
    if profile.virtual_display and screen_on:
        # `j613 screen on`: m1n1 also copies the guest framebuffer into the boot
        # framebuffer that is still scanning out on the internal panel (no DCP calls).
        mirror = getattr(p, "hv_fb_mirror_config", None)
        if mirror is None:
            print("WARNING: this proxyclient cannot mirror to the Air's screen")
        elif mirror(fb.base, fb.size, fb.width, fb.height, fb.stride, screen_rows) == 1:
            print("Air screen mirror enabled")
        else:
            # Not fatal: the browser viewer still works. hv.log says why.
            print("WARNING: m1n1 rejected the Air screen mirror (see hv.log 'fb mirror')")
    capture_contract(2, 3)
    capture_contract(3, 4)

screen_on = (os.environ.get("J613_SCREEN") == "1" or
             (pathlib.Path(__file__).resolve().parent / "firmware" / "screen-on").exists())
screen_rows = int(os.environ.get("J613_SCREEN_ROWS", "0"))  # 0 = m1n1 default
hv.pre_guest_start = configure_display_consumers

# J613 built-in trackpad: hand the multi-touch firmware to the hypervisor, which
# uploads it to the MTP during hv_start() (keyboard works without it).
mtp_fw = args.mtp_firmware or (pathlib.Path(__file__).resolve().parent / "firmware" / "tpmtfw-j613.bin")
no_mtp = os.environ.get("J613_NO_MTP") == "1" or (pathlib.Path(__file__).resolve().parent / "firmware" / "no-mtp").exists()
if no_mtp:
    # Stability switch (`j613 mtp off`): m1n1 skips the MTP/DockChannel bring-up.
    if hasattr(p, "hv_mtp_firmware") and p.hv_mtp_firmware(0, 0):
        print("J613 MTP bring-up disabled (firmware/no-mtp)")
    else:
        print("WARNING: this m1n1 cannot disable the MTP bring-up")
    # Also hide the keyboard/trackpad ACPI device (Mu AcpiPlatformDxe patches the AVHD
    # _STA to 0), so Windows does not load AppleMtpInput at all: the way out if that
    # driver ever crashes Windows at boot. Older Mu builds ignore the property.
    hv.adt["chosen"].wom_avhd_off = b"\x01\x00\x00\x00"
    # hv.start() uploads the ADT into a window of align(devtree_size) bytes, with no check
    # of its own; a larger ADT would run into the TrustCache/firmware placed after it.
    if len(hv.adt.build()) > align(u.ba.devtree_size):
        del hv.adt["chosen"].wom_avhd_off
        print("WARNING: keyboard/trackpad device NOT hidden (no room left in the guest ADT)")
    else:
        print("J613 keyboard/trackpad device hidden from Windows (wom-avhd-off)")
elif mtp_fw and pathlib.Path(mtp_fw).is_file():
    blob = pathlib.Path(mtp_fw).read_bytes()
    fw_addr = p.malloc(len(blob))
    iface.writemem(fw_addr, blob)
    if hasattr(p, "hv_mtp_firmware") and p.hv_mtp_firmware(fw_addr, len(blob)):
        print(f"J613 trackpad firmware staged: {mtp_fw} ({len(blob)} bytes)")
    else:
        print("WARNING: m1n1 did not accept the trackpad firmware")
elif args.mtp_firmware:
    raise SystemExit(f"--mtp-firmware {args.mtp_firmware} not found")

# `j613 usbio diag|gblhost|bt`: read-only USB2 PHY lines, the ADT host-role DWC3 globals
# list with the tunables, the read-only Bluetooth probe after the Wi-Fi probe (below).
# Experimental, off by default (tools/j613/usbio.py, docs/J613-GLASS-R3-usbio.md).
try:
    from tools.j613 import usbio as _usbio
    _usbio_mode = _usbio.mode_from(os.environ, pathlib.Path(__file__).resolve().parent / "firmware")
except ValueError as e:
    print(f"WARNING: {e}; usbio stays off")
    _usbio_mode = None
if _usbio_mode:
    try:
        if _usbio_mode.bits and p.hv_usbio(_usbio.OP_MODE, _usbio_mode.bits) != 1:
            print("WARNING: m1n1 rejected the usbio mode")
        print(f"usbio: {_usbio.describe(_usbio_mode)} (hv.log 'usb: diag:' / 'bt:')")
        if _usbio_mode.bits:
            for _l in _usbio.format_rows(_usbio.inventory(_usbio.props_from_adt(u.adt))):
                print(f"usbio: ADT {_l}")
    except Exception as e:  # older m1n1 without P_HV_USBIO
        print(f"WARNING: this m1n1 cannot do usbio ({e})")

# `j613 usb reset`: Linux-ordered guest-port PHY + DWC3 reset when the guest OS resets
# the xHCI (m1n1 usb_guest_port_reset_ordered). Experimental, off by default.
# `j613 usb tunables`: the same reset, then the ADT DRD controller tunables (mode bit 1).
_usb_tunables = (os.environ.get("J613_USB_TUNABLES") == "1" or
                 (pathlib.Path(__file__).resolve().parent / "firmware" / "usb-tunables").exists())
if (_usb_tunables or os.environ.get("J613_USB_RESET") == "1" or
        (pathlib.Path(__file__).resolve().parent / "firmware" / "usb-reset").exists()):
    try:
        p.hv_usb_reset_mode(3 if _usb_tunables else 1)
        print("Guest USB: ordered PHY + DWC3 reset at the OS controller reset ON" +
              (" + ADT DRD tunables" if _usb_tunables else ""))
    except Exception as e:  # older m1n1 without P_HV_USB_RESET_MODE
        print(f"WARNING: this m1n1 cannot do the ordered USB reset ({e})")

# `j613 usb hotplug [watch]`: m1n1 watches the guest port's PD chip (hpm1, read-only) and on
# a cable event asks Windows to reset the xHCI (USBSTS.HCE + IRQ), then runs the ordered
# reset above at that reset ("usbhp:" lines in hv.log). watch = log the events only.
# Experimental, off by default (tools/j613/usb_hotplug.py).
try:
    from tools.j613 import usb_hotplug as _usbhp
    _usbhp_mode = _usbhp.mode_from(os.environ, pathlib.Path(__file__).resolve().parent / "firmware")
except ValueError as e:
    print(f"WARNING: {e}; USB hot-plug stays off")
    _usbhp_mode = 0
if _usbhp_mode:
    try:
        if p.hv_usb_hotplug_mode(_usbhp_mode) == 1:
            print(f"Guest USB hot-plug: {_usbhp.describe(_usbhp_mode)} (hv.log 'usbhp:')")
        else:
            print("WARNING: m1n1 rejected the USB hot-plug mode")
    except Exception as e:  # older m1n1 without P_HV_USB_HOTPLUG_MODE
        print(f"WARNING: this m1n1 cannot do USB hot-plug ({e})")

# `j613 battery on`: SMC battery keys (read-only) -> Windows battery/AC (ACPI BAT0/ADP1
# on the AVHD page). Off by default: it talks to the SMC while Windows runs.
if (os.environ.get("J613_BATTERY") == "1" or
        (pathlib.Path(__file__).resolve().parent / "firmware" / "battery").exists()):
    try:
        p.hv_battery_mode(1)
        print("Windows battery: SMC battery keys -> ACPI BAT0/ADP1 ON")
    except Exception as e:  # older m1n1 without P_HV_BATTERY_MODE
        print(f"WARNING: this m1n1 cannot serve the battery ({e})")

# `j613 lid on|poll`: m1n1 reads the SMC lid switch + power button (Linux macsmc-input keys
# MSLD/bHLD; `on` also the SMC events) -> Windows ACPI LID0/PWRB + GED LGED on the AVHD page.
# Experimental, off by default (tools/j613/lid.py, docs/J613-LID.md).
try:
    from tools.j613 import lid as _lid
    _lid_mode = _lid.mode_from(os.environ, pathlib.Path(__file__).resolve().parent / "firmware")
except ValueError as e:
    print(f"WARNING: {e}; lid switch + power button stay off")
    _lid_mode = 0
if _lid_mode:
    try:
        if p.hv_lid_mode(_lid_mode) == 1:
            print(f"Windows lid switch + power button: {_lid.describe(_lid_mode)} (hv.log 'lid:')")
        else:
            print("WARNING: m1n1 could not set up the lid switch + power button (hv.log 'lid:')")
    except Exception as e:  # older m1n1 without P_HV_LID_MODE
        print(f"WARNING: this m1n1 cannot serve the lid switch + power button ({e})")

# `j613 sensors on`: SMC temperatures/power read-only -> AVHD +0x200 (hv_sensors.c). Off by default.
if os.environ.get("J613_SENSORS") == "1" or (pathlib.Path(__file__).resolve().parent / "firmware" / "sensors").exists():
    try:
        print("SMC sensors (read-only, hv.log 'sensors:'): " + ("ON" if p.hv_sensors_mode(1) == 1 else "FAILED"))
    except Exception as e:  # older m1n1 without P_HV_SENSORS
        print(f"WARNING: this m1n1 cannot serve the SMC sensors ({e})")
# `j613 gpu probe on`: m1n1 logs the GPU's identity, read-only (hv_gpu.c, tools/j613/gpu.py,
# docs/J613-R4-gpu.md, hv.log 'gpu:'). Off by default.
from tools.j613 import gpu as _gpu
if _gpu.enabled(os.environ, pathlib.Path(__file__).resolve().parent / "firmware"):
    try:
        print("GPU probe (read-only, hv.log 'gpu:'): " + _gpu.describe(p.hv_gpu(_gpu.OP_REPORT, hv.phys_base, mem_top)))
    except Exception as e:  # older m1n1 without P_HV_GPU
        print(f"WARNING: this m1n1 cannot report the GPU ({e})")
# `j613 pmp probe|start|on`: m1n1 checks and starts the T8122 PMP (+ the CPU memory floor)
# at hv_start, before the guest. One-way until reboot; off by default (tools/j613/pmp.py,
# docs/J613-GLASS-R3-pmp.md).
try:
    from tools.j613 import pmp as _pmp
    _pmp_mode = _pmp.mode_from(os.environ, pathlib.Path(__file__).resolve().parent / "firmware")
except ValueError as e:
    print(f"WARNING: {e}; the PMP stays off")
    _pmp_mode = 0
if _pmp_mode:
    try:
        if p.hv_pmp_mode(_pmp_mode) == 1:
            print(f"PMP: {_pmp.describe(_pmp_mode)} (hv.log 'pmp:')")
        else:
            print("WARNING: m1n1 refused the PMP mode (hv.log 'pmp:')")
    except Exception as e:  # older m1n1 without P_HV_PMP_MODE
        print(f"WARNING: this m1n1 cannot start the PMP ({e})")
# `j613 poweroff on`: guest PSCI SYSTEM_OFF turns the Air off (SMC MBSE/PMU shutdown flag,
# Linux macsmc-reboot order) instead of rebooting it. Off by default (tools/j613/poweroff.py).
try:
    from tools.j613 import poweroff as _poweroff
    _poweroff_mode = _poweroff.mode_from(os.environ, pathlib.Path(__file__).resolve().parent / "firmware")
except ValueError as e:
    print(f"WARNING: {e}; Shut down keeps rebooting the Air")
    _poweroff_mode = 0
if _poweroff_mode:
    try:
        if p.hv_poweroff_mode(_poweroff_mode) == 1:
            print(f"Windows Shut down: {_poweroff.describe(_poweroff_mode)} (hv.log 'poweroff:')")
        else:
            print("WARNING: m1n1 could not set up the real power-off; Shut down reboots (hv.log 'poweroff:')")
    except Exception as e:  # older m1n1 without P_HV_POWEROFF_MODE
        print(f"WARNING: this m1n1 cannot power the Air off ({e})")

# `j613 kbdlight on [level]`: m1n1 drives the keyboard backlight (fpwm1) and takes
# Fn+F5/Fn+F6 for darker/brighter. Experimental, off by default.
_kbl = pathlib.Path(__file__).resolve().parent / "firmware" / "kbdlight"
if os.environ.get("J613_KBDLIGHT") or _kbl.exists():
    try:
        _lvl = max(0, min(8, int(os.environ.get("J613_KBDLIGHT") or (_kbl.read_text().strip() or "3"))))
        if p.hv_kbd_backlight(_lvl):
            print(f"Keyboard backlight ON, level {_lvl}/8 (Fn+F5 darker, Fn+F6 brighter)")
        else:
            print("WARNING: m1n1 could not set up the keyboard backlight (see hv.log 'kbdlight:')")
    except Exception as e:  # older m1n1 without P_HV_KBD_BACKLIGHT
        print(f"WARNING: this m1n1 cannot drive the keyboard backlight ({e})")

# Built-in Wi-Fi (m1n1 wlan.c + brcm.c + brcm_msgbuf.c + brcm_fwil.c), experimental, off by
# default:
#   `j613 wifi probe` (firmware/wifi-probe): PCIe link, chip id, Broadcom cores, RAM, OTP.
#   `j613 wifi boot`  (firmware/wifi-boot): the probe, then the BCM4388 firmware from the
#     owner's macOS (`j613 wififw` -> firmware/wifi) picked the way Asahi Linux does
#     (tools/j613/wifi_fw.py) and booted, the msgbuf rings and the dongle init (MAC,
#     CLM/TxCap/calibration blobs, interface up); its console lands in hv.log as "wlan: fw:".
#   `j613 wifi add "<name>"` / `j613 wifi "<name>" ["<password>"]` (firmware/wifi-net,
#     tools/j613/wifi_net.py, up to 8 networks): after the boot, m1n1 scans and joins the
#     strongest saved network (WPA3-SAE or WPA2-PSK, the firmware's supplicant) and keeps
#     reconnecting on its own (brcm_conn.c). Older m1n1 (no stage 3): the first network
#     through stage 2, as before.
# m1n1 works through these calls without printing for longer than the proxy's 3 s read
# timeout (firmware start, the join), so the timeout is raised around them.
_wifi_dir = pathlib.Path(__file__).resolve().parent / "firmware"
_wifi_mode = os.environ.get("J613_WIFI") or (
    "boot" if (_wifi_dir / "wifi-boot").exists() else
    "probe" if (_wifi_dir / "wifi-probe").exists() else "")
if _wifi_mode in ("probe", "boot"):
    def _wifi_call(stage, arg, seconds):
        _old = iface.dev.timeout
        iface.dev.timeout = seconds
        try:
            return p.hv_wifi(stage, arg)
        finally:
            iface.dev.timeout = _old
    try:
        import struct as _wstruct
        from tools.j613 import wifi_fw, wifi_net
        _info = u.malloc(0x100)
        iface.writemem(_info, bytes(0x100))
        ok = _wifi_call(0, _info, 30)
        (_magic, _dev, _chip, _rev, _up, _att, _otpv, _rambase, _ramsize,
         _mod, _ven, _ver) = _wstruct.unpack("<IHHBBBBII16s16s16s", iface.readmem(_info, 68))
        _cstr = lambda b: b.split(b"\0", 1)[0].decode("ascii", "replace")
        _otp = ({"module": _cstr(_mod), "vendor": _cstr(_ven), "version": _cstr(_ver)}
                if _magic == 0x4E414C57 and _otpv else None)
        print(f"Wi-Fi probe: {'OK' if ok else 'FAILED'}: chip {_chip:x} rev {_rev}, "
              f"OTP {_otp or 'none'} (hv.log 'wlan:' lines)")
        if _wifi_mode == "boot" and ok and _magic == 0x4E414C57 and _att:
            _antenna = wifi_fw.antenna_from_adt(u.adt)
            _mac = wifi_fw.mac_from_adt(u.adt)
            _cal = wifi_fw.calblob_from_adt(u.adt)
            _sel, _notes, _col = wifi_fw.select(
                str(_wifi_dir / "wifi"), _chip, _rev,
                os.environ.get("J613_WIFI_BOARD", wifi_fw.BOARD_J613), _otp, _antenna,
                base=os.environ.get("J613_WIFI_FW_BASE"))
            print(f"Wi-Fi: antenna {_antenna}, MAC {_mac.hex(':') if _mac else 'none'}, "
                  f"calibration {len(_cal) if _cal else 0} bytes")
            for _n in _notes:
                print(f"Wi-Fi: {_n}")
            if "bin" not in _sel:
                print("WARNING: no Wi-Fi firmware for this chip in firmware/wifi (`j613 wififw`)")
            else:
                def _stage(data):
                    if not data:
                        return 0, 0
                    addr = u.malloc(len(data))
                    iface.writemem(addr, data)
                    return addr, len(data)
                _rd = lambda k: pathlib.Path(_sel[k].path).read_bytes() if k in _sel else None
                _nv = wifi_fw.nvram_blob(_col.nvram[_sel["txt"].path], _mac) if "txt" in _sel else None
                _fw, _nvr = _stage(_rd("bin")), _stage(_nv)
                _clm, _txc, _sig = _stage(_rd("clm_blob")), _stage(_rd("txcap_blob")), _stage(_rd("sig"))
                _calb = _stage(bytes(_cal) if _cal else None)
                _seed = _stage(os.urandom(256))[0]
                _set = _stage(wifi_net.pack_fw_set(
                    fw=_fw[0], fw_len=_fw[1], nvram=_nvr[0], nvram_len=_nvr[1],
                    clm=_clm[0], clm_len=_clm[1], txcap=_txc[0], txcap_len=_txc[1],
                    sig=_sig[0], sig_len=_sig[1], seed=_seed, cal=_calb[0], cal_len=_calb[1],
                    mac=wifi_net.mac_u64(_mac)))[0]
                ok = _wifi_call(1, _set, 120)
                print(f"Wi-Fi firmware boot + dongle init: {'OK' if ok else 'FAILED'} "
                      f"(fw {_fw[1]} bytes, NVRAM {_nvr[1]}, CLM {_clm[1]}, txcap {_txc[1]}, "
                      f"signature {_sig[1]}, calibration {_calb[1]}; hv.log 'wlan:' lines)")
                _nets = wifi_net.load_all(str(_wifi_dir / "wifi-net"))
                if ok and _nets:
                    _names = ", ".join('"' + n.decode("utf-8", "replace") + '"' for n, _ in _nets)
                    _netsaddr = _stage(wifi_net.pack_wlan_nets(_nets))[0]
                    _netaddr = 0
                    print(f"Wi-Fi: {len(_nets)} saved network(s) {_names}: scanning, joining "
                          f"the strongest (up to ~2 min)...")
                    try:
                        if _wifi_call(3, _netsaddr, 30):
                            ok = _wifi_call(4, 0, 240)
                            print(f"Wi-Fi join: {'CONNECTED' if ok else 'not yet; m1n1 keeps scanning'} "
                                  f"(hv.log 'wlan:' lines; `j613 input`)")
                        else:  # older m1n1 (builds 51/52): one network
                            _ssid = _nets[0][0].decode("utf-8", "replace")
                            print(f"Wi-Fi: this m1n1 takes one network; joining \"{_ssid}\" "
                                  f"(up to ~40 s)...")
                            _netaddr = _stage(wifi_net.pack_wlan_net(*_nets[0]))[0]
                            ok = _wifi_call(2, _netaddr, 120)
                            print(f"Wi-Fi join \"{_ssid}\": {'CONNECTED' if ok else 'FAILED'} "
                                  f"(hv.log 'wlan:' lines; `j613 input`)")
                    finally:
                        # no key material left behind, also when a call times out (m1n1
                        # keeps its own copy for the reconnects)
                        iface.writemem(_netsaddr, bytes(wifi_net.WLAN_NETS_SIZE))
                        if _netaddr:
                            iface.writemem(_netaddr, bytes(140))
                elif ok:
                    print('Wi-Fi: no network saved (`j613 wifi add "<name>"`), not joining')
    except Exception as e:  # older m1n1 without P_HV_WIFI, or no firmware files
        print(f"WARNING: Wi-Fi bring-up skipped ({type(e).__name__}: {e})")

if _usbio_mode and _usbio_mode.bt:  # `j613 usbio bt`: after the Wi-Fi probe above
    try:
        print(f"Bluetooth probe: {'OK' if p.hv_usbio(_usbio.OP_BT_PROBE) == 1 else 'FAILED'} "
              f"(read-only; hv.log 'bt:' lines)")
    except Exception as e:  # older m1n1 without P_HV_USBIO
        print(f"WARNING: this m1n1 cannot probe Bluetooth ({e})")

# Guest clock: Mu's RTC (AppleSiliconPkg VirtualRealTimeClockLib) reads ADT /chosen
# "wom-wall-clock" = (local seconds since 1970, the Air's CNTPCT at that moment) once
# at boot and counts from there; before, Windows got 2019-01 on every boot. Local time:
# Windows keeps the RTC in local time (oobe-unattend.xml: W. Europe Standard Time).
# Older Mu builds ignore the property.
# `j613 clock off|on|YYYY-MM-DD[THH:MM]` (firmware/clock, tools/j613/guest_clock.py): one
# run on the old clock gets Windows past "password has expired" (the install's password
# was set while the guest clock read 2024-04).
try:
    import struct as _struct, time as _time
    from m1n1.sysreg import CNTPCT_EL0 as _CNTPCT_EL0
    from tools.j613 import guest_clock as _gclock
    _clk_file = pathlib.Path(__file__).resolve().parent / "firmware" / "clock"
    try:
        _clk = _gclock.parse_setting(os.environ.get("J613_CLOCK") or
                                     (_clk_file.read_text() if _clk_file.exists() else ""))
    except ValueError as e:
        print(f"WARNING: {e}; using the real time")
        _clk = "on"
    _now = _time.time()
    _cnt = u.mrs(_CNTPCT_EL0)
    _wall = _gclock.wall_seconds(_clk, _now, _time.localtime(_now).tm_gmtoff)
    if _wall is None:
        print(f"Guest clock: {_gclock.describe('off')}")
    else:
        hv.adt["chosen"].wom_wall_clock = _struct.pack("<QQ", _wall, _cnt)
        if len(hv.adt.build()) > align(u.ba.devtree_size):
            del hv.adt["chosen"].wom_wall_clock
            print("WARNING: guest clock not set (no room left in the guest ADT)")
        elif _clk == "on":
            print(f"Guest clock: {_time.strftime('%Y-%m-%d %H:%M:%S %Z', _time.localtime(_now))}")
        else:
            print(f"Guest clock: {_gclock.describe(_clk)} (`j613 clock on` for the real time)")
except Exception as e:
    print(f"WARNING: guest clock not set ({e})")

print("Starting guest...")
hv.start()
