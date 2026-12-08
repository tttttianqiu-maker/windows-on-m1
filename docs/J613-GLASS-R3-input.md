# J613 Glass round 3: input, backlight, lid, battery, buttons, SMC sensors

Agent `input`, branch `glass3/input`, 2026-12-08, experiment `EXP-20261208-066`.
Resources: proxy opcode `0xc2b`, AVHD block `+0x200`, vINTID 69 (reserved, unused).
Ledger: CHG-20261208-40 .. 42.

## Sources inspected

| Source | Path | Revision | Licence | Used for |
|---|---|---|---|---|
| Glass | `drivers/AppleSpiHid/AppleTrackpadPrecision.c` | ba7ea4b (dir 8d004b7) | MIT | palm rules: code adapted |
| Glass | `drivers/AppleMtpHid/*` (`AppleTrackpadHaptics.c`, palm/DWT 7c9db49, Force Touch 8d004b7) | 8d004b7 | GPL-2.0-only OR MIT | design only (Force Touch) |
| Glass | `drivers/AppleSmcSensors/AppleSmcSensors.c` | 337c4c2 | MIT | float32 decode adapted, key list |
| Glass | `drivers/AppleKbdBacklight` | 3743cc5 | GPL-2.0-only OR MIT | compared, nothing to port |
| Glass | `drivers/AppleLidAngle`, `drivers/AppleAopSensors` | d897b89 | GPL-2.0-only OR MIT | ruled out (AOP) |
| Glass | `drivers/AppleSmcButtons` | cb9a6c4 | GPL-2.0-only OR MIT | compared, nothing to port |
| Glass | `drivers/AppleSmcBattery` | 2f328ec | MIT | compared (no `_BTP`), Mu idea |
| Glass | `drivers/AuroraPlatformPower` | e5084c1 | GPL-2.0-only OR MIT | lid policy: ruled out |
| Glass | `targets/`, `integration/` (J613/T8122/J615 grep) | ba7ea4b | MIT | no J613 input data |
| aura | hv code (J613 branches) | 416c096b | data | no M3 input code |
| Asahi Linux | `arch/arm64/boot/dts/apple/t8122.dtsi`, `t8122-j613-j615.dtsi`, `hwmon-laptop.dtsi`, `drivers/hwmon/macsmc-hwmon.c` | 69fdc85 | GPL (facts only) | SMC key names, types, thermal limits |
| m1n1 | `proxyclient/m1n1/fw/smc.py` `get_key_info()` | in tree | MIT | key-info message format |

## What applies to J613 and what does not

Ported:

- **Disable-while-typing, edge palm strips, palm-only click suppression** (Glass
  `AppleTrackpadPrecision.c`). J613's MTP trackpad gives the same contact data. All three are
  off by default. Windows' own touchpad sensitivity setting stays the default mechanism.
- **SMC sensors** (Glass `AppleSmcSensors`, read-only half). These are moved into m1n1, because m1n1
  owns the SMC. Windows only reads registers. The J613 keys come from Linux t8122.dtsi and
  hwmon-laptop.dtsi.

Not ported, with reasons:

- **Force Touch host mode** (`AppleTrackpadHaptics.c`):
  - Glass switches the actuator to host mode with feature report 0x21=1. It reads the factory
    waveforms with GET 0x22/0x23 and plays clicks with OUTPUT 0x53.
  - It reads pressure from finger byte 26. Its thresholds are press 120, release 75 and deep 500.
  - Windows haptic PTP needs the Button Press Threshold report, plus usages 0x41 (intensity), 0x42
    (waveforms) and 0x43 (manual trigger).
  - This is large. A bug leaves the trackpad with no click at all, because in host mode the
    firmware stops clicking by itself. Today the firmware's autonomous click already works (haptic
    click OK since build 42).
  - Design for a later round: m1n1 would forward 0x21/0x53 through a new AVHD write register, the
    driver would expose haptic PTP usages, and the whole thing would be gated by a
    `ForceTouchHostMode` registry value, default 0.
- **Glass "palms use slots only while two stay free"**. This only matters with four or more
  contacts including palms. Our tracker already keeps palms without Confidence.
- **Keyboard backlight**. Glass `AppleKbdBacklight` uses fpwm channel 0, 24 MHz, a 960-cycle period
  and the write order ON, OFF, CTRL. That is what `hv_kbdlight.c` already does. Glass has no idle
  auto-off.
