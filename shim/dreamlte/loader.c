/* SPDX-License-Identifier: GPL-2.0-only
 * Galaxy S8 / S8+ (SM-G950F dreamlte, SM-G955F dream2lte, Exynos 8895) XNU
 * loader. One image for both: the board is read from S-Boot's
 * /chosen/bootargs (androidboot.em.model=SM-G955F is the S8+), and XNU is
 * told with boot-arg dream2=1.
 *
 * S-Boot hands us the BOOT ramdisk as /chosen/linux,initrd-{start,end}; it
 * holds a tools/mkpayload.py "SWEETXNU" v1 container (Mach-O segments, ADT,
 * boot-args). We copy it into the kernel-managed RAM window the ADT names
 * (the 2 GiB bank at 0x880000000, free of firmware carve-outs), build
 * boot_args and jump to XNU's physical entry with the MMU off, as
 * shim/a5xelte/xnu_boot.c does on the Galaxy A5.
 *
 * Every step is drawn on the S-Boot framebuffer and appended to TWRP's
 * ramoops console zone, so after a forced reboot into TWRP the log is in
 * /sys/fs/pstore/console-ramoops-0 (tools/dreamlte-log-pull.ps1).
 *
 * The S8+'s TWRP has a much smaller ramoops (measured 2026-12-06:
 * mem_address 0x92000000, mem_size 32 KiB, record_size 16 KiB, console_size
 * 0, pmsg_size 16 KiB, so one 16 KiB dump zone, then the pmsg zone at
 * 0x92004000). There the pmsg copy goes to that zone instead, as a ring:
 * TWRP shows its last 16 KiB as /sys/fs/pstore/pmsg-ramoops-0.
 */
#include <stdint.h>
#include "../fdt.h"
#include "../font.h"
#include "ufs_probe.h"
#include "smp_probe.h"
#include "touch_probe.h"
#include "pmic.h"
#include "display_probe.h"

#define UFS_PROBE_DMA		0x8f0000000UL	/* high bank, outside XNU's window */

/* ---- board facts (s8-probe v2-v7, live DT, /proc/iomem) ---- */
#define FB_BASE			0xcc000000UL	/* s3cfb.bootloaderfb */
#define FB_W			1440
#define FB_H			2960
#define FB_STRIDE		(FB_W * 4)
#define DECON_TRIG		0x12860070UL	/* DECON_F HW_SW_TRIG_CONTROL */
#define DECON_TRIG_UNMASK	0x1281U		/* uniLoader dreamlte */
#define RAMOOPS_CONSOLE		0x92080000UL	/* TWRP ramoops console zone */
#define RAMOOPS_CONSOLE_SIZE	0x80000UL
#define PRZ_SIG			0x43474244U	/* "DBGC" */
#define XNU_MARKER_PHYS		0x920ff000UL	/* A5_ENTRY_MARKER_PHYS in 0124 */
#define LOW_RAM_BASE		0x80000000UL	/* initrd must be in the low bank */
#define LOW_RAM_END		0xbc800000UL
#define XNU_RAM_BASE		0x880000000UL	/* 2 GiB high bank */
#define XNU_RAM_END		0x900000000UL
#define PAGE_SIZE		4096UL
#define BOOT_LINE_LENGTH	608

/* ---- persistent log ----
 * The same text goes to two ramoops zones with separate headers: the
 * console zone (/sys/fs/pstore/console-ramoops-0) and the pmsg zone
 * (pmsg-ramoops-0). A forced reboot flips a few RAM bits; when one flips a
 * zone header, TWRP drops that zone ("found existing invalid buffer", seen on
 * the first XNU boot), the other copy usually survives. */
struct prz {
	uint32_t sig, start, size;
	uint8_t data[];
};
#define RAMOOPS_PMSG		0x92180000UL	/* after dump, console, ftrace */
/* S-Boot's reboot reason (dream2lte-mainline's reboot-mode node): PMU INFORM3. */
#define PMU_INFORM3		0x1648080cUL
#define REBOOT_RECOVERY		0x12345674U
#define DREAM2_PMSG		0x92004000UL	/* S8+ TWRP: after one 16 KiB dump zone */
#define DREAM2_PMSG_SIZE	0x4000UL
static volatile struct prz *const prz = (volatile struct prz *)RAMOOPS_CONSOLE;
static volatile struct prz *prz2;
static uint32_t prz2_cap;	/* data bytes of the pmsg zone */
#define PRZ_DATA_MAX	(RAMOOPS_CONSOLE_SIZE - 12)
static uint32_t log_len, log2_len;
static int dream2;		/* SM-G955F */

