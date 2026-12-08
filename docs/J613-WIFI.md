# Built-in Wi-Fi on the J613 (Broadcom 4388) — how it works and how to run it

Status (2026-11-29): implemented and host-tested, **not run on the Air yet**
(EXP-20261110-059 for the m1n1 side, EXP-20261110-060 for the Windows adapter). With
feat/wifi-more: WPA3-Personal (SAE), up to 8 saved networks, reconnect on its own, hidden
networks, link speed and signal for Windows / `j613 input` (see "Networks" below).

## Why it is built this way

There is no Windows driver for Apple's Broadcom 4388 (Apple never shipped Boot Camp for
Apple Silicon, and Broadcom's Windows drivers are for other parts). So m1n1 runs the chip
itself, the way Linux brcmfmac does, and hands Windows a plain paravirtual NIC that already
has an ARM64 driver: virtio-net, driven by Red Hat's NetKVM (virtio-win). Asahi's own docs
use the same NIC + driver for Windows 11 VMs on Apple Silicon.

```
Windows: NetKVM (virtio-win NetKVM\w11\ARM64)
   |  virtio 1.x over PCI, INTA -> DSDT _PRT -> vINTID 67
m1n1: hv_vnet.c  (virtio-net 00:01.0 on hv_pci.c's emulated PCIe root)
   |  802.3 frames
m1n1: brcm_conn.c (saved networks: scan, pick, join, reconnect, signal)
   |
m1n1: brcm_msgbuf.c (msgbuf rings, ioctls, events, RX/TX) + brcm_fwil.c (dongle init, escan,
      WPA2/WPA3 join)
   |  PCIe DMA through the pcie0 DART (stream 1)
m1n1: brcm.c (attach, OTP, firmware boot) + wlan.c (PCIe port 0 power/link)
   |
BCM4388 running Apple's firmware (copied from the Air's own macOS)
```

The chip associates with the network itself (firmware supplicant: WPA2-PSK, and WPA3-SAE
when the firmware has it). Windows only sees an Ethernet adapter with the Wi-Fi MAC; its
link goes up when the Wi-Fi is associated and keyed, and its speed is the Wi-Fi rate.

## Running it (owner)

