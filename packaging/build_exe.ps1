<#
.SYNOPSIS
    Build standalone Windows executables dist\Sumiwataru.exe (GUI) and dist\Sumiwataru-CLI.exe (CLI) using PyInstaller.
.DESCRIPTION
    Uses packaging\sumiwataru.spec (--onefile --windowed) and packaging\sumiwataru_cli.spec (--onefile --console)
    to produce dist\Sumiwataru.exe and dist\Sumiwataru-CLI.exe.
#>
[CmdletBinding()]
param(
    [string]$PythonExe = "",
    [ValidateSet("All", "Gui", "Cli")]
    [string]$Target = "All",
    [switch]$Clean
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$GuiSpecFile = Join-Path $PSScriptRoot "sumiwataru.spec"
$CliSpecFile = Join-Path $PSScriptRoot "sumiwataru_cli.spec"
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
Write-Host "[Sumiwataru] Target    : $Target"
Write-Host "[Sumiwataru] Repo root : $RepoRoot"
Write-Host "[Sumiwataru] Python    : $PythonExe"

& $PythonExe -m PyInstaller --version | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller is not installed for '$PythonExe'. Install it first (e.g. pip install pyinstaller)."
}

$Targets = @()
if ($Target -eq "All" -or $Target -eq "Gui") {
    $Targets += @{ Name = "GUI"; Spec = $GuiSpecFile; Exe = "Sumiwataru.exe"; WorkSub = "gui" }
}
if ($Target -eq "All" -or $Target -eq "Cli") {
    $Targets += @{ Name = "CLI"; Spec = $CliSpecFile; Exe = "Sumiwataru-CLI.exe"; WorkSub = "cli" }
}

foreach ($T in $Targets) {
    if (-not (Test-Path $T.Spec)) {
        throw "Spec file not found: $($T.Spec)"
    }
}

if ($Clean) {
    if (Test-Path $BuildDir) { Remove-Item -Recurse -Force $BuildDir }
    foreach ($T in $Targets) {
        $ExeCandidate = Join-Path $DistDir $T.Exe
        if (Test-Path $ExeCandidate) { Remove-Item -Force $ExeCandidate }
    }
}

Push-Location $RepoRoot
try {
    foreach ($T in $Targets) {
        $WorkPath = Join-Path $BuildDir $T.WorkSub
        Write-Host "[Sumiwataru] Building $($T.Name) ($($T.Exe)) via $($T.Spec)"
        & $PythonExe -m PyInstaller `
            --noconfirm `
            --clean `
            --distpath $DistDir `
            --workpath $WorkPath `
            $T.Spec

        if ($LASTEXITCODE -ne 0) {
            throw "PyInstaller build failed for $($T.Exe) with exit code $LASTEXITCODE"
        }

        $OutputExe = Join-Path $DistDir $T.Exe
        if (-not (Test-Path $OutputExe)) {
            throw "Expected output executable not found: $OutputExe"
        }
        $SizeMB = [Math]::Round((Get-Item $OutputExe).Length / 1MB, 2)
        Write-Host "[Sumiwataru] Build succeeded: $OutputExe ($SizeMB MB)"
    }
}
finally {
    Pop-Location
}
