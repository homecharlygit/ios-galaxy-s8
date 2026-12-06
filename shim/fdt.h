#pragma once
#include <stdint.h>

/* Read a u32/u64 (cell-size agnostic) property of /chosen. Returns 0 if absent. */
int fdt_chosen_u64(uintptr_t fdt, const char *prop, uint64_t *out);

/* Find a property of /chosen: its value's address and length. Returns 0 if absent. */
int fdt_chosen_prop(uintptr_t fdt, const char *prop, uintptr_t *val, uint32_t *len);

struct fdt_range {
	uint64_t base, size;
};

/* The root's memory@* reg ranges, and /reserved-memory's children plus /memreserve/. 0 if no FDT. */
int fdt_mem_regions(uintptr_t fdt, struct fdt_range *mem, int maxmem, int *nmem,
		    struct fdt_range *rsv, int maxrsv, int *nrsv);
