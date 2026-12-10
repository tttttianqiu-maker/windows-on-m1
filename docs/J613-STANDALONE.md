# J613 standalone boot (no Hackintosh)

Status 2026-11-29: implemented in m1n1 and host-tested. **Off by default.** It has
not run on hardware yet.

## What it is

Today the Air's ESP `m1n1/boot.bin` fails its preflight on J613. It then prints
"Running proxy..." and the Hackintosh runs `run_uefi.py`. This change gives
boot.bin a J613 runtime (`m1n1_windows/src/hv_autonomous_runtime_j613.c`) that
does the same work as `run_uefi.py` and proxyclient `HV`, in C, and enters Mu
without a host.

The gate is one file on the stub ESP: `m1n1/j613-standalone.conf`. The example
is `config/j613-standalone.conf.example`. boot.bin enters Windows by itself only
when that file exists, parses, and says `standalone=on`. In every other case it
falls back to "Running proxy..." exactly as today:

- the file is missing
- the file has a bad line
- the file says `standalone=off`

## Boot flow (boot.bin with a J613 manifest, layout id 0x613)

1. `hv_autonomous_boot_if_present` runs the 3 s USB debug-host window. If a host
   attaches, the proxy takes over (the assisted workflow, unchanged).
2. `hv_autonomous_prepare` sees chip T8122 and calls `hv_autonomous_prepare_j613`.
   The J313 path is untouched.
3. The VALIDATE stage:
   1. Checks layout 0x613 and the chip.
   2. Checks the heap is below the guest.
   3. Runs `nvme_init`.
   4. Reads the switches (`rust_esp_read_file`, first ESP that has the file).
   5. Loads the trackpad firmware, and the Wi-Fi files when `wifi=boot|on` ("Wi-Fi" below).
   6. Picks the vUART target.
   7. Checks the RAM bounds.
   8. Builds the J613 launch-contract golden and preflights PRE_HV_INIT.
   
   Any failure here runs `nvme_shutdown` and goes to the proxy fallback.
   A failure in a later stage, once `hv_init` has run, reboots instead
   (see Known issues).
4. PLATFORM → DECOMPRESS (xz Mu FD, CRC) → BOOT_DATA → STAGE2 → PCI_NVME →
   XHCI → VUART (POST_HV_INIT) → READY (switches, POST_MAPS) → ENTERED
   (PRE_GUEST, `hv_start`).

## run_uefi.py step → C function → status

Status values:
- **ported**: the step is in C.
- **tested**: covered by host tests.
- **missing**: not in C.