static void prz_put(volatile struct prz *z, uint32_t *len, char c)
{
	if (*len >= PRZ_DATA_MAX)
		return;
	z->data[(*len)++] = (uint8_t)c;
	z->start = *len;
	z->size = *len;
}

/* persistent_ram ring: start = next write offset, size = bytes held. */
static void prz_ring(volatile struct prz *z, uint32_t cap, uint32_t *total, char c)
{
	if (!z || !cap)
		return;
	uint32_t at = *total % cap;
	z->data[at] = (uint8_t)c;
	(*total)++;
	z->start = (at + 1) % cap;
	z->size = *total < cap ? *total : cap;
}

/* console zone only: used for the XNU marker padding */
static void log_ch1(char c)
{
	prz_put(prz, &log_len, c);
}

static void log_ch(char c)
{
	prz_put(prz, &log_len, c);
	prz_ring(prz2, prz2_cap, &log2_len, c);
}

/* ---- screen console ---- */
static volatile uint32_t *const fb = (volatile uint32_t *)FB_BASE;
#define SCALE	3
#define CELL_W	(8 * SCALE)
#define CELL_H	(16 * SCALE + 6)
#define COLS	((FB_W - 48) / CELL_W)
#define ROWS	((FB_H - 160) / CELL_H)
static int row, col;
static uint32_t fg = 0xffffffffU;

static void fill(int x0, int y0, int w, int h, uint32_t c)
{
	for (int y = y0; y < y0 + h && y < FB_H; y++)
		for (int x = x0; x < x0 + w && x < FB_W; x++)
			fb[y * (FB_STRIDE / 4) + x] = c;
}

static void scr_ch(char c)
{
	if (c == '\n' || col >= COLS) {
		col = 0;
		row = (row + 1) % ROWS;
		fill(0, 120 + row * CELL_H, FB_W, CELL_H, 0xff000000U);
		if (c == '\n')
			return;
	}
	if (c < 0x20 || c > 0x7e)
		c = '?';
	const unsigned char *g = font8x16[c - 0x20];
	int x0 = 24 + col * CELL_W, y0 = 120 + row * CELL_H;
	for (int gy = 0; gy < 16; gy++)
		for (int gx = 0; gx < 8; gx++)
			fill(x0 + gx * SCALE, y0 + gy * SCALE, SCALE, SCALE,
			     (g[gy] & (0x80 >> gx)) ? fg : 0xff000000U);
	col++;
}

static void out(const char *s)
{
	while (*s) {
		log_ch(*s);
		scr_ch(*s++);
	}
}

static void hex(uint64_t v)
{
	static const char digits[] = "0123456789abcdef";
	char b[19] = "0x";
	int n = 2, started = 0;
	for (int i = 60; i >= 0; i -= 4) {
		int d = (v >> i) & 0xf;
		if (d || started || i == 0) {
			b[n++] = digits[d];
			started = 1;
		}
	}
	b[n] = 0;
	out(b);
}

static void kv(const char *k, uint64_t v)
{
	out(k);
	out("=");
	hex(v);
	out(" ");
}

