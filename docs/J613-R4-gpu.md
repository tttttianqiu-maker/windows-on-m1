# J613 round 4: can a Windows GPU driver be ported from Glass? (agent `gpu`)

## Short answer for the owner

**Not as a port, and not soon.** Glass's Windows GPU driver (AppleAgxWddm) is real, MIT
licensed and large, but it is written for other GPUs and other macOS GPU firmware, it needs
a lot of support from the layers below it that we do not have, and even on its best machine
it does not yet give a working desktop (Windows' compositor DWM stops after about 53 frames).
The M3 Air's GPU (G15G) is the same generation as Glass's M3 Max target (G15C), so a lot of
Glass's design carries over, but every piece that talks to the actual chip and firmware has
to be redone for this Air. Realistically that is months of work with many hardware runs, and
it can stall at two points that are not code at all: which macOS firmware the Windows boot
entry loads, and who drives the screen.

What exists after this round: one read-only switch, `j613 gpu probe on`, that writes what the
Air's GPU looks like into hv.log. It does not touch the GPU. It answers the first question any
GPU work needs answered: which GPU firmware iBoot loaded for Windows, and whether it lies in
memory Windows uses.

## Sources inspected (read only)

| Repo | Revision | Files | Licence | Use |
|---|---|---|---|---|
| aurora-silicon/Glass | ba7ea4b (unified-windows) | drivers/AppleAgxWddm (README, STATUS, CONTRACT, core/, km/), drivers/AppleAgxGpu, umd/, gpu/ | MIT | facts for the study; no code copied |
| aurora-silicon/aura | 416c096b (origin/main as cloned) | src/kboot_gpu_t8122.c, src/kboot_gpu_t8122_power.c, src/gfx_fw_image_info.h | MIT | ported (see below) |
| aurora-silicon/aura | 416c096b | src/firmware.c, src/kboot_gpu.c, src/kboot_gpu26.c, src/pmgr.c, docs/t8122-gpu-diagnostics.md, docs/releases/1.0.0b15.md | MIT AND GPL-2.0-only (src), docs | facts only |
| aurora-silicon/mu | 063c6b3 (as cloned) | Silicon/Apple/AppleSiliconPkg/Drivers/AcpiPlatformDxe/AcpiPlatform.c, Platform/MacBookAir13M3Pkg/MacBookAir13M3.dsc | BSD-2-Clause-Patent | facts only |
| aurora-silicon/linux | 69fdc85 | arch/arm64/boot/dts/apple/t8122-gpu.dtsi, drivers/gpu/drm/asahi/m3/ (72 files, ~24k lines) | GPL-2.0+ OR MIT / GPL-2.0-only OR MIT | facts only |

aura main is 877f317a per the brief; the two MIT files differ from 416c096b only in the
`aurora,` vs `asahi,` property prefix, which the port does not use.

## 1. What AppleAgxWddm needs from the layers below it

Glass paths are under `drivers/AppleAgxWddm/` unless noted.

**Ownership.** The driver owns GPU power, firmware start, UAT page tables/ASIDs, allocations,
queues and submission; a separate driver (AppleDisplay) owns the DCP and scanout
(README.md:21-24). Present "fails closed until a rendered shared allocation can be handed to
AppleDisplay" (README.md:38-40). So **without a working physical display driver there is no
visible output**, even with a working GPU.

**Firmware.** The driver does not load GPU firmware: iBoot pre-loads it and the driver starts
the ASC CPU, builds the firmware's InitData itself and does the RTKit handshake:
- core/agxw_g15_boot.c:1-8: "J516c (T6031, M3 Max, G15C, macOS 27.2 / 26B123 /
  RTKit-3514.41.1)", verified only against that firmware;
- :59-66 the 27.2 "PPL handoff" page (magic 0x4b1d000000000003), :1030-1055 an encoder for
  "31 InitData objects for J516c T6031 G15C 26B123", :1692-1718 publish TTBAT + PPL magic,
  start the ASC, wait for the firmware's answer;
- :21-45 fixed T6031 offsets, including `SGX_EXPECTED_VERSION 0x07041100` (gen 7, variant 4
  = G15C) and `SGX_EXPECTED_COUNTS_1 0x0021040a` (4 clusters).

**Resources from Mu (ACPI _CRS) and the boot loader.**
- km/AppleAgxWddmUnifiedGpu.c:1083-1104 (J516c): nine resources in fixed order: SGX and ASC
  MMIO windows that must equal compile-time constants (core/agxw_agx3_boot.h:47-50:
  SGX 0x408000000+0x2000000, ASC 0x40a400000+0x6c000, T6031 addresses), then the handoff page,
  TTBs, page tables, shared L2 tables, firmware __TEXT, __DATA and __DATA_SHARED_RO, all
  reserved by the boot loader where iBoot left them.