| run_uefi.py / proxyclient step | C (m1n1_windows/src) | status |
|---|---|---|
| Board/layout pin (`--phys-base`, predicted guest base) | `J613_AUTONOMOUS_LAYOUT` (generated from `config/j613-guest-layout.json`), `hv_assisted_layout_compute` in `prepare_boot_data` | ported, tested (layout generator `--check`, golden test) |
| Launch descriptor / `capture_contract` at 4 checkpoints | `hv_launch_golden_j613_init`, `HV_J613_STANDALONE_*_SCHEMA`, `check_checkpoint` | ported, tested (`hv_launch_golden_j613_test`) |
| `--allow-unsupported-cpufreq` | PLATFORM stage: a `cpufreq_init` failure is logged and is not fatal | ported |
| `j613 cpu fixed\|auto` (P_HV_CPUFREQ_MODE before `cpufreq_init`) | `cpu=`: `hv_cpufreq_set_mode` in PLATFORM before `cpufreq_init`; reset to off if the launch falls back to the proxy | ported (round 4), parser tested vs `tools/j613/cpu.py` |
| `j613 m3 <name>` (P_HV_M3_TUNE before `hv.init()`) | `m3=`: `m3_tune_set` in STAGE2 right before `hv_init` | ported (round 4), tested vs `m3tune.py` |
| `--no-guest-gxf` | `enter_guest`: no SPRR/GXF set-up | ported |
| `firmware/*` switch files (`j613 mtp/screen/usb/battery/kbdlight`) | `hv_j613_config_parse` on `m1n1/j613-standalone.conf`, `read_switches` | ported, tested (`hv_j613_config_test`, `tests/test_j613_standalone_config.py`) |
| `HV.load_raw`: copy ADT, TrustCache, SEPFW, preoslog, Mu; boot args; RVBARs | `prepare_boot_data`, `prepare_secondary_rvbars` | ported |
| `HV.load_raw`: `/chosen/memory-map` (SEPFW, TrustCache, DeviceTree, BootArgs, preoslog, Kernel-mach_header) | `hv_j613_edit_guest_adt` (`hv_j613_plan.c`) on `hv_adt_edit.c` | ported, tested byte-for-byte vs proxyclient (`tests/test_j613_standalone_adt.py`) |
| `HV.load_raw`: drop `__OS_LOG` segments under /arm-io | `hv_adt_edit_remove_segment` | ported, tested |
| `HV.setup_adt`: delete the USB debug-port nodes, product strings | `hv_j613_edit_guest_adt` | ported, tested |
| `j613 mtp off` → `/chosen wom-avhd-off` | `hv_j613_edit_guest_adt` (`hide_avhd`) | ported, tested |
| ADT window check (`align(devtree_size)`) | capacity-checked edits; growing edits last; tail zeroed | ported, tested |
| MCC TrustZone carveout unmap (m1n1 90dbf4c) | `hv_j613_plan_ram_maps` from `mcc_carveouts` | ported, tested |
| `hv.init()`, guest RAM, /arm-io pass-through | `map_stage2`: `hv_init`, `hv_prepare_guest_cpu_state`, `hv_map_hw` | ported |
| `--low-mem` `map_hw` | `map_stage2` | ported |
| PCI ECAM + NVMe (`hv_pci_init`) | PCI_NVME stage | ported (existing function) |
| `XHCI-C-HOOK` ordering (0xb02280000) | `hv_vgic_rearm_j313_xhci_trace` | ported (existing function) |
| vUART | `map_vuart`. With a host bound it uses USB; otherwise the physical UART, which nobody reads on the Air | ported |
| `tba.video` | boot args in `prepare_boot_data` | ported |
| Framebuffer validation against RAM, firmware and ramdisk | `hv_j613_layout_regions`, golden regions | ported, tested |
| `HV.start`: `fb_improve_logo`, `fb_shutdown(True)` | end of `apply_switches`, after every other switch, as in `HV.start()` | ported |
| `configure_display_consumers`: clear the FB, stream to the host, `j613 display`, `j613 screen on` panel mirror | `configure_display` (`hv_configure_fb_stream` only with a host bound in the boot window, `hv_display_call`, `hv_configure_fb_mirror`) | ported. Without a host the panel mirror is the only display |
| Trackpad firmware (`firmware/tpmtfw-j613.bin`) | `load_trackpad_firmware`: `m1n1/tpmtfw-j613.bin`, else `vendorfw/firmware.cpio`; HIDF check; `hv_dchid_set_mt_firmware` | ported, tested (cpio/HIDF) |
| `j613 usb reset` | `hv_usb_ordered_reset` | ported |
| `j613 battery on` | `hv_battery_set_mode` | ported |
| `j613 kbdlight on N` | `hv_kbdlight_setup` | ported |
| `j613 usbio diag\|gblhost\|bt` | `usbio=`: `hv_usbio_set_mode` (before the USB reset), `hv_usbio_bt_probe` after the Wi-Fi start | ported (round 4), tested vs `usbio.py` |
| `j613 usb hotplug on\|watch` | `usb_hotplug=`: `hv_usb_hotplug_set_mode` after the USB reset | ported (round 4), tested vs `usb_hotplug.py` |
| `j613 lid on\|poll` | `lid=`: `hv_lid_set_mode` | ported (round 4), tested vs `lid.py` |
| `j613 sensors on` | `sensors=`: `hv_sensors_set_mode` | ported (round 4) |
| `j613 pmp probe\|start\|on` | `pmp=`: `hv_pmp_set_mode`; the start itself runs in `hv_start` (after the ESP log is sealed) | ported (round 4), tested vs `pmp.py` |
| `j613 display` report / `probe` / `notch` | `configure_display`: the ADT report every boot, `display_probe=`, `display_notch=` (boot args height 1600, mirror below the notch; the reserved window and launch contract keep 1664 rows) | ported (round 4) |
| `j613 gpu probe` | `gpu_probe=`: one `hv_gpu_call(REPORT)` between the sensors and the PMP mode, guest RAM = the layout base to the RAM end (as run_uefi.py) | ported (2026-12-10), tested |
| `j613 poweroff on` | `poweroff=`: `hv_poweroff_set_mode(1)` after the PMP mode (as run_uefi.py) | ported (2026-12-10), tested |
| `--ramdisk` | not loaded; its window is kept free (Windows boots from the SSD) | not needed |
| `j613 clock` → `/chosen wom-wall-clock` (host clock, `tools/j613/guest_clock.py`) | `hv_j613_wall_clock_apply` (`hv_j613_rtc_hw.c`: SMC `CLKM` + PMU `rtc_offset` over SPMI) on `hv_j613_rtc.c`; `clock=`, `tz=`, `utc_offset_minutes=` | ported, tested (`hv_j613_rtc_test`, `tests/test_j613_standalone_config.py` vs guest_clock.py and the tz database, `tests/test_j613_standalone_adt.py` byte-for-byte vs run_uefi.py). See [Wall clock](#wall-clock) |
| Built-in Wi-Fi (`j613 wifi probe/boot`, `j613 wifi add`, P_HV_WIFI 0/1/3/4) | `hv_j613_wifi.c` (`wifi=` switch, files from the ESP), selection/NVRAM/networks check in `wlan_files.c` | ported, tested (C vs `tools/j613/wifi_fw.py`/`wifi_net.py` on shared fixtures: `tests/test_j613_standalone_wifi.py`; `wlan_files_test`; background join in `tests/c/test_brcm_msgbuf.c`). See "Wi-Fi" below |
| `HV.map_essential` PMGR/other tracers; `HV.start` disabling the other iodevs | — | **missing**: pass-through, as on J313 standalone |
| `--wdt-cpu` | — | not ported (opt-in, off in assisted mode too) |
| Host-only: hv.log | `hv_j613_log.c`: RAM ring + `m1n1/j613-standalone.log` on the ESP (see "Reading the log") | ported, tested (`hv_j613_logring_test`, `tests/rust_esp_log`) |
| Host-only: browser FB viewer, telemetry, SIGINT snapshot, `hv.run_shell` | — | assisted only (no host) |

## Wall clock

Assisted mode hands Mu the Hackintosh's local time (`run_uefi.py`, `j613 clock`). The
standalone runtime reads the Air's own RTC instead and sets the same ADT property,
`/chosen wom-wall-clock` = `struct.pack("<QQ", local seconds since 1970, CNTPCT)`, as the
last guest ADT edit in BOOT_DATA. Mu's `VirtualRealTimeClockLib` is unchanged.

How the RTC is read (the Asahi Linux way):
- `drivers/rtc/rtc-macsmc.c` `macsmc_rtc_get_time()`: UTC seconds =
  `sign_extend64(CLKM + rtc_offset, 47) >> 15`. `CLKM` is a 6-byte SMC key (a 48-bit
  counter at 32768 Hz). `rtc_offset` is a 6-byte NVMEM cell in the primary PMU.
- SMC: 6 bytes do not fit the reply, so they come from the SMC's shared SRAM buffer
  (`smc_read_exact`, as `drivers/mfd/macsmc.c` `apple_smc_rw_locked()`; the reply size
  must be 6, as rtc-macsmc checks).
- PMU: `drivers/nvmem/apple-spmi-nvmem.c` reads the cell over SPMI (Extended Register
  Read Long above 0xff, regmap-spmi). Where the cell is comes from the device trees:
  T8122 (Asahi `t8122.dtsi`) and T8112 (`t8112.dtsi`): SPMI controller `0x2e4714000` /
  `0x23d714000`, PMU (stowe) at address 0xe, `rtc-offset@f900`; T8103 (`t8103.dtsi`):
  `0x23d0d9300`, 0xf, `0xd100`. m1n1 checks this against the ADT: an `/arm-io/nub-spmi*`
  or `spmi*` node with that MMIO base, with a child whose `reg` is the PMU address
  (proxyclient `m1n1/hw/pmu.py`). Read-only: nothing is written to the SMC or the PMU.
- The whole second is paired with the counter value at its start (the 1/32768 s
  fraction is taken off CNTPCT).

Settings in `m1n1/j613-standalone.conf` (strict: a bad value makes the whole file
invalid, so boot.bin falls back to the proxy):

| setting | meaning |
|---|---|
| `clock=on` (default; also `real`) | the RTC, in the zone below |
| `clock=off` | no property: Mu's 2019-01 clock (as `j613 clock off`, the expired-password escape) |
| `clock=YYYY-MM-DD` / `clock=YYYY-MM-DDTHH:MM` | that local start time (12:00 without a time), counting from boot; no RTC read |
| `tz=<POSIX TZ>` | zone for `clock=on`. The last line of a tz database file, for example `CET-1CEST,M3.5.0,M10.5.0/3` (Europe/Berlin, Windows "W. Europe Standard Time"), `EST5EDT,M3.2.0,M11.1.0`, `IST-5:30`. Only `Mm.w.d` rules (no `Jn` / `n`); a summer-time zone must give its rules. Note the POSIX sign: `CET-1` is UTC+1 |
| `utc_offset_minutes=N` | instead of `tz=`: a fixed offset east of UTC, -720..840 (60 = UTC+1), no summer time |

Windows keeps the RTC in local time, so the zone must match the Windows install's zone
(`tools/j613/autoinstall/oobe-unattend.xml`: W. Europe Standard Time; the example conf
sets it). Without `tz=` / `utc_offset_minutes=` the guest gets UTC. Only one of them
may be given.

When the property is left out (Mu then starts at 2019-01, as `j613 clock off`):
- `clock=off`;
- the RTC read fails (no cell for the chip, ADT check, SPMI, SMC);
- the RTC reads before 2020-01-01 or from 2100-01-01 UTC (implausible, as after an RTC
  reset), or the local / fixed time is outside Mu's window [2020, 2100);
- no room in the guest ADT window.

Log lines (physical UART, or the USB console if a host attached in the boot window):

    Standalone J613: clock: CLKM <12 hex> + /arm-io/<bus> <pmu>@0xf900 rtc_offset <12 hex> = <s> s UTC + <n>/32768
    Standalone J613: clock: wom-wall-clock = 2026-12-03 20:15:07 local (UTC+01:00) counter 0x...
    Standalone J613: clock: wom-wall-clock left out (<reason>): Mu starts at 2019-01

Hardware check (not run yet): the first line's UTC time must match macOS's clock; in
Windows, `Get-Date` must show the local time. The SPMI controller base, PMU address and
cell offset for T8122 come from the Asahi device tree, not from this Air's ADT.

## What boot.bin does on hardware

- **Today (installed boot.bin, J313 layout id):** PREFLIGHT FAIL → "Running proxy...".
- **With this build, no conf or `standalone=off`:**
  - The log says "Standalone J613: …".
  - NVMe is initialized and shut down again.
  - Then "Running proxy...".
  - With a conf that says `standalone=off` (and `log=esp`, the default),
    m1n1 first writes `m1n1/j613-standalone.log` on that ESP. Without a conf
    nothing is written.
  
  The Hackintosh workflow is the same as today.
- **With `standalone=on`:** Windows starts without the Hackintosh.
  - The display is the panel mirror (`screen=on`).
  - The trackpad works if its firmware is on the ESP.
  - Windows has Wi-Fi only with `wifi=on` (or `boot`) and the Wi-Fi files on the ESP
    ("Wi-Fi" below). The clock comes from the Air's RTC (see [Wall clock](#wall-clock)).
  - There is no hv.log. `m1n1/j613-standalone.log` on the ESP holds m1n1's
    log up to the moment Windows starts (see "Reading the log"). Guest UART
    output goes to the physical UART.
  - Once hv_start runs there is no proxy fallback. A hypervisor crash reboots
    the Air, which then runs boot.bin again and may boot-loop.

## Reading the log (no host)

m1n1 keeps its own console output and writes it to the stub ESP, so a failed
standalone boot leaves something to read.

What is written:

- File: `m1n1/j613-standalone.log` on the ESP that holds
  `m1n1/j613-standalone.conf`. No other file is written, and the `m1n1`
  folder is never created.
- Size: at most 256 KiB. The file is overwritten on each boot, with the
  newest output kept.
- A write is refused, and the file left as it was, in three cases:
  - the volume is marked dirty, for example macOS did not unmount it cleanly;
  - the write would leave less than 1 MiB free;
  - the data is over the 256 KiB bound.
- Switch: `log=esp` (default) or `log=off` in `j613-standalone.conf`. Without
  a valid conf nothing is written.

When it is written (`hv_autonomous_runtime_j613.c`):

1. After the VALIDATE stage fails or finds `standalone=off`, before the proxy
   fallback.
2. After any later stage fails, before the proxy fallback. NVMe is still up
   and the guest has not run.
3. Once, right before `hv_start`. After that, m1n1 never writes the ESP in
   that boot (`hv_j613_log_seal`).

Why there is no later write: from `hv_start` on, Windows drives the SSD
through the virtual NVMe (`hv_nvme.c`). That uses the same controller and
queue as m1n1's own `nvme_read`/`nvme_write`. Windows can also mount the ESP.
A write from the hypervisor tick would race the guest's I/O and its FAT cache,
so there is no periodic write.

The RAM ring (`hv_j613_log.c`, `hv_j613_logring.c`):

- It starts at the beginning of the J613 path. It first gets the console
  history that m1n1 still holds (the last 8 KiB), then every console line,
  the hypervisor's included.
- It sits in 256 KiB right below the guest RAM, when that RAM is above the
  m1n1 heap. It also stays clear of these:
  - the boot framebuffer;
  - every `/chosen/memory-map` and `/chosen/carveout-memory-map` entry;
  - the MCC carveouts.
- Each write is cleaned to DRAM. The runtime's heap check then uses the ring
  as its limit. If the heap ever grows into the ring, the ring stops.
- If there is no room below the guest, the ring is on the heap, for this boot
  only.

### Does the log survive a crash after hv_start?

Only if DRAM keeps its contents through the reset. **Not verified for this
path.** What the sources show:

- xnu (`pexpert/arm/pe_init.c`) keeps its panic log in RAM: iBoot's panic
  region (`/pram` "reg", `/chosen/embedded-panic-log-size`). It expects iBoot
  to "extract panic log from previous session crash". So on Apple Silicon at
  least that region survives the panic reset, and iBoot reads it.
- Nothing found says that other DRAM survives. m1n1's crash path is
  `flush_and_reboot()` → `reboot()` (`start.S`) → `wdt_reboot()`, a watchdog
  reset.
- On the next boot, iBoot, the stub m1n1 and boot.bin all run before the ring
  is read. Any of them could reuse that RAM.

So the ring checks itself:

- It has a magic, its size, a boot number and a check value. Only `head`
  changes, with one aligned store.
- The next standalone boot reads it before reformatting. If the header is
  intact, the file gets a "previous boot N (recovered from RAM after the
  reset)" section before this boot's output (at most 96 KiB of it, unprintable
  bytes shown as `?`).
