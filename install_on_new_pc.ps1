param(
    [string]$PackagePath = (Join-Path $PSScriptRoot "write-research-paper-patched.skill"),
    [string]$SkillsRoot = (Join-Path $env:APPDATA "kimi-desktop\daimon-share\daimon\skills"),
    [string]$PythonExe = "python",
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $PackagePath)) {
    throw "Package not found: $PackagePath"
}

# PowerShell 5.1 Expand-Archive requires a .zip extension, so extract via a temp .zip copy
$tmpRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("wrp_install_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tmpRoot | Out-Null
try {
    $tmpZip = Join-Path $tmpRoot "package.zip"
    Copy-Item $PackagePath $tmpZip
    $extractDir = Join-Path $tmpRoot "extracted"
    Expand-Archive -Path $tmpZip -DestinationPath $extractDir -Force

    $srcDir = Join-Path $extractDir "write-research-paper"
    if (-not (Test-Path (Join-Path $srcDir "SKILL.md"))) {
        throw "Invalid package: missing write-research-paper/SKILL.md"
    }

    New-Item -ItemType Directory -Force -Path $SkillsRoot | Out-Null
    $destDir = Join-Path $SkillsRoot "write-research-paper"
    if (Test-Path $destDir) {
        # Keep backup outside skills scan directory to avoid duplicate skill registration
        $backupRoot = Join-Path (Split-Path $SkillsRoot -Parent) "skill-backups"
        New-Item -ItemType Directory -Force -Path $backupRoot | Out-Null
        $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
        $backupDir = Join-Path $backupRoot "write-research-paper-$stamp"
        Move-Item $destDir $backupDir
        Write-Host "Backed up existing skill to: $backupDir"
    }

    Copy-Item $srcDir $destDir -Recurse
    Write-Host "Installed skill to: $destDir"

    if (-not $SkipTests) {
        $py = Get-Command $PythonExe -ErrorAction SilentlyContinue
        if ($null -eq $py) {
            Write-Host "WARNING: Python '$PythonExe' not found. Skip self-test. Install Python 3.10+ with: python -m pip install pypdf reportlab"
        } else {
            $scriptsDir = Join-Path $destDir "scripts"
            Push-Location $scriptsDir
            try {
                & $PythonExe -m unittest discover -s tests
                if ($LASTEXITCODE -ne 0) {
                    Write-Host "Self-test failed. Usually missing dependencies. Run: $PythonExe -m pip install pypdf reportlab"
                    Write-Host "Then re-run: cd `"$scriptsDir`"; $PythonExe -m unittest discover -s tests"
                    exit 1
                }
                Write-Host "Self-test passed (all unit tests OK)."
            } finally {
                Pop-Location
            }
        }
    }
    Write-Host "Done. Restart Kimi desktop (or start a NEW conversation) before invoking write-research-paper."
} finally {
    if (Test-Path $tmpRoot) { Remove-Item $tmpRoot -Recurse -Force -ErrorAction SilentlyContinue }
}
