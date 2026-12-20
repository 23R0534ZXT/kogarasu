[CmdletBinding()]
param(
    [string]$Python = "python",
    [string]$Out = "build/qualification-0.18.1-bsdtar",
    [string]$EvidenceOut = "artifacts/qualification-remaining/windows/native-bsdtar"
)

# Build the optional native Windows 7-Zip batch backend. No executable is
# downloaded by the application, and no system executable or PATH is replaced.
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $false
Set-StrictMode -Version Latest
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or -not [Environment]::Is64BitOperatingSystem) {
    throw "The bsdtar backend must be built on native 64-bit Windows."
}
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "../.."))
$buildRoot = [IO.Path]::GetFullPath([IO.Path]::Combine($repoRoot, $Out))
$proofRoot = [IO.Path]::GetFullPath([IO.Path]::Combine($repoRoot, $EvidenceOut))
New-Item -ItemType Directory -Path $proofRoot -Force | Out-Null
if (Test-Path -LiteralPath $buildRoot) { throw "Use a fresh native bsdtar build directory: $buildRoot" }
New-Item -ItemType Directory -Path $buildRoot -Force | Out-Null
$cmake = (Get-Command cmake -ErrorAction Stop).Source
$pythonPath = (Get-Command $Python -ErrorAction Stop).Source
$sources = @(
    [ordered]@{
        name = "xz-5.8.5"
        url = "https://github.com/tukaani-project/xz/releases/download/v5.8.5/xz-5.8.5.tar.gz"
        sha256 = "7393bd41ebac79c9817547f27b599a55db5574978f5902453f5a9e6665fec789"
    },
    [ordered]@{
        name = "libarchive-3.8.11"
        url = "https://github.com/libarchive/libarchive/releases/download/v3.8.11/libarchive-3.8.11.tar.gz"
        sha256 = "900fe9fc7237c2b04f090f3c3648de8fe597525771f5035016537ce2d667d12b"
    }
)
$proof = [ordered]@{
    schema = 1
    started_utc = [DateTime]::UtcNow.ToString("o")
    status = "building"
    sources = $sources
    generator = "Visual Studio 17 2022"
    architecture = "x64"
    configuration = "Release"
    linkage = "static libarchive, static liblzma, static MSVC runtime"
    commands = @()
}

function Invoke-BuildChecked {
    param([string[]]$Arguments, [string]$LogName)
    $script:proof.commands += ,(@($cmake) + $Arguments)
    & $cmake @Arguments 2>&1 | Tee-Object -FilePath (Join-Path $proofRoot $LogName)
    if ($LASTEXITCODE -ne 0) { throw "CMake command failed with exit code ${LASTEXITCODE}: $($Arguments -join ' ')" }
}

