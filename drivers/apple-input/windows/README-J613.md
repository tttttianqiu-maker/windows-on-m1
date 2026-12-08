# AppleMtpInput: J613 (MacBook Air M3) built-in keyboard and trackpad

`AppleMtpInput.inf` binds to `ACPI\APPL0613`, the AVHD virtual device that m1n1
exposes (m1n1_windows/src/hv_dchid.h, Mu J613 DSDT `Device(AVHD)`).

Needs, on the m1n1 side:

* an m1n1/Mu build with hv_dchid (build 30 or later);
* `firmware/tpmtfw-j613.bin` on the host for the trackpad
  (`python3 tools/j613/extract-tpmtfw.py "/Volumes/EFI - WINDO"`);
  without it only the keyboard comes up.

Install (unsigned test build from CI artifact `AppleMtpInput-J613-ARM64-Debug`):

1. Windows test signing on (`bcdedit /set testsigning on`, reboot).
2. Copy `AppleMtpInput.inf`, `.sys`, `.cat` into `WINSRC:\j613-jobs\drivers\`;
   the startup mailbox runs `pnputil /add-driver *.inf /install`.

Check with `AppleInputDiag.exe`: `KeyboardReportAcceptedCount`,
`TrackpadReportSubmittedCount`, `FragmentFailureCount` (= m1n1 queue drops).
Host side, hv.log should show `dchid: bring-up done` and
`dchid: AVHD device at 0x5300000000, GSIV 65`.

## When the device shows Code 10

Every start writes a record under the devnode's `Device Parameters` key
(`HKLM\SYSTEM\CurrentControlSet\Enum\ACPI\APPL0613\<instance>`) and under
`Services\AppleMtpInput\Parameters`, readable without a debugger
(`reg query ... /s /f Avhd`; `tools/j613/autoinstall/j613-input-state.cmd`
prints it, `scripts/j613-windows-diag.sh` summarises it):

* `AvhdStartReason`: 0 ok, 1 no resources, 2 no memory range, 3 no range is
  the AVHD page, 4 range shorter than 4 KiB, 5 `MmMapIoSpaceEx` failed,
  6 MAGIC is not `AVHD`, 7 VERSION 0 (see `include/apple_input_avhd_start.h`).
* `AvhdStartStatus`: what PrepareHardware returned. Resource problems return
  `0xC0000182` (STATUS_DEVICE_CONFIGURATION_ERROR), a page that is not m1n1's
  returns `0xC0000186` (STATUS_DEVICE_PROTOCOL_ERROR), a failed mapping
  `0xC000009A`.
* `AvhdStartFlags`: what was tolerated (MemoryLarge, page inside a larger
  range, extra descriptors, mismatched list counts, no interrupt = polling at
  8 ms, ...).
* `AvhdRawN*` / `AvhdTransN*`: the first 8 raw and translated descriptors
  (Type word = type | share << 8 | flags << 16; memory: start/length,
  interrupt: vector/level).
* `AvhdTransportStatus`: written in D0 after KMDF connected the interrupt;
  `0xffffffff` means the start stopped between PrepareHardware and D0
  (interrupt connection).

The driver accepts any resource assignment in which one memory range can be
the AVHD page (`AI_AVHD_IPA`); MAGIC/VERSION decide whether it is m1n1's.

## What Windows gets (driver 0.3, AVHD VERSION 2)

* **Precision Touchpad** (Settings > Bluetooth & devices > Touchpad shows the
  full page). Windows itself does tap-to-click, two-finger right-click, the
  bottom-right right-click zone, the two-, three- and four-finger gestures
  and the edge rules, using the contacts the driver reports.
  * Contact IDs come from the driver's own tracker, which matches MTP
    contacts frame to frame at minimum cost; the MTP id only breaks ties.
    Crossing fingers and a dropped firmware id keep their Windows contact
    ID. A contact that jumps more than about 38 mm in one frame while its
    firmware id changes is reported as a lift plus a new touch.
  * Palm rejection: Confidence is cleared for contacts with a touch major
    or minor over 800 (the Apple palm size in Linux libinput), a tool area
    over 2200, or a hand class (6, 7, 8, 12) with a tool area over 1200 in
    two reports in a row (Glass rule, docs/J613-GLASS-2026-12-07.md). It
    stays cleared for the rest of that contact's life.
  * Optional palm rules, all off by default (Windows' own Settings >
    Touchpad > "Touchpad sensitivity" already ignores touches while you
    type). DWORDs under
    `HKLM\SYSTEM\CurrentControlSet\Services\AppleMtpInput\Parameters`,
    read when the device starts (disable/enable the device or reboot):
    * `PalmTypingDelayMs` (0 to 2000; Glass uses 300): a touch that starts
      within this time after a new key press is a palm for its life.
    * `PalmEdgeZonePercent` (0 to 35; Glass uses 10): within that time, a
      finger in the left or right strip this wide (percent of the pad
      width) becomes a palm even if it was pointing.
    * `PalmClickSuppression` (0/1): a click that starts while only palms
      touch is not reported until the button comes up.
    The devnode's Device Parameters key gets `PalmOptions` and the counters
    `PalmTypingRejections`, `PalmEdgeRejections`, `PalmClicksSuppressed` at
    every D0 exit (sleep, disable, shutdown).
  * At most 5 contacts, the descriptor's maximum. A sixth finger is ignored
    until it lifts. A lifted contact is reported once with Tip clear, and
    repeated empty frames are not sent again.
  * Device Capabilities (report 2), Certification Status (report 3), Input
    Mode (report 4) and Selective Reporting (report 5) are answered as on
    J313. If the mode changes while fingers are down, the driver releases
    them in the old mode and waits until all fingers are up.
* **Mouse fallback** (input mode 0, for example in WinPE and before the PTP
  stack sets mode 3):
  * One finger moves the pointer at 400 counts per inch.
  * Two fingers scroll and pan like the Windows default (content follows
    the fingers).
  * A click is a left click. A click with two fingers down is a right
    click, and the button chosen at the press is held until release.
  * Palms and three or more fingers do not move the pointer.
* **Keyboard**:
  * The Caps Lock LED follows Windows' Caps Lock.
  * Fn+Esc toggles Fn lock. With it on, the top row is media and
    brightness keys without Fn, and F-keys with Fn.
  * Fn+F1/F2 are brightness down/up (Consumer usages 0x70/0x6F),
    Fn+F7 to F12 are media and volume.
  * The Globe (Fn) key tapped alone sends Win+Space (switch input
    language). Globe with another key is Fn.
  * Fn+Backspace is Delete, Fn+arrows are PgUp/PgDn/Home/End.
  * ISO keyboards (German included) get the Linux hid-apple key swap, so
    `^` and `<>` land where the Windows layout expects them. Right Option is
    Right Alt, which is AltGr in those layouts.
* **Power**:
  * D0 exit releases every contact, button and key (zero reports) but
    keeps the virtual HID devices, so Windows does not remove and re-add
    the keyboard and touchpad on every sleep.
  * D0 entry throws away the AVHD reports queued while asleep (no
    replayed keys) and writes the LED state again.
  * The virtual HID devices are deleted only when the device is removed
    (WDF cleanup), never inside a Dx transition.
* **Start-up**: a failed VHF create is retried with back-off (100 ms,
  doubling up to 5 s), at most 8 times per D0 entry. The AVHD poll runs
  every 100 ms for the first 30 s after D0 entry, then every 500 ms.

## Guest report formats

Two version numbers cover the formats between m1n1 and the driver:

* the AVHD VERSION register: m1n1_windows/src/hv_dchid.h `HV_AVHD_VERSION`
  and the driver's `include/apple_input_avhd.h`;
* the trackpad descriptor version: `include/apple_mtp_ptp_descriptor.h`
  `AI_MTP_PTP_DESCRIPTOR_VERSION`.

Change all three places and this section together. The host test
`tests/test_apple_input_j613.py::test_guest_format_versions_agree` checks
that they agree.

AVHD VERSION 1 -> AVHD VERSION 2:

| Register | Access | Meaning |
|---|---|---|
| 0x004 VERSION | read | 2 (1 = no KBD_LEDS/FEATURES and no keyboard output report) |
| 0x034 KBD_LEDS | write | guest LED byte (bit 0 Num, 1 Caps, 2 Scroll, 3 Compose, 4 Kana); m1n1 sends it to the MTP keyboard |
| 0x034 KBD_LEDS | read | last value written |
| 0x038 FEATURES | read | bit 0: Caps Lock LED driven (the MTP keyboard has an LED output report and no send has failed); bit 1: Fn lock on |

The driver writes KBD_LEDS only when VERSION is 2 or higher, and not while
the device is in Dx. m1n1 finds the MTP keyboard's LED output report in its
HID descriptor (LED page usages 1 to 5) and sends it with DCHID_TYPE_OUTPUT /
DCHID_REQ_SET, as Linux dockchannel-hid does. After the first failed send it
stops sending; keyboard input is not affected.

Keyboard (RX_IFACE 0), descriptor from m1n1 (`dchid_guest_kbd_desc`):

* Input report 1, 10 bytes: id, modifiers, reserved, 6 key usages, vendor
  byte (Apple Fn, bit 0). m1n1 has already applied the ISO swap, the Fn
  layer, Fn lock and the Globe tap.
* Input report 2, 5 bytes: Consumer Control, two 16-bit usages (media,
  volume, brightness 0x70/0x6F, search 0x221).
* Output report 1 (VERSION 2), 1 byte after the id: the LED bits above.
  Windows writes it through VHF (`EvtVhfAsyncOperationWriteReport`), and the
  driver passes `byte & 0x1f` to KBD_LEDS.

Trackpad (RX_IFACE 1): MTP report 0x75 as the MTP firmware sends it, a
38-byte header plus n 30-byte fingers (Linux hid-magicmouse
`struct tp_header` / `struct tp_finger`), n <= 11, trimmed by m1n1. The
driver reads these finger fields:

* id (byte 0)
* hover state (byte 1; 3 to 5 = touching)
* contact type (byte 2; 7 = palm)
* X (byte 4) and Y (byte 6)
* touch major (byte 18) and touch minor (byte 20)

The button is header byte 23. DIMS (0x040) gives the 0xd9 dimensions.

Trackpad to Windows, descriptor version 2:

| Report | Collection | Size | Content |
|---|---|---|---|
| 1 input | Precision Touchpad | 35 bytes | 5 x {Confidence, Tip, Contact ID, X, Y}, Scan Time, Contact Count, Button |
| 2 feature | Precision Touchpad | 2 bytes | Device Capabilities: 5 contacts, pad type 0 (clickpad) |
| 3 feature | Precision Touchpad | 257 bytes | Device Certification Status blob |
| 4 feature | Configuration | 2 bytes | Input Mode (0 mouse, 3 PTP) |
| 5 feature | Configuration | 2 bytes | Selective Reporting (surface, button) |
| 6 input | Mouse (new in v2) | 6 bytes | buttons 1-3, X, Y, Wheel, AC Pan (relative, -127..127) |

## Hardware test plan

1. Build m1n1 from this branch and the driver (CI `build-j613-mtp-arm64`).
   At keyboard bring-up hv.log shows either
   `dchid:   keyboard LED output report 1 (1 bytes), Caps Lock at bit 1` or
   `keyboard has no LED output report`.
2. Caps Lock: the key's LED follows Windows. hv.log shows
   `dchid: keyboard LEDs 0x2 from the guest sent` once. On failure it shows
   `keyboard LED report failed, Caps Lock LED disabled`, and typing must
   still work.
3. Press Fn+Esc. Then F12 alone raises the volume, F1 dims the screen and
   Fn+F12 is F12. hv.log shows `dchid: Fn lock on`. Fn+Esc again turns it
   off.
4. Tap Globe alone: the input switcher appears (with two input languages
   installed). Fn+Backspace must still delete forward without the switcher.
5. German ISO layout: the key left of 1 types `^`, the key right of left
   Shift types `<`, and Right Option+Q types `@`.
6. The touchpad settings page lists the Precision Touchpad settings. Tap,
   two-finger tap, three-finger swipe and pinch zoom work. Resting a palm
   while moving one finger does not stop or jump the pointer.
7. Sleep and wake (Start > Power > Sleep, then a key): no repeated key or
   stuck click after resume, and Device Manager does not briefly show the
   keyboard or touchpad as removed.
8. Failure looks like one of these:
   * no touchpad settings page (Windows refused the PTP descriptor; check
     `TrackpadVhfLastStatus` in `AppleInputDiag.exe`);
   * the pointer moves but there are no gestures (stuck in mode 0);
   * Code 10 on the HID devices.