1. Hackintosh: `j613 pull`.
2. One visit in macOS on the Air:
   - `curl -fsSL https://raw.githubusercontent.com/tttttianqiu-maker/windows-on-m1/j613-bringup/scripts/j613-wifi-fw.sh -o /tmp/wifi-fw.sh && bash /tmp/wifi-fw.sh`
     (packs the Wi-Fi firmware to the Desktop; AirDrop it to the Hackintosh's ~/Downloads)
   - `curl -fsSL https://raw.githubusercontent.com/tttttianqiu-maker/windows-on-m1/j613-bringup/scripts/j613-netkvm.sh -o /tmp/netkvm.sh && bash /tmp/netkvm.sh`
     (downloads virtio-win, puts NetKVM on WINSRC, stages a one-shot install job)
3. Hackintosh: `j613 wififw`, then `j613 wifi add "<network name>"` for each network
   (asks for the password twice, shows nothing; stored in firmware/wifi-net, mode 0600,
   never logged). `j613 wifi list` shows the names, `j613 wifi forget "<name>"` drops one,
   `j613 wifi forget` drops all (the file goes). `j613 wifi "<name>"` still works the same
   way (password asked, or given as the second argument as before).
4. Run the newest build as usual; afterwards `j613 input` has a "built-in Wi-Fi" and a
   "Wi-Fi adapter in Windows" section.
5. Next macOS visit: `bash /tmp/netkvm.sh --read` prints what Windows logged
   (netkvm.txt from the install job, net-snapshot.txt from every boot: adapter, IP, ping).

Without the Hackintosh (standalone boot.bin): `wifi=on` in `m1n1/j613-standalone.conf` and the
files `j613 standalone-esp-files` makes, copied to the stub ESP (`docs/J613-STANDALONE.md`
"Wi-Fi"); there the join runs in the background while Windows boots.

Switches: `j613 wifi off` (nothing Wi-Fi runs, no adapter for Windows), `j613 wifi probe`
(PCIe + chip only), `j613 wifi boot` (firmware + init, no join), `j613 wifisel` (offline:
which firmware files the next run picks).

## Networks (m1n1 with brcm_conn.c, branch feat/wifi-more)

- **Which one**: m1n1 scans (escan, all channels; the wildcard SSID plus a directed probe
  for every saved name, so hidden networks answer) and tries the saved networks it saw,
  strongest first (RSSI, 5 GHz +8 dB like the firmware's own join preference), each on the
  BSSID and channel the scan found. Saved networks the scan did not see get a join by name
  over all channels (the firmware's own join scan: a hidden network on a DFS channel,
  where the scan only listens). The order in the file does not matter.
- **Security**: WPA3-SAE when the access point offers SAE and the firmware reports `sae`
  in its capabilities (`wlan: firmware security: WPA3-SAE yes ...`), with PMF (802.11w)
  capable, or required when the AP requires it; else WPA2-PSK with the PMK from the
  Hackintosh, then the firmware's own PMK from the passphrase. A WPA2/WPA3 transition
  network whose SAE fails gets WPA2-PSK on the same access point right away
  (`falling back to WPA2-PSK (transition network)`). The SAE password goes to the firmware
  like brcmfmac's wcc variant (WSEC_PMK passphrase), with the `sae_password` iovar of the
  cyw variant as fallback; the supplicant and SAE run in the firmware.
- **Reconnect**: when the link drops, the firmware gets 2 s to get it back itself (roam);
  then m1n1 scans and joins again. A round that joins nothing waits 5, 10, 20, 40, then
  60 s before the next one, forever. The keys stay in m1n1's memory for that (not in
  Windows' reach); the copies the Hackintosh staged and m1n1's DMA buffers are wiped.
- **Run on the Hackintosh**: run_uefi.py waits for the first round (up to ~2 min); if it
  joined nothing, the run goes on and m1n1 keeps trying in the background.
- **Signal**: while connected, m1n1 reads RSSI, rate and channel every 10 s and logs them
  every 60 s (`wlan: signal: ...`, "(weak)" below -75 dBm). The rate goes to Windows as the
  adapter's link speed (virtio-net VIRTIO_NET_F_SPEED_DUPLEX, half duplex) when NetKVM
  takes that feature; `vnet: guest ..., speed N Mbit/s (driver does not read it)` says
  when it does not.

## What the log says (hv.log)

| Line | Meaning |
| --- | --- |
| `wlan: link up after N ms`, `wlan: chip 4388 rev N` | PCIe link, chip id (stage 2) |
| `wlan: firmware started after N ms`, `wlan: fw: ...` | firmware running, its console |
| `wlan: msgbuf up: ...` | DMA rings set up |
| `wlan: MAC ...` | first ioctl answered: the control path works |
| `wlan: interface up: OK` | CLM/TxCap/calibration loaded, radio up |
| `wlan: firmware security: WPA3-SAE yes, PMF ... yes, firmware supplicant yes, scan interface vN` | what the firmware can do (from `cap`, `mfp`, `sup_wpa`, `scan_ver`) |
| `wlan: N saved network(s): "A" "B"` | the networks m1n1 got from the Hackintosh |
| `wlan: scan: N access points (H hidden)` | one scan; then one line per saved network seen |
| `wlan: scan: "A" -58 dBm on channel 36 (5 GHz), WPA2/WPA3 transition, 2 access point(s)` | best access point of a saved network |
| `wlan: scan: "A" skipped: <why>` | seen, but not joinable here (see Known limits) |
| `wlan: scan: "A" not seen (...); trying a direct join` | join by name over all channels follows |
| `wlan: joining "A" (WPA3-SAE, firmware supplicant) at <bssid>, channel ...` | one attempt |
| `wlan: CONNECTED to <bssid>, RSSI ...; "A" WPA3-SAE, channel 36 (5 GHz)` | associated and keyed |
| `wlan: join "A" (WPA3-SAE) failed: SAE authentication failed (wrong password?) (...)` | the AP refused SAE: password |
| `wlan: join "A" (WPA2-PSK) failed: handshake timeout (wrong password?)` | association OK, keys failed (after the PMK and the passphrase try) |
| `wlan: join "A" (...) failed: not found (...)` / `wlan: "A" was not found with ...` | not there with that security |
| `wlan: WPA3 (SAE) did not work on "A"; falling back to WPA2-PSK (transition network)` | transition network, WPA2 side used |
| `wlan: SAE password through WSEC_PMK refused (...); sae_password iovar: OK` | firmware of the cyw kind |
| `wlan: no saved network joined (round N); next scan in S s` | backoff between rounds |
| `wlan: link lost (reason R); reconnecting unless ...` / `wlan: reconnected (N so far)` | link loss and recovery |
| `wlan: link back without a new join (firmware roam)` | the firmware got it back itself |
| `wlan: signal: RSSI -61 dBm, rate 433.3 Mbit/s, channel 36 (5 GHz), N reconnect(s)` | every 60 s while connected |
| `wlan: escan v3 refused (...), trying v1` | older scan interface; remembered for the run |
| `wlan: TX flowring delete not answered in 1 s; recreating as ring 3` (or 2) | m1n1 made a new TX ring on the other ring id while the firmware still flushes the old one (round 4) |
| `wlan: late TX flowring 2 delete completion (...): N old buffers freed, current ring kept` | the firmware answered a delete after m1n1 had made a new ring (harmless now) |
| `wlan: TX flowring N delete completion, no delete of that ring pending: ignored` | a delete answer for a ring id m1n1 is not deleting (should not happen) |
| `wlan: msgbuf up: ..., rx offset N, ...` | the firmware's rx_dataoffset; anything but 0 is untested on hardware |
| `wlan: firmware console at ... outside the N KiB TCM window: not read` | the console pointer was bad; m1n1 does not read it (round 4) |
| `wlan: TX flowring delete (generation G) not answered in 5000 ms; N buffers reclaimed` | the firmware never answered a delete |
| `vnet: BAR0 at ...` | UEFI/Windows enumerated the adapter |
| `vnet: BAR0 at ... refused (outside the PCI window or over the NVMe BAR): not decoded` | UEFI/Windows put the adapter's BAR somewhere m1n1 will not map (round 4) |
| `vnet: guest driver up` | NetKVM started |
| `vnet: guest driver up, link up, speed N Mbit/s, rx N ..., tx M ...` (every 60 s) | traffic both ways, link speed |
| `vnet: device error (...): NEEDS_RESET` | ring/address problem between NetKVM and m1n1 |
| `wlan: DART fault ...` | the chip DMA'd outside its pool |

## Known limits

- WPA2-Personal and WPA3-Personal (SAE) only. Not supported, logged as `skipped: <why>`:
  enterprise / 802.1X (eduroam, company networks), open networks and captive portals,
  WEP, WPA1, TKIP-only networks, OWE, PSK-SHA256-only and WPA2 networks that require PMF,
  networks that offer only 802.11r fast transition (FT-PSK / FT-SAE without plain PSK/SAE;
  logged as `802.11r (FT) only (not supported)`), and 6 GHz access points (they need SAE hash-to-element, not set up here; a network that
  is also on 2.4/5 GHz is joined there). A 6 GHz-only network is never joined.
- WPA3-only networks need firmware with SAE (the log line above) and the password: a
  network saved as 64 hex digits (a raw WPA2 key) can only do WPA2.
- Passwords: 8..63 printable ASCII characters (or 64 hex digits, WPA2 only); SAE allows
  more, this does not.
- Hidden networks: found by name (directed probes, then a join by name). On DFS channels
  (5 GHz 52-144) the scan only listens, so a hidden network there takes the join-by-name
  path; the firmware handles DFS (radar, channel availability) itself.
- At most 8 saved networks; a scan keeps the first 48 access points it hears.
- The networks are chosen on the Hackintosh before the run; Windows cannot scan or switch
  networks (it sees a cable). Roaming between APs of the same network is the firmware's;
  m1n1 only steps in when the link is gone for 2 s.
- Interrupts are polled by m1n1 every 1 ms (the chip has no interrupt wired to m1n1 here),
  so add up to ~1 ms of latency each way.
- No checksum or segmentation offloads; Windows does them in software.
- Country code is the firmware/CLM default (log line `wlan: country ...`).

## Source map

- m1n1: `src/wlan.c` (port power, PERST#, link, RID2SID), `src/brcm.c` (backplane, cores,
  OTP, firmware download + random seed, shared RAM), `src/brcm_msgbuf.c`,
  `src/brcm_fwil.c`, `src/brcm_conn.c`, `src/hv_vnet.c`, `src/hv_pci.c` (00:01.0 dispatch),
  `src/hv_irq_routes.h` (vINTID 67).
- Mu: `Platform/MacBookAirM3J613Pkg/AcpiTables/DSDT.asl` (PCI0 `_PRT`).
- Host: `run_uefi.py` (Wi-Fi block), `tools/j613/wifi_fw.py` (firmware choice, NVRAM),
  `tools/j613/wifi_net.py` (network file, PMK, structs), `scripts/j613`,
  `scripts/j613-input.sh`, `scripts/j613-wifi-fw.sh`, `scripts/j613-netkvm.sh`,
  `tools/j613/autoinstall/j613-netkvm.cmd`, `j613-net-snapshot.cmd`.
- Tests: `tests/test_brcm_msgbuf.py` (driver vs a simulated dongle and simulated access
  points: escan, SAE/PSK/transition, hidden, wrong passwords, reconnect + backoff,
  flowring races, no keys in the log or DMA memory),
  `tests/test_vnet.py` (device model vs a NetKVM-style driver), `tests/test_wifi_net.py`,
  `tests/test_wifi_fw.py`, `tests/test_wifi_windows.py`, `tests/test_j613_input_tools.py`.
