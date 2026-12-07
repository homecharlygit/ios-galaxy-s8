#!/usr/bin/env python3
"""Generate xnu/patches/0132-dreamlte-namei-trace.patch: log failed path
lookups of chosen processes.

    apply-trace.py XNU_TREE        (a tree with 0001-0131 applied)

Daemons on this port log through os_log, which nothing here can read, and
many exit or crash early because a file or directory the iOS data volume
would have is missing. With boot-arg sweettrace=name1,name2 (process names
as the kernel keeps them, at most 16 characters) every failed namei() of
those processes is logged:

    SWEET NAMEI mobileactivation[123] lookup /private/var/... -> 2

(op: lookup, create, delete, rename; error: errno). At most 3000 lines per
boot. Off without the boot-arg.
"""
import sys
from pathlib import Path

tree = Path(sys.argv[1])
path = tree / 'bsd/vfs/vfs_lookup.c'
text = path.read_text()

HELPER = r'''
#include <pexpert/arm64/board_config.h>
#if defined(DREAMLTE)
/* boot-arg sweettrace=a,b: log failed lookups of these processes (tools/dream2lte/apply-trace.py) */
#include <pexpert/pexpert.h>
static char sweet_trace_names[160];
static int sweet_trace_state;           /* 0 unread, 1 off, 2 on */
static int _Atomic sweet_trace_lines;

static bool
sweet_trace_wanted(proc_t p)
{
	if (sweet_trace_state == 0) {
		sweet_trace_state = PE_parse_boot_argn("sweettrace", sweet_trace_names,
		    sizeof(sweet_trace_names)) && sweet_trace_names[0] ? 2 : 1;
	}
	if (sweet_trace_state != 2 || p == PROC_NULL) {
		return false;
	}
	const char *name = proc_best_name(p);
	size_t n = strlen(name);
	for (const char *t = sweet_trace_names; *t;) {
		const char *end = strchr(t, ',');
		size_t tl = end ? (size_t)(end - t) : strlen(t);
		if (tl == n && n > 0 && strncmp(t, name, n) == 0) {
			return true;
		}
		if (!end) {
			break;
		}
		t = end + 1;
	}
	return false;
}

static void
sweet_trace_namei(proc_t p, const char *path, int error, u_long op)
{
	static const char *const ops[] = { "lookup", "create", "delete", "rename" };
	if (!sweet_trace_wanted(p) || os_atomic_inc(&sweet_trace_lines, relaxed) > 3000) {
		return;
	}
	printf("SWEET NAMEI %s[%d] %s %s -> %d\n", proc_best_name(p), proc_pid(p),
	    ops[op & 3], path ? path : "?", error);
}
#endif /* DREAMLTE */
'''

anchor = '#include <sys/xattr.h>\n'
assert text.count(anchor) == 1, 'anchor'
text = text.replace(anchor, anchor + HELPER, 1)

hook_old = '''	if ((cnp->cn_flags & HASBUF)) {
		cnp->cn_flags &= ~HASBUF;
		zfree(ZV_NAMEI, cnp->cn_pnbuf);
	}
	cnp->cn_pnbuf = NULL;
	ndp->ni_vp = NULLVP;
	ndp->ni_dvp = NULLVP;
'''
hook_new = '''#if defined(DREAMLTE)
	if (error != 0 && error != EJUSTRETURN && error != ERECYCLE && (cnp->cn_flags & HASBUF)) {
		sweet_trace_namei(p, cnp->cn_pnbuf, error, cnp->cn_nameiop);
	}
#endif
''' + hook_old
assert text.count(hook_old) == 1, 'hook'
text = text.replace(hook_old, hook_new, 1)
path.write_text(text)
print('edited bsd/vfs/vfs_lookup.c')