- The file's second line always says `previous boot: recovered…` or
  `previous boot: none`. That line answers the question on hardware.
- The ring does not use iBoot's `/pram` region, because iBoot reads that
  region after a reset and its handling of foreign data there is unknown.

Boot loop: each boot rewrites the file. The file then holds the previous
boot's crash (if DRAM survived) and the current boot up to `hv_start`.

### Reading it from macOS on the Air

The ESP is the stub's EFI partition, the same `diskXsY` that
`scripts/install-esp.sh` takes. Mount it read-only, so reading cannot change
it:

```sh
diskutil list                     # the stub's EFI partition, e.g. disk0s4
diskutil mount readOnly disk0s4   # prints the mount point, e.g. /Volumes/EFI
cat /Volumes/EFI/m1n1/j613-standalone.log
diskutil unmount disk0s4
```

If the volume name differs, `diskutil info disk0s4 | grep "Mount Point"` shows
it. If macOS reports the volume as dirty, run First Aid on it in Disk Utility
before the next standalone boot: m1n1 does not write to a dirty volume.

Things to check in the file:

- `ring: RAM below the guest at 0x…` (persistent placement) or `heap, this boot
  only`.
- `previous boot: recovered…`: DRAM survived the reset.
- The last lines before `entering guest`: how far the boot got.

