# J613: build 58, round 4 (EXP-20261209-067)

Build 57 (never run) plus round 4: bug fixes from a review of the round-3 merges, nine
Wi-Fi checks, standalone parity with a helper script, `j613 triage`, and a read-only GPU
report (docs/J613-R4.md). Every new switch is off, so run 1 is build 57 with fixes.
Use this instead of the build 57 section below.

## A. Get the build

Save `j613-r4-58.tar.gz` (from Claude) into `~/Downloads` on the Hackintosh.

## B. Run 1: everything off

```
j613 pull
j613 usb normal
j613 clock on
j613 mtp on
j613 go 58
```

At the desktop:
   - Settings > System > About: should say Apple M3, 8 cores
   - Settings > System > Activation: note if it asks to reactivate
   - type, scroll, click as usual
Then:
```
j613 collect
j613 triage
```
`triage` prints what failed and the next commands (exit 0 = nothing wrong). Keep the
collect file. Shut Windows down from Start.

## C. One switch per run (optional, any order; `j613 collect` + `j613 triage` after each)

```
j613 gpu probe on   # read-only GPU firmware report ('gpu:' lines)  (undo: j613 gpu probe off)
j613 again
j613 gpu log
```
```
j613 pmp probe      # read-only PMP checks + memory benchmark      (undo: j613 pmp off)
j613 again
```
```
j613 sensors on     # SMC temperatures, read-only                   (undo: j613 sensors off)
j613 again
```
```
j613 cpu auto       # CPU clocks follow load, capped by temperature (undo: j613 cpu off)
j613 again
```
Only after `pmp probe` said "checks passed": `j613 pmp on` (one-way until the Air reboots).
Wi-Fi as before (`j613 wifi boot`, docs/J613-WIFI.md); the round-4 fixes need no new switch.

## D. Optional, only after a clean run 1: boot without the Hackintosh

The boot change on the Air (never run on hardware). In macOS on the Air, in the repo,
with `j613-r4-58.tar.gz` in `~/Downloads`:

```
git pull
sudo scripts/j613-standalone.sh install ~/Downloads/j613-r4-58.tar.gz
sudo scripts/j613-standalone.sh on
```

The script finds the "EFI - WINDO" partition itself and stops if anything looks wrong.
Shut down, unplug the Hackintosh cable, start "Windows 11" from the boot picker.
Back in macOS afterwards: `sudo scripts/j613-standalone.sh log` (ends with "entering guest").

Way back at any time: `sudo scripts/j613-standalone.sh off` (back to "Running proxy...")
or `sudo scripts/j613-standalone.sh restore` (the old boot.bin too).
More switches later, one at a time: `sudo scripts/j613-standalone.sh on cpu=auto`.

# J613: build 57, Glass round 3 (EXP-20261208-066)

Everything from build 56 plus the Glass round-3 work (docs/J613-GLASS-R3.md). All new
switches are off, so run 1 is build 56 with bug fixes and new read-only report lines.
Build 57 also changes Mu (SMBIOS, cache table), so it is a download, not `j613 build`.
If build 56's step A (macOS visit) was never done, do it first (section below).

## A. Get the build

Save `j613-glass-57.tar.gz` (from Claude) into `~/Downloads` on the Hackintosh.

## B. Run 1: everything off

```
j613 pull
j613 usb normal
j613 clock on
j613 mtp on
j613 go 57
```

At the desktop:
   - Settings > System > About: should say Apple M3, 8 cores (before: M1, 6)
   - Settings > System > Activation: note if it asks to reactivate
   - type, scroll, click as usual
Then `j613 input` and `j613 collect`, keep the file. Shut Windows down from Start.

## C. One switch per run (optional, any order; `j613 collect` after each)

```
j613 pmp probe      # read-only PMP checks + memory benchmark      (undo: j613 pmp off)
j613 again
```
```
j613 sensors on     # SMC temperatures, read-only                   (undo: j613 sensors off)
j613 again
```
```
j613 cpu auto       # CPU clocks follow load, capped by temperature (undo: j613 cpu off)
j613 again
```
Only after `pmp probe` said "checks passed": `j613 pmp on` (starts the power processor,
one-way until the Air reboots; faster memory). If a run crashes, turn that switch off.

