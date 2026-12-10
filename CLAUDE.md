# Agent handoff: Windows 11 on the MacBook Air M3 (J613, T8122)

Read `AGENTS.md` first (source-first rules, experiment ledger, change ledger),
then **`docs/J613-HANDOFF.md`** (the complete history and technical detail).
This file is the operational state for an agent running **on the Hackintosh**
(Intel macOS, repo at `~/src/windows-on-m1`, branch `j613-bringup`).

## Owner rules

- **Ask before any disk or boot change on the Air** (partitions, formatting,
  boot files, BCD, firmware). Builds and assisted runs are fine.
- Commits: no assistant attribution trailers (AGENTS.md). Every hardware run
  gets an `investigation/EXPERIMENTS.md` entry before and after; every change a
  row in `investigation/CHANGES.csv` (`python3 -m pytest -q tests/test_change_ledger.py`).
- The owner wants short instructions and minimal manual steps.

## Physical setup

- Air boots its "Windows 11" boot-picker entry = Asahi stub + m1n1 -> standalone
  image fails preflight -> "Running proxy..." on USB (usb-drd0 port).
- After an m1n1 crash the Air reboots by itself back into proxy mode.
- Hackintosh sees two `/dev/cu.usbmodem*` (proxy, vuart).
- USB install stick (WinPE) is only for offline Windows work; WINSRC (exFAT on
  the Air's SSD) holds scripts, `install.wim`, and the `j613-jobs` mailbox.

## Commands (`scripts/j613`)

- `j613 go [N]`  one-command pre-run checklist (pull, pick build, status, watcher, run); `j613 help` lists all
- `j613 lid on|poll|off` (experimental lid switch + power button, build 55+)
- `j613 watch`  watcher: runs the newest `~/Downloads/j613-*.tar.gz`, follow mode
- `j613 again`  re-run the current build (watcher must be running)
- `j613 log`    MTP/DockChannel lines of `hv.log`; `j613 hv` tail of `hv.log`
- `j613 probe`  read-only MTP power/ADT probe (Air at proxy, watcher stopped)
- `j613 status` next tarball the watcher will run + all switches (check before every run)
- `j613 mtp off|on` (off also hides the AVHD device from Windows, build 48+:
  escape hatch if AppleMtpInput crashes Windows), `j613 screen on|off` (Windows on the Air's panel, build 39+),
  `j613 usb reset|normal` (experimental Linux-ordered guest USB reset, build 40+),
  `j613 battery on|off` (experimental Windows battery from the SMC, build 44+),
  `j613 kbdlight on [0-8]|off` (experimental keyboard backlight, Fn+F5/F6, build 47+)
- `j613 input`  one-line verdicts for keyboard/trackpad (+ battery, Wi-Fi) from `hv.log`
- Built-in Wi-Fi (experimental, build 51+ m1n1 side, 52+ Windows adapter):
  `j613 wififw` (firmware packed in macOS on the Air by scripts/j613-wifi-fw.sh),
  `j613 wifi "<network>" ["<password>"]` (prompts when left out; `j613 wifi forget`,
  `j613 wifi probe|boot|off`), Windows driver: scripts/j613-netkvm.sh in macOS on the
  Air stages Red Hat's NetKVM ARM64 + a one-shot install job in the j613-jobs mailbox.
- `j613 poweroff on|off` (experimental): Windows Shut down turns the Air off (SMC/PMU
  sequence of Linux macsmc-reboot) instead of rebooting it; press the power button to boot
  again. Standalone: `poweroff=on`.
- Memory/CPU speed as Windows sees it (macOS on the Air, WINSRC mounted):
  `bash scripts/j613-perf.sh` stages a one-shot read-only job (winsat mem/cpu, 4 min after
  the next boot), `--read` shows the result and whether `j613 pmp on` is worth a run.
- Build (Linux or macOS with the cross toolchain):
  `BOARD=j613 sh scripts/build-development.sh --display virtual --debug uart`
  -> `dist/j613/debug-uart/` (MANIFEST.json, SHA256SUMS); package as
  `tar -czf ~/Downloads/j613-<name>-<n>.tar.gz -C dist/j613 debug-uart`.

## Building on the Hackintosh (Intel macOS) — no Docker

- **Use `j613 build <name>`** (`scripts/j613-build-m1n1.sh`): compiles m1n1
  natively and reuses the installed `J613_EFI.fd`; writes
  `~/Downloads/j613-<name>.tar.gz` for the watcher. Needs
  `brew install llvm lld rustup` (+ `rustup-init`,
  `rustup target add aarch64-unknown-none-softfloat`) and python3.
- **Do not set up Docker.** It is only needed if `mu/` changes (Mu last changed
  in c0cd337); the script refuses with a clear message in that case. All
  current work (trackpad SError) is m1n1-only.
- Commit before building so MANIFEST.json says `source_dirty: false`.
- CI artifacts without login and the trackpad firmware: see docs/J613-HANDOFF.md §3, §6.

## State (2026-12-09)

Working:
- SMP, Windows 11 Pro on the internal SSD (assisted, virtual display only;
  the physical DCP handoff is rejected by M3 DCP firmware, EXP-20261105-006).
- MTP keyboard/trackpad coprocessor in m1n1 (`m1n1_windows/src/hv_mtp.c`,
  `hv_dchid.c`): DAPF init, SRAM 0x2fac00000, OSLOG buffer reply, DockChannel
  HID, all interfaces; keyboard reports flow; trackpad firmware upload with
  power-method-1 fallback; haptic click works. Exposed to Windows as the AVHD
  device (IPA 0x5300000000, GSIV 65, ACPI `APPL0613`).
- Windows driver `drivers/apple-input/windows/AppleMtpInput` (CI job
  build-j613-mtp-arm64; host tests `tests/test_apple_input_j613.py`).

Open, in priority order:
00000. **Build 58 (2026-12-09, EXP-20261209-067, docs/J613-TONIGHT.md top)**: round 4
   (docs/J613-R4.md): MCC TZ decode fix, RTKit timeout keeps DMA buffers, Wi-Fi fixes,
   standalone parity + `scripts/j613-standalone.sh`, `j613 triage`, `j613 gpu probe on`
   (GPU not portable from Glass yet, docs/J613-R4-gpu.md). Supersedes build 57 (never ran).
0000. **Build 57 (2026-12-08, EXP-20261208-066, superseded by build 58)**: Glass round 3
   (docs/J613-GLASS-R3.md): MCC carveout fallback + T8122 report, DCP 14.x fixes, Mu SMBIOS
   M3/PPTT caches, opt-in `j613 pmp|cpu|sensors|display|usbio|m3`. Download build (Mu changed).
000. **Build 55 (2026-12-03, EXP-20261203-063, docs/J613-TONIGHT.md top)**: build 54's run
   (never ran) + round-3 bug hunt (CHG-20261203-001..012: vGIC SPI priorities, PSCI CPU_ON,
   ICC traps, NVMe shutdown flush + lost IRQ, virtio alignment, escan bounds, adt.rs tree,
   Mu PPTT/FADT/RTC), `j613 lid on|poll|off` (opt-in, docs/J613-LID.md, vINTID 68, 0xc25),
   `j613 go` / `j613 help`, standalone RTC clock + ESP log + Wi-Fi (boot.bin, not installed).
   Driver round-3 fixes (CHG-20261203-012) are in the tree but not in a pinned CI package yet.
00. **Build 54 (2026-11-29, EXP-20261129-062, docs/J613-TONIGHT.md top)**: build 53's
   goals + AppleMtpInput 0.3 (Precision Touchpad, Caps Lock LED, Fn lock; CI run
   46279947765), bug sweep, USB hotplug (`j613 usb hotplug`), Wi-Fi WPA3 + saved networks
   (`j613 wifi add`), standalone boot runtime (off; install-esp.sh needs the owner's yes,
   docs/J613-STANDALONE.md). `j613 collect` makes one report file.
0. **Build 53 (2026-11-29, EXP-20261129-061, docs/J613-TONIGHT.md top)**: root cause
   of AppleMtpInput Code 10 found: m1n1 hv_start() mapped the EL2 ADT over the AVHD
   page at 0x5300000000 (fixed in m1n1 d371f7c). Expired password ("password has
   expired", install made on the 2024 guest clock): `j613 clock off` for one run +
   the never-expire job (j613-netkvm.sh --password-only), then `j613 clock on`.
   Driver package with start diagnostics: CI run 46275912282.
1. **SErrors** (builds 35/36, also EL1 SErrors in WinPE): likely cause found
   2026-11-09 — m1n1 had no T8122 MCC support, so the TrustZone carveouts
   stayed mapped (m1n1 + guest stage 2); L2C_ERR_ADR 0x103fbbdc140 /
   0x103fc1f4600 is in the carveout area just below the top of the 16 GiB DRAM.
   Fixed in m1n1 90dbf4c (build 38), hardware check pending
   (EXP-20261109-048; handoff §7). Keep `j613 mtp off` and the trackpad
   firmware renamed (`firmware/tpmtfw-j613.bin` -> `.bin.off`) until a clean
   run, then re-enable one at a time.
2. Windows Setup is broken ("could not complete the installation" after a
   hard reset mid-Setup). Reinstall: `scripts/j613-postcfg-prep.sh --reinstall`
   on the Air arms a one-shot flag; WinPE reinstalls and applies settings,
   driver, test signing, no automatic repair, then powers off. Do it with
   build 38. The watcher always runs the NEWEST ~/Downloads/j613-*.tar.gz —
   check with `ls -t ~/Downloads/j613-*.tar.gz | head -1` before a run.
3. Keyboard/trackpad in Windows: EXP-049 (build 40) = keys reach m1n1, no
   input in Windows. m1n1 ae2af33 (CHG-20261109-010) sanitizes what the guest
   gets (Linux descriptor fixup, plain guest keyboard descriptor, ISO swap,
   trackpad report trim, queue fixes) and logs guest AVHD use ("dchid: avhd");
   m1n1 5df3acb adds the hid-apple Fn layer. EXP-053 (build 42): m1n1 side
   all OK (keyboard, trackpad 12194x7408, ISO), but Windows never started the
   driver (Setup left ACPI\APPL0613\0 at Code 28; DISM-staged package not
   retried). Next: EXP-054 with build 45 (or 43/44; Mu 4766076+: AVHD _UID
   0x613 = new devnode), docs/J613-TONIGHT.md; fallback
   scripts/j613-windows-diag.sh. Build 44+ also has Fn + top row media keys
   (m1n1 481eb50) and the opt-in battery (m1n1 641ec3b/97af25a, Mu
   5b3ed9f/c0278d4: BAT0/ADP1 on the AVHD page, SMC read-only every 60 s,
   bad reads never reach Windows); battery run = EXP-055 after EXP-054.
   Build 47 adds the real Windows clock (Mu f469884 + run_uefi.py: host local
   time via ADT /chosen wom-wall-clock; before, Windows booted at 2019-01),
   the T8122 EVT_USB2_CTL step in `j613 usb reset` (EXP-052) and the opt-in
   keyboard backlight (EXP-056).
4. USB under Windows: cause understood (Linux dwc3-apple.c: one connect event
   per PHY+DWC3 init; eUSB2 repeater reset by the PD chip). Build 40 logs the
   AIC level of the xHCI IRQ and has `j613 usb reset` (Linux-ordered reset).
   Full write-up and the run order for everything else (screen, standalone,
   battery, Wi-Fi, audio, GPU): `docs/J613-RESEARCH-2026-11-09.md`.
5. Built-in Wi-Fi (2026-11-10/11, implemented, hardware pending): m1n1 runs the BCM4388
   like Linux brcmfmac (wlan.c PCIe/power, brcm.c attach + firmware boot, brcm_msgbuf.c
   rings/ioctls, brcm_fwil.c dongle init + WPA2-PSK join with the firmware supplicant)
   and gives Windows a virtio-net adapter at 00:01.0 of the emulated PCIe root
   (hv_vnet.c, INTA -> vINTID 67 via the DSDT _PRT) that NetKVM drives. Host tests run
   the protocol code against a simulated dongle (tests/test_brcm_msgbuf.py) and the
   device model the way NetKVM drives it (tests/test_vnet.py). EXP-059 (build 51:
   firmware + join) then EXP-060 (build 52: Windows adapter). Run steps, log lines and
   limits: `docs/J613-WIFI.md`.

## References in this repo / scratch

- Asahi `t8122.dtsi` (MTP, DART, DockChannel), Linux `drivers/soc/apple/rtkit.c`,
  `rtkit-helper.c`, `drivers/hid/dockchannel-hid/`, aurora J613 overlay
  (`power-method 2`, firmware-version specific; this Air's MTP firmware
  rejects it with 0xe00002c2).