/* ---- payload (tools/mkpayload.py v1) ---- */
struct payload_seg {
	uint64_t vmaddr, vmsize, file_off, file_size;
};
struct payload {
	char magic[8];
	uint32_t version, nsegs;
	uint64_t virt_base, entry_va, adt_off, adt_size, kernel_end;
	uint64_t phys_base, mem_size;
	char cmdline[BOOT_LINE_LENGTH];
	struct payload_seg segs[];
};
struct boot_video {
	uint64_t v_baseAddr, v_display, v_rowBytes, v_width, v_height, v_depth;
};
struct boot_args {
	uint16_t Revision, Version;
	uint64_t virtBase, physBase, memSize, topOfKernelData;
	struct boot_video Video;
	uint32_t machineType;
	uint64_t deviceTreeP;
	uint32_t deviceTreeLength;
	char CommandLine[BOOT_LINE_LENGTH];
	uint64_t bootFlags, memSizeActual;
};
_Static_assert(__builtin_offsetof(struct payload, segs) == 0x2a8, "payload layout");
_Static_assert(__builtin_offsetof(struct boot_args, CommandLine) == 108, "boot_args layout");
_Static_assert(sizeof(struct boot_args) == 736, "boot_args size");

uint64_t dl_boot_args;	/* read by start.S */

/* MMU off: everything is Device memory, keep accesses naturally aligned. */
static void copy(uintptr_t dst, uintptr_t src, uint64_t n)
{
	if (!((dst | src) & 7)) {
		for (; n >= 8; n -= 8, dst += 8, src += 8)
			*(volatile uint64_t *)dst = *(volatile uint64_t *)src;
	}
	for (; n; n--, dst++, src++)
		*(volatile uint8_t *)dst = *(volatile uint8_t *)src;
}

static void zero(uintptr_t dst, uint64_t n)
{
	for (; n && (dst & 7); n--, dst++)
		*(volatile uint8_t *)dst = 0;
	for (; n >= 8; n -= 8, dst += 8)
		*(volatile uint64_t *)dst = 0;
	for (; n; n--, dst++)
		*(volatile uint8_t *)dst = 0;
}

static void clean(uintptr_t start, uintptr_t end)
{
	uint64_t ctr;
	__asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
	uintptr_t line = 4UL << ((ctr >> 16) & 0xf);
	for (uintptr_t p = start & ~(line - 1); p < end; p += line)
		__asm__ volatile("dc civac, %0" : : "r"(p) : "memory");
	__asm__ volatile("dsb sy" ::: "memory");
}

static int magic_ok(const volatile char *m)
{
	const char *want = "SWEETXNU";
	for (int i = 0; i < 8; i++)
		if (m[i] != want[i])
			return 0;
	return 1;
}

static uint64_t fail(const char *why)
{
	fg = 0xffff4040U;
	out("FAIL: ");
	out(why);
	out("\nHold POWER+VOL DOWN, then POWER+BIXBY+VOL UP -> TWRP\n");
	return 0;
}

/* Leave an 8-byte hole at XNU_MARKER_PHYS inside the pstore text. XNU's
 * start_first_cpu stores "XNUELTE1" there (0124 A5_ENTRY_MARKER_PHYS). */
static void reserve_marker(void)
{
	uint32_t at = (uint32_t)(XNU_MARKER_PHYS - (RAMOOPS_CONSOLE + 12));
	const char *tag = "\nXNU entry marker: [";
	uint32_t tag_len = 0;
	while (tag[tag_len])
		tag_len++;
	while (log_len < at - tag_len)
		log_ch1(log_len % 128 == 127 ? '\n' : ' ');
	for (uint32_t i = 0; i < tag_len; i++)
		log_ch1(tag[i]);
	for (int i = 0; i < 8; i++)
		log_ch1('-');
	log_ch1(']');
	log_ch1('\n');
}

/* Days since 1970-01-01 of a proleptic Gregorian date (Howard Hinnant). */
static int64_t days_from_civil(int64_t y, unsigned m, unsigned d)
{
	y -= m <= 2;
	int64_t era = (y >= 0 ? y : y - 399) / 400;
	unsigned yoe = (unsigned)(y - era * 400);
	unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
	unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
	return era * 146097 + (int64_t)doe - 719468;
}

/* Append " key=value" to XNU's boot-args, if it fits. */
static void append_arg(volatile struct boot_args *ba, const char *arg)
{
	int at = 0, n = 0;
	while (at < BOOT_LINE_LENGTH && ba->CommandLine[at])
		at++;
	while (arg[n])
		n++;
	if (at + n >= BOOT_LINE_LENGTH)
		return;
	for (int i = 0; i < n; i++)
		ba->CommandLine[at++] = arg[i];
	ba->CommandLine[at] = 0;
}