- km/AppleAgxWddmHardware.c:1-15, :32-43, :508-527 (the older G14 path): eight resources
  plus a "m1n1/Mu handoff" of firmware hardware data stamped by the loader.
- mu AcpiPlatform.c:469-475 (NTAS0023/NTAS0024 HIDs), :477-517 (resource order and fixed
  T602x MMIO constants), :1645-1705 (NTAS0024 is withheld unless an "AGBP" GPU backing-pool
  HOB from m1n1 exists, and it also carries the DCP windows and the boot framebuffer).
- STATUS.md:189-215: the backing pool is a 1 GiB carveout reserved by **their m1n1**
  (`gpu_backing_pool.c`) and Mu (`GpuBackingPool.h`), with matching constants in three places.

**Power.** PMGR through a separate Glass driver ("apple-pmgr-core",
AppleAgxWddmHardware.c:9); core/agxw_g15_boot.c:21-27 reaches the GPU PMGR page through the
SGX window. **Interrupts**: Glass's Windows runs on aura with a native AIC HAL extension
(targets/j714s/windows/drivers/AicHal/HalExtAppleInterruptController.c); ours sees a GIC
emulated by m1n1, so every GPU IRQ would need a vINTID route in m1n1.

**Hypercalls.** None found in the driver (grep for hvc/hypercall). It relies on aura trapping
CNTPCT_EL0 on T8142 only (km/AppleAgxWddmUnifiedGpu.c:42-45).

**Profiles.** core/agxw_profile.c:7-49 knows G14, J813 (M5, G17) and J516C (M3 Max, G15C).
km/AppleAgxWddmProfile.c:52-55 admits J516C only in the "unified" FULL mode. There is **no
mention of G15G or T8122 anywhere** in Glass's drivers/AppleAgxWddm, drivers/AppleAgxGpu,
umd/ or gpu/ (grep).

**User mode.** The D3D/Vulkan side is a Mesa (honeykrisp) Vulkan driver plus DXVK and a
bridge (gpu/honeykrisp-port/README.md:1-12), built from a Mesa worktree that is not in the
Glass repo ("mesa-agx-failclosed-g15-g17"). Shader compiler support for G15G: **unverified**.

**State on its own targets** (STATUS.md, updated 2026-08-17, driver 0.1.466): adapter starts,
compute works, "DWM presents real pixels, then stops after ~53 frames" (:23-37), 120 Hz and
HDR not working (:38-39), watchdog bugchecks open (:40-49, backlog :240-243).

### G15C-specific vs generation-generic

| Generic (G15 generation, likely reusable) | G15C/J516c/27.2-specific (redo for J613) |
|---|---|
| WDDM 2.1 DDI layer, allocation/paging/VidMm policy (km/) | MMIO window constants and _CRS layout |
| UAT page-table format and VM model (core/agxw_vm.c, agxw_kernel_uat.c), 42-bit profile | SGX ID check (variant 4, 4 clusters) |
| RTKit transport, Peterson handoff lock | InitData encoder (31 objects, HwData, IO map, DVFS for 4 clusters) |
| Queue/completion/scheduler logic | job encoder sizes/offsets for 26B123 (agxw_g15_job.c:1-22, cluster-dependent compute regs) |
| Backing pool, D3DKMT contract (CONTRACT.md) | the firmware version itself (27.2) |

## 2. What the J613 has and does not have

Facts from aura and Aurora Linux (not measured by us):
- GPU: G15G, ID gen 7 variant 2, one die, one cluster of 10 core slots, 8 or 10 active
  (aura kboot_gpu_t8122_power.c:7-9, :88-96; kboot_gpu.c:2075-2088).
- Registers (Aurora Linux t8122-gpu.dtsi:26-60): ASC 0x292400000+0x6c000, SGX
  0x290000000+0x4000000, mailbox 0x292408000, GPU IRQs AIC 706-709, 727, 729, 721, mailbox
  IRQs 723-726, power domain ps_gfx.
- Firmware the Air loads: with the 14.8.3 stub (our Windows entry, per
  docs/J613-GLASS-R3-display.md) iBoot loads "g15g build c0", RTKit 2419.140.12 (aura
  firmware.c:384-393). aura marks it **experimental: its ABI is assumed, never validated**.