## The helper on the Air: scripts/j613-standalone.sh (round 4)

In macOS on the Air, in the repo, all with `sudo` (docs/J613-R4-standalone.md):

| command | what it does |
|---|---|
| `install <build.tar.gz>` | checks the build (only `debug-uart/`, SHA256SUMS incl. boot.bin), then `install-esp.sh install` (original boot.bin kept once in `/var/backups/m1n1-windows/`). Writes no conf. |
| `on [key=value ...]` | writes `m1n1/j613-standalone.conf` from the example: `standalone=on`, `trackpad=on` only if `m1n1/tpmtfw-j613.bin` is on the ESP, other keys as given (only keys the example has). Refuses before `install`. |
| `off` | removes the conf only (back to "Running proxy..."). |
| `status` / `log` | read-only: what is installed, the conf, the files; the ESP log. |
| `restore` | `install-esp.sh restore` + removes the conf. |

The ESP is the one partition named "EFI - WINDO" (or `--disk diskXsY`), and it must be an
internal EFI/msdos partition holding `m1n1/boot.bin`, or the script stops without a change.
A replaced or removed conf is copied to `/var/backups/m1n1-windows/<disk>.j613-standalone.conf.prev`.

## What installing it would need (not done; owner's yes first, CLAUDE.md)

Both steps are disk/boot changes on the Air:

