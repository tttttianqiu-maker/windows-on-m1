# power-input: SMC / PMU+RTC / lid+button / keyboard backlight / MTP / ACPI battery (J613, T8122)

Agent `power-input`, 2026-12-03. Base: m1n1_windows `claude/project-thread-3mo34x` 98842aa.

## Sources (read 2026-12-03)

| Source | Version | License |
|---|---|---|
| AsahiLinux/linux branch `asahi`, sparse clone in `(local clone)` | 201be96 (2026-11-16) | per file, below |
| `arch/arm64/boot/dts/apple/t8122.dtsi`, `t8122-j613.dts`, `hwmon-laptop.dtsi` | same | GPL-2.0+ OR MIT |
| `drivers/power/supply/macsmc-power.c` | same | GPL-2.0-only OR MIT |
| `drivers/mfd/macsmc.c`, `drivers/input/misc/macsmc-input.c`, `drivers/rtc/rtc-macsmc.c`, `drivers/power/reset/macsmc-reboot.c`, `drivers/nvmem/apple-spmi-nvmem.c`, `drivers/gpio/gpio-macsmc.c`, `drivers/soc/apple/rtkit-helper.c` | same | GPL-2.0-only OR MIT |
| `drivers/hid/dockchannel-hid/dockchannel-hid.c` | same | GPL-2.0 OR MIT |
| `drivers/pwm/pwm-apple.c` | same | GPL-2.0 OR MIT |
| torvalds/linux master `arch/arm64/boot/dts/apple/t8122.dtsi` | 2026-12-03 | GPL-2.0+ OR MIT (no smc/spmi/mtp nodes yet in mainline) |
| AsahiLinux/m1n1 main, clone in `(local clone)` | 5d915ba (2026-11-26) | MIT up to ce2b8a4 (2026-10-02), GPL-2.0 after |
| aurora-silicon.github.io `src/data/support.json` | main 88e3572 | site data (facts only) |
| Microsoft, "ACPI battery and power subsystem firmware implementation", https://learn.microsoft.com/en-us/windows-hardware/design/component-guidelines/acpi-battery-and-power-subsystem-firmware-implementation | 2026-12-03 | docs (facts only) |

No code was copied. The one code change ports facts (key names, cell offsets, order) only.

## Findings