try {
    Invoke-BuildChecked -Arguments @("--version") -LogName "cmake-version.log"
    foreach ($source in $sources) {
        $download = Join-Path $buildRoot ($source.name + ".tar.gz")
        Invoke-WebRequest -Uri $source.url -OutFile $download
        $actual = (Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $source.sha256) { throw "Source checksum mismatch: $($source.url)" }
    }
    # Python's data filter rejects traversal and unsafe link targets. The source
    # archives have already matched the pinned upstream release digests.
    $extract = @'
import sys
import tarfile
from pathlib import Path
folder = Path(sys.argv[1])
for path in sorted(folder.glob("*.tar.gz")):
    with tarfile.open(path, "r:gz") as archive:
        archive.extractall(folder, filter="data")
'@
    & $pythonPath -c $extract $buildRoot
    if ($LASTEXITCODE -ne 0) { throw "Verified native source extraction failed." }

    $prefix = Join-Path $buildRoot "xz-install"
    $xzBuild = Join-Path $buildRoot "xz-build"
    $archiveBuild = Join-Path $buildRoot "libarchive-build"
    Invoke-BuildChecked -Arguments @(
        "-S", (Join-Path $buildRoot "xz-5.8.5"), "-B", $xzBuild,
        "-G", "Visual Studio 17 2022", "-A", "x64",
        "-DCMAKE_INSTALL_PREFIX=$prefix", "-DCMAKE_INSTALL_LIBDIR=lib",
        "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded", "-DBUILD_SHARED_LIBS=OFF",
        "-DBUILD_TESTING=OFF", "-DXZ_NLS=OFF", "-DXZ_DOC=OFF",
        "-DXZ_TOOL_XZ=OFF", "-DXZ_TOOL_XZDEC=OFF", "-DXZ_TOOL_LZMADEC=OFF",
        "-DXZ_TOOL_LZMAINFO=OFF", "-DXZ_TOOL_SCRIPTS=OFF"
    ) -LogName "xz-configure.log"
    Invoke-BuildChecked -Arguments @("--build", $xzBuild, "--config", "Release", "--parallel", "2") -LogName "xz-build.log"
    Invoke-BuildChecked -Arguments @("--install", $xzBuild, "--config", "Release") -LogName "xz-install.log"
    $lzmaLibrary = Join-Path $prefix "lib/lzma.lib"
    if (-not (Test-Path -LiteralPath $lzmaLibrary -PathType Leaf)) { throw "The static x64 liblzma build is missing." }
    Invoke-BuildChecked -Arguments @(
        "-S", (Join-Path $buildRoot "libarchive-3.8.11"), "-B", $archiveBuild,
        "-G", "Visual Studio 17 2022", "-A", "x64",
        "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded", "-DMSVC_USE_STATIC_CRT=ON",
        "-DBUILD_SHARED_LIBS=OFF", "-DENABLE_TAR=ON", "-DENABLE_TAR_SHARED=OFF",
        "-DENABLE_CPIO=OFF", "-DENABLE_CAT=OFF", "-DENABLE_UNZIP=OFF",
        "-DENABLE_TEST=OFF", "-DBUILD_TESTING=OFF", "-DENABLE_LZMA=ON",
        "-DLIBLZMA_INCLUDE_DIR=$(Join-Path $prefix 'include')", "-DLIBLZMA_LIBRARY=$lzmaLibrary",
        "-DENABLE_ZLIB=OFF", "-DENABLE_BZip2=OFF", "-DENABLE_LZ4=OFF",
        "-DENABLE_ZSTD=OFF", "-DENABLE_LZO=OFF", "-DENABLE_LIBB2=OFF",
        "-DENABLE_OPENSSL=OFF", "-DENABLE_MBEDTLS=OFF", "-DENABLE_NETTLE=OFF",
        "-DENABLE_LIBXML2=OFF", "-DENABLE_BSDXML=OFF", "-DENABLE_EXPAT=OFF",
        "-DENABLE_WIN32_XMLLITE=OFF", "-DENABLE_ICONV=OFF", "-DENABLE_PCREPOSIX=OFF",
        "-DENABLE_PCRE2POSIX=OFF", "-DENABLE_LIBGCC=OFF"
    ) -LogName "libarchive-configure.log"
    Invoke-BuildChecked -Arguments @("--build", $archiveBuild, "--config", "Release", "--target", "bsdtar", "--parallel", "2") -LogName "libarchive-build.log"
    $binary = Join-Path $archiveBuild "bin/Release/bsdtar.exe"
    if (-not (Test-Path -LiteralPath $binary -PathType Leaf)) { throw "The native bsdtar executable is missing." }
    $version = & $binary --version
    if ($LASTEXITCODE -ne 0) { throw "The native bsdtar executable did not run." }
    if ($version -notmatch 'libarchive 3\.8\.11' -or $version -notmatch 'liblzma/5\.8\.5') {
        throw "The native backend must report the pinned libarchive and liblzma versions: $version"
    }
    $proof.version = $version
    $proof.binary = $binary
    $proof.binary_sha256 = (Get-FileHash -LiteralPath $binary -Algorithm SHA256).Hash.ToLowerInvariant()
    $proof.liblzma_sha256 = (Get-FileHash -LiteralPath $lzmaLibrary -Algorithm SHA256).Hash.ToLowerInvariant()
    Copy-Item -LiteralPath (Join-Path $xzBuild "CMakeCache.txt") -Destination (Join-Path $proofRoot "xz-CMakeCache.txt")
    Copy-Item -LiteralPath (Join-Path $archiveBuild "CMakeCache.txt") -Destination (Join-Path $proofRoot "libarchive-CMakeCache.txt")
    Copy-Item -LiteralPath (Join-Path $buildRoot "libarchive-3.8.11/COPYING") -Destination (Join-Path $proofRoot "libarchive-COPYING.txt")
    Copy-Item -LiteralPath (Join-Path $buildRoot "xz-5.8.5/COPYING") -Destination (Join-Path $proofRoot "xz-COPYING.txt")
    Copy-Item -LiteralPath (Join-Path $buildRoot "xz-5.8.5/COPYING.0BSD") -Destination (Join-Path $proofRoot "xz-COPYING.0BSD.txt")
    $env:FIREBLADE_BSDTAR = $binary
    $proof.status = "built"
    Write-Output "FIREBLADE_BSDTAR=$binary"
    Write-Output $version
} catch {
    $proof.status = "failed"
    $proof.error = $_.Exception.ToString()
    throw
} finally {
    $proof.finished_utc = [DateTime]::UtcNow.ToString("o")
    $proof | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $proofRoot "build.json") -Encoding utf8
}
