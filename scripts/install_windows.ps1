<#
.SYNOPSIS
    One-click Windows installer for EprjPhys (compiled engine + JLC EDA Pro .eext).

.DESCRIPTION
    Reads release-manifest.json, downloads (or copies from -LocalDist) both
    eprjphys-engine-win-x64.zip and eprjphys.eext, verifies SHA-256 digests,
    extracts the Windows engine to %LOCALAPPDATA%\eprjphys\engines\<version>\,
    and prints instructions to import eprjphys.eext in JLC EDA Pro 4.1+.
#>
[CmdletBinding()]
param(
    [string]$LocalDist = "",
    [string]$ManifestPath = "",
    [string]$InstallRoot = "",
    [string]$DownloadDir = "",
    [switch]$SkipEngine,
    [switch]$SkipEext,
    [switch]$NoDesktopShortcut,
    [switch]$Force
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Resolve-ManifestFile {
    param(
        [string]$ExplicitPath,
        [string]$DistDir
    )
    if ($ExplicitPath) {
        if (-not (Test-Path -LiteralPath $ExplicitPath -PathType Leaf)) {
            throw "Manifest not found: $ExplicitPath"
        }
        return (Resolve-Path -LiteralPath $ExplicitPath).Path
    }

    $repoRoot = Split-Path -Parent $PSScriptRoot
    $repoManifest = Join-Path $repoRoot "release-manifest.json"
    $distManifest = if ($DistDir) { Join-Path $DistDir "release-manifest.json" } else { "" }

    if (Test-Path -LiteralPath $repoManifest -PathType Leaf) {
        $parsed = Get-Content -LiteralPath $repoManifest -Raw -Encoding UTF8 | ConvertFrom-Json
        $engineSha = ""
        if ($parsed.artifacts -and $parsed.artifacts.windows_engine) {
            $engineSha = [string]$parsed.artifacts.windows_engine.sha256
        }
        $hasDistManifest = $distManifest -and (Test-Path -LiteralPath $distManifest -PathType Leaf)
        if ($engineSha -or -not $hasDistManifest) {
            return $repoManifest
        }
        return (Resolve-Path -LiteralPath $distManifest).Path
    }

    if ($distManifest -and (Test-Path -LiteralPath $distManifest -PathType Leaf)) {
        return (Resolve-Path -LiteralPath $distManifest).Path
    }

    throw "release-manifest.json not found. Pass -ManifestPath or -LocalDist."
}

function Get-ArtifactEntry {
    param(
        [object]$Manifest,
        [string]$Key,
        [string]$FallbackFilename
    )
    $entry = $null
    if ($Manifest.artifacts) {
        $prop = $Manifest.artifacts.PSObject.Properties[$Key]
        if ($prop) {
            $entry = $prop.Value
        }
        else {
            $byName = $Manifest.artifacts.PSObject.Properties[$FallbackFilename]
            if ($byName) { $entry = $byName.Value }
        }
    }
    $ver = [string]$Manifest.version
    $tag = if ($Manifest.tag) { [string]$Manifest.tag } else { "v$ver" }
    $base = ([string]$Manifest.release_base_url).TrimEnd("/")
    $filename = $FallbackFilename
    if ($entry -and $entry.filename) {
        $filename = [string]$entry.filename
    }
    $url = ""
    if ($entry -and $entry.url) {
        $url = [string]$entry.url
    }
    elseif ($base) {
        $url = "$base/$tag/$filename"
    }
    $sha = ""
    if ($entry -and $entry.sha256) {
        $sha = ([string]$entry.sha256).Trim().ToLowerInvariant()
    }
    $entrypoint = if ($entry -and $entry.PSObject.Properties["entrypoint"] -and $entry.entrypoint) {
        [string]$entry.entrypoint
    }
    else {
        "eprjphys.exe"
    }
    return [PSCustomObject]@{
        Filename   = $filename
        Url        = $url
        Sha256     = $sha
        Entrypoint = $entrypoint
    }
}

function Verify-FileSha256 {
    param(
        [string]$Path,
        [string]$ExpectedSha256,
        [string]$Label
    )
    if (-not $ExpectedSha256) {
        throw "Manifest has no SHA-256 digest for $Label; refusing unverified installation."
    }
    $actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $ExpectedSha256.ToLowerInvariant()) {
        throw "SHA-256 mismatch for $Label. Expected $ExpectedSha256, got $actual."
    }
    Write-Host "[OK] Verified SHA-256 for $Label ($actual)"
}

function Fetch-Artifact {
    param(
        [object]$Artifact,
        [string]$DistDir,
        [string]$TargetPath
    )
    $targetParent = Split-Path -Parent $TargetPath
    if (-not (Test-Path -LiteralPath $targetParent)) {
        New-Item -ItemType Directory -Path $targetParent -Force | Out-Null
    }
    if ($DistDir) {
        $src = Join-Path $DistDir $Artifact.Filename
        if (-not (Test-Path -LiteralPath $src -PathType Leaf)) {
            throw "Artifact not found in -LocalDist: $src"
        }
        Copy-Item -LiteralPath $src -Destination $TargetPath -Force
        return $src
    }
    if (-not $Artifact.Url) {
        throw "No download URL configured for $($Artifact.Filename)."
    }
    Write-Host "[..] Downloading $($Artifact.Url) ..."
    Invoke-WebRequest -Uri $Artifact.Url -OutFile $TargetPath -UseBasicParsing
    return $Artifact.Url
}

$resolvedManifestPath = Resolve-ManifestFile -ExplicitPath $ManifestPath -DistDir $LocalDist
$manifest = Get-Content -LiteralPath $resolvedManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$version = [string]$manifest.version
if (-not $version) {
    throw "Manifest $resolvedManifestPath is missing 'version'."
}

