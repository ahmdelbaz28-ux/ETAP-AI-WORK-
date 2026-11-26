<#
.SYNOPSIS
Installs or verifies AhmedETAP CAD/BIM C# Desktop Bridge assemblies for AutoCAD and Autodesk Revit.
#>
[CmdletBinding()]
param(
    [string]$RevitVersion = "2024",
    [string]$SourceArtifactsDir = "",
    [string]$AutoCADBundleDir = "$env:APPDATA\Autodesk\ApplicationPlugins\AhmedEtapAutoCADBridge.bundle\Contents",
    [switch]$VerifyOnly,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
if (-not $SourceArtifactsDir) {
    $repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
    $SourceArtifactsDir = Join-Path $repoRoot "artifacts\cad_bim"
}
$revitAddinsDir = Join-Path $env:APPDATA "Autodesk\Revit\Addins\$RevitVersion"

function Verify-Checksum {
    param([string]$ArtifactPath, [string]$ChecksumFile)
    if (-not (Test-Path $ChecksumFile)) {
        throw "Checksum manifest missing (fail-closed): $ChecksumFile"
    }
    $leaf = Split-Path $ArtifactPath -Leaf
    $expectedLine = Get-Content $ChecksumFile | Where-Object { $_ -match "\b$([regex]::Escape($leaf))$" } | Select-Object -First 1
    if (-not $expectedLine) {
        throw "Checksum entry missing for '$leaf' in $ChecksumFile"
    }
    $expectedHash = ($expectedLine -split '\s+')[0].Trim().ToUpperInvariant()
    $actualHash = (Get-FileHash -Path $ArtifactPath -Algorithm SHA256).Hash.ToUpperInvariant()
    if ($expectedHash -ne $actualHash) {
        throw "SHA-256 verification failed for '$leaf': expected $expectedHash, got $actualHash"
    }
    Write-Output "[OK] SHA-256 verified for $leaf"
}

if ($Uninstall) {
    $revitDll = Join-Path $revitAddinsDir "BazSparkRevitBridge.dll"
    $revitAddin = Join-Path $revitAddinsDir "BazSparkRevitBridge.addin"
    $acadDll = Join-Path $AutoCADBundleDir "AhmedEtapAutoCADBridge.dll"
    foreach ($item in @($revitDll, $revitAddin, $acadDll)) {
        if (Test-Path $item) {
            Remove-Item $item -Force
            Write-Output "[REMOVED] $item"
        }
    }
    exit 0
}

$checksumPath = Join-Path $SourceArtifactsDir "CHECKSUMS.sha256"
$acadSrc = Join-Path $SourceArtifactsDir "AhmedEtapAutoCADBridge.dll"
$revitSrc = Join-Path $SourceArtifactsDir "BazSparkRevitBridge.dll"
$manifestSrc = Join-Path $SourceArtifactsDir "BazSparkRevitBridge.addin"

foreach ($required in @($acadSrc, $revitSrc, $manifestSrc)) {
    if (-not (Test-Path $required)) {
        throw "Required bridge artifact not found: $required"
    }
    Verify-Checksum -ArtifactPath $required -ChecksumFile $checksumPath
}

if ($VerifyOnly) {
    Write-Output "[PASS] VerifyOnly completed -- all CAD/BIM bridge artifacts intact."
    exit 0
}

New-Item -ItemType Directory -Path $AutoCADBundleDir -Force | Out-Null
New-Item -ItemType Directory -Path $revitAddinsDir -Force | Out-Null

Copy-Item $acadSrc (Join-Path $AutoCADBundleDir "AhmedEtapAutoCADBridge.dll") -Force
Copy-Item $revitSrc (Join-Path $revitAddinsDir "BazSparkRevitBridge.dll") -Force
Copy-Item $manifestSrc (Join-Path $revitAddinsDir "BazSparkRevitBridge.addin") -Force

Write-Output "[INSTALLED] AutoCAD Bridge -> $AutoCADBundleDir"
Write-Output "[INSTALLED] Revit Bridge -> $revitAddinsDir"
