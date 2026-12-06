#!/usr/bin/env python3
"""Apply the Galaxy S8+ (SM-G955F, dream2lte, Exynos 8895) layer on top of
the S8 one (0124, tools/dreamlte/apply-dreamlte.py) and 0126-0128. Output
is exported as xnu/patches/0129-dream2lte-s8plus.patch.

The S8+ runs the same kernel as the S8. The loader (shim/dreamlte) reads
the model from S-Boot's bootargs and adds boot-arg dream2=1; everything
here keys off that at run time, so one kernel serves both phones.

What differs on the S8+, measured on an SM-G955F (2026-12-06) and in
github.com/proshiv85-byte/dream2lte-mainline:
  - touch: STM FTS8 at 0x49 on the same hsi2c_23, rails and gpa1-0
    interrupt as the S8's S6SY761 (0x48). Protocol: mainline stmfts.c and
    dream2lte-mainline's FTS8 changes (patch 0003: reset, wait for
    CONTROLLER_READY, interrupt enable {b6 00 2c 48}, force calibration).
    Coordinates are panel pixels, 1440x2960 (stock DT stm,max_coords).
  - TWRP's ramoops: 32 KiB at 0x92000000 (one 16 KiB dump zone, no console
    zone, 16 KiB pmsg at 0x92004000), not the S8 TWRP's 2 MiB. The kernel's
    console copy goes to that pmsg zone as a ring (its last 16 KiB).
  - battery: 3500 mAh (the S8: 3000).
Also, for both phones: boot-arg twrp_after=N reboots into TWRP after N s.
Every replacement asserts its expected match count.
Usage: apply-dream2lte.py XNU_TREE
"""
import sys
from pathlib import Path

tree = Path(sys.argv[1])


def edit(rel, pairs):
    path = tree / rel
    text = path.read_text()
    for old, new, count in pairs:
        found = text.count(old)
        if found != count:
            raise SystemExit(f'{rel}: expected {count}x {old!r}, found {found}')
        text = text.replace(old, new)
    path.write_text(text)
    print(f'edited {rel}')


# ---- console copy in TWRP's pmsg zone: where depends on the phone ----
edit('pexpert/arm/pe_serial.c', [
    ('#define KLOG_CAP        (A5_KLOG_SIZE - 12)\n',
     '/*\n'
     ' * The S8+ (boot-arg dream2=1, set by the loader) has a smaller TWRP\n'
     ' * ramoops: 16 KiB of pmsg at 0x92004000. The ring keeps its last 16 KiB.\n'
     ' */\n'
     '#define DREAM2_KLOG_PHYS 0x92004000\n'
     '#define DREAM2_KLOG_SIZE 0x4000\n'
     'static uint32_t klog_cap = A5_KLOG_SIZE - 12;\n'
     '#define KLOG_CAP        klog_cap\n', 1),
    ('\tklog_hdr = (volatile uint32_t *)ml_io_map(A5_KLOG_PHYS, A5_KLOG_SIZE);\n',
     '\tuint32_t dream2 = 0;\n'
     '\t(void)PE_parse_boot_argn("dream2", &dream2, sizeof(dream2));\n'
     '\tklog_cap = (dream2 ? DREAM2_KLOG_SIZE : A5_KLOG_SIZE) - 12;\n'
     '\tklog_hdr = (volatile uint32_t *)ml_io_map(dream2 ? DREAM2_KLOG_PHYS : A5_KLOG_PHYS,\n'
     '\t    dream2 ? DREAM2_KLOG_SIZE : A5_KLOG_SIZE);\n', 1),
    # The loader's ring may already have wrapped in 16 KiB: continue at its
    # write offset, whatever it is, as long as the header is consistent.
    ('\tif (klog_hdr[0] == 0x43474244u && klog_hdr[1] == klog_hdr[2] &&\n'
     '\t    klog_hdr[2] < KLOG_CAP - 0x10000) {\n'
     '\t\tklog_start = klog_size = klog_hdr[2];\n',
     '\tif (klog_hdr[0] == 0x43474244u && klog_hdr[1] < KLOG_CAP && klog_hdr[2] <= KLOG_CAP &&\n'
     '\t    (klog_hdr[2] == KLOG_CAP || klog_hdr[1] == klog_hdr[2])) {\n'
     '\t\tklog_start = klog_hdr[1];\n'
     '\t\tklog_size = klog_hdr[2];\n', 1),
])

