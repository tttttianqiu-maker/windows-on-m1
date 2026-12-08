# J613 round 4: Wi-Fi review (nine suspicions, Bluetooth probe)

Agent `wifi`, 2026-12-08, branch `r4/wifi` (root and `m1n1_windows`). Nothing here is a new
switch: the fixes are plain bug fixes inside the existing, opt-in `j613 wifi probe|boot`
path and the virtio-net adapter that Windows only sees after `j613 wifi boot`. Nothing
writes firmware, NVRAM, partitions or boot files. No new opcode, AVHD block or vINTID.

## Sources inspected

| Source | Path | Revision | Licence | Used for |
| --- | --- | --- | --- | --- |
| aurora-silicon/linux | `drivers/net/wireless/broadcom/brcm80211/brcmfmac/msgbuf.c`, `flowring.c`, `pcie.c`, `cfg80211.c` | 69fdc85 | ISC (Linux kernel code: facts only, per the brief) | TX request ids, flowring delete handling, rx_dataoffset, console, link-up rules |
| OASIS virtio | Virtual I/O Device (VIRTIO) Version 1.2, §4.1.4.9 "PCI configuration access capability" | CS01 | spec | VIRTIO_PCI_CAP_PCI_CFG layout and MUST |
| our mu | `Silicon/Apple/T8122FamilyPkg/T8122FamilyPkg.dsc.inc` (PcdPciMmio64Base/Size) | 3acd58c | BSD-2-Clause-Patent | PCI window 0x400000000 + 512 MiB |
| our m1n1 | `src/hv_pci.c` (BAR0_SIZE), `src/hv_usbio.c`, `src/bt_pci_probe.c`, `src/wlan.c` | bc5dd6a | MIT | NVMe BAR size, Bluetooth probe review |

No code was copied; every fix is our own code. Linux facts are cited in comments by path.

## Verdicts