| Fact | Source | What the port does | Verdict |
|---|---|---|---|
| SMC: `smc@2ec400000` + SRAM `0x2ede00000` (1 MiB), `apple,t8122-smc`, `apple,t8103-smc`; mailbox `asc-mailbox-v4` | t8122.dtsi | `/arm-io/smc` from the ADT, endpoint 0x20 | matches; no M3-specific endpoint or protocol change in macsmc.c (t8103 compatible fallback) |
| SMC protocol: READ 0x10, WRITE 0x11, INIT 0x17, NOTIFICATION 0x18, data ≤4 bytes inline, timeout 500 ms, NTAP=1 at probe / 0 before shutdown | macsmc.c | smc.c same values, 500 ms timeout, NTAP in hv_lid.c | matches |
| SMC GPIO key `gP` + lowercase 2-digit hex, value `CMD_OUTPUT (1<<24) \| level` | gpio-macsmc.c | hv_dchid.c `smc_gpio_key`, same | matches |
| MTP reset GPIOs: afe-reset = SMC GPIO 8, stm-reset = SMC GPIO 24 (active low); GPIO_CMD 3 = pulse 10 ms | t8122-j613.dts, dockchannel-hid.c | J613_GPIO_AFE_RESET 8 / STM 24, 10 ms pulse | matches |
| MTP: `mtp@2fa400000`, SRAM `0x2fac00000`+1 MiB, `apple,rtk-helper-asc4`, CPU_CONTROL 0x44 RUN bit 4, DART stream 1, DockChannel `fifo@2fab14000`, data window `0x2fab28000`, fifo-size 0x800, firmware `apple/tpmtfw-j613.bin`, reset_interface(0) then (2) after firmware | t8122.dtsi, t8122-j613.dts, rtkit-helper.c, dockchannel-hid.c | hv_mtp.c / hv_dchid.c same values | matches (no 2026 changes upstream) |
| Keyboard backlight = `pwm-leds` on `fpwm1` (0x2a1044000, ps_fpwm1, clkref 24 MHz), period 40000 ns; regs CTRL 0x00, OFF 0x18, ON 0x1c, ENABLE\|OUTPUT_ENABLE\|UPDATE; not SMC | t8122-j613.dts, t8122.dtsi, pwm-apple.c; Aurora lists J613 keyboard backlight "works" | hv_kbdlight.c: same base, 960 cycles at 24 MHz, same bits | matches |
| Lid/button: MSLD u8 (1 = closed), bHLD u32 bit 0, events 0x7203 / 0x7201, codes 0x01 / 0x06 / 0xfe / 0x00 | macsmc-input.c (asahi) | lid_proto.h same | matches |
| Battery keys: BUIC u8 %, B0FC/B0DC u16 mAh, B0AV u16 mV, B0AC s16 mA, B0CT u16, BNCB u8 cells, nominal 3800 mV/cell, AC online = CHIS u32 != 0 | macsmc-power.c | hv_battery.c / dchid_proto.c same keys and sizes | matches |
| Linux status uses CH0R/CHCE/CHCC/AC-i/BSFC/CHNC/CHSC; critical = BCF0 (u8 on SMC fw ≥ 2.7, else u32, chosen by key size) and ACSt | macsmc-power.c | charging = AC && B0AC > 0; critical = discharging, on battery, ≤ 5 % | works for Windows (state bits mutually exclusive, "neither" when idle on AC as MS requires); BCF0 = candidate (below) |
| B0RM byte order depends on SMC firmware (big endian before 2.7) | macsmc-power.c `macsmc_swap_b0rm` | not read (remaining = BUIC × B0FC) | good: avoids the endianness trap |
| RTC = sign_extend(CLKM + rtc_offset, 47) >> 15; rtc_offset cell pmic@e `0xf900`, 6 bytes, spmi `0x2e4714000` | rtc-macsmc.c, t8122.dtsi | hv_j613_rtc*.c same | matches |
| PMU nvmem cells: boot-stage@f701, boot-error-count@f702 bits 0-3, panic-count@f702 bits 4-7, boot-error-stage@f703, shutdown-flag@f70f bit 3, pm-setting@f801, fault-shadow@867b (16), socd@8b00 (0x400) | t8122.dtsi | used: rtc_offset only | power-off now uses boot_stage + shutdown_flag (commit below) |
| Power-off: MBSE='offw', boot_stage=0, shutdown_flag=1, NTAP=0, MBSE='off1', 100 ms; restart: MBSE='rest', shutdown_flag=0, then 'phra' | macsmc-reboot.c, macsmc.c | PSCI SYSTEM_OFF ran `flush_and_reboot()` (the Air rebooted on "Shut down"; docs/J613-LID.md promises shut down) | **fixed (opt-in)**, commit 9da0b05 |
| SPMI: ack-condition fix (upstream 94a8cb8) and gen-4 register layout (a09a5e2) | m1n1 upstream | already in the fork's spmi.c | nothing to do; T8122 is gen 1 (`apple,t8103-spmi` compatible) |
| m1n1 upstream 2025–2026 in smc.c / dockchannel / mtp / kbd / lid | git log | — | no relevant upstream changes (smc.c untouched upstream) |
| hwmon on laptops: PHPC, TB0T, TCHP, TW0P, SBAV, VD0R (J613 has no fan keys) | hwmon-laptop.dtsi | none exposed to Windows | not needed now (candidate: ACPI thermal zone from TB0T) |
| MS battery rules: `_BIX` rev 0, mW units, low ≤ 5 % of design, granularity 1 ≤ 1 %, granularity 2 ≤ 75 mW, cycle count > 0, Notify 0x81 on `_BIX` change, Notify 0x80 on `_BST` change, "must implement `_BTP`" | MS doc | DSDT BAT0: rev 0, mW, low 3 %, gran 1/1 mWh, BGED notifies 0x80/0x81/ADP 0x80; **no `_BTP`**; cycle count 0 when unknown; rate 0xFFFFFFFF when unknown | conforms except `_BTP` (candidate; Mu change, needs the Docker build) |

## Code changes

Branch `feat/power-input` in `(agent worktree)` (m1n1_windows), one commit:

