# J613 lid switch + power button for Windows (`j613 lid`)

Experimental, off by default. With it on, Windows sees an ACPI lid (closing the lid is
reported to Windows) and an ACPI power button (a press of the Touch ID / power key is
reported to Windows). No sleep is involved: m1n1 only reports; what Windows does is its
power setting (set below).

## Use

```
j613 lid on        # SMC events (recommended)
j613 lid poll      # fallback: no events, SMC read every 2 s
j613 lid off       # default
j613 status        # shows "lid        : on (experimental)"
```

Once in Windows (an admin prompt, or a j613-jobs mailbox job), set the lid to do nothing
and the power button to shut down. This platform cannot sleep (no S3, Modern Standby is
off: `PlatformAoAcOverride 0` from the install, hibernate off), so "Sleep", the Windows
default for both, is not an action that works here:

```
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /setdcvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS PBUTTONACTION 3
powercfg /setdcvalueindex SCHEME_CURRENT SUB_BUTTONS PBUTTONACTION 3
powercfg /setactive SCHEME_CURRENT
```

(LIDACTION / PBUTTONACTION: 0 do nothing, 1 sleep, 2 hibernate, 3 shut down.) The same in
the UI: Control Panel > Power Options > "Choose what closing the lid does" > "When I close
the lid: Do nothing", "When I press the power button: Shut down". Shut down from the
button goes through Windows' normal shutdown (PSCI SYSTEM_OFF to m1n1). By default m1n1
answers SYSTEM_OFF with a reboot; `j613 poweroff on` (m1n1 hv_poweroff.c, opt-in,
hardware check pending) makes it a real power-off the way Linux macsmc-reboot does it. The button press
is a short press: holding the key about 10 s still forces the Mac off in the SMC, whatever
Windows does (Linux macsmc-input sees that as button code 0x00 "held long"; m1n1 logs it).

## Check after a run

`j613 input` has a section `-- lid switch + power button`. Close the lid for 3 s, open
it, press the power key once (short) while Windows runs. hv.log lines (`j613 hv`, all
start with `lid:`):

```
lid: lid switch + power button ON (SMC events (NTAP) + MSLD/bHLD every 1 s), setup ... us
lid: start: MSLD ok 0x0 (lid open), bHLD ok 0x0 (power button up)
lid: Windows read the lid/button flags the first time (_STA/_LID: lid open, power button present)
lid: Windows connected the lid/button event interrupt (GED, vINTID 68)
lid: lid closed (SMC event 0x72030100) at 95 s, Windows notified via GED
lid: Windows took events 0x1 (_EVT #1: Notify LID0 )
lid: power button pressed (SMC event 0x72010601) at 104 s, Windows notified via GED
lid: Windows took events 0x2 (_EVT #3: Notify PWRB)
```

What the lines decide:

- `start: MSLD FAILED` / `bHLD FAILED`: the SMC does not have the key (or not with that
  size); that device stays hidden from Windows for the run. Both failed: the lid stays off.
- `NTAP write failed`: no events; changes still come from the 1 s reads (`(MSLD read ...)`
  instead of `(SMC event ...)`); a press shorter than 1 s is then missed.
- `lid closed (MSLD read ...)` but never `(SMC event ...)` with NTAP ok: the SMC ignores NTAP
  on this firmware, or sends other event codes: see `lid: other SMC event 0x...`.
- `SMC mailbox error`: the SMC RTKit died while kept open; reads go on, no events.
  Use `j613 lid poll`.
- Any SError / instability that only shows with `j613 lid on`: try `j613 lid poll`
  (the old open/read/quiesce SMC pattern) and report.
- In Windows: Device Manager > System devices: "ACPI Lid", "ACPI Power Button", two
  "Generic Bus" / GED entries (battery one only with `j613 battery on`).

## Design