/* Is the S8+ (SM-G955F) the board? S-Boot's bootargs name the model. */
static int find_text(uintptr_t at, uint32_t len, const char *what)
{
	uint32_t n = 0;
	while (what[n])
		n++;
	for (uint32_t i = 0; i + n <= len; i++) {
		uint32_t j = 0;
		while (j < n && *(volatile const char *)(at + i + j) == what[j])
			j++;
		if (j == n)
			return 1;
	}
	return 0;
}

static int board_is_dream2(uintptr_t dtb)
{
	uintptr_t args;
	uint32_t len;
	if (!fdt_chosen_prop(dtb, "bootargs", &args, &len) || len > 0x2000)
		return 0;
	return find_text(args, len, "SM-G955") || find_text(args, len, "dream2lte");
}

/* XNU's platform expert has no clock on the S8 (iOS showed 1969). Pass the
 * PMIC RTC as "s8rtc=" = UTC seconds at system-counter zero; the kernel
 * adds the counter (patch 0124, PEGetUTCTimeOfDay). RTC bytes from 0x04:
 * msec, sec, min, hour, weekday mask, day, month, year-2000 (boot 26). */
static void rtc_bootarg(volatile struct boot_args *ba, uint64_t raw)
{
	unsigned sec = (raw >> 8) & 0x7f, min = (raw >> 16) & 0x7f;
	unsigned hour = (raw >> 24) & 0x1f, day = (raw >> 40) & 0x1f;
	unsigned mon = (raw >> 48) & 0x0f, year = 2000 + ((raw >> 56) & 0x7f);
	if (sec > 59 || min > 59 || hour > 23 || !day || !mon || mon > 12 || year < 2024)
		return;
	int64_t t = days_from_civil(year, mon, day) * 86400 + hour * 3600 + min * 60 + sec;
	uint64_t cnt;
	__asm__ volatile("isb; mrs %0, cntpct_el0" : "=r"(cnt));
	t -= (int64_t)(cnt / 26000000);
	kv("rtc unix", (uint64_t)t);
	out("\n");
	char num[24];
	int n = 0;
	do {
		num[n++] = (char)('0' + t % 10);
		t /= 10;
	} while (t && n < 20);
	char arg[32] = " s8rtc=";
	int at = 7;
	while (n)
		arg[at++] = num[--n];
	arg[at] = 0;
	append_arg(ba, arg);
}

/*
 * The low banks' free RAM, for XNU (boot-arg lowram=1; osfmk/arm64/arm_vm_init.c
 * reads it): the root's memory@* ranges below the 0x880000000 bank, less
 * /reserved-memory, /memreserve/ and what S-Boot's command line and this
 * loader use (LOWRAM_KEEP), each range cut to whole 2 MiB blocks (the
 * physical aperture maps them with 2 MiB blocks). A table at boot_args + 0x800:
 * "LOWRAM01", u32 count, u32 0, then count x {u64 base, u64 size}.
 */
#define LOWRAM_MAX	6
#define LOWRAM_ALIGN	0x200000UL
#define LOWRAM_MIN	0x400000UL
struct lowram_table {
	char magic[8];
	uint32_t count, zero;
	struct fdt_range r[LOWRAM_MAX];
};
static const struct fdt_range LOWRAM_KEEP[] = {
	{ 0x80000000UL, 0x02000000UL },	/* kaslr_region, dram_test, S-Boot's and this loader's own */
	{ 0x89000000UL, 0x02000000UL },	/* the payload (initrd) and the DTB: read before XNU runs, kept anyway */
	{ 0x8f000000UL, 0x00200000UL },	/* the secondary CPUs' CPU_ON trampoline (patch 0124, sweet CPU start) */
	{ 0x90000000UL, 0x06000000UL },	/* ess_setup 0x91200000, ramoops/pmsg 0x92000000, sec_* logs to 0x92398000 */
	{ 0xcc000000UL, 0x02000000UL },	/* s3cfb.bootloaderfb: the framebuffer XNU draws into */
};