1. Build: `BOARD=j613 sh scripts/build-development.sh --display virtual --debug uart`,
   or `j613 build <name>` (m1n1 only). The result is `dist/j613/debug-uart/boot.bin`.
2. Install boot.bin to the stub ESP from macOS on the Air:
   `sudo scripts/install-esp.sh install --disk diskXsY --image boot.bin`.
   This backs up to `/var/backups/m1n1-windows/`, renames atomically, and
   `restore` undoes it. With no conf file this changes nothing visible.
3. Only for the hardware test: copy the example to the same ESP as
   `m1n1/j613-standalone.conf` with `standalone=on`. Optionally add
   `m1n1/tpmtfw-j613.bin`, and the Wi-Fi files ("Wi-Fi" below).

## Hardware test (proposal)

1. Install boot.bin without a conf file. Check that the Air still reaches
   "Running proxy..." and that `j613 again` still runs Windows assisted.
2. Write the conf with `standalone=on mtp=off trackpad=off battery=off`. Boot
   with the Hackintosh unplugged. Expected: Windows on the panel.
3. Then `mtp=on`, then `trackpad=on`, one at a time (the same order as the
   SError plan).
4. Log check, done along the way: after any run, read
   `m1n1/j613-standalone.log` from macOS ("Reading the log").
   - Step 1 with a conf saying `standalone=off`: the file must exist and end
     in the proxy fallback.
   - Step 2: it must end in `entering guest`.
   - After a crash that rebooted the Air into another standalone boot: the
     second line says whether DRAM kept the previous boot's ring.

