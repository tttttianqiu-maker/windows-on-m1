# J613 round 4: standalone boot parity and the Air-side helper (agent `standalone`)

Goal: boot Windows on the Air without the Hackintosh. The standalone runtime
(`m1n1_windows/src/hv_autonomous_runtime_j613.c`, docs/J613-STANDALONE.md) existed but
knew only some of the assisted switches, and it was installed by hand. Nothing here has
run on hardware.

## Sources inspected (all in this repo, our own code; no external code ported)

| what | path | revision | licence |
|---|---|---|---|
| assisted launcher, switch order | `run_uefi.py` | root r4/standalone base ba17885 | MIT (repo) |
| switch words | `tools/j613/{cpu,m3tune,usbio,usb_hotplug,lid,pmp,display}.py` | same | MIT (repo) |
| `j613` commands | `scripts/j613` (`#:` lines) | same | MIT (repo) |
| proxy opcode -> setter | `m1n1_windows/src/proxy.c` (0xc1f..0xc2c) | m1n1 bc5dd6a | MIT |
| setters | `hv_cpufreq.c`, `chickens.c` (`m3_tune_set`), `hv_usbio.c`, `hv_usb_hotplug.c`, `hv_lid.c`, `hv_sensors.c`, `hv_pmp.c`, `hv_display.c`, `display_facts.c` | m1n1 bc5dd6a | MIT |
| `HV.start()` order | `m1n1_windows/proxyclient/m1n1/hv/__init__.py` | m1n1 bc5dd6a | MIT |
| `hv_start`, hv tick, fb stream/mirror | `hv.c`, `hv_fb_stream.c`, `uartproxy.c`, `iodev.c`, `uart.c` | m1n1 bc5dd6a | MIT |
| SMC sessions | `smc.c` (kept session, lock) | m1n1 bc5dd6a | MIT |
| carveouts | `mcc.c` (`mcc_unmap_carveouts`, run from `mmu_init`) | m1n1 bc5dd6a | MIT |
| ESP install | `scripts/install-esp.sh` | root ba17885 | MIT |

The Glass/aura/mu reference repos were not needed: this round is parity inside our tree.

## 1. Switch parity (m1n1 conf keys)

Every key is default off (or keeps its old default), takes the words of the matching
`tools/j613/<switch>.py` in lower case, and an empty or unknown value makes the whole conf
invalid (= "Running proxy...", as before). `config/j613-standalone.conf.example` names them all.

| assisted (`j613 ...`) | conf key | applied in the standalone path | before this round |
|---|---|---|---|
| `mtp off` | `mtp=` | BOOT_DATA (ADT `wom-avhd-off`) + READY | yes |
| trackpad firmware | `trackpad=` | VALIDATE (ESP read) + READY | yes |
| `screen on`, rows | `screen=`, `screen_rows=` | READY, display hook | yes |
| `usb reset` / `tunables` | `usb_reset=`, `usb_tunables=` | READY | yes |
| `battery on` | `battery=` | READY | yes |
| `kbdlight on N` | `kbdlight=` | READY | yes |
| `clock` | `clock=`, `tz=`, `utc_offset_minutes=` | BOOT_DATA (last ADT edit) | yes |
| `wifi probe/boot/add` | `wifi=` | VALIDATE (files) + READY | yes |
| `cpu fixed\|auto` | `cpu=off\|fixed\|auto` | PLATFORM: `hv_cpufreq_set_mode` right before `cpufreq_init` | **added** |
| `m3 <name>` | `m3=off\|<name>[,<name>]` | STAGE2: `m3_tune_set` right before `hv_init` | **added** |
| `usbio diag\|gblhost\|bt` | `usbio=off\|diag,gblhost,bt` | READY: mode before the USB reset; bt probe after the Wi-Fi start | **added** |
| `usb hotplug on\|watch` | `usb_hotplug=off\|on\|watch` | READY, after the USB reset | **added** |
| `lid on\|poll` | `lid=off\|on\|poll` | READY | **added** |
| `sensors on` | `sensors=` | READY | **added** |
| `pmp probe\|start\|on` | `pmp=off\|probe\|start\|on` | READY (mode); the start runs in `hv_start` | **added** |
| `display notch` | `display_notch=` | VALIDATE: boot-args height 2560x1600 (`display_notch_safe_height`); display hook: placement below the notch | **added** |
| `display probe` | `display_probe=` | display hook | **added** |
| `display` report (every run) | (always) | display hook: `hv_display_call(REPORT)` | **added** |