Source: Linux `drivers/input/misc/macsmc-input.c` ("input: macsmc-input: New driver to
handle the Apple Mac SMC buttons/lid", v6, 2025-12-15,
https://lkml.iu.edu/hypermail/linux/kernel/2512.1/05184.html) and `drivers/mfd/macsmc.c`
(https://lkml.iu.edu/hypermail/linux/kernel/2506.1/03210.html):

| | Linux | m1n1 (`lid_proto.h`) |
|---|---|---|
| lid at probe | `apple_smc_read_u8(MSLD)` -> `SW_LID` (1 = closed) | `LID_SMC_KEY_MSLD`, 1 byte |
| button at probe | `apple_smc_read_u32(bHLD)`, `val & 1` -> `KEY_POWER` | `LID_SMC_KEY_BHLD`, 4 bytes |
| events on | `apple_smc_write_flag(NTAP, true)` (u8 1) | `LID_SMC_KEY_NTAP` |
| event | `SMC_MSG_NOTIFICATION` 0x18, data bits 63:32 | `smc_poll()` |
| lid event | type 0x7203, closed = `!!((ev >> 8) & 0xff)` | `lid_notify()` |
| button event | type 0x7201, code `(ev >> 8) & 0xff` (0x01 power, 0x06 Touch ID), pressed `!!(ev & 0xff)`; 0xfe held short (ignored), 0x00 held long | same |

No device tree property is involved: the SMC node (t8112.dtsi `smc@23e400000`,
`"apple,t8112-smc", "apple,smc"`, children `gpio` and `reboot` only,
https://lkml.indiana.edu/hypermail/linux/kernel/2506.1/03207.html) has nothing for input;
macsmc-input is an MFD cell the SMC core adds, and its probe fails with -ENODEV when neither
key exists, as `hv_lid_set_mode` does. m1n1 finds the SMC through the ADT (`/arm-io/smc`).

m1n1 (`src/hv_lid.c`):

- `j613 lid on` (`HV_LID_EVENTS`): the SMC session stays booted (`smc_keep_open`, shared by
  the battery, GPIO and Wi-Fi users through `smc_init`/`smc_shutdown`), NTAP = 1, the mailbox
  is drained every 10 ms from the hypervisor tick and MSLD/bHLD are re-read every 1 s as a
  safety net. A polled lid change must read the same twice in a row (`LID_POLL_CONFIRM`);
  an SMC event counts at once.
- `j613 lid poll` (`HV_LID_POLL`): boot/read/quiesce every 2 s (the battery's pattern). Each
  cycle logs an RTKit boot line; a cycle over 250 ms stops the polling.
- Guest registers on the AVHD page at +0x180 (`DCHID_LID_*`): `LMAG` "LIDS", `LFLG` (bit 0
  lid present, 1 lid open, 2 button present, 3 button down), `LEVT` (read-to-clear: bit 0
  lid changed, bit 1 button pressed), `LCNT`, `PCNT`, `LSRC`. AVHD `VERSION` is unchanged
  (2); AppleMtpInput never reads this block. Off reads all zero.
- Changes raise GED vINTID 68 (`HV_IRQ_SYNTHETIC_LID_VINTID`, reserved against hardware
  routes like 65/66/67).

ACPI (Mu `MacBookAirM3J613Pkg/AcpiTables/DSDT.asl`):

- `LID0` PNP0C0D, `_LID` = LFLG bit 1 (ACPI 6.5 9.4: 0 = closed, Notify 0x80 on change).
- `PWRB` PNP0C0C, Notify 0x80 on a press (ACPI 6.5 4.8.2.2.1.2 control method power button,
  9.5: 0x80 = pressed in S0). The FADT (MacBookAirFamilyPkg) sets `HW_REDUCED_ACPI` and
  `PWR_BUTTON` (power button = control method device, ACPI 6.5 Table 4.8); hardware-reduced
  ACPI has no fixed-feature PM1 event block, so the fixed power button is not an option.
- `LGED` ACPI0013 (Generic Event Device, ACPI 6.5 4.1.1.1: interrupt-signalled events on
  hardware-reduced platforms), `_CRS` Interrupt 68, `_EVT` reads LEVT once and notifies.
  Windows binds ACPI0013 with its inbox ACPI driver (the battery's BGED does the same).
- `_STA` of all three is 0 unless LMAG reads "LIDS" and the device's present bit is set.
  No `_PRW`/`_PSW`: there is no sleep state to wake from.

Tests: `m1n1_windows/tests/lid_proto_test.c` (state machine), `tests/test_j613_lid.py`
(switch, proxy opcode 0xc25, DSDT contract + iasl, `j613 input` verdict).

Not done: S0ix / Modern Standby, wake, the lid in the standalone runtime
(`hv_j613_config`), a "Turn off the display" lid action (Windows offers it only with
Modern Standby).
