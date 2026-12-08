# J613 Glass round 3: summary (2026-12-08)

Round 3 of porting aurora-silicon's Glass (Windows drivers, ba7ea4b), aura (T8122 m1n1
fork, main 416c096b) and Aurora Mu (063c6b3) to this M3 Air. Seven parallel agents, one
area each; their own write-ups are linked below. Rounds 1/2: docs/J613-GLASS-2026-12-07.md.
Everything new is in build 57 (EXP-20261208-066). Every switch is **off by default**.

Licensing: code was copied only from files with an MIT SPDX header (cited where used);
"MIT AND GPL", GPL and unlabeled sources were used for facts only.

## What is in build 57

| Area | What it does | Default | Doc |
|---|---|---|---|
| MCC / SError | TZ carveouts are now unmapped from iBoot's ADT list when the MCC windows do not cover it (before: silently left mapped); MCC plane count read fix; read-only T8122 report in hv.log (AMCC read-only region, DCP/DCPEXT `__OS_LOG` buffers vs m1n1's memory, the carveout an SError address falls in, MTP DMA window) | always on (bug fix + read-only report) | [mcc](J613-GLASS-R3-mcc.md) |
| M3 CPU tuning | `j613 m3 <name>`: one opt-in tuning bit at a time for SError tests (p-chickens, e-chickens, dc-mva, siq, cntrdir, wfi-ret, nex-pg, acc-bp) | off | [mcc](J613-GLASS-R3-mcc.md) |
| Display | macOS 14.x DCP firmware fixes (cherry-picks); read-only ADT display report (always); `j613 display probe on` (guarded DCP/DART probe); `j613 display notch on` (2560x1600 below the notch with `j613 screen on`); `j613 display log` | report on, rest off | [display](J613-GLASS-R3-display.md) |
| PMP | `j613 pmp probe` = read-only checks + memcpy benchmark; `start` = starts the T8122 power processor (one-way until the Air reboots); `on` = start + CPU memory floor (Aurora measured 21 -> 67..92 GB/s CPU copy) | off | [pmp](J613-GLASS-R3-pmp.md) |
| CPU clocks | `j613 cpu fixed` (E 2268 / P 2172 MHz) or `auto` (governor: guest load + SMC die temperatures, steps down at 95 C, lowest state at 105 C, fail-safe with recovery) | off (iBoot's clocks) | [cpufreq](J613-GLASS-R3-cpufreq.md) |
| SMC sensors | `j613 sensors on`: 14 SMC temperatures/power, read-only every 30 s, AVHD +0x200 | off | [input](J613-GLASS-R3-input.md) |
| Trackpad palms | Glass palm rules in AppleMtpInput (typing delay, edge strips, palm-click suppression), registry DWORDs, all 0 = off | off; needs the next driver package | [input](J613-GLASS-R3-input.md) |
| USB / Bluetooth | `j613 usbio diag` (read-only USB2 PHY lines), `gblhost` (ADT host-role DWC3 list, with `usb tunables`), `bt` (read-only Bluetooth function probe, with `wifi probe`) | off | [usbio](J613-GLASS-R3-usbio.md) |
| Mu | PPTT cache nodes (E 128K/64K/4M, P 192K/128K/16M); SMBIOS now says MacBook Air (13-inch, M3, 2024), Mac15,12, Apple M3, 8 cores (before: M1, 6 cores) | always on | [mu](J613-GLASS-R3-mu.md) |
| RTKit | `rtkit_boot` gives up after 10 s instead of hanging (every coprocessor) | always on | [pmp](J613-GLASS-R3-pmp.md) |

Proxy opcodes: 0xc26 cpu, 0xc27 pmp, 0xc28 display, 0xc29 usbio, 0xc2a usb hotplug,
0xc2b sensors, 0xc2c m3. AVHD page: +0x200 sensors, +0x280 CPU clock status.

## Risks to know before the run

- **SMBIOS change** = new hardware identity for Windows. If Windows is activated, it may
  ask to reactivate. Check Settings > System > Activation in run 1.
- **`__OS_LOG` overlap** (mcc agent): aura says J613 iBoot leaves DCP/DCPEXT log buffers at
  stage-1 base +0x120000/+0x140000, which may fall inside m1n1's .bss. The new report line
  says whether it does on this Air; if yes, that is the strongest SError lead so far.
- **SMC sessions**: lid, CPU governor and sensors now share one SMC session (reference
  counted, one lock). Never leave the SMC booted without a reader (EXP-045/046).
- **PMP start is one-way** until the Air reboots. Run `probe` first.

## What does not apply to the M3 Air (and why)

- Glass AppleBcmWifi / ApplePcie / AppleUsbDwc3 / AppleUsb4 / AppleTypeC: other chips or
  scaffolds; our Wi-Fi runs in m1n1 with virtio-net to Windows.
- Glass Force Touch host mode: needs a factory calibration we cannot read safely yet.
- Glass AppleKbdBacklight, AppleSmcButtons: ours already does the same.
- Glass AppleLidAngle / AppleAopSensors: need the AOP, which is not up on J613.
- Glass AppleAgxGpu / AppleAgxWddm: a WDDM GPU driver is a long project (feasibility only).
- Aurora Mu MADT boot-CPU order, GTDT/FADT/SPCR: ours is hardware-proven; Aurora's T8122
  package was never booted.
- Aurora Mu _LPI, thermal zone, _BTP: need data we do not expose yet.
- aura's Linux FDT handoff fixes (PCIe aliases): no device tree goes to Windows.
- Linux floor governor: m1n1 sets one static PMP floor instead.
- Bluetooth driver (KMDF BTHX from Glass): designed, not built (needs m1n1 to boot BT).
