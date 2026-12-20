[CmdletBinding()]
param(
    [string]$Python = "python",
    [string]$Out = "artifacts/qualification-remaining/windows",
    [string]$ExpectedHead = $env:GITHUB_SHA
)

# Only run on a disposable Windows machine. The SMB test creates and removes its
# own localhost share; enabling it is an explicit decision in the calling job.
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $false
Set-StrictMode -Version Latest

if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw "The remaining Windows checks require native Windows."
}
if ($env:FIREBLADE_TEST_SMB -ne "1") {
    throw "Set FIREBLADE_TEST_SMB=1 only on a disposable Windows runner."
}

$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "../.."))
$output = if ([IO.Path]::IsPathRooted($Out)) {
    [IO.Path]::GetFullPath($Out)
} else {
    [IO.Path]::GetFullPath((Join-Path $repoRoot $Out))
}
New-Item -ItemType Directory -Path $output -Force | Out-Null
$runtimePath = Join-Path $output "windows-runtime.json"
$evidence = [ordered]@{
    schema = 1
    scope = "windows"
    started_utc = [DateTime]::UtcNow.ToString("o")
    status = "preparing"
    expected_head = $ExpectedHead
    github_run_id = $env:GITHUB_RUN_ID
    github_run_attempt = $env:GITHUB_RUN_ATTEMPT
    github_server_url = $env:GITHUB_SERVER_URL
    github_repository = $env:GITHUB_REPOSITORY
    runner_name = $env:RUNNER_NAME
    runner_os = $env:RUNNER_OS
    runner_arch = $env:RUNNER_ARCH
    runner_environment = $env:RUNNER_ENVIRONMENT
    image_os = $env:ImageOS
    image_version = $env:ImageVersion
    powershell = $PSVersionTable.PSVersion.ToString()
}

function Invoke-Checked {
    param(
        [Parameter(Mandatory)][string]$File,
        [string[]]$Arguments = @(),
        [Parameter(Mandatory)][string]$Log
    )
    & $File @Arguments 2>&1 | Tee-Object -FilePath $Log
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code ${LASTEXITCODE}: $File $($Arguments -join ' ')"
    }
}

