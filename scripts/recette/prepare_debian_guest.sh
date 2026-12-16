#!/usr/bin/env bash
# Prepare the exact Debian kernel, matching symbols and a minimal isolated guest.
set -euo pipefail

work=$1
mkdir -p "$work"
kernel=linux-image-6.12.117+deb13-amd64_6.12.117-1_amd64.deb
symbol=Debian_6.12.117+deb13-amd64_6.12.117-1_amd64.json.xz
curl -fLSs --retry 3 "https://deb.debian.org/debian/pool/main/l/linux-signed-amd64/$kernel" -o "$work/$kernel"
curl -fLSs --retry 3 "https://github.com/Abyss-W4tcher/volatility3-symbols/releases/download/isf-Debian-amd64-6.12.117/$symbol" -o "$work/$symbol"
(
  cd "$work"
  sha256sum --check <<'SUMS'
ca712d36790184f6ac125ce2b20ea4e2202ae6bb7817b7de268f1f0115ccda73  linux-image-6.12.117+deb13-amd64_6.12.117-1_amd64.deb
14433e131ad7acd06cbb288c2765f198fa0837c34c8db14bf0eafe2b4e70a566  Debian_6.12.117+deb13-amd64_6.12.117-1_amd64.json.xz
SUMS
)
dpkg-deb --extract "$work/$kernel" "$work/kernel"
mkdir -p "$work/initramfs/bin" "$work/initramfs/proc" "$work/initramfs/dev"
cp /bin/busybox "$work/initramfs/bin/"
ln -s busybox "$work/initramfs/bin/sleep"
cat > "$work/initramfs/init" <<'GUEST'
#!/bin/busybox sh
set -eu
/bin/busybox mount -t devtmpfs devtmpfs /dev
/bin/busybox mount -t proc proc /proc
exec >/dev/console 2>&1
/bin/sleep 1200 &
first=$!
/bin/sleep 1200 &
second=$!
for pid in "$first" "$second"; do
    until [ "$(/bin/busybox cat "/proc/$pid/comm")" = sleep ]; do /bin/sleep 0.1; done
    printf 'KOGARASU_WITNESS %s sleep\n' "$pid"
done
/bin/busybox cat /proc/version
/bin/busybox head -n 1 /proc/meminfo
printf 'KOGARASU_CAPTURE_READY\n'
wait
GUEST
chmod 755 "$work/initramfs/init"
(cd "$work/initramfs" && find . -print0 | cpio --null -o -H newc | gzip > "$work/initramfs.cpio.gz")
