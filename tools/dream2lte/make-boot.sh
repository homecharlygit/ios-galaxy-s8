#!/bin/bash
# Kernel Mach-O -> Galaxy S8+ (SM-G955F, dream2lte) BOOT image.
#   make-boot.sh KERNEL STOCK_BOOT.img OUT.img [extra boot-args...]
#
# Same loader and kernel as the S8 (tools/dreamlte/make-boot.sh does the
# work); the loader finds the S8+ from S-Boot's bootargs by itself and adds
# dream2=1. STOCK_BOOT.img must come from THIS phone (any BOOT that S-Boot
# accepts: its header and DTBH are reused), e.g. a TWRP backup of sda7.
#
# Default boot-args: the S8's working iOS set (docs/s8-install.md), plus
#   mali=8         the GPU bring-up, all eight steps (bsd/dev/sweet_mali.c)
#   lowram=1       also use the free RAM of the two low banks (patch 0130)
#   twrp_next=1    any warm reset after this boot starts TWRP
#   twrp_after=900 back to TWRP after 15 minutes, logs flushed
# Extra arguments are appended. XNU takes the first occurrence of a key, so
# to change a default, pass DEFAULTS="..." with the whole set instead.
set -euo pipefail
here=$(dirname "$(realpath "$0")")
[ $# -ge 3 ] || { sed -n 2,17p "$0"; exit 1; }
kernel=$1 stock=$2 out=$3
shift 3
DEFAULTS=${DEFAULTS:-"debug=0xc serial=3 cpus=4 keepsyms=1 -enable_kprintf_spam -noprogress rd=ufsroot0 ufsroot=USERDATA \
unentitled_ios_sim_launch=1 ignition_level=1 wdt_test=no_user_checkin ufsrw=1 rootrw=1 \
launchd_unsecure_cache=1 wdt=-1 a5touchprobe=0 a5fb_keep_on=1 a5fb_noconsole=1 sweetfb_native=1 \
mali=8 lowram=1 twrp_next=1 twrp_after=900"}
# shellcheck disable=SC2086
exec bash "$here/../dreamlte/make-boot.sh" "$kernel" "$stock" "$out" $DEFAULTS "$@"