Push-Location $repoRoot
try {
    $head = (& git rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0) { throw "Cannot identify the checked-out Git HEAD." }
    $evidence.head = $head
    $evidence.tree = (& git rev-parse 'HEAD^{tree}').Trim()
    if ($LASTEXITCODE -ne 0) { throw "Cannot identify the checked-out Git tree." }
    if ($ExpectedHead -and $head -ne $ExpectedHead) {
        throw "HEAD $head does not match expected commit $ExpectedHead."
    }
    & git diff --quiet HEAD --
    if ($LASTEXITCODE -ne 0) { throw "Tracked files differ from HEAD before qualification." }

    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    $isAdministrator = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    $evidence.identity = $identity.Name
    $evidence.administrator = $isAdministrator
    if (-not $isAdministrator) { throw "The native SMB test requires an elevated Windows account." }
    $operatingSystem = Get-CimInstance Win32_OperatingSystem
    $evidence.windows = [ordered]@{
        caption = $operatingSystem.Caption
        version = $operatingSystem.Version
        build = $operatingSystem.BuildNumber
        architecture = $operatingSystem.OSArchitecture
        culture = (Get-Culture).Name
        system_locale = (Get-WinSystemLocale).Name
    }

    $longPathsKey = "HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem"
    $previousLongPaths = [Microsoft.Win32.Registry]::GetValue(
        "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\FileSystem", "LongPathsEnabled", $null
    )
    New-ItemProperty -Path $longPathsKey -Name LongPathsEnabled -PropertyType DWord -Value 1 -Force | Out-Null
    $evidence.long_paths = [ordered]@{
        before = $previousLongPaths
        enabled = (Get-ItemPropertyValue -Path $longPathsKey -Name LongPathsEnabled)
    }
    if ($evidence.long_paths.enabled -ne 1) { throw "Windows long paths are not enabled." }

    Get-Command New-SmbShare, Remove-SmbShare -ErrorAction Stop | Out-Null
    Start-Service LanmanServer
    Start-Service LanmanWorkstation
    $evidence.smb = @(
        Get-Service LanmanServer, LanmanWorkstation |
            Select-Object Name, @{Name = "status"; Expression = { $_.Status.ToString() }}
    )
    if (@($evidence.smb | Where-Object status -ne "Running").Count -ne 0) {
        throw "The native SMB client and server services must both be running."
    }

    $installedSevenZip = @(
        @($env:ProgramFiles, ${env:ProgramFiles(x86)}) |
            Where-Object { $_ } |
            ForEach-Object { Join-Path $_ "7-Zip/7z.exe" } |
            Where-Object { Test-Path -LiteralPath $_ -PathType Leaf }
    )
    if ($installedSevenZip.Count -eq 0) {
        $choco = (Get-Command choco -ErrorAction Stop).Source
        Invoke-Checked -File $choco -Arguments @("install", "7zip", "--yes", "--no-progress") -Log (Join-Path $output "7zip-install.log")
        $installedSevenZip = @(
            @($env:ProgramFiles, ${env:ProgramFiles(x86)}) |
                Where-Object { $_ } |
                ForEach-Object { Join-Path $_ "7-Zip/7z.exe" } |
                Where-Object { Test-Path -LiteralPath $_ -PathType Leaf }
        )
    }
    if ($installedSevenZip.Count -eq 0) { throw "A real system installation of Windows 7-Zip is required." }
    $sevenZip = $installedSevenZip[0]
    $makecab = Join-Path $env:SystemRoot "System32/makecab.exe"
    $tar = Join-Path $env:SystemRoot "System32/tar.exe"
    foreach ($tool in @($sevenZip, $makecab, $tar)) {
        if (-not (Test-Path -LiteralPath $tool -PathType Leaf)) { throw "Required native archive tool is missing: $tool" }
    }
    $evidence.archive_tools = @(
        foreach ($tool in @($sevenZip, $makecab, $tar)) {
            [ordered]@{
                path = $tool
                version = (Get-Item -LiteralPath $tool).VersionInfo.FileVersion
                sha256 = (Get-FileHash -LiteralPath $tool -Algorithm SHA256).Hash.ToLowerInvariant()
            }
        }
    )
    Invoke-Checked -File $sevenZip -Arguments @("i") -Log (Join-Path $output "7zip-version.log")
    Invoke-Checked -File $tar -Arguments @("--version") -Log (Join-Path $output "tar-version.log")

    $frameworkRelease = Get-ItemPropertyValue -Path "HKLM:\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full" -Name Release
    $evidence.net_framework_release = $frameworkRelease
    if ($frameworkRelease -lt 528040) { throw "The legacy reader must run on real .NET Framework 4.8 or later." }
    $dotnet = (Get-Command dotnet -ErrorAction Stop).Source
    $env:FIREBLADE_DOTNET = $dotnet
    Invoke-Checked -File $dotnet -Arguments @("--info") -Log (Join-Path $output "dotnet-info.log")
    Invoke-Checked -File $dotnet -Arguments @("msbuild", "-version", "-nologo") -Log (Join-Path $output "msbuild-version.log")
    $evidence.dotnet = $dotnet

    $pythonPath = (Get-Command $Python -ErrorAction Stop).Source
    $env:PYTHONUTF8 = "1"
    $env:PYTHONPATH = (Join-Path $repoRoot "src") + [IO.Path]::PathSeparator + $repoRoot
    $env:QT_QPA_PLATFORM = "windows"
    $env:FIREBLADE_LANGUAGE = "fr"
    # This calls the actual Windows API and the built-in OEM codec. Changing the
    # console code page or replacing GetOEMCP would not qualify the skipped test.
    $pythonProbe = @'
import codecs
import ctypes
import importlib.metadata
import json
import os
import platform
import sys
from pathlib import Path

if os.name != "nt" or sys.platform != "win32" or platform.system() != "Windows":
    raise SystemExit("Native Windows Python is required")
if sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
    raise SystemExit("Qualification requires 64-bit Python 3.12")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetOEMCP.argtypes = []
kernel32.GetOEMCP.restype = ctypes.c_uint
oem_code_page = kernel32.GetOEMCP()
encoded = "\u00a0".encode("oem", errors="strict")
if encoded.decode("oem", errors="strict") != "\u00a0":
    raise SystemExit("The real Windows OEM code page cannot round-trip NBSP")
if encoded != "\u00a0".encode(f"cp{oem_code_page}", errors="strict"):
    raise SystemExit("The OEM codec does not match the native Windows code page")
from fireblade.core import external_archives
decoder = Path(external_archives.tool("7zz"))
if not decoder.samefile(sys.argv[1]):
    raise SystemExit("Archive tests must use the installed Windows 7-Zip")
print(json.dumps({
    "executable": sys.executable,
    "version": sys.version,
    "platform": platform.platform(),
    "os_name": os.name,
    "sys_platform": sys.platform,
    "oem_code_page": oem_code_page,
    "oem_codec": codecs.lookup("oem").name,
    "nbsp_oem_hex": encoded.hex(),
    "archive_decoder": str(decoder.resolve()),
    "packages": {name: importlib.metadata.version(name) for name in (
        "pytest", "PySide6-Essentials", "duckdb", "fastapi", "httpx"
    )},
}))
'@
    $probeJson = & $pythonPath -c $pythonProbe $sevenZip
    if ($LASTEXITCODE -ne 0) { throw "Native Windows Python/OEM/archive preflight failed." }
    $evidence.python = $probeJson | ConvertFrom-Json
    Invoke-Checked -File $pythonPath -Arguments @("-m", "pip", "freeze", "--all") -Log (Join-Path $output "python-packages.txt")

    & (Join-Path $PSScriptRoot "release_0181_bsdtar.ps1") -Python $pythonPath -EvidenceOut (Join-Path $output "native-bsdtar")
    if (-not $env:FIREBLADE_BSDTAR) { throw "The native LZMA-capable bsdtar backend was not configured." }
    $evidence.native_bsdtar = [ordered]@{
        path = $env:FIREBLADE_BSDTAR
        sha256 = (Get-FileHash -LiteralPath $env:FIREBLADE_BSDTAR -Algorithm SHA256).Hash.ToLowerInvariant()
    }

    # Preserve the actual native decoder inputs and outputs for the strict solid
    # archive test. This diagnostic never changes decoder selection or test code.
    $solidArchiveProbe = @'
import dataclasses
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import traceback
from contextlib import ExitStack
from pathlib import Path

from fireblade.core import archives, external_archives, solid_archives

if os.name != "nt" or sys.platform != "win32":
    raise SystemExit("The solid archive diagnostic requires native Windows")
folder = Path(sys.argv[1]) / "solid-7zip-diagnostic"
folder.mkdir()
seven_zip = external_archives.tool("7zz")
native_tar = solid_archives._system_bsdtar("7zip")
report = {
    "diagnostic_only": True,
    "seven_zip": seven_zip,
    "selected_bsdtar": str(native_tar) if native_tar else None,
    "configured_bsdtar": os.environ.get("FIREBLADE_BSDTAR"),
    "path_tar": shutil.which("tar"),
    "path_bsdtar": shutil.which("bsdtar"),
    "commands": {},
    "verification_events": [],
}
try:
    report["generic_bsdtar_discovery"] = external_archives.tool("bsdtar")
except ValueError as error:
    report["generic_bsdtar_discovery_error"] = str(error)

def capture(name, arguments):
    completed = subprocess.run(arguments, cwd=folder, capture_output=True, timeout=60)
    (folder / (name + ".stdout")).write_bytes(completed.stdout)
    (folder / (name + ".stderr")).write_bytes(completed.stderr)
    report["commands"][name] = {
        "arguments": list(map(str, arguments)),
        "returncode": completed.returncode,
        "stdout_bytes": len(completed.stdout),
        "stderr_bytes": len(completed.stderr),
    }
    return completed

def trace_verified(frame, event, argument):
    if frame.f_code is solid_archives._verified_members.__code__:
        if event == "return":
            report["verification_events"].append({
                "event": event,
                "line": frame.f_lineno,
                "returned": "verified_reader" if callable(argument) else repr(argument),
            })
        elif event == "exception":
            report["verification_events"].append({
                "event": event,
                "line": frame.f_lineno,
                "type": argument[0].__name__,
                "message": str(argument[1]),
            })
    return trace_verified

try:
    expected = {"tree/empty": b""}
    (folder / "tree/sub").mkdir(parents=True)
    (folder / "tree/empty").touch()
    for number in range(20):
        name = f"tree/sub/file-{number:02}.txt"
        expected[name] = f"Data {number:02} ".encode() * 1100
        (folder / name).write_bytes(expected[name])
    source = folder / "solid.7z"
    created = capture("7zip-create", [seven_zip, "a", "-t7z", "-ms=on", source, "tree"])
    created.check_returncode()
    capture("7zip-listing", [
        seven_zip, "l", "-slt", "-ba", "-sccUTF-8", "-bsp0", "-bse2", "--", source
    ])
    capture("7zip-canonical", [seven_zip, "x", "-so", "-bso0", "-bsp0", "-bse2", "--", source])
    if native_tar:
        tar_arguments = [str(native_tar), "--format=gnutar", "-cf", "-", "--", "@" + str(source)]
        labelled = capture("system-tar", tar_arguments)
        (folder / "system-tar.tar").write_bytes(labelled.stdout)
        try:
            with tarfile.open(fileobj=io.BytesIO(labelled.stdout), mode="r:") as table:
                report["tar_members"] = [
                    {"name": item.name, "size": item.size, "type": item.type.decode("ascii")}
                    for item in table
                ]
        except tarfile.TarError as error:
            report["tar_read_error"] = str(error)
        code, diagnostic, spool = external_archives._run(tar_arguments, 8 * 1024**2, lambda: None)
        with spool:
            (folder / "system-tar-bounded.stdout").write_bytes(spool.read())
        (folder / "system-tar-bounded.stderr").write_bytes(diagnostic)
        report["bounded_tar_returncode"] = code
    reader = external_archives.ExternalArchive(
        source, source.name, None, lambda: None, 100, kind="7zip"
    )
    members = reader.members()
    report["members"] = [dataclasses.asdict(member) for member in members]
    sys.settrace(trace_verified)
    try:
        with ExitStack() as stack:
            verified = solid_archives._verified_members(
                reader, members, 8 * 1024**2, archives._safe, stack
            )
            report["batch_verified"] = verified is not None
            if verified is not None:
                report["verified_payloads_match"] = True
                for member in members:
                    if not member.directory:
                        with verified(member) as incoming:
                            payload = incoming.read()
                        if payload != expected[member.name.replace("\\", "/")]:
                            report["verified_payloads_match"] = False
    finally:
        sys.settrace(None)
except Exception:
    report["exception"] = traceback.format_exc()
finally:
    (folder / "diagnostic.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
print(json.dumps(report, indent=2))
'@
    Invoke-Checked -File $pythonPath -Arguments @("-c", $solidArchiveProbe, $output) -Log (Join-Path $output "solid-7zip-diagnostic.log")

    $buildRoot = Join-Path $repoRoot "build/qualification-0.18.1-windows"
    if (Test-Path -LiteralPath $buildRoot) { Remove-Item -LiteralPath $buildRoot -Recurse -Force }
    New-Item -ItemType Directory -Path $buildRoot -Force | Out-Null
    $modernOutput = Join-Path $buildRoot "modern"
    $legacyOutput = Join-Path $buildRoot "legacy"
    $fixtureOutput = Join-Path $buildRoot "legacy-fixture"
    $modernProject = Join-Path $repoRoot "src/fireblade/plugin_host/Fireblade.PluginHost.csproj"
    $legacyProject = Join-Path $repoRoot "src/fireblade/plugin_host/legacy/Fireblade.LegacyHost.csproj"
    $fixtureProject = Join-Path $repoRoot "src/fireblade/plugin_host/qa_legacy/Fixture.csproj"
    foreach ($project in @($modernProject, $legacyProject, $fixtureProject)) {
        foreach ($generated in @("bin", "obj")) {
            $generatedPath = Join-Path (Split-Path $project) $generated
            if (Test-Path -LiteralPath $generatedPath) { Remove-Item -LiteralPath $generatedPath -Recurse -Force }
        }
    }
    Invoke-Checked -File $dotnet -Arguments @(
        "publish", $modernProject, "-c", "Release", "-r", "win-x64", "--self-contained", "true",
        "-p:DebugType=none", "-p:ContinuousIntegrationBuild=true", "-p:IncludeAllContentForSelfExtract=true",
        "-o", $modernOutput, "-bl:$(Join-Path $output 'modern-host-build.binlog')"
    ) -Log (Join-Path $output "modern-host-build.log")
    Invoke-Checked -File $dotnet -Arguments @(
        "build", $legacyProject, "-c", "Release", "--no-incremental",
        "-p:DebugType=none", "-p:ContinuousIntegrationBuild=true", "-o", $legacyOutput,
        "-bl:$(Join-Path $output 'legacy-host-build.binlog')"
    ) -Log (Join-Path $output "legacy-host-build.log")
    Invoke-Checked -File $dotnet -Arguments @(
        "build", $fixtureProject, "-c", "Release", "--no-incremental",
        "-p:DebugType=none", "-p:ContinuousIntegrationBuild=true", "-o", $fixtureOutput,
        "-bl:$(Join-Path $output 'legacy-fixture-build.binlog')"
    ) -Log (Join-Path $output "legacy-fixture-build.log")

    $env:FIREBLADE_PLUGIN_HOST = Join-Path $modernOutput "Fireblade.PluginHost.exe"
    $env:FIREBLADE_LEGACY_PLUGIN_HOST = Join-Path $legacyOutput "Fireblade.LegacyHost.exe"
    $env:FIREBLADE_LEGACY_PLUGIN_FIXTURE = Join-Path $fixtureOutput "Fireblade.LegacyFixture.dll"
    foreach ($binary in @($env:FIREBLADE_PLUGIN_HOST, $env:FIREBLADE_LEGACY_PLUGIN_HOST, $env:FIREBLADE_LEGACY_PLUGIN_FIXTURE)) {
        if (-not (Test-Path -LiteralPath $binary -PathType Leaf)) { throw "Required built helper is missing: $binary" }
    }
    Invoke-Checked -File $env:FIREBLADE_PLUGIN_HOST -Arguments @("--self-test") -Log (Join-Path $output "modern-host-self-test.log")
    Invoke-Checked -File $env:FIREBLADE_LEGACY_PLUGIN_HOST -Arguments @("--self-test") -Log (Join-Path $output "legacy-host-self-test.log")
    $frameworkJson = & $env:FIREBLADE_PLUGIN_HOST framework $env:FIREBLADE_LEGACY_PLUGIN_FIXTURE
    if ($LASTEXITCODE -ne 0) { throw "The actual modern host could not inspect the legacy fixture." }
    $evidence.fixture_framework = ($frameworkJson | ConvertFrom-Json).framework
    if ($evidence.fixture_framework -ne ".NETFramework,Version=v4.8") { throw "The QA fixture must target .NET Framework 4.8." }
    $evidence.helpers = [ordered]@{
        modern = $env:FIREBLADE_PLUGIN_HOST
        legacy = $env:FIREBLADE_LEGACY_PLUGIN_HOST
        fixture = $env:FIREBLADE_LEGACY_PLUGIN_FIXTURE
    }
    $binaryHashes = @(
        Get-ChildItem -LiteralPath $buildRoot -File -Recurse | Sort-Object FullName |
            ForEach-Object {
                [ordered]@{
                    path = [IO.Path]::GetRelativePath($buildRoot, $_.FullName).Replace("\", "/")
                    bytes = $_.Length
                    sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
                }
            }
    )
    $binaryHashes | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $output "binaries-sha256.json") -Encoding utf8
    $evidence.status = "running"
    $evidence | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $runtimePath -Encoding utf8

    # The shared runner owns the single committed oracle, checks all collected
    # nodeids, and rejects any missing, duplicated, failed, errored or skipped test.
    Invoke-Checked -File $pythonPath -Arguments @(
        "-m", "scripts.qualification.release_0181", "--scope", "windows", "--out", $output
    ) -Log (Join-Path $output "qualification-runner.log")
    $evidence.status = "passed"
} catch {
    $evidence.status = "failed"
    $evidence.error = $_.Exception.ToString()
    throw
} finally {
    $evidence.finished_utc = [DateTime]::UtcNow.ToString("o")
    $evidence | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $runtimePath -Encoding utf8
    Pop-Location
}