## D. Optional, only after a clean run 1: boot without the Hackintosh

This is the boot change on the Air (docs/J613-STANDALONE.md, never run on hardware yet).
In macOS on the Air, in the repo, with `j613-glass-57.tar.gz` in `~/Downloads`:

```
git pull
diskutil info disk0s4 | grep "Volume Name"     # must say: EFI - WINDO
tar -xzf ~/Downloads/j613-glass-57.tar.gz -C /tmp
sudo scripts/install-esp.sh install --disk disk0s4 --image /tmp/debug-uart/boot.bin
ESP=$(diskutil info disk0s4 | awk -F': *' '/Mount Point/{print $2}')
sed -e 's/^standalone=off/standalone=on/' -e 's/^trackpad=on/trackpad=off/' \
    config/j613-standalone.conf.example | sudo tee "$ESP/m1n1/j613-standalone.conf" >/dev/null
```

Shut down, unplug the Hackintosh cable, start "Windows 11" from the boot picker.
Expected: Windows on the Air's screen with the keyboard (trackpad off in this first try).
The log is `m1n1/j613-standalone.log` on that ESP.

Way back (boot-loop or anything odd): hold the power button for the boot picker, start
macOS, then `sudo rm "$ESP/m1n1/j613-standalone.conf"` (back to "Running proxy...") or
`sudo scripts/install-esp.sh restore --disk disk0s4` (the old boot.bin).

# J613: build 56, two runs (EXP-20261207-064, EXP-20261207-065)

Build 55's run (if it has not run yet) with the new keyboard/trackpad driver (palm rule,
round-3 fixes, CI run 47863592930) and, in the second run only, the USB tunables. About
35 minutes. Use this instead of the build 55 section below.

## A. On the Air, in macOS (one visit)

```
curl -fsSL https://raw.githubusercontent.com/tttttianqiu-maker/windows-on-m1/9c3905751b437ed06ebb6d9e4f809692f13672c8/scripts/j613-netkvm.sh -o /tmp/netkvm.sh && bash /tmp/netkvm.sh --password-only
curl -fsSL https://raw.githubusercontent.com/tttttianqiu-maker/windows-on-m1/9c3905751b437ed06ebb6d9e4f809692f13672c8/scripts/j613-windows-diag.sh -o /tmp/diag.sh && bash /tmp/diag.sh
```

Stages the never-expire password job and the new driver package (AppleMtpInput.sys
SHA-256 15599b61...). Shut down.

## B. On the Hackintosh: build

There is no download: the tarball is built here, from `j613-bringup`.

```
j613 pull
j613 build 56
```

Writes `~/Downloads/j613-56.tar.gz` (m1n1 compiled here, Mu firmware reused from the
installed build). If it stops with "Mu needs a real (Docker/Linux) build", the installed
build is older than 55: run build 55 (`j613 go 55`) once first, then `j613 build 56` again.

## C. Run 1 (EXP-064): driver + palm rule, USB as before

```
j613 usb normal
j613 clock off
j613 mtp on
j613 battery off
j613 go 56
```

At the desktop wait 2 minutes, then:
   - type; Caps Lock LED; Fn+Esc then F12 = volume up
   - Settings > Bluetooth & devices > Touchpad: full page; two-finger scroll, three-finger swipe
   - new: rest a palm on the pad while typing, then point and scroll with one/two fingers
     for a minute. Palms must not move the pointer, no finger may go dead mid-gesture.
`j613 input`, keep the output. Shut Windows down from the Start menu. Then the real clock:

```
j613 clock on
j613 again
```

Windows signs in by itself. `j613 input`, then `j613 collect`, keep the file.

## D. Run 2 (EXP-065): USB tunables, nothing else changed

Before the run, plug a USB stick or mouse into the Windows USB-C port (the one the
Hackintosh cable is NOT in; docs/J613-USB-HOTPLUG.md).