# ---- touch: FTS8 on the S8+ ----
FTS8 = r'''
/*
 * Galaxy S8+ (SM-G955F): STM FTS8 at 0x49, same bus, rails and interrupt
 * pin as the S8's S6SY761. mainline stmfts.c + dream2lte-mainline 0003.
 * Events are 8 bytes: [0] low nibble the event, high nibble the finger;
 * x = [1] | ([2] & 0xf) << 8, y = [2] >> 4 | [3] << 4, panel pixels.
 */
#define FTS8_ADDR               0x49u
#define FTS8_READ_INFO          0x80u
#define FTS8_READ_ONE_EVENT     0x85u
#define FTS8_MS_MT_SENSE_ON     0x93u
#define FTS8_SYSTEM_RESET       0xa0u
#define FTS8_FULL_FORCE_CAL     0xa2u
#define FTS8_EV_NO_EVENT        0x00u
#define FTS8_EV_ENTER           0x03u
#define FTS8_EV_LEAVE           0x04u
#define FTS8_EV_MOTION          0x05u
#define FTS8_EV_ERROR           0x0fu
#define FTS8_EV_READY           0x10u
#define FTS8_EV_SLEEP_OUT_READY 0x11u
#define FTS8_EV_STATUS          0x16u
#define FTS8_EV_DEBUG           0xdbu

static bool
fts8_cmd(uint8_t cmd)
{
	return s8i2c_xfer(s8ts_i2c, FTS8_ADDR, &cmd, 1, NULL, 0);
}

static bool
fts8_event(uint8_t ev[8])
{
	uint8_t cmd = FTS8_READ_ONE_EVENT;
	return s8i2c_xfer(s8ts_i2c, FTS8_ADDR, &cmd, 1, ev, 8);
}

/* Poll events until one of want/want2 (or ms pass). */
static bool
fts8_wait_event(uint8_t want, uint8_t want2, unsigned ms)
{
	uint8_t ev[8];
	for (unsigned t = 0; t < ms; t += 10) {
		delay(10000);
		if (fts8_event(ev) && (ev[0] == want || ev[0] == want2)) {
			return true;
		}
	}
	return false;
}

/* Panel pixel -> SweetHIDTouch's 1080x1920 grid (see s8ts_report). */
static void
fts8_contact(unsigned tid, bool down, unsigned x, unsigned y)
{
	if (tid >= S8TS_FINGERS) {
		return;
	}
	if (x > 1439) {
		x = 1439;
	}
	if (y > 2959) {
		y = 2959;
	}
	if (s8ts_native) {
		x = x * 1080 / 1440;
		y = y * 1920 / 2960;
	} else {
		int px = (int)x - (1440 - 1125) / 2;
		int py = (int)y - (2960 - 2436) / 2;
		px = px < 0 ? 0 : (px > 1124 ? 1124 : px);
		py = py < 0 ? 0 : (py > 2435 ? 2435 : py);
		x = (unsigned)px * 1080 / 1125;
		y = (unsigned)py * 1920 / 2436;
	}
	if (down) {
		if (!s8ts_down[tid]) {
			printf("S8+ TOUCH: down id=%u x=%u y=%u\n", tid, x, y);
		}
		s8ts_down[tid] = true;
		s8ts_x[tid] = (uint16_t)x;
		s8ts_y[tid] = (uint16_t)y;
		if (tid < 5) {
			sweet_hid_touch((int)tid, 1, (int)x, (int)y);
		}
	} else if (s8ts_down[tid]) {
		s8ts_down[tid] = false;
		if (tid < 5) {
			sweet_hid_touch((int)tid, 0, s8ts_x[tid], s8ts_y[tid]);
		}
	}
}

static void
fts8_thread(void *arg, wait_result_t result)
{
	uint8_t ev[8];
	unsigned errors = 0;
	(void)arg;
	(void)result;
	printf("S8+ TOUCH: worker started\n");
	for (;;) {
		/* INT (gpa1-0) is level low while events are queued. */
		if (a5touch_read(s8ts_alive, S8TS_GPA1_DAT) & 1u) {
			s8ts_wait(8);
			continue;
		}
		if (!fts8_event(ev)) {
			if (++errors <= 8 || !(errors & 255)) {
				printf("S8+ TOUCH: event read failed (%u)\n", errors);
			}
			s8ts_wait(20);
			continue;
		}
		errors = 0;
		switch (ev[0]) {
		case FTS8_EV_NO_EVENT:
			s8ts_wait(4);   /* INT low with an empty stack */
			continue;
		case FTS8_EV_READY:
		case FTS8_EV_SLEEP_OUT_READY:
		case FTS8_EV_STATUS:
		case FTS8_EV_DEBUG:
			continue;
		}
		unsigned tid = ev[0] >> 4;
		unsigned x = ev[1] | ((unsigned)(ev[2] & 0x0f) << 8);
		unsigned y = (ev[2] >> 4) | ((unsigned)ev[3] << 4);
		switch (ev[0] & 0x0f) {
		case FTS8_EV_ENTER:
		case FTS8_EV_MOTION:
			fts8_contact(tid, true, x, y);
			break;
		case FTS8_EV_LEAVE:
			fts8_contact(tid, false, x, y);
			break;
		case FTS8_EV_ERROR:
			printf("S8+ TOUCH: error event %02x %02x %02x %02x %02x %02x\n", ev[1], ev[2], ev[3], ev[4], ev[5], ev[6]);
			break;
		}
	}
}

/* dream2lte-mainline stmfts_power_on() + stmfts8_configure() + open. */
static bool
fts8_start(void)
{
	static const uint8_t int_enable[] = { 0xb6, 0x00, 0x2c, 0x48 };
	uint8_t info[8] = {0}, cmd = FTS8_READ_INFO;
	thread_t thread;
	bool ok = false;

	for (int i = 0; i < 25 && !ok; i++) {   /* it stretches the clock while booting */
		ok = s8i2c_xfer(s8ts_i2c, FTS8_ADDR, &cmd, 1, info, 8);
		if (!ok) {
			delay(20000);
		}
	}
	if (!ok) {
		printf("S8+ TOUCH: no FTS8 at 0x49\n");
		return false;
	}
	printf("S8+ TOUCH: FTS8 info %02x %02x %02x %02x %02x %02x %02x %02x\n", info[0], info[1], info[2], info[3],
	    info[4], info[5], info[6], info[7]);
	if (!fts8_cmd(FTS8_SYSTEM_RESET) || !fts8_wait_event(FTS8_EV_READY, FTS8_EV_READY, 500)) {
		printf("S8+ TOUCH: no CONTROLLER_READY after the reset\n");
		return false;
	}
	if (!s8i2c_xfer(s8ts_i2c, FTS8_ADDR, int_enable, sizeof(int_enable), NULL, 0)) {
		printf("S8+ TOUCH: interrupt enable failed\n");
		return false;
	}
	if (!fts8_cmd(FTS8_FULL_FORCE_CAL) || !fts8_wait_event(FTS8_EV_STATUS, FTS8_EV_READY, 1000)) {
		printf("S8+ TOUCH: force calibration not confirmed (going on)\n");
	}
	if (!fts8_cmd(FTS8_MS_MT_SENSE_ON)) {
		printf("S8+ TOUCH: sense on failed\n");
		return false;
	}
	if (kernel_thread_start(fts8_thread, NULL, &thread) == KERN_SUCCESS) {
		thread_deallocate(thread);
	} else {
		printf("S8+ TOUCH: thread start failed\n");
	}
	return true;
}
'''

