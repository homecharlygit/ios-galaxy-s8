#!/usr/bin/env python3
"""Generate xnu/patches/0131-dreamlte-var-skeleton.patch: the kernel creates
the /private/var directories iOS expects but this root does not have.

    apply-vardirs.py XNU_TREE        (a tree with 0001-0130 applied)

The iOS root on USERDATA has no data-volume template: /private/var/mobile
holds only Library/Preferences, and there is no /private/var/tmp,
/private/var/mobile/tmp or /private/var/root. Daemons that set a user dir
suffix and ask confstr(_CS_DARWIN_USER_TEMP_DIR) for their temp dir
(libsystem_coreservices: $HOME/... or /var/tmp/) fail and exit(1). biomed
does, about every 10 s, and powerd's BiomeStorage call to it never returns;
profiled's power assertion waits on powerd, and SpringBoard's main thread
(SetupAssistant -> ManagedConfiguration) waits on profiled: the Apple logo
stays up (boots s8p-t19, t20, sampled with sweetsample=). The system users'
home directories are missing too; containermanagerd looks them up (s8p-t23,
traced with sweettrace=).

The kernel mounts the root read-only and launchd remounts it read-write. A
kernel thread waits for that, then creates each missing directory through
the file system (mkdir1at with a kernel path, as root), with iOS's owner and
mode, and logs "SWEET VAR: ...". An existing directory keeps its mode but
gets iOS's owner (s8p-t27: /private/var/Keychains made as root by 0133).
Boot-arg sweetvar=0 turns it off.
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


CODE = r'''
#include <pexpert/arm64/board_config.h>
#if defined(DREAMLTE)
/*
 * The /private/var skeleton (tools/dream2lte/apply-vardirs.py): this root has
 * no data-volume template, and daemons that need their temp or cache
 * directory exit(1) without it. Created once launchd has remounted the root
 * read-write; existing directories are left alone. Boot-arg sweetvar=0: off.
 */
#include <kern/clock.h>
#include <kern/startup.h>
#include <kern/thread.h>
#include <pexpert/pexpert.h>

static const struct {
	const char *path;
	mode_t mode;
	uid_t uid;
	gid_t gid;
} sweet_var_dirs[] = {
	{ "/private/var/tmp", 01777, 0, 0 },
	{ "/private/var/run", 0755, 0, 1 },
	{ "/private/var/logs", 0755, 0, 0 },
	{ "/private/var/root", 0755, 0, 0 },
	{ "/private/var/root/Library", 0755, 0, 0 },
	{ "/private/var/root/Library/Caches", 0755, 0, 0 },
	{ "/private/var/root/Library/Preferences", 0755, 0, 0 },
	{ "/private/var/root/tmp", 0755, 0, 0 },
	{ "/private/var/mobile/tmp", 0755, 501, 501 },
	{ "/private/var/mobile/Documents", 0755, 501, 501 },
	{ "/private/var/mobile/Media", 0755, 501, 501 },
	{ "/private/var/mobile/Library/Caches", 0755, 501, 501 },
	{ "/private/var/mobile/Library/Logs", 0755, 501, 501 },
	/* the home directories of /etc/master.passwd's system users (containermanagerd looks them up) */
	{ "/private/var/empty", 0555, 0, 0 },
	{ "/private/var/networkd", 0755, 24, 24 },
	{ "/private/var/wireless", 0755, 25, 25 },
	{ "/private/var/installd", 0755, 33, 33 },
	{ "/private/var/db/lockdown", 0755, 213, 213 },
	{ "/private/var/db/astris", 0755, 245, 245 },
	{ "/private/var/db/ondemand", 0755, 249, 249 },
	{ "/private/var/db/findmydevice", 0755, 254, 254 },
	{ "/private/var/db/datadetectors", 0755, 257, 257 },
	{ "/private/var/db/analyticsd", 0755, 263, 263 },
	{ "/private/var/db/timed", 0755, 266, 266 },
	{ "/private/var/db/gpsd", 0755, 267, 267 },
	{ "/private/var/db/diskimagesiod", 0755, 271, 271 },
	{ "/private/var/db/rmd", 0755, 277, 277 },
	{ "/private/var/db/accessoryupdater", 0755, 278, 278 },
	{ "/private/var/db/knowledgegraphd", 0755, 279, 279 },
	{ "/private/var/db/coreml", 0755, 280, 280 },
	{ "/private/var/db/mmaintenanced", 0755, 283, 283 },
	{ "/private/var/db/darwindaemon", 0755, 284, 284 },
	/* securityd (_securityd) creates keychain-2.db here; owned by root it cannot, the keychain is
	 * unavailable (-25291) and mobileactivationd's migration fails (s8p-t27) */
	{ "/private/var/Keychains", 0755, 64, 64 },
};

/* an existing directory with another owner (made by an earlier boot) gets iOS's owner */
static void
sweet_var_fix_owner(vfs_context_t ctx, const char *path, uid_t uid, gid_t gid)
{
	struct vnode_attr va;
	vnode_t vp = NULLVP;

	if (vnode_lookup(path, 0, &vp, ctx) != 0) {
		return;
	}
	VATTR_INIT(&va);
	VATTR_WANTED(&va, va_uid);
	VATTR_WANTED(&va, va_gid);
	if (vnode_getattr(vp, &va, ctx) == 0 && (va.va_uid != uid || va.va_gid != gid)) {
		uid_t was_uid = va.va_uid;
		gid_t was_gid = va.va_gid;
		VATTR_INIT(&va);
		VATTR_SET(&va, va_uid, uid);
		VATTR_SET(&va, va_gid, gid);
		int error = vnode_setattr(vp, &va, ctx);
		printf("SWEET VAR: chown %s %d:%d -> %d:%d: %d\n", path, was_uid, was_gid, uid, gid, error);
	}
	vnode_put(vp);
}

static void
sweet_var_thread(__unused void *arg, __unused wait_result_t wr)
{
	vfs_context_t ctx = vfs_context_kernel();
	int waited = 0;

	/* launchd's mount-phase remounts / read-write; give up after 10 minutes */
	while (rootvnode == NULLVP || rootvnode->v_mount == NULL ||
	    (rootvnode->v_mount->mnt_flag & MNT_RDONLY)) {
		if (waited >= 600) {
			printf("SWEET VAR: the root stayed read-only, nothing created\n");
			return;
		}
		delay_for_interval(2, NSEC_PER_SEC);
		waited += 2;
	}
	int made = 0, had = 0;
	for (size_t i = 0; i < sizeof(sweet_var_dirs) / sizeof(sweet_var_dirs[0]); i++) {
		struct vnode_attr va;
		VATTR_INIT(&va);
		VATTR_SET(&va, va_mode, sweet_var_dirs[i].mode);
		VATTR_SET(&va, va_uid, sweet_var_dirs[i].uid);
		VATTR_SET(&va, va_gid, sweet_var_dirs[i].gid);
		int error = mkdir1at(ctx, CAST_USER_ADDR_T(sweet_var_dirs[i].path), &va, AT_FDCWD, UIO_SYSSPACE);
		if (error == 0) {
			made++;
			printf("SWEET VAR: created %s %o %d:%d\n", sweet_var_dirs[i].path,
			    sweet_var_dirs[i].mode, sweet_var_dirs[i].uid, sweet_var_dirs[i].gid);
		} else if (error == EEXIST) {
			had++;
			sweet_var_fix_owner(ctx, sweet_var_dirs[i].path, sweet_var_dirs[i].uid, sweet_var_dirs[i].gid);
		} else {
			printf("SWEET VAR: mkdir %s failed: %d\n", sweet_var_dirs[i].path, error);
		}
	}
	printf("SWEET VAR: %d created, %d already there (root read-write after %d s)\n", made, had, waited);
}

__startup_func
static void
sweet_var_start(void)
{
	uint32_t on = 1;
	thread_t thread;

	PE_parse_boot_argn("sweetvar", &on, sizeof(on));
	if (on && kernel_thread_start(sweet_var_thread, NULL, &thread) == KERN_SUCCESS) {
		thread_deallocate(thread);
	}
}
STARTUP(EARLY_BOOT, STARTUP_RANK_LAST, sweet_var_start);
#endif /* DREAMLTE */
'''

text = (tree / 'bsd/vfs/vfs_syscalls.c').read_text()
if 'sweet_var_thread' in text:
    raise SystemExit('already applied')
(tree / 'bsd/vfs/vfs_syscalls.c').write_text(text.rstrip('\n') + '\n' + CODE)
print('edited bsd/vfs/vfs_syscalls.c')