Risk and way back:
- A crash after `hv_start` can boot-loop.
- Way back: hold the power button for the boot picker and start macOS. In macOS,
  either delete the conf or set `standalone=off`, or run `install-esp.sh restore`.
- The 3 s USB window still lets the Hackintosh take over when it is plugged in.

## Wi-Fi

Status 2026-12-03: implemented and host-tested; never run on hardware (Wi-Fi has not run in
the assisted path either yet: EXP-059/060 pending). Off unless the conf says `wifi=`.

### What m1n1 does

`wifi=off|probe|boot|on` in `m1n1/j613-standalone.conf` (default `off`):

| value | what runs | Windows |
|---|---|---|
| `off` | nothing | no Wi-Fi adapter |
| `probe` | PCIe link, chip id, OTP (`j613 wifi probe`) | no adapter |
| `boot` | + firmware boot and dongle init (`j613 wifi boot`) | virtio-net adapter, no network |
| `on` | + the saved networks: scan, join the strongest, reconnect (`j613 wifi add`) | adapter, link up once joined |

The steps are `run_uefi.py`'s Wi-Fi block, in C (`m1n1_windows/src/hv_j613_wifi.c`):

1. VALIDATE (NVMe up, the same ESP as the conf): reads `m1n1/wifi/firmware.cpio` and, for
   `on`, `m1n1/wifi/networks.bin`. All ESP reads happen
   here, long before `hv_start`. A missing file is logged; it never stops the launch.
