/*
 * Just enough flattened-device-tree parsing to find what ABL put in
 * /chosen (initrd location). Big-endian, 4-byte aligned tokens.
 */
#include "fdt.h"

#define FDT_MAGIC	0xd00dfeed
#define FDT_BEGIN_NODE	1
#define FDT_END_NODE	2
#define FDT_PROP	3
#define FDT_NOP		4
#define FDT_END		9

static uint32_t be32(uintptr_t a)
{
	return __builtin_bswap32(*(volatile uint32_t *)a);
}

static int streq(const char *a, const char *b)
{
	while (*a && *a == *b)
		a++, b++;
	return *a == *b;
}

static uintptr_t align4(uintptr_t a)
{
	return (a + 3) & ~3UL;
}

static uintptr_t skip_str(uintptr_t p)
{
	/* byte loads are fine on Device memory as long as they are aligned to 1 */
	while (*(volatile char *)p)
		p++;
	return p + 1;
}

int fdt_chosen_prop(uintptr_t fdt, const char *prop, uintptr_t *val, uint32_t *len)
{
	if (!fdt || be32(fdt) != FDT_MAGIC)
		return 0;
	uintptr_t p = fdt + be32(fdt + 8);		/* off_dt_struct */
	uintptr_t strings = fdt + be32(fdt + 12);	/* off_dt_strings */
	int depth = 0, in_chosen = 0;

	for (;;) {
		uint32_t tok = be32(p);
		p += 4;
		switch (tok) {
		case FDT_BEGIN_NODE: {
			const char *name = (const char *)p;
			depth++;
			in_chosen = depth == 2 && streq(name, "chosen");
			p = align4(skip_str(p));
			break;
		}
		case FDT_END_NODE:
			if (in_chosen)
				return 0;
			depth--;
			break;
		case FDT_PROP: {
			uint32_t plen = be32(p), nameoff = be32(p + 4);
			uintptr_t pval = p + 8;
			if (in_chosen && streq((const char *)(strings + nameoff), prop)) {
				*val = pval;
				*len = plen;
				return 1;
			}
			p = align4(pval + plen);
			break;
		}
		case FDT_NOP:
			break;
		default:	/* FDT_END or garbage */
			return 0;
		}
	}
}

int fdt_chosen_u64(uintptr_t fdt, const char *prop, uint64_t *out)
{
	uintptr_t val;
	uint32_t len;

	if (!fdt_chosen_prop(fdt, prop, &val, &len))
		return 0;
	if (len == 4)
		*out = be32(val);
	else if (len == 8)
		*out = (uint64_t)be32(val) << 32 | be32(val + 4);
	else
		return 0;
	return 1;
}

static uint64_t cells(uintptr_t p, uint32_t n)
{
	uint64_t v = 0;
	for (uint32_t i = 0; i < n; i++)
		v = v << 32 | be32(p + 4 * i);
	return v;
}

static int starts(const char *s, const char *prefix)
{
	while (*prefix)
		if (*s++ != *prefix++)
			return 0;
	return 1;
}

static void add(struct fdt_range *r, int max, int *n, uint64_t base, uint64_t size)
{
	if (size && *n < max) {
		r[*n].base = base;
		r[*n].size = size;
		(*n)++;
	}
}

/*
 * RAM and what firmware keeps of it: the reg ranges of the root's memory@*
 * nodes, and of /reserved-memory's children plus the /memreserve/ block.
 * Cells as the parents' #address-cells/#size-cells say (properties come
 * before subnodes in a flattened tree).
 */
int fdt_mem_regions(uintptr_t fdt, struct fdt_range *mem, int maxmem, int *nmem,
		    struct fdt_range *rsv, int maxrsv, int *nrsv)
{
	*nmem = *nrsv = 0;
	if (!fdt || be32(fdt) != FDT_MAGIC)
		return 0;
	uintptr_t p = fdt + be32(fdt + 8);
	uintptr_t strings = fdt + be32(fdt + 12);
	for (uintptr_t m = fdt + be32(fdt + 16);; m += 16) {	/* /memreserve/ */
		uint64_t base = cells(m, 2), size = cells(m + 8, 2);
		if (!base && !size)
			break;
		add(rsv, maxrsv, nrsv, base, size);
	}
	uint32_t root_ac = 2, root_sc = 1, rm_ac = 2, rm_sc = 1;
	int depth = 0, in_mem = 0, in_rm = 0;

	for (;;) {
		uint32_t tok = be32(p);
		p += 4;
		switch (tok) {
		case FDT_BEGIN_NODE: {
			const char *name = (const char *)p;
			depth++;
			if (depth == 2) {
				in_mem = starts(name, "memory");
				in_rm = streq(name, "reserved-memory");
			}
			p = align4(skip_str(p));
			break;
		}
		case FDT_END_NODE:
			if (depth == 2)
				in_mem = in_rm = 0;
			depth--;
			if (depth <= 0)
				return 1;
			break;
		case FDT_PROP: {
			uint32_t plen = be32(p), nameoff = be32(p + 4);
			uintptr_t v = p + 8;
			const char *pn = (const char *)(strings + nameoff);
			if (depth == 1 && streq(pn, "#address-cells"))
				root_ac = be32(v);
			else if (depth == 1 && streq(pn, "#size-cells"))
				root_sc = be32(v);
			else if (depth == 2 && in_rm && streq(pn, "#address-cells"))
				rm_ac = be32(v);
			else if (depth == 2 && in_rm && streq(pn, "#size-cells"))
				rm_sc = be32(v);
			else if (streq(pn, "reg") && ((depth == 2 && in_mem) || (depth == 3 && in_rm))) {
				uint32_t ac = in_mem ? root_ac : rm_ac, sc = in_mem ? root_sc : rm_sc;
				uint32_t step = 4 * (ac + sc);
				if (ac >= 1 && ac <= 2 && sc >= 1 && sc <= 2)
					for (uint32_t o = 0; o + step <= plen; o += step) {
						uint64_t base = cells(v + o, ac), size = cells(v + o + 4 * ac, sc);
						if (in_mem)
							add(mem, maxmem, nmem, base, size);
						else
							add(rsv, maxrsv, nrsv, base, size);
					}
			}
			p = align4(v + plen);
			break;
		}
		case FDT_NOP:
			break;
		default:
			return 1;
		}
	}
}