```
j613 usb tunables
j613 again
```

At the desktop: does the USB device show up? Then `j613 hv | grep -E "DRD tunables|ordered reset"`
and `j613 collect`. Afterwards `j613 usb normal`.

## E. Send Claude

Both `j613 input` outputs, both collect files, the `j613 hv | grep` line, and on the next
macOS visit `bash /tmp/diag.sh --read` and `bash /tmp/netkvm.sh --read`.

| You see | Do |
|---|---|
| "password has expired" with clock off | `j613 clock 2024-04-02`, `j613 again` |
| Windows resets or blue-screens once the keyboard driver starts | `j613 mtp off`, `j613 again`, then `j613 collect` |
| A finger stops working while a palm rests | note it, keep `j613 collect`: the palm thresholds are unverified on J613 |
| Run 2 crashes or hangs at Windows' USB start | `j613 usb normal`, `j613 again`, `j613 collect` |
| "DRD tunables: ... missing" in hv.log | the J613 ADT has no such list: run 2 equals `j613 usb reset`, note it |
| Never reaches "Running proxy..." | `j613 go 55`, tell Claude |

# J613: build 55, one run (EXP-20261203-063)

Build 54's run (it never ran) with about 40 more bug fixes in m1n1, Mu and the
scripts. About 25 minutes. Use this instead of the build 54 section below.

## A. On the Air, in macOS (one visit)

```
curl -fsSL https://raw.githubusercontent.com/tttttianqiu-maker/windows-on-m1/a6b195b53a11370eb9d50910477c9151b30e0ed4/scripts/j613-netkvm.sh -o /tmp/netkvm.sh && bash /tmp/netkvm.sh --password-only
curl -fsSL https://raw.githubusercontent.com/tttttianqiu-maker/windows-on-m1/a6b195b53a11370eb9d50910477c9151b30e0ed4/scripts/j613-windows-diag.sh -o /tmp/diag.sh && bash /tmp/diag.sh
```

Stages the never-expire password job and keyboard driver 0.3. Shut down.

## B. On the Hackintosh

1. `j613 pull`
2. Put `j613-features-55.tar.gz` in `~/Downloads`.
3. Old clock first (autologon works, the jobs run):

```
j613 clock off
j613 mtp on
j613 battery off
j613 go 55
```

`j613 go` checks the build, shows `j613 status`, starts the watcher if needed (asks
first) and runs it. At the desktop wait 2 minutes, then try:
   - type something; Caps Lock: the key's LED lights
   - Fn+Esc, then F12 alone = volume up (Fn+Esc again turns it off)
   - Settings > Bluetooth & devices > Touchpad shows the full page; two-finger scroll,
     three-finger swipe
   Then `j613 input`, keep the output. Shut Windows down from the Start menu.
4. Real clock:

```
j613 clock on
j613 again
```