static void lowram_cut(struct fdt_range *f, int *nf, uint64_t cb, uint64_t ce)
{
	for (int i = 0; i < *nf; i++) {
		uint64_t b = f[i].base, e = b + f[i].size;
		if (ce <= b || cb >= e)
			continue;
		if (cb > b && ce < e) {		/* split */
			if (*nf < 32) {
				f[*nf].base = ce;
				f[*nf].size = e - ce;
				(*nf)++;
			}
			f[i].size = cb - b;
		} else if (cb <= b && ce >= e) {
			f[i].size = 0;
		} else if (cb <= b) {
			f[i].base = ce;
			f[i].size = e - ce;
		} else {
			f[i].size = cb - b;
		}
	}
}

static void lowram_table(uintptr_t dtb, uintptr_t at)
{
	struct fdt_range mem[8], rsv[32], f[32];
	int nmem, nrsv, nf = 0;
	volatile struct lowram_table *tb = (volatile struct lowram_table *)at;
	uint64_t total = 0;

	if (!fdt_mem_regions(dtb, mem, 8, &nmem, rsv, 32, &nrsv)) {
		out("lowram: no FDT\n");
		return;
	}
	for (int i = 0; i < nmem; i++)
		if (mem[i].base < XNU_RAM_BASE && nf < 32) {
			f[nf] = mem[i];
			if (f[nf].base + f[nf].size > XNU_RAM_BASE)
				f[nf].size = XNU_RAM_BASE - f[nf].base;
			nf++;
		}
	for (int i = 0; i < nrsv; i++)
		lowram_cut(f, &nf, rsv[i].base, rsv[i].base + rsv[i].size);
	for (unsigned i = 0; i < sizeof(LOWRAM_KEEP) / sizeof(LOWRAM_KEEP[0]); i++)
		lowram_cut(f, &nf, LOWRAM_KEEP[i].base, LOWRAM_KEEP[i].base + LOWRAM_KEEP[i].size);

	uint32_t n = 0;
	for (;;) {	/* the largest first, LOWRAM_MAX of them */
		int best = -1;
		uint64_t bs = 0;
		for (int i = 0; i < nf; i++) {
			uint64_t b = (f[i].base + LOWRAM_ALIGN - 1) & ~(LOWRAM_ALIGN - 1);
			uint64_t e = (f[i].base + f[i].size) & ~(LOWRAM_ALIGN - 1);
			if (f[i].size && e > b && e - b > bs) {
				bs = e - b;
				best = i;
			}
		}
		if (best < 0 || bs < LOWRAM_MIN || n == LOWRAM_MAX)
			break;
		uint64_t b = (f[best].base + LOWRAM_ALIGN - 1) & ~(LOWRAM_ALIGN - 1);
		tb->r[n].base = b;
		tb->r[n].size = bs;
		total += bs;
		n++;
		f[best].size = 0;
	}
	tb->count = n;
	tb->zero = 0;
	for (int i = 0; i < 8; i++)
		tb->magic[i] = "LOWRAM01"[i];
	kv("lowram ranges", n);
	kv("bytes", total);
	out("\n");
	for (uint32_t i = 0; i < n; i++) {
		kv("  at", tb->r[i].base);
		kv("size", tb->r[i].size);
		out("\n");
	}
}

