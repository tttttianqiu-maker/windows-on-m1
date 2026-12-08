# J613 round 4: `j613 triage` (a fix list from one run's report)

After a run the owner makes one report (`j613 collect`, a `.tar.gz` on the Desktop) and
reads `j613 input`. `j613 triage` reads that report and prints, in a few short lines, what
failed and what to run next, the same night. `--json` gives the same to the next Claude
session.

```
j613 triage                 # the newest ~/Desktop/j613-report-*.tar.gz, else hv.log
j613 triage hv.log          # any one log, a report folder, or a runs/<time>/ folder
j613 triage -v <file>       # also the first log line of each problem (cleaned)
j613 triage --json <file>   # for Claude
j613 triage --rules         # the rule catalogue
```

Exit status: 0 no problems, 1 problems, 2 nothing to read. Read-only; Python 3.9+
standard library (`tools/j613/triage.py`). A 64 MB hv.log takes about 8 s.

## Output

```
j613 triage: 4 problems, 2 warnings
source: j613-report-20261208-231500.tar.gz (hv 48211 lines), run runs/20261208-230102
build : m1n1 1234567 mu abcdef0 root fedcba9
problems:
  - crash    SError (CPU memory/bus error): m1n1 stopped  [hv.log:40211]
  - crash    the SError address is inside a TrustZone carveout (MCC unmap missed it)  [hv.log:40214]
  - crash    m1n1 itself crashed and rebooted the Air  [hv.log:40215]
  - crash    the run ended early: the Air crashed, rebooted or disconnected  [run/summary.txt:2]
warnings:
  - crash    it crashed with experimental switches on: lid
  - setup    setup: repo 2 commit(s) behind origin (x)  [doctor.txt:2]
ok: host preflight OK; guest started; Windows started the other CPU cores
switches (status): sensors on
switches (this run): trackpad fw on, lid on
next:
  1. j613 mtp off
  2. mv firmware/tpmtfw-j613.bin firmware/tpmtfw-j613.bin.off
  3. j613 lid off
  4. j613 pull
  5. j613 again
  6. send the report to Claude
```

- Line 1: the verdict. Problems = `fail` rules, warnings = `warn` rules.
- Order: crash (SError, m1n1 exceptions, bugchecks, hangs, host script / USB link) first,
  then boot stages (guest start, Windows cores, SSD), then subsystems in catalogue order.
- `switches (status)`: `status.txt` at collect time, defaults left out.
  `switches (this run)`: what `run_uefi.py` printed in hv.log, i.e. what the run used.
- `next`: every problem's and warning's next step, split into single steps, deduplicated,
  `j613 again` and "send the report to Claude" last.
- A crash with experimental switches on adds their off commands.

## What it reads

From a collect report (read in memory, nothing unpacked): `hv.log` (or `hv-head.log` +
`hv-tail.log`, else `run/hv-*.log`), `run/summary.txt` (the run status line),
`run/console.log`, `doctor.txt` (setup failures with their fix, except "Air not
connected", which is always so after a run), `status.txt`, `repo.txt` (the installed
build's MANIFEST), `run/FOLDER`. `input.txt` is only used when there is no hv.log (it is
made from hv.log, whose own rules cover the same lines).

## The rule catalogue

`RULES` in `tools/j613/triage.py`, 167 entries: crash/host 17, boot/disk 18, memory 9,
keyboard/trackpad 30, battery 4, lid 9, keyboard backlight 3, sensors 6, CPU clocks 8,
PMP 8, display 7, USB/Bluetooth 12, Wi-Fi 18, switches 16, input/doctor 2. Each entry:

| field | meaning |
|---|---|
| `pattern` | regex on the log line |
| `sub`, `verdict` | subsystem; fail / warn / ok / info |
| `msg` | one plain-English line (`{1}` = a captured group, cleaned) |
| `next` | a `j613 ...` command or "send the report to Claude" (`;` separates steps) |
| `src` | the source line that prints it (`file:line`) |
| `ex` | one example log line |
| `kind` | `match` (line present), `expect` (line missing although `when` is there), `min` (too few) |
| `unless` | stays quiet when this is in the log (after a crash, the stages that never came are not listed again) |

