Release 0.18.1 qualification runs the exact remaining cases in
`config/qualification-0.18.1.json`. Missing, duplicate, skipped or failed cases
prevent a successful receipt.

On native Windows, run `release_0181_windows.ps1` with Python 3.12 x64, the .NET
SDK, CMake and Visual Studio 2022 C++ tools. A disposable elevated runner must
explicitly set `FIREBLADE_TEST_SMB=1`. The script builds the real .NET helpers and
executes all 19 Windows cases without changing them.

Windows' built-in `System32/tar.exe` can read CAB but may report
`LZMA codec is unsupported` for 7-Zip archives. The optional
`FIREBLADE_BSDTAR` setting names an absolute path to a trusted installed
`bsdtar.exe` with LZMA support. It is used only for the Windows 7-Zip batch
optimization; CAB keeps using the system TAR executable. Relative paths, missing
files and other executable names are ignored. With no usable configured backend,
the existing system decoder and verified individual-member fallback remain
available. Neither PATH nor the current evidence directory supplies this backend.

For reproducible CI, `release_0181_bsdtar.ps1` builds native x64 bsdtar from the
official libarchive 3.8.11 and XZ Utils 5.8.5 source releases after verifying their
pinned SHA256 digests. libarchive, liblzma and the MSVC runtime are linked
statically. It does not replace Windows system files or change PATH. The calling
Windows script sets `FIREBLADE_BSDTAR` only in its process environment. The
application never downloads or builds this optional dependency itself.

The Windows artifacts retain source URLs/digests, build commands, logs, CMake
caches, notices, backend hashes, real native archive listings and both decoder
outputs. The existing byte comparison, member identity checks, CRC validation,
extraction budgets and cancellation controls still apply before publication.