| # | Suspicion | Verdict | What was done |
| --- | --- | --- | --- |
| 1 | TX status generation | **Real bug.** The firmware completes a deleted ring's frames when it flushes the ring, possibly after the delete was given up on (msgbuf.c). The request id was `buffer + 1` only, so a late status could free a buffer that a newer ring had reused. | Request id = 1 + buffer + 128 × (generation mod 16), max 2048 like Linux's `pktid + 1`; the status frees only a buffer of that generation; a delete completion frees exactly its generation. m1n1 2c3c3b1. |
| 2 | E_LINK status check | **Not a bug.** Link-up is SET_SSID success + PSK_SUP keyed (brcm_fwil.c), after `brcm_link_clear()`, exactly like `brcmf_is_linkup`. E_LINK only clears the link (like `brcmf_is_linkdown`); its status (e.g. NO_NETWORKS, `brcmf_is_nonetwork`) never makes a link up. | None. |
| 3 | FT-only AKM | **Real bug.** An AP offering only FT-PSK / FT-SAE was planned as plain PSK/SAE; the join cannot work without FT IEs and a mobility domain. | `akm_psk()` / `akm_sae()` count only plain AKMs; FT-only is skipped with `802.11r (FT) only (not supported)`. Mixed FT + plain still joins plain. m1n1 0c5fd6f. |
| 4 | Console read bounds vs tcm_size | **Real bug.** On a bad buffer `console_init` returned early but left a header address outside BAR2 set, and `brcm_console_poll` read it. | `brcm_console_fits()` checks header and buffer against tcm_size; out of range = console off. m1n1 cc0909e. |
| 5 | Flowring recreate after a delete | **Real bug.** The 1 s recreate reused ring id 2 and zeroed the TCM indices of a ring the firmware still owned (Linux frees a flowid only on its delete response, flowring.c / msgbuf.c). | Alternate ring id 3 (when `max_flowrings >= 2` and the submission index slots exist), busy ids refused, delete completions matched by ring id. With one flowring m1n1 waits for the answer or the 5 s reclaim. m1n1 2c3c3b1. |
| 6 | virtio PCI_CFG capability | **Real (spec MUST, §4.1.4.9).** NetKVM does not need it, so not a Windows-visible bug today. | Capability at 0x84 (cap_len 20), BAR 0 access through `pci_cfg_data` (0x94), 1/2/4-byte aligned. m1n1 80fff02. |
| 7 | BAR overlap in the emulated PCIe root | **Real (hardening).** A guest-written BAR0 outside the 512 MiB window or over the NVMe BAR got a stage-2 hook; a later unmap could punch a hole into the NVMe BAR. | `hv_pci_bar_placement_ok()`; refused BARs are not decoded (one log line); no unmap over a moved NVMe BAR. hv_pci.c (NVMe) untouched. m1n1 80fff02. |
| 8 | rx_dataoffset | **Not a bug.** Same use as Linux (ring item + offset for events/ioctl; buffer + offset for RX when the completion's data_offset is 0); offsets are bounds-checked. **Unverified:** a non-zero offset was never seen on hardware (it is in the `msgbuf up` line). | None. |
| 9 | ioctl_resp key wipe | **Real (defence in depth).** A firmware that echoes a SET buffer would leave the PMK / SAE password in `ioctl_resp` and the response DMA buffer. Whether the 4388 echoes is **unverified**. | Response DMA buffer zeroed before it is reposted; `ioctl_resp` zeroed after the caller has its copy (and on a dropped late answer). m1n1 2c3c3b1. |

## Bluetooth probe vs Wi-Fi (01:00.0): no interference

- `j613 usbio bt` runs once, from run_uefi.py, after the whole Wi-Fi bring-up and join and
  before the guest starts, on the proxy thread (no concurrent ring service).
- `hv_usbio_bt_probe()` only touches 01:00.1 (`ecam + (1 << 20) + (1 << 12)`); Wi-Fi is
  01:00.0 (`ecam + (1 << 20)`). Root-port windows (0x20..0x2c) and RID2SID are read only.
- Its only writes are BAR sizing on 01:00.1, only while that function's memory decode is
  off, values restored (bt_pci_probe_test.c checks 8 writes and no others, 0 with decode
  on). Function 0's BARs, BAR0 window (0x80) and command register are never written.

## Tests

- `tests/c/test_brcm_msgbuf.c` (simulated dongle): two flowring ids, refuses a create on an
  id with a pending delete (status 4 is our assumption, **unverified**), counts host writes
  to a busy ring's indices, late flush statuses after a recreate, FT-only and FT+PSK APs,
  password absent from DMA and the response copy, console bounds. Failing before, passing
  after; also under ASan/UBSan.
- `tests/c/test_vnet.c`: 5 capabilities, PCI_CFG window, BAR placement (outside window, last
  page, NVMe moved over the BAR). `tests/test_vnet.py`: window/NVMe sizes match Mu and hv_pci.c.
- `m1n1_windows/tests/hv_pci_state_test.c`: placement helper.
- Root pytest 598 passed, 1 skipped (with Mu headers; this worktree's `mu/MU_BASECORE` is
  empty, the run used the main checkout's read-only); m1n1 build clean, run_host_tests.sh ok.

## Hardware check for the owner (with the next Wi-Fi run, nothing extra to switch)

1. `j613 wifi boot` (and the network saved) as before, run.
2. `j613 log` / `grep 'wlan:\|vnet:' hv.log`:
   - pass: `CONNECTED`, then `vnet: guest driver up ... rx N, tx M` with both counts growing.
   - pass: no `late TX flowring`, `no delete of that ring pending`, `console ... outside`,
     `vnet: BAR0 ... refused` lines. If `recreating as ring 3` appears, the link must still
     carry traffic after it (that is the case fixed here).
   - note the `rx offset N` value in `wlan: msgbuf up`; report it if not 0.
3. Fail: `vnet: BAR0 ... refused` (Windows placed the adapter outside the window: send
   hv.log), or traffic stopping after a `recreating` line.

## Not done / unverified

- No hardware run. The firmware's answer to a create on a busy ring id, its echo of SET
  buffers, and a non-zero rx_dataoffset are unverified.
- hv_pci.c (NVMe BAR) does not check the Wi-Fi BAR in return; only vnet refuses. Not needed
  while UEFI/Windows assign non-overlapping BARs.