Sources read for the catalogue (all in this repo): `m1n1_windows/src` (exception.c,
hv_exc.c, hv.c, hv_vm.c, rtkit.c, mcc.c, chickens.c, hv_mtp.c, hv_dchid.c, hv_battery.c,
hv_lid.c, hv_kbdlight.c, hv_sensors.c, cpufreq.c, hv_cpufreq.c, hv_pmp.c, hv_display.c,
hv_vgic.c, usb.c, hv_usb_hotplug.c, hv_usbio.c, wlan.c, brcm.c, brcm_conn.c, brcm_fwil.c,
brcm_msgbuf.c, hv_vnet.c, hv_nvme.c, nvme.c, hv_psci.c), `run_uefi.py`,
`m1n1_windows/proxyclient/m1n1/proxy.py`, `scripts/j613-run.sh`,
`scripts/run-assisted.sh`, `scripts/j613-input.sh`, `scripts/j613-doctor.sh`,
`scripts/j613-collect.sh`, and the expectations of docs/J613-TONIGHT.md (build 57) and the
"hardware check" sections of docs/J613-GLASS-R3-{mcc,pmp,cpufreq,input,display,usbio,mu}.md.
No outside code was used.

### The catalogue cannot drift

`tests/test_j613_triage.py` checks, for every rule: the cited file exists; the statement
at the cited line still holds a string that can print the example (C printf formats are
turned into regexes, `%d` -> digits, `%s` -> anything; Python f-string fields and shell
`$(...)`/`$VAR` likewise); the rule's pattern matches the example; the same for the
`when` condition. A printf that moves or changes wording fails the test with the strings
it found there. One rule (`py-traceback`) cites a grep pattern (`logview.py:78`) and is
checked for its key word only.

Other tests: one synthetic log per rule (it fires), a crash log (crash first, the
trackpad firmware fix, the experimental switch off commands, no piling-on), an all-good
log (no problems), an empty file, ordering crash -> boot -> subsystems, `expect` rules,
counts and `file:line`, a collect-style `.tar.gz` (doctor, MANIFEST, run folder, input.txt
not read), `input.txt` alone, the command line (`--json`, the Desktop default, exit codes)
and the `scripts/j613` arm.

## Never printed

Wi-Fi network names and passwords. `j613 collect` already cuts the password and its key
and leaves the network name out of the status; hv.log itself still has network names
(`run_uefi.py` "saved network(s)", `wlan: scan:` and `join` lines). Here:

- Wi-Fi rules (`show=False`) never show log text; no Wi-Fi rule captures a group.
- every log text shown (evidence with `-v`, captured groups, doctor/input lines) goes
  through `clean()`: quoted strings become `"..."`, everything after `password`,
  `passphrase`, `psk`, `pmk` is cut, lines naming Wi-Fi/wlan/SSID/network are not shown.
- status lines whose name mentions networks are dropped.

A test puts a network name and a password into hv.log, status.txt and doctor.txt and
checks that neither appears in the text or JSON output.

## Switches

None. `j613 triage` is a reader; it changes nothing on the Air or the Hackintosh.
`scripts/j613`: one `triage)` arm plus its `#:` help lines.

## Unverified

- `HV: guest runtime ready` is printed when the guest first enables the xHCI interrupt
  (vINTID 857, hv_vgic.c); whether Mu or only Windows does that is not checked, so it is
  an `ok` line only, never a failure.
- "Windows started fewer than 7 secondary cores" is a note, not a warning: the number of
  cores Windows brings up on J613 has not been confirmed from a log.
- The "no-smp" stage (`HV: Entering guest secondary`) assumes Mu does not start the
  secondary cores itself (it uses PSCI CPU_ON from the Windows kernel).

## Hardware check (no hardware needed beyond a normal run)

1. After the next run: `j613 collect`, then `j613 triage`.
   Pass: line 1 is a verdict; problems (if any) match what `j613 input` and the screen
   showed; `next` names commands that exist (`j613 help`).
2. `j613 triage --json > ~/Desktop/triage.json` and send it with the report.
3. Fail: a problem the run clearly had is missing, or a line is wrong: send the report;
   the rule to add or fix is a few lines in `RULES`.
