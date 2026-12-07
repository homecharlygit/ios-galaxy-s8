# Galaxy S8+ (SM-G955F, dream2lte) port: progress

Branch `dream2lte` adds the Galaxy S8+ to the S8 port (`DREAMLTE_PROGRESS.md`) and
brings up its GPU, a Mali-G71 MP20, from XNU. The hardware reference is
[proshiv85-byte/dream2lte-mainline](https://github.com/proshiv85-byte/dream2lte-mainline)
(Linux 6.x with panfrost on this phone). The GPU code follows HakiOS's Exynos 9810
driver ([danstronics/ios-s9plus-exynos](https://github.com/danstronics/ios-s9plus-exynos),
APSL 2.0). This file keeps what was seen on the phone separate from plans.

## Status (2026-12-06)

| Area | State on the S8+ |
| --- | --- |
| RAM | 3210 MiB: the whole 2 GiB high bank plus 1162 MiB of the low banks (`lowram=1`; was 512 MiB). See RAM |
| Boot | Same loader and kernel as the S8. The loader recognizes the S8+ from S-Boot's bootargs (`SM-G955` / `dream2lte`) and passes `dream2=1` |
| iOS | Boots to SpringBoard (boot s8p-t1, 4 cores) |
| Logs | Loader and kernel log into TWRP's 16 KiB pmsg zone at `0x92004000` (the S8's zone is elsewhere). The 4 MiB ring at the end of USERDATA works as on the S8 |
| Touch | STM FTS8 at I2C 0x49 on `hsi2c_23` (the S8 has an S6SY761). A polled XNU driver answers READ_INFO; contacts are mapped onto the screen grid |
| Battery | Capacity 3500 mAh |
| ACPM | Works: the APM firmware's mailbox (7 channels), with PMIC reads and writes on channel 2 |
| GPU | **Steps 1–8 pass.** The Mali-G71 runs a job in identity mode and through its own page tables |
| Mesa | Not started on the device. The plan is under "Mesa phase" |

## Using it

```bash
tools/dream2lte/make-boot.sh KERNEL BACKUP/BOOT.img out.img     # default boot-args + mali=8 twrp_next=1 twrp_after=900
adb push out.img /tmp/boot.img && adb shell dd if=/tmp/boot.img of=/dev/block/sda7 bs=1M conv=fsync && adb reboot
tools/dream2lte/pull-log.sh NAME                                # after it is back in TWRP: logs/pmsg-NAME.txt, logs/sweetlog-NAME.txt
```

- On the S8+, BOOT is `sda7` and USERDATA is `sda28`. This TWRP has no `/dev/block/by-name`; use `/dev/block/platform/*/by-name/`.
- `twrp_next=1`: any warm reset after this boot starts TWRP. The PMU's INFORM3 is set to `0x12345674`. A kernel panic also resets into TWRP. A long-press forced restart does not keep INFORM3. To reach TWRP after one, hold Vol-Down + Power, then Vol-Up + Bixby + Power.
- `twrp_after=N`: N seconds after IOKit starts, plus 12 s for the log flush, the phone resets into TWRP. Test boots return on their own.
- XNU uses the first occurrence of each boot-arg. To change a default, pass `DEFAULTS="..."` with the whole set.

## RAM

XNU now gets the **whole 2 GiB bank at 0x880000000**. It used to get 512 MiB of it. This applies to the S8 and the S8+: `tools/mkadt_dreamlte.py`, and `DRAM_SIZE=0x20000000` restores the old size. Two fixes made the 2 GiB boot work:

- **Compressor VA.** This kernel is built with the macOS VM policy, which reserves 16× RAM of kernel VA for the compressor pool. At 2 GiB that is 32 GiB, which together with the 24 GiB zone map did not fit: the S8's first 2 GiB boot panicked in `kmem_range_init`, claim "compressor". DREAMLTE now sizes the pool as iOS does (pool = RAM). The fix is in 0129.
- **Commpage text slot.** `pmap_create_commpages` puts the commpage text at a random 4 KiB slot. With 16 KiB software pages over 4 KiB hardware pages, 3 slots in 4 panic in `write_pte_fast` ("PTE write is unaligned"). Boots s8p-t9 and t10 drew slots 193 and 189; the 512 MiB boots happened to draw aligned ones. The slot is now rounded to a whole software page (0129).

- **16 KiB kernel pages.** Above 1 GiB, XNU's `arm_init` selects 16 KiB kernel pages (`PAGE_SHIFT_CONST = PAGE_MAX_SHIFT`); at 512 MiB it used the 4 KiB hardware pages. Each VM page is now 4 hardware PTEs. Boot s8p-t10: `vm_page_bootstrap` 127926 free + 3146 wired pages, `mem_sz` 0x7d4b4000 (about 2004 MiB). At 512 MiB it was 118652 + 12420 pages of 4 KiB.

Boot s8p-t11 (2 GiB, 4 CPUs, mali=8) ran SpringBoard for the whole 15 minutes and returned to TWRP on the timer. The same background daemons crash-loop as at 512 MiB (an existing problem); SpringBoard did not crash.

The loader still zeroes only the first 512 MiB. With the MMU off these are uncached stores, and XNU zero-fills the pages it hands out.

**The rest of the 4 GiB** is in two low banks, which TWRP's device tree lists:

| Bank | Size | Firmware reservations inside it |
| --- | --- | --- |
| `0x80000000-0xbc7fffff` | 968 MiB | dram_test, TIMA (2 MiB at 0xb1000000), TWRP's ramoops (0x92000000), S-Boot's DTB/loader area |
| `0xc0000000-0xffffffff` | 1 GiB | seclog, camera (228 MiB), secure_camera, abox, ION pools, modem (144 MiB), cp_ram_logging, gnss, plus the framebuffer at 0xcc000000 |

XNU's ARM pmap manages one contiguous physical range from `gPhysBase` (the high bank, where the kernel is). With boot-arg **`lowram=1`** (on by default in `tools/dream2lte/make-boot.sh`) XNU also uses the low banks' free RAM:

- **Loader** (`lowram_table` in `shim/dreamlte/loader.c`, `fdt_mem_regions` in `shim/fdt.c`): it reads the memory nodes, `/memreserve/` and `/reserved-memory` from S-Boot's device tree. It subtracts those and a keep list, then writes the 6 largest 2 MiB-aligned free ranges to a table ("LOWRAM01") at boot_args + 0x800. The keep list covers S-Boot's and the loader's areas, the payload and DTB, ramoops/logs at 0x90000000–0x96000000, the framebuffer at 0xcc000000, and the secondary CPUs' CPU_ON trampoline at 0x8f000000.
- **Kernel** (`xnu/patches/0130-dream2lte-lowram.patch`, generated by `tools/dream2lte/apply-lowram.py`):
  - `arm_vm_init` reads the table from the loader's page (`topOfKernelData - 0x800`; `arm_init` copies boot_args into `const_boot_args`). It block-maps each range into the physical aperture after the high bank, one `ptov_table` entry each, and adds the bytes to `max_mem`, `sane_size` and `max_mem_actual`.
  - The pmap's per-page tables start at the lowest range (`vm_first_phys`). `pa_valid()` is true below `gPhysBase` only inside the ranges, so the holes stay I/O to the pmap. The tables span the holes, which costs about 20 MiB.
  - The pages reach the VM at `STARTUP(EARLY_BOOT)` through `vm_page_create()`, the path `ml_static_mfree()` uses. They live outside the boot-time `vm_pages[]` array, whose page numbers are implied by the index.
  - `S8 MEM` lines in the log, at 60 s and before the TWRP timer's reset, give the totals.

The ranges on this S8+:

| Range | Size |
| --- | --- |
| `0x96000000` | 432 MiB |
| `0xd1400000` | 236 MiB |
| `0xb1200000` | 182 MiB |
| `0xeac00000` | 136 MiB |
| `0x82000000` | 112 MiB |
| `0x8b000000` | 64 MiB |

Boot s8p-t17: `S8 MEM: max_mem 3210 MiB, VM pages 202064 (3157 MiB), free 103212 (1612 MiB), low banks 6 ranges 1162 MiB`. SpringBoard started as at 2 GiB, with no panic, and boot s8p-t18 ran it for the whole 15 minutes. Without `lowram=1`, or without the loader's table, nothing changes.

Smaller free pieces are left out, because the aperture's `ptov_table` has only 8 entries. XNU does not get the RAM that firmware reserves for the camera, the modem and the other carve-outs either.

## S8+ facts (read from the phone)

- Stock DT: `mali@13900000`, IRQs 60/61/59 (job/MMU/GPU), pd-g3d status PMU+0x40E4 mask 0xF, `gpu_default_voltage` 800000, start/min clock 260 MHz, max 546 MHz. These match the S8's downstream values.
- The framebuffer (0xcc000000, 1440×2960), RAM map and DECON trigger are the S8's.
- Touch: FTS8 on `hsi2c_23` (0x108e0000), interrupt gpa1-0, rails LDO34/35. READ_INFO returned `36 70 01 00 26 23 00 00` (boot s8p-t2).
- TWRP ramoops: base 0x92000000, 32 KiB, record 16K, pmsg 16K at 0x92004000.
- ACPM: SRAM 0x16500000 (0xB400 bytes), initdata at +0x2850. The 8895 table is upstream's: 6 plugins at +0x22f8, 7 channels at +0x2058, each 0x48 bytes. The 9810 port's version string at +0x6C does not exist here.
- BUCK6 (vdd_g3d, S2MPS17): B6CTRL 0x23 = 0xb8, B6OUT1 0x24 = 0x36 (637 mV) as S-Boot leaves it. The value is 300 mV + 6.25 mV per step; the DT cap is 850 mV (0x58).
- G3D domain: on as S-Boot leaves it (configuration 0xf, status 0x3000f). In CMU_G3D, +0x100 reads 0x10 and PLL_CON0 at +0x120 reads 0. The GPU clock comes from CMU_TOP through the user mux. Mainline leaves it alone, and so do we.
- **CMU_G3D has holes.** Reading +0x4 is a synchronous external abort (ESR 0x96000210). Read only named registers.
- GPU: GPU_ID 0x60a00001, MMU_FEATURES 0x2830 (48-bit VA, 40-bit PA), shader cores 0x17771777 (20), tiler 0x1, L2 0x1, AS_PRESENT 0xff, JS_PRESENT 0x7.

## Test boots

| Boot | Kernel / args | Result |
| --- | --- | --- |
| s8p-t1 | mali=7, cpus=4, twrp_after=900 | iOS reached SpringBoard on the S8+. The timer brought it back to TWRP after about 16 min. The GPU code had not run: CI had skipped 0125–0128 as malformed |
| s8p-t2 | regenerated 0128, twrp_after=150 | FTS8 answered. The domain was on. ACPM rejected the table, because it was looking for the 9810's version string. Reached step 1 of 7 |
| s8p-t3, t4 | upstream ACPM layout, cpus=4 then 1 | "Hang", and the user had to force a restart. The log stopped at IOKit init. The real cause was found in t5 |
| s8p-t5 | `say()` writes each GPU line straight into pmsg, mali=1 | Panic logged: a data abort in `step_look`'s CMU_G3D dump at +0x4. t3 and t4 were the same panic, with the console lost |
| s8p-t6 | no dump; panic → TWRP | ACPM works (7 channels, PMIC channel usable, BUCK6 read). The 800 mV target came out as 0x80, which is 1100 mV, because the code divided by 25 instead of 25000. `rail_set`'s 850 mV cap refused it and nothing was written |
| s8p-t7 | divisor fixed, mali=7 | **All 7 steps.** BUCK6 637 → 800 mV. GPU reset, all cores powered. A WRITE_VALUE job on JS1 in identity mode wrote 0xc0ffee71: job status DONE, MMU fault 0 |
| s8p-t9, t10 | 2 GiB RAM, cpus=4 | Panic `write_pte_fast: PTE write is unaligned` in `pmap_create_commpages` (t10's backtrace, written to pmsg by the new panic hook) |
| s8p-t11 | commpage slot fix | **2 GiB works.** SpringBoard ran for 15 min, no panic |
| s8p-t12, t13 | lowram=1 | No effect: `S8 MEM` showed 0 low ranges. The kernel read the table at `args + 0x800`, but `args` is `const_boot_args`, a copy (t14: table magic 0) |
| s8p-t15 | table read from the loader's page | Panic `Unexpected fault in kernel static region` zeroing a low page: `arm_vm_page_granular_prot` block-maps only `pa >= gPhysBase`, so the low ranges had aperture VAs with nothing mapped behind them |
| s8p-t16 | low ranges block-mapped | Panic `pmap_assert_free: Found at least one mapping to 0x8f000000`: the CPU_ON trampoline page (patch 0124) was handed to the VM |
| s8p-t17 | trampoline page kept by the loader | **3210 MiB works**: 6 low ranges, 1162 MiB more. SpringBoard started, no panic in 150 s |
| s8p-t18 | the default image (15-minute timer) | SpringBoard ran for the whole 15 minutes, no panic; 1588 MiB still free at the end |
| s8p-t8 | step 8, mali=8 | **All 8 steps.** Page tables: four levels, AS_TRANSTAB 0x883924000, AS_TRANSCFG 0x10001c6. The same job at GPU VA 0x100000 wrote its word, with no MMU fault |

## Patches and tools on this branch

- `xnu/patches/0126`, `0127`: the M2 cluster gates. Their content is unchanged, but before they were malformed and CI's `git apply` skipped them.
- `xnu/patches/0128-dreamlte-mali-g71-bringup.patch`:
  - `bsd/dev/sweet_acpm.c`: the ACPM mailbox and PMIC access.
  - `bsd/dev/sweet_mali.c`: the Mali bring-up, steps 1–8.
  - Wiring into `IOKitBSDInit.cpp`.
- `xnu/patches/0129-dream2lte-s8plus.patch`, generated by `tools/dream2lte/apply-dream2lte.py`:
  - pmsg zone chosen at runtime, plus `sweet_klog_line()`, a synchronous log line.
  - FTS8 touch driver.
  - `twrp_after` timer, and panic → TWRP (the PMU is mapped at STARTUP(OSLOG), so early panics reset too), with a frame-pointer backtrace in pmsg.
  - RAM: the compressor's VA as on iOS, and the commpage text at a 16K-aligned slot.
  - S8+ battery capacity.
- `xnu/patches/0130-dream2lte-lowram.patch`, generated by `tools/dream2lte/apply-lowram.py`: the low RAM banks (see RAM).
- `shim/dreamlte/loader.c`: S8+ detection, `dream2=1`, the pmsg ring on the S8+, `twrp_next`, the FTS8 probe, the low-RAM table.
- `tools/dream2lte/make-boot.sh` and `pull-log.sh`.
- 0125 (a per-I/O UFS debug printf) is still left out of CI on purpose. 0031 and 0041 are skipped, as before.

## Mesa phase (next)

The S8+ GPU works under Linux. dream2lte-mainline runs panfrost + Mesa, OpenGL ES 3.1. HakiOS shows the path under XNU:

1. **Step 9, kernel service.** Port HakiOS's `hakios.mali.cpp` (845 lines, APSL) as an IOKit service with a user client that speaks panfrost's DRM ioctls as selectors:
   - GET_PARAM, CREATE_BO, MMAP_BO, GET_BO_OFFSET, SUBMIT, WAIT_BO, MADVISE, GEM_CLOSE.
   - Its C half needs: buffer mapping into the step 8 tables (`map_page` above), a job queue on JS0/JS1 with interrupts or polling, and parameters from step 4's registers.
   - HakiOS's surface requests (0x7c–0x7f) need our IOSurface/framebuffer path (`SWEET SURF`) instead of HakiOS's MiniIOSurface.
2. **Mesa for iOS.**
   - HakiOS builds Mesa 25.0.7 with `tools/mesa/panfrost-darwin.patch` and a libdrm stand-in (`hakios-drm`), against an iPhoneOS 16.5 SDK and a Darwin cross clang. Output: `libOSMesa.8.dylib`.
   - On the G71, also apply dream2lte-mainline's `tools/mesa-g71/0001-pan-bi-fix-derivatives-on-Mali-G71.patch`: CLPER reads zero on this G71 r0, so derivatives are broken without it.
   - This machine has neither the iOS SDK nor a Darwin linker setup yet.
3. **Test program.** An OSMesa GLES program in the iOS root (as HakiOS's `gl_osmesa.c`), run from launchd, with the frame copied to the framebuffer.
4. **Compositor.** HakiOS draws iOS through Mesa only partly, with a DRM shim. That comes last.

The kernel side (steps 8–9) can be tested on the phone without Mesa, using a small job submitted through the user client.
