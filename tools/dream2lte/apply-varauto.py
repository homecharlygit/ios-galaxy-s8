#!/usr/bin/env python3
"""Generate xnu/patches/0133-dreamlte-var-autodirs.patch: create missing
parent directories under /private/var when a process creates a file there.

    apply-varauto.py XNU_TREE        (a tree with 0001-0132 applied)

The iOS root on USERDATA has no data-volume template, so daemons find the
directories of their stores missing: accountsd's Core Data store under
~/Library/Accounts cannot be created, accountsd aborts on the exception,
and profiled (and behind it SpringBoard) waits on it forever (s8p-t25).
0131 creates a fixed list; this covers the rest.

When a create lookup (open with O_CREAT, mkdir, ...) of an absolute path
under /private/var/ or /var/ fails with ENOENT (namei's buffer then
holds "private/var/...", the /var symlink resolved), the kernel creates the
missing directories of that path, 0755, owned by the caller's uid/gid, and
logs "SWEET VARAUTO: <dir> uid:gid". That call still fails; the daemon's
next attempt (launchd restarts it) finds the directory. Not for the last
component, never outside /private/var. Boot-arg sweetvarauto=0: off.
"""
import sys
from pathlib import Path

tree = Path(sys.argv[1])
path = tree / 'bsd/vfs/vfs_lookup.c'
text = path.read_text()

HELPER = r'''
#if defined(DREAMLTE)
/* 0133: missing parents of a create under /private/var (tools/dream2lte/apply-varauto.py) */
#include <sys/kauth.h>
extern int sweet_var_mkdir(const char *path, mode_t mode, uid_t uid, gid_t gid);  /* vfs_syscalls.c */
static int sweet_varauto_state;         /* 0 unread, 1 off, 2 on */
static int _Atomic sweet_varauto_made;

static void
sweet_varauto(vfs_context_t ctx, const char *path)
{
	char dir[MAXPATHLEN];
	const char *rest;

	if (sweet_varauto_state == 0) {
		uint32_t on = 1;
		PE_parse_boot_argn("sweetvarauto", &on, sizeof(on));
		sweet_varauto_state = on ? 2 : 1;
	}
	if (sweet_varauto_state != 2 || path == NULL ||
	    vfs_context_proc(ctx) == kernproc /* our own mkdirs */) {
		return;
	}
	/*
	 * after namei follows a symlink the buffer holds its target and the rest:
	 * "private/var/..." for /var, "../../private/var/..." for links near the
	 * root (s8p-t26); ".." at the root stays there
	 */
	while (strncmp(path, "../", 3) == 0) {
		path += 3;
	}
	if (strncmp(path, "/private/var/", 13) == 0) {
		rest = path + 13;
	} else if (strncmp(path, "private/var/", 12) == 0) {
		rest = path + 12;
	} else if (strncmp(path, "/var/", 5) == 0) {
		rest = path + 5;
	} else {
		return;
	}
	if (strnstr(path, "/../", MAXPATHLEN) != NULL || strlen(path) >= sizeof(dir) - 16 ||
	    os_atomic_load(&sweet_varauto_made, relaxed) > 400) {
		return;
	}
	kauth_cred_t cred = vfs_context_ucred(ctx);
	uid_t uid = kauth_cred_getuid(cred);
	gid_t gid = kauth_cred_getgid(cred);
	strlcpy(dir, "/private/var/", sizeof(dir));
	size_t base = strlen(dir);
	/* every component but the last: mkdir -p */
	for (const char *s = rest, *slash; (slash = strchr(s, '/')) != NULL; s = slash + 1) {
		size_t len = (size_t)(slash - rest);
		if (slash == s) {
			continue;
		}
		memcpy(dir + base, rest, len);
		dir[base + len] = '\0';
		/* directories whose owner is not the first daemon to reach them */
		uid_t du = uid;
		gid_t dg = gid;
		if (strcmp(dir, "/private/var/Keychains") == 0) {
			du = dg = 64;   /* _securityd */
		}
		int error = sweet_var_mkdir(dir, 0755, du, dg);
		if (error == 0) {
			os_atomic_inc(&sweet_varauto_made, relaxed);
			printf("SWEET VARAUTO: %s %d:%d (for %s)\n", dir, du, dg,
			    proc_best_name(vfs_context_proc(ctx)));
		} else if (error != EEXIST) {
			break;
		}
	}
}
#endif /* DREAMLTE */
'''

anchor = '#endif /* DREAMLTE */\n'
assert text.count(anchor) == 1, 'anchor (0132 helper)'
text = text.replace(anchor, anchor + HELPER, 1)

old = '''		sweet_trace_namei(p, cnp->cn_pnbuf, error, cnp->cn_nameiop);
	}
'''
new = '''		sweet_trace_namei(p, cnp->cn_pnbuf, error, cnp->cn_nameiop);
	}
	if (error == ENOENT && (cnp->cn_nameiop & OPMASK) == CREATE && (cnp->cn_flags & HASBUF)) {
		sweet_varauto(ctx, cnp->cn_pnbuf);
	}
'''
assert text.count(old) == 1, 'hook'
text = text.replace(old, new, 1)
path.write_text(text)
print('edited bsd/vfs/vfs_lookup.c')

# the mkdir helper next to 0131's code in vfs_syscalls.c (mkdir1at is static there)
vs = tree / 'bsd/vfs/vfs_syscalls.c'
t = vs.read_text()
old = 'static void\nsweet_var_thread('
new = '''int sweet_var_mkdir(const char *path, mode_t mode, uid_t uid, gid_t gid);

int
sweet_var_mkdir(const char *path, mode_t mode, uid_t uid, gid_t gid)
{
	struct vnode_attr va;
	VATTR_INIT(&va);
	VATTR_SET(&va, va_mode, mode);
	VATTR_SET(&va, va_uid, uid);
	VATTR_SET(&va, va_gid, gid);
	return mkdir1at(vfs_context_kernel(), CAST_USER_ADDR_T(path), &va, AT_FDCWD, UIO_SYSSPACE);
}

static void
sweet_var_thread('''
assert t.count(old) == 1, 'vfs_syscalls anchor'
vs.write_text(t.replace(old, new, 1))
print('edited bsd/vfs/vfs_syscalls.c')