- Where it works: per aura's docs, Aurora Linux starts the T8122 GPU on 26.x (25G83, J613
  path) and 27.2 firmware; the release notes report one J615 (15" M3 Air) boot on 27.2 with a
  working render node (docs/releases/1.0.0b15.md:8, :49). The Linux runtime is
  drivers/gpu/drm/asahi/m3/ (~24k lines of Rust, "GPL-2.0-only OR MIT"), whose T8122 table
  (m3/hw/t8122.rs) includes PMP telemetry windows in the firmware's IO map. *Unverified here.*
- aura's own powered identity probe powers the GPU on (kboot_gpu_t8122_power.c:20-43); there
  is no read-only way to read the GPU ID registers with the GPU off.

What does **not** exist on our side: GPU MMIO/IRQ pass-through in m1n1, any reservation of
the UAT regions and firmware segments out of Windows' RAM, a GPU backing pool, an ACPI GPU
device in our Mu, a physical display path (EXP-20261105-006), a running PMP (`j613 pmp` is
opt-in and untested), and any GPU runtime for the 14.8.3 G15G firmware anywhere (Linux,
Glass or aura).

## 3. A real path, as milestones

Each one names what blocks it. Nothing past M0 is started.

| | Milestone | Blocked by | Size (rough) |
|---|---|---|---|
| M0 | Know the GPU state: `j613 gpu probe on` (this round) | one owner run | done |
| M1 | Decide the firmware: stay on 14.8.3 (nobody can start that GPU firmware) or move the Windows entry to a 26.x/27.2 stub (where Linux works) | owner decision; it is a boot change, and it would also change the DCP, MTP and SMC firmware our display, keyboard and trackpad code was tuned for (m1n1 refuses DCP work on firmware >= 15.0, 82be99f) | days to re-validate everything else |
| M2 | m1n1 keeps the UAT regions and GPU firmware segments out of Windows' RAM (the probe says if they are in it now) | M0 result | days |
| M3 | Windows owns the screen: a physical DCP driver (or the m1n1 handoff) | EXP-20261105-006; on 26.x/27.2 a full IOMFB/DCP driver for J613 | weeks to months |
| M4 | GPU firmware starts under m1n1: pass SGX/ASC/mailbox through, route ~11 IRQs as vINTIDs, give the guest GPU power control, bring the firmware to "ready" (first from m1n1/proxy Python, the way Asahi started) | M1, M2; a G15G InitData layout for the chosen firmware (Linux m3 runtime is the reference, its MIT option allows reuse with care) | weeks |
| M5 | A J613 profile in AppleAgxWddm: constants, ID check, G15G InitData and job encoders, Mu ACPI device + backing pool | M4; Glass's own DWM stall | months |
| M6 | User mode: Mesa/DXVK for G15G | M5; G15G compiler support (unverified) | weeks to months |

Possible shortcut, **unverified**: a render-only WDDM GPU paired with the current basic
display (Windows can pair a render-only and a display-only adapter). It would skip M3, but
every frame would still be copied by the CPU, so the visible gain would be small.

**Size estimate.** The part of Glass that would have to be rewritten for G15G is roughly the
G15C boot and job engines (core/agxw_g15_boot.c 2435 + core/agxw_g15_job.c 3159 lines) plus
the profile hooks spread through km/, on top of ~124k lines of core/ + km/ that would have to
be understood and kept working. Add m1n1 pass-through and memory work, a Mu device, and the
display driver. With the owner running every hardware test by hand, this is a multi-month
project with a real chance of stopping at M1 or M3. It is not a feature for a build or two.

**What to do first:** run the probe (below); if the owner wants to pursue a GPU at all, the
order is M1 (firmware decision), then M3 (screen), then M4. The PMP probably matters for GPU
clocks and power (the T8122 firmware IO map has PMP telemetry windows), but nothing says it
is needed to start the firmware: *unverified*.

## 4. What was ported in this round

m1n1 `r4/gpu` ec1dc1358caf684b4728e7a9da2afcc4f0c1bb6e:
- `src/gpu_facts.c/.h`: image-info header and RTKit string parsers **adapted from aura
  416c096b src/gfx_fw_image_info.h (MIT)**; the known-image table (the 14.8.3 "g15g build c0"
  UUID and sizes) and the segment-layout rule are facts from aura firmware.c / kboot_gpu26.c;
  a DRAM/carveout range check. Host test `tests/gpu_facts_test.c`.
- `src/hv_gpu.c/.h`: the report. Same nodes and "identity only" rule as **aura 416c096b
  src/kboot_gpu_t8122.c (MIT)**, printed instead of exported to an FDT. Power state through
  this tree's read-only `pmgr_adt_power_is_on()` (aura's `pmgr_adt_power_is_off()` makes the
  same read-only check). aura's powered probe (kboot_gpu_t8122_power.c) is **not** ported:
  it powers the GPU on.