# ---- test loop: back to TWRP after twrp_after= seconds ----
TWRP = r'''
/*
 * Boot-arg twrp_after=N: N seconds after this point the phone reboots into
 * TWRP, so test boots end where their logs can be read, with no buttons.
 * S-Boot reads the reboot reason from PMU INFORM3 (0x1648080c; recovery
 * 0x12345674) and the reset is PMU SWRESET (0x16480400 bit 0), as in
 * dream2lte-mainline's reboot-mode and syscon-reboot nodes. The on-disk log
 * (sweet_ufs.c) is flushed every ufslogsecs (10 s): 12 s are left for it.
 */
#define S8_PMU_PA               0x16480000u
#define S8_PMU_INFORM3          0x080cu
#define S8_PMU_SWRESET          0x0400u
#define S8_REBOOT_RECOVERY      0x12345674u

static uint32_t s8twrp_secs;
static vm_offset_t s8twrp_pmu;          /* mapped ahead when twrp_next=1: no mapping in a panic */

/*
 * Called at the end of a panic (osfmk/kern/debug.c): with twrp_next=1 the
 * phone resets into TWRP instead of waiting forever, the panic kept in pmsg.
 */
void sweet_panic_twrp(void);
extern void sweet_klog_line(const char *s);     /* pexpert/arm/pe_serial.c: straight into pmsg */

/*
 * The panicking thread's frames, by their frame pointers, into pmsg: the
 * console's panic text has no backtrace here (boot s8p-t9). Symbolize with
 * the kernel's symbols (the kernel is not slid on DREAMLTE).
 */
static void
s8twrp_backtrace(void)
{
	uintptr_t *fp = (uintptr_t *)__builtin_frame_address(0);
	char line[64];

	sweet_klog_line("S8 PANIC backtrace (lr by frame):\n");
	for (int i = 0; i < 32; i++) {
		if (fp == NULL || ((uintptr_t)fp & 0xf) != 0 || (uintptr_t)fp < VM_MIN_KERNEL_ADDRESS ||
		    (uintptr_t)fp > VM_MAX_KERNEL_ADDRESS - 16) {
			break;
		}
		snprintf(line, sizeof(line), "S8 PANIC  %2d lr %#lx\n", i, fp[1]);
		sweet_klog_line(line);
		fp = (uintptr_t *)fp[0];
	}
}

void
sweet_panic_twrp(void)
{
	s8twrp_backtrace();
	if (s8twrp_pmu == 0) {
		return;
	}
	*(volatile uint32_t *)(s8twrp_pmu + S8_PMU_INFORM3) = S8_REBOOT_RECOVERY;
	__builtin_arm_dsb(0xf);
	*(volatile uint32_t *)(s8twrp_pmu + S8_PMU_SWRESET) = 1;
	__builtin_arm_dsb(0xf);
	for (;;) {
		__builtin_arm_wfe();
	}
}

static void
s8twrp_thread(void *arg, wait_result_t result)
{
	(void)arg;
	(void)result;
	delay_for_interval(s8twrp_secs, NSEC_PER_SEC);
	printf("S8 TWRP: %u s are over: rebooting into TWRP in 12 s\n", s8twrp_secs);
	delay_for_interval(12, NSEC_PER_SEC);
	vm_offset_t pmu = ml_io_map(S8_PMU_PA, 0x1000);
	if (pmu) {
		*(volatile uint32_t *)(pmu + S8_PMU_INFORM3) = S8_REBOOT_RECOVERY;
		__builtin_arm_dsb(0xf);
		*(volatile uint32_t *)(pmu + S8_PMU_SWRESET) = 1;
		__builtin_arm_dsb(0xf);
	}
	for (;;) {
		delay_for_interval(1, NSEC_PER_SEC);
	}
}

/*
 * With twrp_next=1 the PMU is mapped as soon as the kernel can map I/O, so a
 * panic before IOKit (boot s8p-t9) also resets into TWRP.
 */
static void
s8twrp_early(void)
{
	uint32_t next = 0;
	if (PE_parse_boot_argn("twrp_next", &next, sizeof(next)) && next && s8twrp_pmu == 0) {
		s8twrp_pmu = ml_io_map(S8_PMU_PA, 0x1000);
	}
}
STARTUP(OSLOG, STARTUP_RANK_FIRST, s8twrp_early);

static void
s8twrp_start(void)
{
	thread_t thread;
	uint32_t next = 0;
	if (PE_parse_boot_argn("twrp_next", &next, sizeof(next)) && next) {
		if (s8twrp_pmu == 0) {
			s8twrp_pmu = ml_io_map(S8_PMU_PA, 0x1000);
		}
		printf("S8 TWRP: a panic resets into TWRP (twrp_next)\n");
	}
	if (!PE_parse_boot_argn("twrp_after", &s8twrp_secs, sizeof(s8twrp_secs)) || s8twrp_secs == 0) {
		return;
	}
	printf("S8 TWRP: back to TWRP in %u s (twrp_after)\n", s8twrp_secs);
	if (kernel_thread_start(s8twrp_thread, NULL, &thread) == KERN_SUCCESS) {
		thread_deallocate(thread);
	}
}
'''