Windows must sign in by itself (and no disk check after step 3's shutdown).
`j613 input` once more, then `j613 collect` and keep the file it names.
5. Next macOS visit: `bash /tmp/diag.sh --read` and `bash /tmp/netkvm.sh --read`.
Send Claude both `j613 input` outputs, the collect file and those two.

| You see | Do |
|---|---|
| "password has expired" in step 3 | `j613 clock 2024-04-02`, `j613 again` |
| "password has expired" in step 4 | `j613 clock off`; the job did not run, paste `bash /tmp/netkvm.sh --read` |
| Windows resets or blue-screens once the keyboard driver starts | `j613 mtp off`, `j613 again`, then `j613 collect` |
| Never reaches "Running proxy..." / m1n1 crash at start | `j613 go 54` (build 54), tell Claude |
| No Touchpad page, but the pointer moves | fine for now, note it |

Optional, if time: `j613 lid on`, `j613 again`, in Windows set the lid action to
"Do nothing" (docs/J613-LID.md), close and open the lid, press Touch ID once,
`j613 input`. Wi-Fi: docs/J613-WIFI.md. Booting without the Hackintosh
(docs/J613-STANDALONE.md) changes the Air's boot files: only after you say yes.

# J613: build 54, one run (EXP-20261129-062)

Everything from build 53 (password way in, keyboard driver Code 10 fix) plus the new
keyboard/trackpad driver 0.3 (Precision Touchpad gestures, Caps Lock LED, Fn lock) and
the bug sweep. About 25 minutes. Use this instead of the build 53 section below.

## A. On the Air, in macOS (one visit)

```
curl -fsSL https://raw.githubusercontent.com/tttttianqiu-maker/windows-on-m1/d650444334b0aecf085f0e6b2f8b0e9af7af361e/scripts/j613-netkvm.sh -o /tmp/netkvm.sh && bash /tmp/netkvm.sh --password-only
curl -fsSL https://raw.githubusercontent.com/tttttianqiu-maker/windows-on-m1/d650444334b0aecf085f0e6b2f8b0e9af7af361e/scripts/j613-windows-diag.sh -o /tmp/diag.sh && bash /tmp/diag.sh
```

Stages the never-expire password job and driver 0.3 (replaces an older staged one).
Shut down.

## B. On the Hackintosh

1. Merge PR #1 in windows-on-m1, m1n1_windows and apple_silicon_platforms_mu, then
   `j613 pull`.
2. Put `j613-features-54.tar.gz` in `~/Downloads`, delete older `j613-*.tar.gz` there.
3. Old clock first (autologon works, the jobs run):

```
j613 clock off
j613 mtp on
j613 battery off
j613 status
j613 again
```

`j613 status`: next build `j613-features-54`, clock off, MTP on. At the desktop wait
2 minutes, then try:
   - type something; Caps Lock: the key's LED lights
   - Fn+Esc, then F12 alone = volume up (Fn+Esc again turns it off)
   - Settings > Bluetooth & devices > Touchpad shows the full page; two-finger scroll,
     three-finger swipe
   Then `j613 input`, keep the output.
4. Real clock:

```
j613 clock on
j613 again
```

Windows must sign in by itself. `j613 input` once more, then `j613 collect` and keep
the file it names (no firmware, no Wi-Fi password in it).
5. Next macOS visit: `bash /tmp/diag.sh --read` and `bash /tmp/netkvm.sh --read`.
Send Claude both `j613 input` outputs, the collect file and those two.

| You see | Do |
|---|---|
| "password has expired" in step 3 | `j613 clock 2024-04-02`, `j613 again` |
| "password has expired" in step 4 | `j613 clock off`; the job did not run, paste `bash /tmp/netkvm.sh --read` |
| Windows resets or blue-screens once the keyboard driver starts | `j613 mtp off`, `j613 again`, then `j613 collect` |
| No Touchpad page, but the pointer moves | fine for now, note it |

Optional, same session, if time: `j613 usb hotplug watch`, `j613 again`, plug a USB
stick in at the desktop, `j613 input` (docs/J613-USB-HOTPLUG.md). Wi-Fi has its own
sheet (docs/J613-WIFI.md). Booting without the Hackintosh (docs/J613-STANDALONE.md)
changes the Air's boot files: only after you say yes.

# J613: build 53, one run (EXP-20261129-061)

Gets Windows past "password has expired" and starts the keyboard/trackpad driver
(m1n1 used to cover its device page with the ADT: Code 10). About 20 minutes.

## A. On the Air, in macOS (one visit)

```
curl -fsSL https://raw.githubusercontent.com/tttttianqiu-maker/windows-on-m1/1cc3c012c08b5dd20901518efbd9b6a48b8b4f23/scripts/j613-netkvm.sh -o /tmp/netkvm.sh && bash /tmp/netkvm.sh --password-only
curl -fsSL https://raw.githubusercontent.com/tttttianqiu-maker/windows-on-m1/1cc3c012c08b5dd20901518efbd9b6a48b8b4f23/scripts/j613-windows-diag.sh -o /tmp/diag.sh && bash /tmp/diag.sh
```

The first stages the never-expire password job, the second the keyboard driver
(new package with start diagnostics) and the boot-time repair. Shut down.

## B. On the Hackintosh

1. Merge PR #1 in windows-on-m1 (and #1 in m1n1_windows and apple_silicon_platforms_mu),
   then `j613 pull`.
2. Put `j613-avhd-53.tar.gz` in `~/Downloads`, delete older `j613-*.tar.gz` there.
3. Then:

```
j613 clock off
j613 mtp on
j613 battery off
j613 status
j613 again
```

`j613 status`: next build `j613-avhd-53`, clock off, MTP on. Air into proxy mode.
Windows starts on its old 2024 clock, so the password is young and the autologon
works; the two jobs run at that boot. Give it 2 minutes at the desktop, try the
keyboard and trackpad, then `j613 input` and keep the output.

4. Back to the real clock:

```
j613 clock on
j613 again
```

Windows must sign in by itself again (passwords never expire now). `j613 input`
once more.

5. Next macOS visit: `bash /tmp/diag.sh --read` and `bash /tmp/netkvm.sh --read`.
Paste both `j613 input` outputs and those two to Claude.

| You see | Do |
|---|---|
| "password has expired" in step 3 | `j613 clock 2024-04-02`, `j613 again` |
| "password has expired" in step 4 | `j613 clock off`; the job did not run, paste `bash /tmp/netkvm.sh --read` |
| Windows resets or blue-screens once the keyboard driver starts | `j613 mtp off`, `j613 again`, paste `j613 input` |

The older runs (battery, backlight, USB) are below and unchanged.

# J613: keyboard + trackpad run, then battery (EXP-20261110-054, -055)

Two runs, about 10 minutes each. Everything happens on the Hackintosh except
where it says "on the Air".

## 0. Build and repo

1. Download the newest build into `~/Downloads` and delete older
   `j613-*.tar.gz` there: the watcher always runs the newest tarball.
   - `j613-ged-49.tar.gz` (m1n1 89bfd89, Mu 11c809d): use this one for
     every run below. Same as 48 (emergency off switch, below) plus instant
     battery updates for run 2. 48 is fine for run 1.
   - Already started run 1 with 44 or 45? Fine, finish it; use 47 after.
2. `j613 pull` (brings `j613 battery`, `j613 kbdlight`, `j613 input`, the
   clock hand-over and this file). If it complains about divergent branches:
   `git fetch && git reset --hard origin/j613-bringup && git submodule update
   --init` (firmware/ and runs/ are untracked and stay).

What is in it, compared with build 42 (EXP-053):
- The keyboard/trackpad ACPI device has a new `_UID`, so Windows sees new
  hardware and installs the AppleMtpInput driver it already has in its driver
  store (EXP-053: Windows never started the driver on the old device, which
  Setup had marked "no driver"). No WinPE pass, no macOS boot.
- Fn + top row = media keys.
- Windows shows the real date and time (it booted at January 2019 before).
- Switches, all off by default: battery % (`j613 battery on`), keyboard
  backlight (`j613 kbdlight on`), USB reset (`j613 usb reset`).

## 1. Run 1: keyboard + trackpad

```
cd ~/src/windows-on-m1
mv firmware/tpmtfw-j613.bin.off firmware/tpmtfw-j613.bin   # if it is still .off
j613 battery off
j613 status
```

Expected: next build `j613-ged-49`, MTP on, trackpad fw present, Air
screen on, USB reset off, battery off, kbdlight off, watcher running (`j613
watch` in its own Terminal if not).

`j613 again`, then put the Air into proxy mode as usual.

If you staged `diag-appl0613.cmd` on WINSRC earlier, the first Windows boot
runs it once and Windows shuts itself down about a minute after the desktop
("j613 diag done"). That is expected: `j613 again` once more.

### Try

Windows installs the driver for the "new" device in the background after boot:
give it about 2 minutes at the desktop (or the sign-in screen) before you judge
the keyboard. A "setting up a device" notification is a good sign.

- Keyboard: Cmd (⌘) is the Windows key, Option is Alt. Type into the Start
  search. Fn+Backspace = Delete, Fn+Enter = Insert, Fn+arrows = PgUp/PgDn/
  Home/End. On a German (ISO) keyboard `^` and `<` are where the keycaps say.
- Media keys (hold Fn): F7/F8/F9 previous/play-pause/next, F10/F11/F12
  mute/volume down/up (the volume pop-up shows even without a sound device),
  F4 search. F1/F2 brightness probably does nothing (virtual display).
  Without Fn the top row is F1-F12.
- Trackpad: move, click (press or tap), two-finger scroll, two-finger click =
  right click.
- Clock: the taskbar should show the real time (the Hackintosh's).

### Verdict

```
j613 input
```

Paste the output to Claude whatever happened.

## 2. Run 2: battery (only after run 1)

```
j613 battery on
j613 status          # battery: on (experimental)
j613 again
```

Proxy mode as usual. In Windows: a battery icon in the taskbar with the same
percentage macOS shows. Plug and unplug the charger once and watch the icon:
it should follow within about a minute (m1n1 reads the battery every 60 s and
tells Windows when something changed). Then `j613 input`
and paste it: the battery section says whether Windows found the battery and
how often it polls.

m1n1 reads the battery from the SMC (the Mac's power controller) read-only
every 60 s, the same values Linux reads. It never changes charging. If Windows
stutters every minute, or anything odd happens: `j613 battery off`.

## 3. Run 3: keyboard backlight (after run 1 works)

```
j613 battery off      # one thing at a time
j613 kbdlight on      # start level 3 of 8; `j613 kbdlight on 6` = brighter start
j613 again
```

The keys light up when Windows starts. Fn+F5 = darker, Fn+F6 = brighter (m1n1
handles these two, Windows never sees them while this is on). `j613 input`
shows the last level. If the Air resets or the log shows an SError right after
a `kbdlight:` line: `j613 kbdlight off` and paste the output.

## If something fails

| `j613 input` says | Do |
|---|---|
| `[FAIL] SError` with trackpad firmware on | `mv firmware/tpmtfw-j613.bin firmware/tpmtfw-j613.bin.off`, `j613 again` (keyboard only) |
| `keyboard not ready in m1n1` / `trackpad did not come up` | paste the output |
| `the Windows driver never touched the device` | Windows side: one macOS visit, below |
| everything `[ok]` but Windows ignores keys or the cursor | Windows HID side: one macOS visit, below |
| battery `[FAIL]` | `j613 battery off`, paste the output |
| Windows blue-screens or restarts over and over once the keyboard driver starts | `j613 mtp off`, `j613 again`: hides the keyboard device so the driver does not load (build 48+), then paste `j613 input` |

One macOS visit (on the Air, in macOS; prints what Windows recorded, then stages
a boot-time diagnose + repair job that never shuts Windows down):

```
curl -fsSL https://raw.githubusercontent.com/tttttianqiu-maker/windows-on-m1/09d68699a2f9b446e0ac7b11a5e36de6b9430e52/scripts/j613-windows-diag.sh -o /tmp/diag.sh && bash /tmp/diag.sh
```

Then shut down, `j613 again`, proxy mode. The job runs before the sign-in
screen, so if the repair works the keyboard works in that same boot. It also
installs a boot task that writes `j613-jobs/input-snapshot.txt` 2 minutes after
every boot. Next macOS visit: `bash /tmp/diag.sh --read` (or the curl line
again) shows the results.

## 4. Run 4: USB (EXP-20261109-052)

Separate run, one variable: `j613 kbdlight off`, `j613 usb reset`, plug a USB
mouse or a USB stick that is NOT the Windows install stick into the Air before
boot, `j613 again`. Expect the worst case to be a sudden Air reset (known
failure mode, no damage). Then `grep -a -E "xHCI|AIC 1030|usb" hv.log | tail
-60` and paste it. Build 47 adds the M3-only step Linux does when it powers the
USB2 PHY on, and logs the PHY's power state for the next fix.