- **Lid angle** (`AppleLidAngle`, AOP EPIC `las`) and **ambient light** (AOP `als`). Both are AOP
  services on T8122, and m1n1 does not run the AOP. The sensor block's CAPS bits 4/5 say so.
- **Fan**. J613 is fanless and has no fan keys. CAPS bit 3 is always 0.
- **SMC buttons**. `AppleSmcButtons` uses MSLD/bHLD/NTAP and events 0x7201/0x7203. That equals
  `hv_lid.c` (`j613 lid`).
- **AuroraPlatformPower lid policy**. It combines the hinge angle with MSLD and treats a
  disagreement as open. That needs the AOP angle.
- **AppleSpiHid transport**. It is the SPI keyboard of J313/J316. J613 uses MTP.

## What was ported (commits)

| Change | Repo | Commit |
|---|---|---|
| CHG-20261208-40 palm rules (protocol + driver + INF + tests) | root | a110e126eda42fed6c098d0d64852fea407d8207 |
| CHG-20261208-41 SMC sensors, `smc_get_key_info`, host test | m1n1_windows | 8ac826729df6e1e38c415722741279f2f57083b1 |
| CHG-20261208-41 `j613 sensors`, run_uefi.py hook, submodule bump, pytest | root | cd78d9cbc0e260645c27cbb465291e3cdd5646ff |
| CHG-20261208-42 this document | root | see ledger |

## Switches and log lines

### Palm rules (AppleMtpInput)

The settings are DWORDs in the devnode's `Device Parameters`
(`HKLM\SYSTEM\CurrentControlSet\Enum\ACPI\APPL0613\<instance>\Device Parameters`). The INF
creates them as 0 with NOCLOBBER, so values you set survive a driver update. The driver reads
them when the device starts.

| Value | Range | Glass default | Meaning |
|---|---|---|---|
| `PalmTypingDelayMs` | 0..2000 (0 off) | 300 | a touch that starts this long after a new key press is a palm for its life |
| `PalmEdgeZonePercent` | 0..35 (0 off) | 10 | during that window, a pointing contact in the left/right strip (percent of width) becomes a palm |
| `PalmClickSuppression` | 0/1 | on | a click that starts while only palms touch is not sent |

At D0 exit the driver writes `PalmOptions` (typing, plus edge<<16, plus click<<24) and the
counters `PalmTypingRejections`, `PalmEdgeRejections` and `PalmClicksSuppressed`.

### SMC sensors (m1n1)

Switch: `j613 sensors on|off`. This writes `firmware/sensors`, or set `J613_SENSORS=1`.
`run_uefi.py` then calls `hv_sensors_mode(1)`, which sends `P_HV_SENSORS` (0xc2b). The default
is off.

Behaviour:

1. At the start, each key is checked once with SMC get-key-info. Temperature and power keys
   must be `flt ` with size 4. `mTPL` must be `si32` with size 4. Any other key is left out.
2. Every 30 s, m1n1 runs `smc_init` → `smc_read_exact` → `smc_shutdown`. It never writes.
   If a refresh takes more than 250 ms, the period doubles, up to 240 s.
3. If a read fails or gives an implausible value (temperature outside -40..150 C, power
   outside -1..500 W, pressure outside 0..255), the last good value is kept and the key's
   VALID bit is cleared.
4. A key that fails 5 refreshes in a row is dropped from PRESENT.

The block at AVHD `+0x200` is u32 registers, read-only. It reads 0 while the switch is off.
The AVHD VERSION is unchanged.

| Offset | Register | Contents |
|---|---|---|
| +0x00 | MAG | `SENS` |
| +0x04 | PRESENT | bit n = key n is on this SMC with the expected type |
| +0x08 | VALID | bit n = the last read of key n was good |
| +0x0c | SEQ | refreshes done |
| +0x10 | CAPS | bit0 temperatures, bit1 power, bit2 thermal pressure, bit3 fan, bit4 ALS, bit5 lid angle (bits 3-5 are always 0 on J613) |
| +0x14 | PERIOD | refresh period in s |
| +0x18 | HOT | hottest valid CPU die key, deci-Kelvin (0 = none) |
| +0x1c | HELD | reads held back so far |
| +0x20.. | keys 0..13 | Te05 Te0P Tp05 Tp0L Tp0b Tp0r TB0T TW0P TCHP TH0x (deci-Kelvin), PSTR PDTR PHPC (mW), mTPL (level) |