if (-not $InstallRoot) {
    if (-not $env:LOCALAPPDATA) {
        throw "LOCALAPPDATA environment variable is not set; pass -InstallRoot."
    }
    $InstallRoot = Join-Path $env:LOCALAPPDATA "eprjphys"
}
if (-not $DownloadDir) {
    $DownloadDir = Join-Path $InstallRoot "releases\v$version"
}

Write-Host "EprjPhys Windows Installer (version $version)"
Write-Host "  Manifest    : $resolvedManifestPath"
Write-Host "  InstallRoot : $InstallRoot"

$engineExePath = ""
$eextPath = ""

if (-not $SkipEngine) {
    $engineArt = Get-ArtifactEntry `
        -Manifest $manifest `
        -Key "windows_engine" `
        -FallbackFilename "eprjphys-engine-win-x64.zip"
    $engineDir = Join-Path $InstallRoot "engines\$version"
    $markerPath = Join-Path $engineDir ".facade-installed.json"
    $needsInstall = $true

    if (-not $Force -and (Test-Path -LiteralPath $markerPath -PathType Leaf)) {
        $marker = Get-Content -LiteralPath $markerPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $existingExe = Get-ChildItem -Path $engineDir -Filter $engineArt.Entrypoint `
            -Recurse -File -ErrorAction SilentlyContinue | Select-Object -First 1
        $markerSha = if ($marker.sha256) {
            ([string]$marker.sha256).ToLowerInvariant()
        } else { "" }
        if ($existingExe -and $markerSha -and $markerSha -eq $engineArt.Sha256) {
            $engineExePath = $existingExe.FullName
            $needsInstall = $false
            Write-Host "[OK] Engine $version already installed at $engineExePath"
        }
    }

    if ($needsInstall) {
        $zipName = "eprjphys-engine-" + [guid]::NewGuid().ToString("N") + ".zip"
        $tempZip = Join-Path ([System.IO.Path]::GetTempPath()) $zipName
        try {
            $sourceDesc = Fetch-Artifact `
                -Artifact $engineArt -DistDir $LocalDist -TargetPath $tempZip
            Verify-FileSha256 `
                -Path $tempZip -ExpectedSha256 $engineArt.Sha256 -Label $engineArt.Filename
            if (Test-Path -LiteralPath $engineDir) {
                Remove-Item -LiteralPath $engineDir -Recurse -Force
            }
            New-Item -ItemType Directory -Path $engineDir -Force | Out-Null
            Expand-Archive -LiteralPath $tempZip -DestinationPath $engineDir -Force
            $foundExe = Get-ChildItem -Path $engineDir -Filter $engineArt.Entrypoint `
                -Recurse -File | Select-Object -First 1
            if (-not $foundExe) {
                $missing = $engineArt.Entrypoint
                throw "Extracted archive to $engineDir, but $missing was not found."
            }
            $engineExePath = $foundExe.FullName
            $markerObj = [ordered]@{
                version  = $version
                filename = $engineArt.Filename
                sha256   = $engineArt.Sha256
                source   = $sourceDesc
            }
            $markerJson = $markerObj | ConvertTo-Json -Depth 4
            Set-Content -LiteralPath $markerPath -Value $markerJson -Encoding UTF8
            Write-Host "[OK] Installed Windows engine to $engineDir"
        }
        finally {
            if (Test-Path -LiteralPath $tempZip) {
                Remove-Item -LiteralPath $tempZip -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

if (-not $SkipEext) {
    $eextArt = Get-ArtifactEntry `
        -Manifest $manifest `
        -Key "jlc_extension" `
        -FallbackFilename "eprjphys.eext"
    $eextPath = Join-Path $DownloadDir $eextArt.Filename
    Fetch-Artifact -Artifact $eextArt -DistDir $LocalDist -TargetPath $eextPath | Out-Null
    Verify-FileSha256 -Path $eextPath -ExpectedSha256 $eextArt.Sha256 -Label $eextArt.Filename
    Write-Host "[OK] Saved JLC EDA Pro extension to $eextPath"
}

$shortcutPath = ""
if ($engineExePath -and -not $NoDesktopShortcut) {
    try {
        $desktop = [Environment]::GetFolderPath("Desktop")
        if ($desktop) {
            $engineFolder = Split-Path -Parent $engineExePath
            $shortcutPath = Join-Path $desktop "EprjPhys Engine.lnk"
            $shell = New-Object -ComObject WScript.Shell
            $lnk = $shell.CreateShortcut($shortcutPath)
            $lnk.TargetPath = $engineExePath
            $lnk.WorkingDirectory = $engineFolder
            $lnk.Description = "Start the EprjPhys local engine in the background"
            $lnk.Save()
            Write-Host "[OK] Desktop shortcut: $shortcutPath"
        }
    }
    catch {
        $shortcutPath = ""
        Write-Host "[..] Could not create a desktop shortcut: $($_.Exception.Message)"
    }
}

Write-Host ""
Write-Host "Next steps:"
if ($engineExePath) {
    if ($shortcutPath) {
        Write-Host "  1. Double-click 'EprjPhys Engine' on your desktop to start the local engine."
    } else {
        Write-Host "  1. Double-click eprjphys.exe to start the local engine in the background:"
        Write-Host "     $engineExePath"
    }
    Write-Host "     (No terminal needed. Advanced: `"$engineExePath`" engine vitals | engine park)"
}
if ($eextPath) {
    Write-Host "  2. Open JLC EDA Pro 4.1+ -> Extensions -> Extension Manager -> Import Extension"
    Write-Host "     Select: $eextPath  and enable the external interaction permission."
}
Write-Host "  3. Menu EprjPhys -> open the panel. No PCB yet? Click the demo board button."