edit('bsd/dev/a5xelte_touch.c', [
    ('#include <pexpert/arm64/board_config.h>\n',
     '#include <pexpert/arm64/board_config.h>\n'
     '#include <kern/startup.h>\n'
     '#include <mach/vm_param.h>\n', 1),
    ('static void\ndreamlte_touch_start(void)\n{\n',
     FTS8.lstrip('\n') + TWRP + '\nstatic void\ndreamlte_touch_start(void)\n{\n', 1),
    ('\t(void)PE_parse_boot_argn("s8touch", &enabled, sizeof(enabled));\n',
     '\ts8twrp_start();\n'
     '\t(void)PE_parse_boot_argn("s8touch", &enabled, sizeof(enabled));\n', 1),
    ('\ts8i2c_reset(s8ts_i2c);\n'
     '\tif (!s8ts_cmd_read(0x55, b, 1) || b[0] != 0x20) {     /* BOOT_STATUS */\n',
     '\ts8i2c_reset(s8ts_i2c);\n'
     '\tuint32_t dream2 = 0;\n'
     '\t(void)PE_parse_boot_argn("dream2", &dream2, sizeof(dream2));\n'
     '\tif (dream2) {                                          /* S8+: FTS8 */\n'
     '\t\t(void)fts8_start();\n'
     '\t\treturn;\n'
     '\t}\n'
     '\tif (!s8ts_cmd_read(0x55, b, 1) || b[0] != 0x20) {     /* BOOT_STATUS */\n', 1),
])