Log lines in hv.log:

- `sensors: ON (SMC read-only, 30 s refresh, AVHD +0x200)`
- One line per key: `sensors: Te05 type 'flt ' size 4 flags 0x..`, or `... not on this SMC`.
- `sensors: N of 14 keys present (mask 0x...., caps 0x.)`
- `sensors: #1 cpu max 45.3 C Te05 41.0 ... PSTR 3.21 W ... mTPL 0 (held 0, guest reads 0)`.
  This appears after refreshes 1 and 2 and then every 20th refresh.
- `sensors: refresh took N ms, period now N s`, or `sensors: Xxxx failed 5 refreshes in a row ..., left out`
- `sensors: Windows read the sensor block the first time ...`. This only appears once Mu reads
  the block (see below).

vINTID 69 is not used. The block is polled. 69 stays reserved for a later GED that would call
`Notify(TZ, 0x80)` when a threshold is crossed.

## Ideas for the mu agent (not edited here)

1. **ACPI thermal zone from the block.**
   - `ThermalZone(TZ00)`: `_STA` gated on MAG == `SENS` and on bit 0..5 of PRESENT.
   - `_TMP` = HOT (+0x18), or 2732 when it is 0.
   - `_TZP` 300 (30 s, the refresh period). Because the block is polled, use `_TZP`, not a GED.
   - `_PSV` 3732 (100 C): the SoC die passive limit, `apple,soc-die-passive-millicelsius`.
   - `_HOT` 3832 (110 C). Avoid `_CRT` at 110 C. The PMP firmware already holds the die below
     that, and a misread would power the machine off.
   - With no `_PSL`/`_TC1`/`_TC2`, Windows only displays the zone. That is fine for a first run.
2. **Battery `_BTP`** (round 2 noted that it is missing). It needs a write register in the
   battery block and an m1n1 compare against BUIC. This is out of scope here. The sensor block
   gives `TB0T` for a battery temperature display.
3. The cpufreq agent (+0x280) can read HOT at `+0x218` instead of reading the SMC a second time.

## Hardware checks

Run each one separately, with an `EXPERIMENTS.md` entry before and after (owner).

1. **SMC sensors** (`j613 sensors on`, nothing else new)
   - Run and log in to Windows.
   - `j613 hv | grep sensors:` should show the per-key type lines and `N of 14 keys present`.
     Expected: the six CPU keys present. TB0T, TW0P, TCHP, PSTR, PDTR, PHPC and mTPL are
     probably present. TH0x is unverified on J613.
   - `#1` and `#2` lines should show CPU temperatures between 30 and 60 C at idle and PSTR of a few W.
   - There should be no `refresh took` line, and keyboard/trackpad must behave as before.
   - `j613 sensors off` then makes the next run print no `sensors:` lines.
   - Failure signs: `SMC unavailable`, or every key `not on this SMC`. The second one would mean
     the get-key-info reply format is wrong.
2. **Typing window** (`PalmTypingDelayMs` = 300, then disable/enable the device in Device Manager)
   - Type, and touch the trackpad within 0.3 s: the pointer does not move.
   - After 0.3 s the pointer moves normally.
   - `PalmTypingRejections` > 0 after the device is disabled.
3. **Edge strips** (`PalmEdgeZonePercent` = 10, together with step 2)
   - Move a finger along the left edge while typing: it stops being a pointer.
   - The same move without typing works.
   - `PalmEdgeRejections` > 0.
4. **Palm-only click** (`PalmClickSuppression` = 1)
   - Rest a palm (a large contact) and press with it: no click.
   - A finger click works, and the haptic click still happens because it comes from the firmware.
   - `PalmClicksSuppressed` > 0.
5. **Defaults**: with all three at 0, the driver behaves exactly as before. `PalmOptions` = 0.

## Unverified

- Which of the 14 keys exist on this Air, and their types. They come from Linux t8122 DTs and
  Glass M5 data. The probe decides at runtime.
- The get-key-info reply layout (size, type, flags) comes from the m1n1 proxyclient. It has
  not yet been used from C on T8122.
- PSTR/PDTR/PHPC units (W as float) come from Glass. This is not confirmed on M3.
- The cost of booting and quiescing the SMC every 30 s while Windows runs. The battery block
  does this every 60 s. The slow-refresh back-off is the safeguard.
- None of the palm rules have run on hardware. Their thresholds are Glass's, tuned on other
  trackpads.