READY now runs in `run_uefi.py`'s order: MTP -> usbio mode -> USB reset -> hot-plug ->
battery -> lid -> sensors -> PMP mode -> kbdlight -> Wi-Fi -> Bluetooth probe ->
`fb_improve_logo` / `fb_shutdown(true)` -> display hook (clear, stream, display report /
probe / notch, mirror), the last two as `HV.start()` does. Before, the display hook ran
first. A refused setter is logged and never fatal, as run_uefi.py prints a WARNING.

`display_notch`: only the boot-args height Mu sees and the mirror change (as
run_uefi.py's `fb_height`); the reserved framebuffer window and the launch-contract
regions keep the full 1664 rows, so the preflight golden is unchanged.

Not ported (assisted-only or not a switch): `--wdt-cpu`, ramdisk, host viewer/telemetry,
`HV.map_essential`/iodev disabling (see doubts).

Commits: m1n1 `r4/standalone` (see the report), root `r4/standalone`.

## 2. Audit: standalone vs assisted, first hardware boot

Fixed (with tests):
- **Framebuffer stream with no host.** `hv_configure_fb_stream` was set up whenever the
  build profile is "virtual display", host or not; with no host every hv tick copied a
  chunk and tried to send it to the physical UART iodev (no queue: dropped). It is now set
  up only when a USB host was bound in the boot window.
- **`cpu=` leaking into the proxy session.** `cpu=` is the only switch set before
  `hv_init`. If a stage between PLATFORM and STAGE2 fails, the runtime falls back to the
  proxy; run_uefi.py sends `j613 cpu` only when it is on, so a left-over `auto` would run
  the governor (and keep an SMC session) unasked. `runtime_failed` now sets it back to off
  (clocks already set by `cpufreq_init` stay until reboot, as they would assisted).
  `m3=` is applied after the "no in-place proxy" marker, so any later failure reboots.
- **Order** of `fb_shutdown`/display vs. the other switches (above).

Checked, same as assisted:
- MCC carveouts: `mcc_unmap_carveouts` runs from `mmu_init` at m1n1 start in both paths
  (T8122 MCC + ADT fallback, build 57); the standalone plan punches the same list out of
  the guest RAM map and refuses a carveout overlapping the fixed layout.
- PMP: `hv_pmp_start` runs inside `hv_start` in both paths, before the MTP.
- `cpufreq_init` refusal: logged, not fatal (= `--allow-unsupported-cpufreq`).
- SMC: the RTC read (BOOT_DATA, `clock=on`) uses `smc_init`/`smc_shutdown`, which hand out
  the kept session when `cpu=auto` already opened it; lid/sensors/battery come later, as assisted.
- Panel mirror with no host: needs only m1n1's own boot framebuffer mapping (`fb_init`).
- 3 s USB window: a Hackintosh with the watcher running still takes the proxy.

Doubts (not changed; unverified):
1. **Physical UART stays a console.** Assisted `HV.start()` sets every other iodev's usage
   to 0, so at runtime m1n1 prints only to USB. Standalone keeps the physical UART as
   console and vUART target; `uart_putbyte` busy-waits per byte (~87 us at 115200 baud), so
   m1n1 log lines and Mu's DEBUG serial output stall the printing CPU. Could slow the boot;
   the J313 standalone path does the same.
2. **UART RX = "user interrupt".** The hv tick treats any byte readable on
   `uartproxy_iodev` (the physical UART with no host) as a host interrupt and enters the
   proxy, freezing Windows. Harmless if the Air's debug UART RX is idle (nothing attached).
3. PMP and MTP bring-up happen inside `hv_start`, after the ESP log is sealed: their lines
   are only in the RAM ring (recovered on the next boot only if DRAM survives).
4. The USB gadget from the boot window stays up on usb-drd0 (that port is hidden from
   Windows, as assisted); nothing services it afterwards.
5. With `trackpad=on` and no `m1n1/tpmtfw-j613.bin`, VALIDATE reads `vendorfw/firmware.cpio`
   (up to 64 MiB) into a heap that never shrinks; `heap_below_guest` catches an overrun
   (proxy fallback). The helper writes `trackpad=off` in that case.
6. `diskutil info` field names the helper relies on ("Volume Name", "Partition Type",
   "Type (Bundle)", "Device Location"/"Internal", "Mounted", "Mount Point",
   "Volume Read-Only") are from memory of macOS output, not checked on this Air. If one
   differs the helper refuses (safe), it does not guess.

## 3. Helper: scripts/j613-standalone.sh (macOS on the Air)

```
sudo scripts/j613-standalone.sh install ~/Downloads/j613-<build>.tar.gz
sudo scripts/j613-standalone.sh on            # or: on mtp=off wifi=boot cpu=auto ...
sudo scripts/j613-standalone.sh status
sudo scripts/j613-standalone.sh log
sudo scripts/j613-standalone.sh off           # conf removed: back to "Running proxy..."
sudo scripts/j613-standalone.sh restore       # original boot.bin back + conf removed
```

- ESP: the one partition whose volume name is "EFI - WINDO" (two or none: stop), or
  `--disk diskXsY` before the command; then it must be internal, partition type EFI, msdos,
  and hold `m1n1/boot.bin`. Anything else: stop, nothing changed.
- `install`: the tarball may hold only `debug-uart/...` (no absolute paths, no `..`, no
  symlinks), needs `boot.bin`, `MANIFEST.json` and a `SHA256SUMS` that lists boot.bin and
  checks; then `scripts/install-esp.sh install` (it validates the image, keeps the original
  boot.bin once in `/var/backups/m1n1-windows/`, swaps atomically). It never writes a conf.
- `on`: refuses before `install` (no backup of the original); conf from the example with
  `standalone=on`, `trackpad=on` only if `m1n1/tpmtfw-j613.bin` is on the ESP; extra
  `key=value` only for keys the example has, values `[A-Za-z0-9,:./+_-]`; written to a
  temp file and renamed. A replaced/removed conf is kept in `/var/backups/m1n1-windows/`.
- `status`/`log` mount read-only. Every command leaves the ESP unmounted if it found it so.
- Nothing runs unless typed: no launch agent, no boot hook. Tests:
  `tests/test_j613_standalone_script.py` (fake diskutil/id/install-esp.sh; the written conf
  is parsed by m1n1's own `hv_j613_config.c`).

## Log lines (ESP log `m1n1/j613-standalone.log`, or the UART)

    Standalone J613: switches from ESP 0: standalone=1 mtp=1 trackpad=0 ...
    Standalone J613: switches: wifi=0 cpu=0 m3=0x0 usbio=0x0 usb_hotplug=0 lid=0 sensors=0 pmp=0 display_notch=0 display_probe=0
    Standalone J613: display_notch: guest surface 2560x1600          (display_notch=on)
    Standalone J613: display report flags 0x...                     (every boot)
    Standalone J613: WARNING: ... refused (see '<prefix>:' above)   (a setter said no)
    Standalone J613: entering guest entry=0x100510b4000 ...

plus each setter's own lines, as in hv.log: `cpufreq:`, `M3 tune:`, `usbio:`, `usbhp:`,
`lid:`, `sensors:`, `pmp:`, `display:`, `bt:`.

## Hardware check (owner; after a clean assisted run of the same build)

1. macOS on the Air, in the repo: `sudo scripts/j613-standalone.sh install ~/Downloads/j613-<build>.tar.gz`.
   Pass: "Installed standalone image", then "no m1n1/j613-standalone.conf".
2. `sudo scripts/j613-standalone.sh on`. Pass: it lists `standalone=on`, `trackpad=off`.
3. Shut down, unplug the Hackintosh, start "Windows 11" from the boot picker.
   Pass: Windows on the Air's panel, keyboard works. Fail: stuck/reboot loop.
4. Back in macOS (hold power for the boot picker if needed):
   `sudo scripts/j613-standalone.sh log`. Pass: the "switches:" line shows all new switches 0
   and the file ends with "entering guest". On a failure the last lines say where it stopped.
5. Way back at any time: `sudo scripts/j613-standalone.sh off` (or `restore`).
Then one switch at a time, e.g. `sudo scripts/j613-standalone.sh on cpu=auto`, same checks.
