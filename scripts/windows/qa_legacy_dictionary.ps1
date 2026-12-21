[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$RepoRoot,
    [Parameter(Mandatory)][string]$Python,
    [string]$Out = "artifacts/legacy-dictionary-targeted",
    [string]$ExpectedHead = $env:GITHUB_SHA
)

# Only the CLR4 helper build from release_0181_windows.ps1 is reused here.
# No version guard, SMB/archive provisioning, or 19-case runner is invoked.
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $false
Set-StrictMode -Version Latest
$repo = [IO.Path]::GetFullPath($RepoRoot)
$output = if ([IO.Path]::IsPathRooted($Out)) {
    [IO.Path]::GetFullPath($Out)
} else {
    [IO.Path]::GetFullPath((Join-Path $repo $Out))
}
New-Item -ItemType Directory -Path $output -Force | Out-Null
$runtimePath = Join-Path $output "runtime.json"
$node = "tests/core/test_audit_fix_ingestion_plugins.py::test_dictionary_reader_keeps_the_union_and_nonnull_types[FIREBLADE_LEGACY_PLUGIN_HOST-FIREBLADE_LEGACY_PLUGIN_FIXTURE-LegacyDictionaryReader]"
$evidence = [ordered]@{
    scope = "One exact LegacyDictionaryReader nodeid; real Windows .NET Framework 4.8"
    status = "preparing"
    started_utc = [DateTime]::UtcNow.ToString("o")
    expected_head = $ExpectedHead
    nodeid = $node
    powershell = $PSVersionTable.PSVersion.ToString()
}
$environmentNames = @(
    "FIREBLADE_DOTNET", "FIREBLADE_PLUGIN_HOST", "FIREBLADE_LEGACY_PLUGIN_HOST",
    "FIREBLADE_LEGACY_PLUGIN_FIXTURE", "PYTHONUTF8", "PYTHONPATH"
)
$savedEnvironment = @{}
foreach ($name in $environmentNames) {
    $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}

function Invoke-Checked {
    param([string]$File, [string[]]$Arguments, [string]$Log)
    & $File @Arguments 2>&1 | Tee-Object -FilePath $Log
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code ${LASTEXITCODE}: $File $($Arguments -join ' ')"
    }
}

Push-Location $repo
try {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
        throw "This target requires native Windows; it cannot qualify CLR4 under Linux."
    }
    $head = (& git rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0) { throw "Cannot identify the checked-out HEAD." }
    $evidence.head = $head
    $evidence.tree = (& git rev-parse 'HEAD^{tree}').Trim()
    if ($LASTEXITCODE -ne 0) { throw "Cannot identify the checked-out tree." }
    if ($ExpectedHead -and $head -ne $ExpectedHead) { throw "HEAD differs from ExpectedHead." }
    & git diff --quiet HEAD --
    if ($LASTEXITCODE -ne 0) { throw "Tracked files differ from HEAD before the target run." }
    $evidence.net_framework_release = Get-ItemPropertyValue -Path "HKLM:\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full" -Name Release
    if ($evidence.net_framework_release -lt 528040) { throw "Real .NET Framework 4.8 or later is required." }
    $dotnet = (Get-Command dotnet -ErrorAction Stop).Source
    $pythonPath = (Get-Command $Python -ErrorAction Stop).Source
    $env:FIREBLADE_DOTNET = $dotnet
    $env:PYTHONUTF8 = "1"
    $env:PYTHONPATH = (Join-Path $repo "src") + [IO.Path]::PathSeparator + $repo
    Invoke-Checked -File $dotnet -Arguments @("--info") -Log (Join-Path $output "dotnet-info.log")
    Invoke-Checked -File $dotnet -Arguments @("msbuild", "-version", "-nologo") -Log (Join-Path $output "msbuild-version.log")
    $pythonProbe = @'
import importlib.metadata
import json
import os
import platform
import sys
if os.name != "nt" or sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
    raise SystemExit("Native 64-bit Windows Python 3.12 is required")
print(json.dumps({"executable": sys.executable, "version": sys.version, "platform": platform.platform(), "packages": {name: importlib.metadata.version(name) for name in ("pytest", "duckdb")}}))
'@
    $pythonJson = & $pythonPath -c $pythonProbe
    if ($LASTEXITCODE -ne 0) { throw "Native Python preflight failed." }
    $evidence.python = $pythonJson | ConvertFrom-Json

    $buildRoot = Join-Path $output ("build-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $buildRoot | Out-Null
    $modernOutput = Join-Path $buildRoot "modern"
    $legacyOutput = Join-Path $buildRoot "legacy"
    $fixtureOutput = Join-Path $buildRoot "legacy-fixture"
    $modernProject = Join-Path $repo "src/fireblade/plugin_host/Fireblade.PluginHost.csproj"
    $legacyProject = Join-Path $repo "src/fireblade/plugin_host/legacy/Fireblade.LegacyHost.csproj"
    $fixtureProject = Join-Path $repo "src/fireblade/plugin_host/qa_legacy/Fixture.csproj"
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
        if (-not (Test-Path -LiteralPath $binary -PathType Leaf)) { throw "A built helper is missing: $binary" }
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
    @(
        Get-ChildItem -LiteralPath $buildRoot -File -Recurse | Sort-Object FullName |
            ForEach-Object {
                [ordered]@{
                    path = [IO.Path]::GetRelativePath($buildRoot, $_.FullName).Replace("\", "/")
                    bytes = $_.Length
                    sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
                }
            }
    ) | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $output "binaries-sha256.json") -Encoding utf8
    $evidence.status = "running"
    $evidence | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $runtimePath -Encoding utf8
    $junit = Join-Path $output "legacy-dictionary.xml"
    Invoke-Checked -File $pythonPath -Arguments @(
        "-m", "pytest", "-q", $node, "--junitxml=$junit", "--basetemp=$(Join-Path $output 'pytest-temp')"
    ) -Log (Join-Path $output "pytest.log")
    # Import only the pure exact-node JUnit verifier, never the old versioned runner.
    $verify = @'
import json
import sys
from pathlib import Path
from scripts.qualification.release_0181 import verify_junit
print(json.dumps(verify_junit(Path(sys.argv[1]), [sys.argv[2]])))
'@
    $verification = & $pythonPath -c $verify $junit $node
    if ($LASTEXITCODE -ne 0) { throw "The exact target did not pass once without skip/error/failure." }
    $verification | Set-Content -LiteralPath (Join-Path $output "verified-results.json") -Encoding utf8
    $evidence.results = @($verification | ConvertFrom-Json)
    & git diff --quiet HEAD --
    if ($LASTEXITCODE -ne 0) { throw "Tracked files changed during the target run." }
    $evidence.status = "passed"
} catch {
    $evidence.status = "failed"
    $evidence.error = $_.Exception.ToString()
    throw
} finally {
    $evidence.finished_utc = [DateTime]::UtcNow.ToString("o")
    $evidence | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $runtimePath -Encoding utf8
    foreach ($name in $environmentNames) {
        [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], "Process")
    }
    Pop-Location
}
