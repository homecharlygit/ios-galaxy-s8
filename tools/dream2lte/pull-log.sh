#!/bin/sh
# Pull the logs of the last iOS boot from a Galaxy S8+ in TWRP.
#   pull-log.sh NAME        -> logs/pmsg-NAME.txt, logs/sweetlog-NAME.txt
#
# - pmsg: the loader's and kernel's console as a ring in TWRP's 16 KiB pmsg
#   zone (0x92004000); the end of a boot that hung, even before the root.
# - sweetlog: the kernel's 4 MiB console ring at the end of USERDATA
#   (sweet_ufs.c), flushed every 10 s once the iOS root is mounted read/write.
# Only reads.
set -eu
name=${1:?usage: pull-log.sh NAME}
repo=$(cd "$(dirname "$0")/../.." && pwd)
mkdir -p "$repo/logs"
adb exec-out 'cat /sys/fs/pstore/pmsg-ramoops-0 2>/dev/null' > "$repo/logs/pmsg-$name.txt" || true
echo "pmsg: $(wc -c < "$repo/logs/pmsg-$name.txt") bytes -> logs/pmsg-$name.txt"
dev=$(adb shell 'readlink -f /dev/block/platform/*/by-name/USERDATA' | tr -d '\r')
bytes=$(adb shell "blockdev --getsize64 $dev" | tr -d '\r')
skip=$((bytes / 4096 - 1025))
adb exec-out "dd if=$dev bs=4096 skip=$skip count=1025 2>/dev/null" > "$repo/logs/sweetlog-$name.bin"
if python3 "$repo/tools/sweet-log.py" "$repo/logs/sweetlog-$name.bin" "$repo/logs/sweetlog-$name.txt" 2>/dev/null; then
	echo "sweetlog: logs/sweetlog-$name.txt"
else
	echo "sweetlog: none (no root mounted read/write in that boot?)"
fi
rm -f "$repo/logs/sweetlog-$name.bin"