- `P_HV_GPU = 0xc2d` in proxy.h/proxy.c/proxy.py.

Root `r4/gpu`: `scripts/j613` `gpu` case block, `tools/j613/gpu.py` (switch + flag names),
the run_uefi.py block (after `hv.load_raw`, before `hv.start`), `tests/test_j613_gpu.py`.

### What the probe reads

ADT only, plus two guarded DRAM reads and PMGR state:
- `/arm-io/sgx`, `/arm-io/gfx-asc`: compatible, reg windows (translated), interrupts,
  clock-gates, core/cluster/perf-state metadata, the four UAT regions;
- `iop-gfx-nub`: pre-loaded flag and uuid; `mapper-gfx-asc`: compatible;
- gfx-asc segments (name, phys, iova, flags) and where each lies (guest RAM, m1n1, above or
  below), the segment layout;
- the image-info header (0x38 bytes at __TEXT+0x4200, or +0x200 for 27.2) and the 64-byte
  RTKit string, only if MCC listed the carveouts and the range is plain DRAM outside all of
  them, with the exception guard on (aura's rules);
- PMGR PS registers of sgx and gfx-asc and their parents (read-only).

No GPU, ASC or mailbox register is touched. Nothing is mapped, powered or written.

### Switch and log lines

`j613 gpu probe on|off`, `j613 gpu log`, `j613 gpu` (state). Environment: `J613_GPU_PROBE=1`.
Off by default. run_uefi prints `GPU probe (read-only, hv.log 'gpu:'): <flags>`.

Example hv.log lines (values made up):
```
gpu: probe (read-only), OS firmware 14.8.3 (iBoot-10151.140.19.700.2)
gpu: sgx /arm-io/sgx compatible gpu,t8122
gpu: sgx reg[0] 0x290000000+0x1000000
gpu: uat ttbs (gpu-region) 0x...+0x4000 (DRAM above the guest)
gpu: gfx-asc 2 segments, layout __TEXT;__DATA (14.x/26.x)
gpu: fw __TEXT iova 0x... flags 0x1 0x...+0x64000 (DRAM below m1n1 (iBoot's))
gpu: firmware image DF697F05-F6B5-33EF-A137-61C4A73D666A patchbay 0x5d54a+0x1e8 text 0x64000: g15g build c0, OS 14.8.3
gpu: firmware RTKit-2419.140.12
gpu: power /arm-io/sgx off (PS 0x...)
gpu: probe flags 0x...
```

## 5. Hardware check (EXP-20261209-067, build 58)

1. `j613 gpu probe on`, then a normal run; afterwards `j613 gpu log`, then `j613 gpu probe off`.
2. **Pass:** a `gpu: probe flags` line, no `FAULTED`, the Windows boot unchanged.
   Record: the firmware image line and RTKit version, the layout, every `GUEST RAM`
   or `SPANS` line, and the power line.
3. **Fail:** a `FAULTED` line or an SError right after `gpu: firmware __TEXT` / `gpu:
   firmware header`: turn the probe off and note it (the read is the only new load; the
   guard should catch a fault).
4. What it decides: if the image is "g15g build c0" (expected), the Windows entry runs a GPU
   firmware nobody can start, so milestone M1 comes first. If a fw or uat line says
   `GUEST RAM` (or `SPANS`), Windows can overwrite memory iBoot handed the GPU: harmless while the GPU is
   off, but M2 is needed before any GPU work.

## Ideas for the coordinator (not done)

- Mu: nothing now. A GPU ACPI device only makes sense after M4.
- m1n1: if the probe shows UAT/firmware regions in guest RAM, a reservation in the memory
  map (M2) is the next small, safe step.

## Unverified

- That the Windows entry's stub is 14.8.3 and loads "g15g build c0" (the probe tells).
- That Aurora Linux's T8122 GPU support works on the J613 (aura reports a J615 on 27.2).
- Mesa compiler support for G15G; whether the PMP is needed to start the GPU firmware;
  the render-only + basic display shortcut.
- That the J613's gfx-asc segments are in plain DRAM outside the MCC carveouts (aura reads
  the same header on the J613; the probe checks before reading).
