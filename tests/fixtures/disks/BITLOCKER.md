# Synthetic BitLocker FAT volume

`bitlocker-fat.E01` uses the public recovery-password test volume from
[Dissect FVE 4.6](https://github.com/fox-it/dissect.fve/tree/c03d2dc5ece7a53cb6ef76c3567d63e6c9ab12ee/tests).
The upstream test volume is from the Dissect Team at Fox-IT, part of NCC Group.
The upstream gzip at `tests/_data/bde/recovery_password.bin.gz` has SHA-256
`9999adc2a6d1c8b0248974236f4d0a0d4fe9be45d77ebab041865289c6eef00e`.
The corresponding published test password is in `tests/bde/test_bde.py`.
This fixture carries the upstream AGPL-3.0-or-later license, reproduced in
[NTFS-LICENSE.txt](NTFS-LICENSE.txt).

The upstream volume has BitLocker metadata and selected encrypted sectors. Its NTFS
filesystem is incomplete. To exercise navigation and collection, the first 64 logical
sectors were replaced with the FAT12 filesystem from `tests/core/test_disk.py:fat_image`.
The FAT boot sector's 16-bit sector count at offset 19 was set to 64.
Each 512-byte sector was encrypted using the test volume's AES-XTS cipher and its
physical sector index. Logical sectors below the virtualized sector count use the
virtualized block offset from the BitLocker metadata. All other sectors and the
recovery-password protector are preserved. The FAT includes `VAR/LOG/AUTH.LOG`.

The synthetic raw volume has SHA-256
`760f93323efefcdbb256668ee49551b51149431866a9d9cd48b940d6855e6b6c`.


The raw volume was wrapped with libewf 20140816 using
`ewfacquirestream -q -c best -t bitlocker-fat < volume.img`.
The E01 container has SHA-256
`661eddde85efaf62926b3eec56bbf357501fb706b9b634946f9fc6a201bf9e16`.
