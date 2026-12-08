<#
.SYNOPSIS
    Build standalone Windows executable dist\Sumiwataru.exe using PyInstaller.
.DESCRIPTION
    Uses packaging\sumiwataru.spec (--onefile --windowed) to produce dist\Sumiwataru.exe.
#>
[CmdletBinding()]
param(
    [string]$PythonExe = "",
    [switch]$Clean
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$SpecFile = Join-Path $PSScriptRoot "sumiwataru.spec"
$DistDir = Join-Path $RepoRoot "dist"
$BuildDir = Join-Path $RepoRoot "build\pyinstaller"

if (-not $PythonExe) {
    $VenvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (Test-Path $VenvPy) {
        $PythonExe = $VenvPy
    } elseif (Test-Path "D:\apps\Python312\python.exe") {
        $PythonExe = "D:\apps\Python312\python.exe"
    } else {
        $PythonExe = "python"
    }
}

$InitFile = Join-Path $RepoRoot "sumiwataru\__init__.py"
$AppVersion = "unknown"
if (Test-Path $InitFile) {
    $VerMatch = Select-String -Path $InitFile -Pattern '__version__\s*=\s*"([^"]+)"' | Select-Object -First 1
    if ($VerMatch) {
        $AppVersion = $VerMatch.Matches[0].Groups[1].Value
    }
}

Write-Host "[Sumiwataru] Version   : v$AppVersion"
Write-Host "[Sumiwataru] Repo root : $RepoRoot"
Write-Host "[Sumiwataru] Python    : $PythonExe"
Write-Host "[Sumiwataru] Spec file : $SpecFile"

if (-not (Test-Path $SpecFile)) {
    throw "Spec file not found: $SpecFile"
}

& $PythonExe -m PyInstaller --version | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller is not installed for '$PythonExe'. Install it first (e.g. pip install pyinstaller)."
}

if ($Clean) {
    if (Test-Path $BuildDir) { Remove-Item -Recurse -Force $BuildDir }
    $ExeCandidate = Join-Path $DistDir "Sumiwataru.exe"
    if (Test-Path $ExeCandidate) { Remove-Item -Force $ExeCandidate }
}

Push-Location $RepoRoot
try {
    & $PythonExe -m PyInstaller `
        --noconfirm `
        --clean `
        --distpath $DistDir `
        --workpath $BuildDir `
        $SpecFile

    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build failed with exit code $LASTEXITCODE"
    }
}
finally {
    Pop-Location
}

$OutputExe = Join-Path $DistDir "Sumiwataru.exe"
if (-not (Test-Path $OutputExe)) {
    throw "Expected output executable not found: $OutputExe"
}

$SizeMB = [Math]::Round((Get-Item $OutputExe).Length / 1MB, 2)
Write-Host "[Sumiwataru] Build succeeded: $OutputExe ($SizeMB MB)"