# ---- RAM: the compressor's kernel VA as on iOS, so the whole 2 GiB bank fits ----
# The kernel is built with the macOS VM policy, which reserves 16 x RAM of
# kernel VA for the compressor pool: 32 GiB at 2 GiB of RAM, which with the
# 24 GiB zone map did not fit (S8 boot 1: kmem_range_init, claim
# "compressor"). iOS sizes the pool at RAM.
edit('osfmk/vm/vm_compressor.c', [
    ('#include <vm/vm_compressor.h>\n',
     '#include <vm/vm_compressor.h>\n'
     '#if defined(__arm64__)\n'
     '#include <pexpert/arm64/board_config.h>   /* DREAMLTE */\n'
     '#endif\n', 1),
    ('#if XNU_TARGET_OS_OSX\n'
     '\n'
     '\tif (vm_compression_limit == 0) {\n'
     '\t\tif (max_mem <= (4ULL * 1024ULL * 1024ULL * 1024ULL)) {\n',
     '#if XNU_TARGET_OS_OSX && !defined(DREAMLTE)\n'
     '\n'
     '\tif (vm_compression_limit == 0) {\n'
     '\t\tif (max_mem <= (4ULL * 1024ULL * 1024ULL * 1024ULL)) {\n', 1),
])

# ---- the commpage's text at a whole software page ----
# On this kernel a software page is 16 KiB over 4 KiB hardware pages
# (PAGE_RATIO 4), and pmap_enter writes 4 PTEs from a 32-byte-aligned PTE.
# The commpage text's random leaf index (0-511) was 16K-aligned 1 time in 4:
# write_pte_fast panicked "PTE write is unaligned" in pmap_create_commpages
# (boots s8p-t9/t10, 2 GiB: indices 193 and 189). 512 MiB boots drew a
# lucky number. A no-op where PAGE_RATIO is 1.
edit('osfmk/arm/pmap/pmap.c', [
    ('\t\tint text_leaf_index = random() % num_ptes;\n',
     '\t\tint text_leaf_index = (random() % num_ptes) & ~(PAGE_RATIO - 1);\n', 1),
])

# ---- a panic with twrp_next=1 resets into TWRP (sweet_panic_twrp above) ----
edit('osfmk/kern/debug.c', [
    ('#include <pexpert/device_tree.h>\n',
     '#include <pexpert/device_tree.h>\n'
     '#if defined(__arm64__)\n'
     '#include <pexpert/arm64/board_config.h>\n'
     '#endif\n', 1),
    ('\tif (debug_boot_arg & DB_REBOOT_ALWAYS) {\n'
     '\t\tkdp_machine_reboot_type(kPEPanicRestartCPU, debugger_panic_options);\n'
     '\t}\n',
     '#if defined(DREAMLTE)\n'
     '\tif (debugger_current_op == DBOP_PANIC) {\n'
     '\t\textern void sweet_panic_twrp(void);\n'
     '\t\tsweet_panic_twrp();            /* bsd/dev/a5xelte_touch.c: only with twrp_next=1 */\n'
     '\t}\n'
     '#endif\n'
     '\tif (debug_boot_arg & DB_REBOOT_ALWAYS) {\n'
     '\t\tkdp_machine_reboot_type(kPEPanicRestartCPU, debugger_panic_options);\n'
     '\t}\n', 1),
])

# ---- battery: 3500 mAh on the S8+ ----
edit('iokit/Kernel/arm/SweetBattery.cpp', [
    ('#define SWEET_BAT_MAH 3000u\n',
     '/* S8 3000 mAh; S8+ (boot-arg dream2=1) 3500 mAh. */\n'
     'static inline unsigned\n'
     'sweet_bat_mah(void)\n'
     '{\n'
     '\tuint32_t dream2 = 0;\n'
     '\t(void)PE_parse_boot_argn("dream2", &dream2, sizeof(dream2));\n'
     '\treturn dream2 ? 3500u : 3000u;\n'
     '}\n'
     '#define SWEET_BAT_MAH sweet_bat_mah()\n', 1),
])
