param(
    [switch]$Test,
    [string]$SdkScript = $env:VIDEO_REPAIR_SDK_SCRIPT
)

$ErrorActionPreference = 'Stop'

function Test-VideoRepairToolchain {
    $vrLinker = Get-Command link.exe -ErrorAction SilentlyContinue
    if (-not $vrLinker) { return $false }
    $vrLibraryFolders = @($env:LIB -split ';' | Where-Object { $_ })
    $vrKernelFound = $false
    $vrUcrtFound = $false
    foreach ($vrLibraryFolder in $vrLibraryFolders) {
        if (Test-Path -LiteralPath (Join-Path $vrLibraryFolder 'kernel32.lib')) { $vrKernelFound = $true }
        if (Test-Path -LiteralPath (Join-Path $vrLibraryFolder 'ucrt.lib')) { $vrUcrtFound = $true }
    }
    return ($vrKernelFound -and $vrUcrtFound)
}

function Import-VideoRepairSystemToolchain {
    $vrVswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (-not (Test-Path -LiteralPath $vrVswhere)) { return }
    $vrInstallation = & $vrVswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (-not $vrInstallation) { return }
    $vrDevShell = Join-Path ($vrInstallation | Select-Object -First 1) 'Common7\Tools\Launch-VsDevShell.ps1'
    if (Test-Path -LiteralPath $vrDevShell) {
        & $vrDevShell -Arch amd64 -HostArch amd64 -SkipAutomaticLocation
    }
}

if ($SdkScript) {
    $vrExplicitSdk = (Resolve-Path -LiteralPath $SdkScript).Path
    Write-Output "Loading explicitly configured SDK environment: $vrExplicitSdk"
    . $vrExplicitSdk
} elseif (-not (Test-VideoRepairToolchain)) {
    Import-VideoRepairSystemToolchain
    if (-not (Test-VideoRepairToolchain)) {
        # Reuse an optional workspace-provided portable toolchain. No shared
        # project path is required; VIDEO_REPAIR_SDK_SCRIPT is the explicit
        # way to select a different portable SDK on another computer.
        $vrCandidates = @((Join-Path $PSScriptRoot 'tools\Use-PortableWindowsSdk.ps1'))
        $vrWorkspace = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
        $vrSharedRuntime = Join-Path $vrWorkspace '_runtime'
        if (Test-Path -LiteralPath $vrSharedRuntime) {
            foreach ($vrRuntimeFolder in (Get-ChildItem -LiteralPath $vrSharedRuntime -Directory)) {
                $vrCandidates += Join-Path $vrRuntimeFolder.FullName 'Use-PortableWindowsSdk.ps1'
            }
        }
        foreach ($vrCandidate in $vrCandidates) {
            if (Test-Path -LiteralPath $vrCandidate) {
                Write-Output "Loading available portable SDK environment: $vrCandidate"
                . $vrCandidate
                if (Test-VideoRepairToolchain) { break }
            }
        }
    }
}

if (-not (Test-VideoRepairToolchain)) {
    throw 'MSVC x64 linker and Windows SDK libraries were not found. Install the Visual Studio Desktop C++ workload with Windows SDK, run a Developer PowerShell, or set VIDEO_REPAIR_SDK_SCRIPT to a trusted portable SDK environment script.'
}
if (-not (Get-Command cargo.exe -ErrorAction SilentlyContinue)) {
    throw 'cargo.exe was not found. Install the Rust x86_64-pc-windows-msvc toolchain.'
}

Push-Location $PSScriptRoot
try {
    & cargo.exe build --release --locked
    if ($LASTEXITCODE -ne 0) { throw "Rust release build failed: $LASTEXITCODE" }
    if ($Test) {
        & cargo.exe test --locked
        if ($LASTEXITCODE -ne 0) { throw "Rust tests failed: $LASTEXITCODE" }
    }
    $vrTargetRoot = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { Join-Path $PSScriptRoot 'target' }
    Write-Output ('Rust desktop executable: ' + (Join-Path $vrTargetRoot 'release\VideoRepair.exe'))
} finally {
    Pop-Location
}