- **9da0b05** `hv: opt-in real power-off for guest PSCI SYSTEM_OFF (J613)`
  - `src/poweroff_proto.{c,h}` (MIT, pure): the Linux macsmc-reboot power-off order
    (MBSE offw → PMU boot_stage 0xf701 = 0 → PMU 0xf70f bit 3 set (read-modify-write) →
    NTAP = 0 → MBSE off1 → 100 ms). off1 is never sent if the shutdown flag could not be
    written (Linux: without it "the device will just reboot"); offw/boot_stage/NTAP failures
    are logged only, as Linux does.
  - `src/hv_poweroff.{c,h}`: hardware ops (smc_write, spmi_ext_{read,write}_long on pmic@e),
    `hv_poweroff_set_mode()`, `hv_poweroff_system()`; T8122 only.
  - `src/hv_j613_rtc_hw.c`: `hv_j613_pmu_open()` (same ADT cross-checked PMU lookup the clock
    uses; `read_rtc` unchanged).
  - `src/hv_psci.c`: `hv_psci_turn_off_system()` calls `hv_poweroff_system()` first; it returns
    when off (default) or on failure, then the old `flush_and_reboot()` runs.
  - `src/proxy.{h,c}`, `proxyclient/m1n1/proxy.py`: `P_HV_POWEROFF_MODE = 0xc28`,
    `hv_poweroff_mode(enable)`. 0xc28 is in the "0xc25..0xc29 for parallel branches" gap:
    the lead should check no other branch took it.
  - Test: `tests/poweroff_proto_test.c` (in run_host_tests.sh): exact order and values,
    bit-cell RMW keeps other bits, soft vs fatal failures, no off1 without the flag, no wait
    after a refused off1.
- Verification: `make host-tests` passes (baseline passed too). All m1n1 C objects compile
  with `make -k USE_CLANG=1 TOOLCHAIN=/usr/bin/ LLDDIR=/usr/bin/` (aarch64 clang); the full
  image does not link here (no `aarch64-unknown-none-softfloat` Rust target, no aarch64
  gcc). `tests/python` result unchanged from baseline (2 failed / 5 errors there too, in
  test_loadobjs).
- Not done (outside my worktree): host wiring. `run_uefi.py` + `scripts/j613` need a
  `j613 poweroff on|off` switch that calls `p.hv_poweroff_mode(1)` before the guest starts
  (same pattern as `hv_lid_mode`), and docs/J613-LID.md should then say that "Shut down"
  only powers off with it on.

## Candidates needing a hardware run / owner decision

1. **Power-off (9da0b05)**, opt-in. Run: `j613 poweroff on` (once wired), Windows Start > Shut
   down. Expect `poweroff: guest SYSTEM_OFF, turning the Mac off` and the Air off (no
   reboot). Failure lines: `poweroff: failed at <step> ... falling back to a reboot`. Note:
   if off1 fails after the flag was written, the fallback WDT reboot may also end "off"
   (that is what the PMU flag means). With it on, follow mode no longer restarts the run
   after a shutdown: the owner presses the power button. Concurrency: SYSTEM_OFF uses the
   SMC session from the calling CPU; the lid/battery tick may use the same session from
   CPU 0 — Windows normally calls SYSTEM_OFF after CPU_OFF of the others, so not expected,
   but watch for `SMC: message id ... still outstanding`.
2. **Restart through the SMC** (Linux: MBSE 'rest', boot_stage 0, shutdown_flag 0, then
   'phra'): not changed; PSCI SYSTEM_RESET stays the validated WDT reboot. Setting
   boot_stage = 0 before it would stop iBoot from seeing every Windows reboot as an unclean
   one (boot_stage stays 0x2f, iBoot's value, under the hypervisor) — needs a run to see if
   iBoot/macOS cares.
3. **Battery critical from BCF0** instead of / in addition to "≤ 5 %": the SMC's own flag
   (Linux reads it once at probe "to enable critical shutdown notifications"); size 1 byte
   on SMC firmware ≥ 2.7 else 4 — needs SMC GET_KEY_INFO (0x13), not implemented in smc.c.
4. **`_BTP` in the J613 DSDT** (MS: "must implement"): a store-only `_BTP` is enough because
   m1n1 already notifies on every change; Mu change, so it waits for the next Docker build.
5. **Cycle count 0** when B0CT fails (MS: must be > 0): cosmetic.
6. No M3-specific SMC endpoint, mailbox or key differences were found for battery, AC,
   lid, power button, RTC, GPIO in the 2026-11 Asahi tree; mainline Linux has no T8122 SMC
   node yet.