2. READY (before `hv_start`, after the other switches): `wlan_probe` → firmware choice from
   the chip revision, the OTP and the ADT antenna, exactly as `tools/j613/wifi_fw.py`
   `select()` (`wlan_fw_select`, `wlan_files.c`) → NVRAM conversion as `nvram_blob()` with
   the ADT MAC → `wlan_boot` with the ADT calibration blob → `wlan_set_networks` →
   `wlan_connect_start`.
3. The join runs from `wlan_poll` while Windows boots: assisted mode waits up to ~2 min for
   the first round, standalone does not (Windows sees the cable plugged in once joined).
   Reconnects work as in assisted mode (`docs/J613-WIFI.md`).

The 256-byte firmware random seed (assisted: `os.urandom(256)` on the Hackintosh) is
SHA-256 in counter mode over 64 bytes from the SEP's random generator (`sep_get_random`,
as m1n1's kboot uses for Linux), iBoot's `/chosen random-seed` and the timer
(`wlan_seed_derive`). With fewer than 32 bytes from both sources the firmware is not
started.

Every failure is logged and leaves Windows without Wi-Fi; none stops the launch. The networks
file is wiped from m1n1's heap once the Wi-Fi code has its copy (and on a failed launch).

### The files on the ESP

Next to `m1n1/j613-standalone.conf`, on the same ESP:

| file | content |
|---|---|
| `m1n1/wifi/firmware.cpio` | newc cpio ("070701"), one member `brcm/<name>` per firmware file. `<name>` is what asahi-installer installs (`wifi_fw.Collection.files()`): `brcmfmac<chip><stepping>-pcie.apple,<board>[-<module>[-<vendor>[-<version>]]][-<antenna>].<bin\|txt\|clm_blob\|txcap_blob\|sig>`. Only chip 4388 and board `apple,dnieper`, every stepping/module/antenna (m1n1 chooses at boot). NVRAM `.txt` is already processed (asahi-installer `process_nvram`). At most 64 MiB. |
| `m1n1/wifi/networks.bin` | `struct wlan_nets` (`wlan.h`), the bytes `wifi_net.pack_wlan_nets()` gives `P_HV_WIFI` stage 3: exactly 1128 bytes, little-endian. `u32 magic "WNTS"` (0x53544e57), `u32 count` (≤ 8), then 8 × 140-byte `struct wlan_net`: `u32 magic "WNET"` (0x54454e57), `u32 ssid_len` (1..32), `u8 ssid[32]`, `u8 pmk[32]` (WPA2 PMK, PBKDF2-SHA1(password, SSID, 4096)), `u32 pass_len` (0..63; 0 = the network was saved as a 64-hex-digit key), `char pass[64]`. Unused entries are zero. |

m1n1 does not look for Wi-Fi firmware in the stub's `vendorfw/firmware.cpio`: whether this
Air's copy has the 4388 files is not known, and `networks.bin` has to be copied anyway.

**`networks.bin` holds the Wi-Fi passwords in plain text** (as `firmware/wifi-net` does on
the Hackintosh). Anything that can read the stub ESP can read them: macOS as admin, any OS
booted on the Air, and Windows as administrator (the ESP is on the SSD Windows uses, without a
drive letter until someone assigns one). m1n1 never prints them (only network names).

### Making the files (Hackintosh) and copying them (macOS on the Air)

Copying to the ESP is a change on the Air's disk: owner's yes first (CLAUDE.md).

1. Hackintosh, once the Wi-Fi firmware and networks are set up as for assisted Wi-Fi
   (`j613 wififw`, `j613 wifi add "<network>"`):

   ```
   j613 standalone-esp-files
   ```

   It writes a new folder `~/Desktop/j613-esp-wifi-<date>/` with `m1n1/wifi/firmware.cpio`
   and `m1n1/wifi/networks.bin` (mode 0600), and prints the network names and which `wifi=`
   to set. It only writes into that new folder (an existing, non-empty folder is refused);
   it never touches a disk. `j613 standalone-esp-files <folder>` picks the folder. Firmware
   only: `python3 tools/j613/standalone_esp.py <folder> --no-networks`.