uint64_t dl_main(uintptr_t dtb, uint64_t el, uint64_t sctlr)
{
	*(volatile uint32_t *)DECON_TRIG = DECON_TRIG_UNMASK;
	dream2 = el == 1 && board_is_dream2(dtb);
	prz2 = (volatile struct prz *)(dream2 ? DREAM2_PMSG : RAMOOPS_PMSG);
	prz2_cap = (uint32_t)(dream2 ? DREAM2_PMSG_SIZE : RAMOOPS_CONSOLE_SIZE) - 12;
	prz->sig = PRZ_SIG;
	prz->start = prz->size = 0;
	prz2->sig = PRZ_SIG;
	prz2->start = prz2->size = 0;
	fill(0, 0, FB_W, FB_H, 0xff000000U);
	fg = 0xffffff00U;
	out("S8LOADER BEGIN  (ios-s8 dreamlte/dream2lte XNU loader)\n");
	out(dream2 ? "board: Galaxy S8+ (SM-G955F, dream2lte)\n" :
		     "board: Galaxy S8 (SM-G950F, dreamlte)\n");
	fg = 0xffffffffU;
	kv("EL", el);
	kv("SCTLR", sctlr);
	kv("DTB", dtb);
	out("\n");
	if (el != 1)
		return fail("not entered at EL1");

	uint64_t rd_start, rd_end;
	if (!fdt_chosen_u64(dtb, "linux,initrd-start", &rd_start) ||
	    !fdt_chosen_u64(dtb, "linux,initrd-end", &rd_end))
		return fail("no initrd in /chosen");
	kv("initrd", rd_start);
	kv("end", rd_end);
	out("\n");
	if (rd_start < LOW_RAM_BASE || rd_end > LOW_RAM_END || rd_end <= rd_start)
		return fail("initrd outside low RAM");

	const volatile struct payload *p = (const volatile struct payload *)rd_start;
	uint64_t length = rd_end - rd_start;
	if (length < sizeof(struct payload) || !magic_ok(p->magic) || p->version != 1)
		return fail("initrd is not a SWEETXNU v1 payload");
	uint64_t nsegs = p->nsegs;
	kv("segs", nsegs);
	kv("virt", p->virt_base);
	kv("entry", p->entry_va);
	out("\n");
	kv("phys", p->phys_base);
	kv("mem", p->mem_size);
	kv("adt", p->adt_size);
	out("\n");
	if (!nsegs || nsegs > 32 ||
	    __builtin_offsetof(struct payload, segs) + nsegs * sizeof(struct payload_seg) > length ||
	    p->adt_off > length || p->adt_size > length - p->adt_off)
		return fail("bad payload header");
	if (p->phys_base < XNU_RAM_BASE || p->phys_base >= XNU_RAM_END || !p->mem_size ||
	    p->mem_size > XNU_RAM_END - p->phys_base ||
	    p->entry_va < p->virt_base || p->kernel_end < p->virt_base)
		return fail("payload RAM outside the 0x880000000 bank");
	uintptr_t mem_end = p->phys_base + p->mem_size;
	uintptr_t kernel_end = p->phys_base + (p->kernel_end - p->virt_base);
	if (kernel_end >= mem_end)
		return fail("kernel larger than RAM window");

	/* iBoot hands XNU zeroed RAM; S-Boot leaves the previous OS's data
	 * (TWRP's Linux after `adb reboot`, partly decayed after a forced
	 * reboot). XNU 6 hung right after its version line, in
	 * vm_mem_bootstrap, depending on how the phone was rebooted. */
	/* The first 512 MiB (where the kernel and its bootstrap allocations
	 * are): with the MMU off these stores are uncached, so all 2 GiB
	 * would cost many seconds. XNU zero-fills the pages it hands out. */
	out("zeroing XNU RAM...\n");
	zero(p->phys_base, p->mem_size < 0x20000000UL ? p->mem_size : 0x20000000UL);
	out("zeroed\n");

	for (uint64_t i = 0; i < nsegs; i++) {
		const volatile struct payload_seg *s = &p->segs[i];
		if (s->vmaddr < p->virt_base || s->file_size > s->vmsize ||
		    s->file_off > length || s->file_size > length - s->file_off ||
		    s->vmsize > p->mem_size || s->vmaddr - p->virt_base > p->mem_size - s->vmsize)
			return fail("bad segment");
		uintptr_t dst = p->phys_base + (s->vmaddr - p->virt_base);
		copy(dst, rd_start + s->file_off, s->file_size);
		zero(dst + s->file_size, s->vmsize - s->file_size);
		clean(dst, dst + s->vmsize);
		out("seg ");
		hex(i);
		out(" -> ");
		hex(dst);
		out(" ");
		hex(s->vmsize);
		out("\n");
	}

	uintptr_t adt_pa = kernel_end;
	uintptr_t ba_pa = (adt_pa + p->adt_size + PAGE_SIZE - 1) & ~(PAGE_SIZE - 1);
	if (ba_pa + PAGE_SIZE > mem_end)
		return fail("no room for ADT/boot_args");
	copy(adt_pa, rd_start + p->adt_off, p->adt_size);
	zero(ba_pa, PAGE_SIZE);
	volatile struct boot_args *ba = (volatile struct boot_args *)ba_pa;
	ba->Revision = 2;
	ba->Version = 2;
	ba->virtBase = p->virt_base;
	ba->physBase = p->phys_base;
	ba->memSize = p->mem_size;
	ba->topOfKernelData = ba_pa + PAGE_SIZE;
	ba->deviceTreeP = p->virt_base + (adt_pa - p->phys_base);
	ba->deviceTreeLength = (uint32_t)p->adt_size;
	for (int i = 0; i < BOOT_LINE_LENGTH; i++)
		ba->CommandLine[i] = p->cmdline[i];
	ba->memSizeActual = p->mem_size;
	_Static_assert(sizeof(struct boot_args) <= 0x800 && 0x800 + sizeof(struct lowram_table) <= PAGE_SIZE, "lowram table");
	lowram_table(dtb, ba_pa + 0x800);
	clean(adt_pa, ba_pa + PAGE_SIZE);

	uintptr_t entry_pa = p->phys_base + (p->entry_va - p->virt_base);
	if (entry_pa >= kernel_end)
		return fail("entry outside kernel");
	dl_boot_args = ba_pa;
	kv("adt_pa", adt_pa);
	kv("boot_args", ba_pa);
	out("\n");
	kv("entry_pa", entry_pa);
	out("\ncmdline: ");
	for (int i = 0; i < BOOT_LINE_LENGTH && p->cmdline[i]; i++) {
		char c[2] = { p->cmdline[i], 0 };
		out(c);
	}
	out("\n");
	/* twrp_next=1: the next warm reset (a forced one after a hang too, or
	 * the kernel's twrp_after=) starts TWRP instead of this BOOT. */
	if (find_text((uintptr_t)p->cmdline, BOOT_LINE_LENGTH, "twrp_next=1")) {
		*(volatile uint32_t *)PMU_INFORM3 = REBOOT_RECOVERY;
		kv("INFORM3 (next reset -> TWRP)", *(volatile uint32_t *)PMU_INFORM3);
		out("\n");
	}
	ufs_probe(kv, out, UFS_PROBE_DMA);
	rtc_bootarg(ba, pmic_init(kv, out));
	if (dream2)
		append_arg(ba, " dream2=1");
	clean(ba_pa, ba_pa + PAGE_SIZE);
	touch_probe(kv, out, dream2);
	battery_probe(kv, out);
	display_probe(kv, out);
	mngs_probe(kv, out);
	/* smp_probe(kv, out) proved the PMU power-up (boot 19); it leaves the
	 * probed cores' PMU power on, which hid the 0 -> 0xF edge XNU needs. */
	(void)smp_probe;
	fg = 0xff40ff40U;
	out("\nJUMP TO XNU\n");
	reserve_marker();
	clean(RAMOOPS_CONSOLE, RAMOOPS_CONSOLE + RAMOOPS_CONSOLE_SIZE);
	clean((uintptr_t)prz2, (uintptr_t)prz2 + prz2_cap + 12);
	return entry_pa;
}

void dl_exception(uint64_t slot)
{
	uint64_t esr, elr, far;
	__asm__ volatile("mrs %0, esr_el1" : "=r"(esr));
	__asm__ volatile("mrs %0, elr_el1" : "=r"(elr));
	__asm__ volatile("mrs %0, far_el1" : "=r"(far));
	fg = 0xffff4040U;
	out("\nLOADER EXCEPTION ");
	kv("slot", slot);
	kv("ESR", esr);
	kv("ELR", elr);
	kv("FAR", far);
	out("\n");
	for (;;)
		__asm__ volatile("wfe");
}

/* gcc may emit calls for struct copies; keep the image self-contained. */
void *memset(void *d, int c, unsigned long n)
{
	unsigned char *q = d;
	while (n--)
		*q++ = (unsigned char)c;
	return d;
}

void *memcpy(void *d, const void *s, unsigned long n)
{
	unsigned char *q = d;
	const unsigned char *r = s;
	while (n--)
		*q++ = *r++;
	return d;
}
