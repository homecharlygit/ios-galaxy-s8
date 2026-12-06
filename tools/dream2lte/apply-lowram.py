#!/usr/bin/env python3
"""Generate xnu/patches/0130-dream2lte-lowram.patch: XNU uses the low RAM banks.

    apply-lowram.py XNU_TREE        (a tree with 0001-0129 applied)

The Galaxy S8/S8+ have RAM in three banks: 0x80000000 (968 MiB),
0xc0000000 (1 GiB) and 0x880000000 (2 GiB). XNU's ARM pmap manages one
contiguous range from gPhysBase, the 2 GiB bank, where the loader puts the
kernel. The two low banks also hold firmware's reservations (camera, modem,
secure memory, logs) and the framebuffer. With boot-arg lowram=1:

  - the loader (shim/dreamlte/loader.c, lowram_table) leaves the low banks'
    free ranges, from the phone's own device tree, in a table at
    boot_args + 0x800: "LOWRAM01", count, then {base, size} pairs, 2 MiB
    aligned, at most 6;
  - arm_vm_init reads it, maps each range into the physical aperture after
    the high bank (one ptov_table entry each), and counts the bytes into
    max_mem, sane_size and max_mem_actual (hw.memsize);
  - the pmap's per-page tables start at the lowest range (vm_first_phys);
    pa_valid() is true below gPhysBase only inside the ranges, so the holes
    (reservations, the framebuffer, the 30 GiB gap) stay I/O to the pmap;
  - the pages go to the VM at STARTUP(EARLY_BOOT) through vm_page_create(),
    the path ml_static_mfree() uses for memory outside the boot-time
    vm_pages[] array (whose entries' physical pages are implied by their
    index, so it cannot have holes).

Without lowram=1 (or without the loader's table) nothing changes.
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


GLOBALS = r'''
#if defined(DREAMLTE)
/*
 * The low RAM banks (boot-arg lowram=1): the loader's table of their free
 * ranges at boot_args + 0x800 (shim/dreamlte/loader.c, lowram_table).
 * Sorted by address; the pmap's tables start at the first (pmap_data.h).
 */
#include <kern/startup.h>
#define SWEET_LOWRAM_MAX 6
struct sweet_lowram_table {
	char magic[8];
	uint32_t count, zero;
	struct { uint64_t base, size; } r[SWEET_LOWRAM_MAX];
};
SECURITY_READ_ONLY_LATE(pmap_paddr_t) sweet_lowram_base[SWEET_LOWRAM_MAX];
SECURITY_READ_ONLY_LATE(pmap_paddr_t) sweet_lowram_end[SWEET_LOWRAM_MAX];
SECURITY_READ_ONLY_LATE(unsigned int) sweet_lowram_count;
SECURITY_READ_ONLY_LATE(uint64_t) sweet_lowram_bytes;
/* what sweet_lowram_read() saw, for the log (S8 MEM, bsd/dev/a5xelte_touch.c) */
SECURITY_READ_ONLY_LATE(uint32_t) sweet_lowram_why;     /* 0 not run, 1 no boot-arg, 2 no table, 3 overlap, 4 used */
SECURITY_READ_ONLY_LATE(uint64_t) sweet_lowram_seen[3]; /* magic, count, first base */

static uint64_t
sweet_lowram_read(boot_args *args)
{
	/*
	 * Not args + 0x800: arm_init() copied the struct into const_boot_args.
	 * The loader's boot_args page is the last one below topOfKernelData
	 * (a physical address), still in start.s's mapping of the kernel.
	 */
	const struct sweet_lowram_table *t = (const struct sweet_lowram_table *)
	    (args->topOfKernelData - 0x800 - gPhysBase + gVirtBase);
	uint32_t on = 0, n;
	uint64_t span = 0;

	sweet_lowram_why = 1;
	if (!PE_parse_boot_argn("lowram", &on, sizeof(on)) || on == 0) {
		return 0;
	}
	memcpy(&sweet_lowram_seen[0], t->magic, 8);
	sweet_lowram_seen[1] = t->count;
	sweet_lowram_seen[2] = t->r[0].base;
	sweet_lowram_why = 2;
	if (memcmp(t->magic, "LOWRAM01", 8) != 0 || t->count == 0 || t->count > SWEET_LOWRAM_MAX) {
		kprintf("SWEET LOWRAM: no table from the loader\n");
		return 0;
	}
	n = 0;
	for (uint32_t i = 0; i < t->count; i++) {
		uint64_t b = t->r[i].base, s = t->r[i].size;
		if (s == 0 || ((b | s) & ARM_TT_TWIG_OFFMASK) != 0 || b + s > gPhysBase || b + s < b) {
			kprintf("SWEET LOWRAM: range %u %#llx+%#llx refused\n", i, b, s);
			continue;
		}
		/* insertion by address */
		uint32_t j = n;
		while (j > 0 && sweet_lowram_base[j - 1] > b) {
			sweet_lowram_base[j] = sweet_lowram_base[j - 1];
			sweet_lowram_end[j] = sweet_lowram_end[j - 1];
			j--;
		}
		sweet_lowram_base[j] = b;
		sweet_lowram_end[j] = b + s;
		n++;
	}
	for (uint32_t i = 1; i < n; i++) {
		if (sweet_lowram_base[i] < sweet_lowram_end[i - 1]) {
			kprintf("SWEET LOWRAM: overlapping ranges: not used\n");
			sweet_lowram_why = 3;
			return 0;
		}
	}
	for (uint32_t i = 0; i < n; i++) {
		sweet_lowram_bytes += sweet_lowram_end[i] - sweet_lowram_base[i];
		span += sweet_lowram_end[i] - sweet_lowram_base[i] + ARM_TT_TWIG_SIZE;
		kprintf("SWEET LOWRAM: %#llx-%#llx\n", sweet_lowram_base[i], sweet_lowram_end[i]);
	}
	sweet_lowram_count = n;
	sweet_lowram_why = 4;
	kprintf("SWEET LOWRAM: %u ranges, %llu MiB more RAM\n", n, sweet_lowram_bytes >> 20);
	return span;
}

/* pa in a low range: arm_vm_page_granular_prot maps blocks of these too */
static bool
sweet_lowram_has(pmap_paddr_t pa)
{
	for (unsigned int i = 0; i < sweet_lowram_count; i++) {
		if (pa >= sweet_lowram_base[i] && pa < sweet_lowram_end[i]) {
			return true;
		}
	}
	return false;
}

/* The low ranges to the VM, outside vm_pages[] (vm_page_create, as ml_static_mfree). */
extern void vm_page_create(ppnum_t start, ppnum_t end);
__startup_func
static void
sweet_lowram_release(void)
{
	for (unsigned int i = 0; i < sweet_lowram_count; i++) {
		vm_page_create((ppnum_t)atop(sweet_lowram_base[i]), (ppnum_t)atop(sweet_lowram_end[i]));
	}
	if (sweet_lowram_count) {
		printf("SWEET LOWRAM: %llu MiB in %u ranges given to the VM\n", sweet_lowram_bytes >> 20,
		    sweet_lowram_count);
	}
}
STARTUP(EARLY_BOOT, STARTUP_RANK_FIRST, sweet_lowram_release);
#endif /* DREAMLTE */
'''

edit('osfmk/arm64/arm_vm_init.c', [
    # the aperture's block mappings were for the high bank only: the low ranges' slides mapped nothing (t15)
    ('\t\t\tif ((pa >= gPhysBase) && (pa < real_avail_end)) {\n',
     '#if defined(DREAMLTE)\n'
     '\t\t\tif (((pa >= gPhysBase) && (pa < real_avail_end)) || (pa < gPhysBase && sweet_lowram_has(pa))) {\n'
     '#else\n'
     '\t\t\tif ((pa >= gPhysBase) && (pa < real_avail_end)) {\n'
     '#endif\n', 1),
    ('SECURITY_READ_ONLY_LATE(vm_map_address_t) physmap_end = (vm_map_address_t)0;\n',
     'SECURITY_READ_ONLY_LATE(vm_map_address_t) physmap_end = (vm_map_address_t)0;\n' + GLOBALS, 1),
    # the aperture: one entry per low range, after the high bank's
    ('\tarm_vm_physmap_slide(temp_ptov_table, (args->topOfKernelData - gPhysBase + gVirtBase),\n'
     '\t    real_avail_end - args->topOfKernelData, AP_RWNA, ARM64_GRANULE_ALLOW_BLOCK | ARM64_GRANULE_ALLOW_HINT); // rest of physmem\n',
     '\tarm_vm_physmap_slide(temp_ptov_table, (args->topOfKernelData - gPhysBase + gVirtBase),\n'
     '\t    real_avail_end - args->topOfKernelData, AP_RWNA, ARM64_GRANULE_ALLOW_BLOCK | ARM64_GRANULE_ALLOW_HINT); // rest of physmem\n'
     '#if defined(DREAMLTE)\n'
     '\t/* the low banks (lowram=1): their PAs are below gPhysBase; the slide\'s arithmetic is modulo 2^64 */\n'
     '\tfor (unsigned int i = 0; i < sweet_lowram_count; i++) {\n'
     '\t\tarm_vm_physmap_slide(temp_ptov_table, (vm_map_address_t)(sweet_lowram_base[i] - gPhysBase + gVirtBase),\n'
     '\t\t    sweet_lowram_end[i] - sweet_lowram_base[i], AP_RWNA, ARM64_GRANULE_ALLOW_BLOCK | ARM64_GRANULE_ALLOW_HINT);\n'
     '\t}\n'
     '#endif\n', 1),
    # room for it in the aperture, after the bootstrap-table check (which is about start.s's mapping only)
    ('\tif (pages_used > BOOTSTRAP_TABLE_SIZE) {\n'
     '\t\tpanic("BOOTSTRAP_TABLE_SIZE too small for memory config");\n'
     '\t}\n'
     '#endif\n',
     '\tif (pages_used > BOOTSTRAP_TABLE_SIZE) {\n'
     '\t\tpanic("BOOTSTRAP_TABLE_SIZE too small for memory config");\n'
     '\t}\n'
     '#endif\n'
     '#if defined(DREAMLTE)\n'
     '\t{\n'
     '\t\tuint64_t lowram_span = sweet_lowram_read(args);\n'
     '\t\tphysmap_end += lowram_span;\n'
     '\t\tstatic_memory_end += lowram_span;\n'
     '\t\tdynamic_memory_begin += lowram_span;\n'
     '\t\tif (dynamic_memory_begin > VM_MAX_KERNEL_ADDRESS) {\n'
     '\t\t\tpanic("lowram: no kernel VA for the low banks\' aperture");\n'
     '\t\t}\n'
     '\t}\n'
     '#endif\n', 1),
    ('\tsane_size = mem_size - (avail_start - gPhysBase);\n'
     '\tmax_mem = mem_size;\n',
     '\tsane_size = mem_size - (avail_start - gPhysBase);\n'
     '\tmax_mem = mem_size;\n'
     '#if defined(DREAMLTE)\n'
     '\t/* the low banks count as memory from here on; their pages reach the VM at EARLY_BOOT */\n'
     '\tsane_size += sweet_lowram_bytes;\n'
     '\tmax_mem += sweet_lowram_bytes;\n'
     '\tmax_mem_actual += sweet_lowram_bytes;\n'
     '\tmem_actual += sweet_lowram_bytes;\n'
     '#endif\n', 1),
])

edit('osfmk/arm/pmap/pmap_data.h', [
    ('static inline bool\n'
     'pa_valid(pmap_paddr_t pa)\n'
     '{\n'
     '\treturn (pa >= vm_first_phys) && (pa < vm_last_phys);\n'
     '}\n',
     '#if defined(DREAMLTE)\n'
     '/* The low RAM banks (lowram=1, osfmk/arm64/arm_vm_init.c): by address, below gPhysBase. */\n'
     'extern pmap_paddr_t sweet_lowram_base[], sweet_lowram_end[];\n'
     'extern unsigned int sweet_lowram_count;\n'
     '#endif\n'
     '\n'
     'static inline bool\n'
     'pa_valid(pmap_paddr_t pa)\n'
     '{\n'
     '#if defined(DREAMLTE)\n'
     '\tif (__improbable(pa < gPhysBase)) {\n'
     '\t\t/* below the high bank only the loader\'s free ranges are RAM; the holes stay I/O */\n'
     '\t\tif (vm_last_phys == 0) {\n'
     '\t\t\treturn false;\n'
     '\t\t}\n'
     '\t\tfor (unsigned int i = 0; i < sweet_lowram_count; i++) {\n'
     '\t\t\tif (pa >= sweet_lowram_base[i] && pa < sweet_lowram_end[i]) {\n'
     '\t\t\t\treturn true;\n'
     '\t\t\t}\n'
     '\t\t}\n'
     '\t\treturn false;\n'
     '\t}\n'
     '#endif\n'
     '\treturn (pa >= vm_first_phys) && (pa < vm_last_phys);\n'
     '}\n', 1),
])

edit('osfmk/arm/pmap/pmap_data.c', [
    ('\tconst unsigned int npages = (unsigned int)atop(mem_size);\n',
     '#if defined(DREAMLTE)\n'
     '\t/* from the lowest low-bank range (lowram=1) to the top of the high bank, holes included */\n'
     '\tconst unsigned int npages = (unsigned int)atop(mem_size +\n'
     '\t    (sweet_lowram_count ? gPhysBase - sweet_lowram_base[0] : 0));\n'
     '#else\n'
     '\tconst unsigned int npages = (unsigned int)atop(mem_size);\n'
     '#endif\n', 1),
    # pmap_object's offsets from the first managed page (== gPhysBase without the low banks)
    ('\t\t    (vm_object_offset_t) ((ptoa(VM_PAGE_GET_PHYS_PAGE(mem))) - gPhysBase);\n',
     '\t\t    (vm_object_offset_t) ((ptoa(VM_PAGE_GET_PHYS_PAGE(mem))) - vm_first_phys);\n', 1),
    ('\t\tmem = vm_page_lookup(pmap_object, (pa - gPhysBase));\n',
     '\t\tmem = vm_page_lookup(pmap_object, (pa - vm_first_phys));\n', 1),
])

edit('osfmk/arm/pmap/pmap.c', [
    ('\tvm_first_phys = gPhysBase;\n',
     '#if defined(DREAMLTE)\n'
     '\tvm_first_phys = sweet_lowram_count ? sweet_lowram_base[0] : gPhysBase;     /* lowram=1 */\n'
     '#else\n'
     '\tvm_first_phys = gPhysBase;\n'
     '#endif\n', 1),
    ('\t_vm_object_allocate(mem_size, pmap_object);\n',
     '#if defined(DREAMLTE)\n'
     '\t_vm_object_allocate(vm_last_phys - vm_first_phys, pmap_object);   /* offsets from vm_first_phys */\n'
     '#else\n'
     '\t_vm_object_allocate(mem_size, pmap_object);\n'
     '#endif\n', 1),
])

# Proof in the log: the memory totals 60 s after boot and before the TWRP timer's
# reset (the kernel's boot lines leave the 4 MiB console ring in a long boot).
edit('bsd/dev/a5xelte_touch.c', [
    ('static void\n'
     's8twrp_thread(void *arg, wait_result_t result)\n'
     '{\n'
     '\t(void)arg;\n'
     '\t(void)result;\n'
     '\tdelay_for_interval(s8twrp_secs, NSEC_PER_SEC);\n',
     'extern unsigned int vm_page_free_count;\n'
     'extern uint32_t vm_page_pages;\n'
     'extern unsigned int sweet_lowram_count;\n'
     'extern uint64_t sweet_lowram_bytes;\n'
     'extern uint32_t sweet_lowram_why;\n'
     'extern uint64_t sweet_lowram_seen[3];\n'
     '\n'
     'static void\n'
     's8mem(void)\n'
     '{\n'
     '\tprintf("S8 MEM: max_mem %llu MiB, VM pages %u (%llu MiB), free %u (%llu MiB), low banks %u ranges %llu MiB\\n",\n'
     '\t    max_mem >> 20, vm_page_pages, ((uint64_t)vm_page_pages * PAGE_SIZE) >> 20,\n'
     '\t    vm_page_free_count, ((uint64_t)vm_page_free_count * PAGE_SIZE) >> 20,\n'
     '\t    sweet_lowram_count, sweet_lowram_bytes >> 20);\n'
     '\tprintf("S8 MEM: lowram why %u, table magic %#llx count %llu first %#llx\\n",\n'
     '\t    sweet_lowram_why, sweet_lowram_seen[0], sweet_lowram_seen[1], sweet_lowram_seen[2]);\n'
     '}\n'
     '\n'
     'static void\n'
     's8twrp_thread(void *arg, wait_result_t result)\n'
     '{\n'
     '\t(void)arg;\n'
     '\t(void)result;\n'
     '\tif (s8twrp_secs > 60) {\n'
     '\t\tdelay_for_interval(60, NSEC_PER_SEC);\n'
     '\t\ts8mem();\n'
     '\t\tdelay_for_interval(s8twrp_secs - 60, NSEC_PER_SEC);\n'
     '\t} else {\n'
     '\t\tdelay_for_interval(s8twrp_secs, NSEC_PER_SEC);\n'
     '\t}\n'
     '\ts8mem();\n', 1),
])