2. Put the folder on a USB stick (or AirDrop it). Not through iCloud or mail: the passwords
   are inside.
3. macOS on the Air, Terminal (the stick shows up as `/Volumes/<stick>`):

   ```
   diskutil list
   ```

   The stub's ESP is the small `EFI` partition ("EFI - ..." from the Asahi installer) on
   the internal disk that holds `m1n1/boot.bin` and `m1n1/j613-standalone.conf`. Then, with
   its identifier (e.g. `disk0s5`) and the mount point `diskutil` prints:

   ```
   sudo diskutil mount disk0s5
   ESP="/Volumes/EFI - WINDO"            # what diskutil printed
   ls "$ESP/m1n1/boot.bin" "$ESP/m1n1/j613-standalone.conf"   # both must be there
   df -h "$ESP"                          # room for firmware.cpio
   sudo mkdir -p "$ESP/m1n1/wifi"
   sudo cp /Volumes/<stick>/j613-esp-wifi-*/m1n1/wifi/* "$ESP/m1n1/wifi/"
   sudo nano "$ESP/m1n1/j613-standalone.conf"   # wifi=on (or wifi=boot without networks)
   sudo diskutil unmount "$ESP"
   ```

   Then delete the folder from the stick and the Desktop.

Afterwards: a changed network or password means making the files again and copying
`networks.bin` again; a macOS update that changes the Wi-Fi firmware means copying
`firmware.cpio` again. `wifi=off` in the conf turns all of it off without deleting anything.

### Log lines (physical UART / ESP log; no hv.log without the Hackintosh)

| line | meaning |
|---|---|
| `Standalone J613: Wi-Fi: wifi=on, firmware from m1n1/wifi/firmware.cpio (N bytes)` | VALIDATE read the firmware |
| `... no m1n1/wifi/networks.bin: no network to join` | `wifi=on` without the networks file |
| `... probe OK: chip 4388 rev R, OTP module=... vendor=... version=...` | stage 0 |
| `... antenna X0, MAC from the ADT, calibration N bytes` | the ADT inputs of the selection |
| `... bin: brcmfmac4388c0-pcie.apple,dnieper.bin (N bytes)` (one per kind) | what `wifi_fw.select()` would pick |
| `... firmware random seed from 64 SEP bytes and 64 ADT random-seed bytes` | seed sources |
| `... firmware boot + dongle init OK (...)` | stage 1 done; Windows gets the adapter |
| `... joining the strongest of N saved network(s) while Windows starts` | background join started |
| `wlan: ...` | the same lines as assisted mode (`docs/J613-WIFI.md`) |

## Known issues found on the way (fixed)

- `rust/src/adt.rs` accessors ignored their `dt` argument and used the global
  ADT, so the J313 runtime's `adt_setprop(guest_adt, …)` edited the host ADT.
  They now work on the tree they are given (host test `adt_rust_test`, two
  distinct ADT blobs). `adt_setprop` still only overwrites a property of the
  same size; J613 keeps `hv_adt_edit.c` because it adds, grows and deletes.
- The J313 runtime named "Kernel_mach__header" (proxyclient's attribute
  spelling). The ADT property is "Kernel-mach_header" (`HV_ADT_PROP_KERNEL_HEADER`,
  host test `hv_guest_memory_map_test`).
- `tools/artifact_manifest.py` described only the J313 guest contract. It now
  has the J613 contract (layout 0x613, `config/j613-guest-layout.json`, checked
  against `hv_launch_golden_j613`); `build-standalone.sh` passes `--board`.
- A stage failure after VALIDATE fell back to the proxy with `hv_init` and NVMe
  still up. Now `nvme_shutdown` runs, and after `hv_init` the runtime reboots
  instead (there is no inverse of `hv_init` upstream; hv_init starts the secondaries, which
  spin in m1n1 code that a chainload would overwrite).
  After the reboot the 3 s USB window lets an attached host take the proxy.
  A deterministic failure after `hv_init` with no host attached will reboot in
  a loop; the way back above applies.
