The synthetic RPM contains two regular text files from the included spec. Debian
rpmbuild 4.20.1 produced it with the XZ payload selection below. The package
contains no installation scripts. The import qualification reads its bytes.

    cp qualification.spec.txt qualification.spec
    rpmbuild -bb --define '_binary_payload w6.xzdio' qualification.spec

The SHA-256 of the retained build is
`4563cc1a7b1191ca0b85299f4cb5669a80e53dcc1f114a91072da186c508a273`.

Both ZIP fixtures contain 20 copies of the syslog line used in the test as
`Logs/auth.log` (method 93), followed by one stored `Logs/syslog` record.

- CPython 3.14.10's `zipfile.ZipFile.writestr` wrote `zstd.zip` using
  `ZIP_ZSTANDARD` with fixed 1980 ZIP timestamps. SHA-256
  `7b4100dbcb43e68c04564432a53fb86104bbdf4716dc919b74c7f21a144e5be3`.
- Debian libzip 1.11.3 wrote `aes-zstd.zip` using
  `zip_set_file_compression(..., 93, 0)` and
  `zip_file_set_encryption(..., ZIP_EM_AES_256, ...)` on its first member,
  with the public test password `audit-qualification-only`. SHA-256
  `361076584d8b5e77f9bf687774cf6b1fb770664120ebbc0869ca76ff52fc20bb`.
