# Ordinary archive import fixtures

The five `test_read_format_*` files are the original binary bytes from
libarchive's BSD-licensed test suite, commit
[`7f53fce04e4e672230f4eb80b219af17975e4f83`](https://github.com/libarchive/libarchive/tree/7f53fce04e4e672230f4eb80b219af17975e4f83/libarchive/test)
(v3.8.2), decoded from the upstream `.uu` (uuencoded) files. Their independent
expected text and file counts come from
`test_read_format_cab.c` (store, MSZIP and LZX) and
`test_read_format_cpio_svr4_{gzip,bzip2}_rpm.c` (RPM sample payloads).
They contain only ordinary generated sample files. See `LICENSE-libarchive`.

`synthetic.xar` and `synthetic.arj` were generated for this qualification from
three local dummy files, with no user data:

* `alpha.csv` — `Asset,Count\nNorth,1\nSouth,2\n`
* `nested/B sample.csv` — `Asset,Count\nEast,3\n`
* `empty.txt` — zero bytes

The XAR was written using system libarchive's `archive_write_set_format_xar`
and regular file entries (mode 0644, fixed member mtime 1700000000); the writer
adds the directory and has its own TOC metadata. The ARJ was written using
Debian `arj_3.10.22-28_amd64.deb`'s `arj a -y` in the dummy files' folder.

SHA-256 (binary fixture files):
    0672797c111fca020fefe1b4b86de410f0eed36b52482a5bd282527392124d0e  test_read_format_cab_1.cab
    c1a19b9c5f0d185079292ebb7ac0378e773d5ffd92e3b118c111178200064d85  test_read_format_cab_2.cab
    e0e679fc38b64ee633dd9d162518f498f70252a10b7670ec7932dfe750cbcea8  test_read_format_cab_3.cab
    d652b81accaeaf5761b807971fd9ca75f00ebaeefad237a80f08f7764a24b66c  test_read_format_cpio_svr4_bzip2_rpm.rpm
    dcc4f3ab933335bf3822d94079fdf4f0b7ac4c65773ca8e9a973a1cec7c553d6  test_read_format_cpio_svr4_gzip_rpm.rpm
    930c968d6b32eef1d1094f70444824211518a02b63203a4e0c73f26641a970f3  synthetic.arj
    4f1e90f6048a2761f062086e57808bb7ab7d0d0b34a793dd3eac899e52de13b9  synthetic.xar

`synthetic.deb` is an actual local package produced by
`dpkg-deb --build --root-owner-group package capture.deb`. It contains an
ordinary package control file and `usr/share/audit/table.csv` with the same
CSV bytes as alpha.csv above. It has no installation scripts and is only
read as archive data (never installed or executed).
    be0614980410bfa495f91dc9709af3c4759bc017eae4e6dcf6c25504ba651832  synthetic.deb
