param(
    [string]$PkgUrl = "https://raw.githubusercontent.com/yystuio/write-research-paper-skill/main/write-research-paper-patched.skill",
    [string]$SkillsRoot = (Join-Path $env:APPDATA "kimi-desktop\daimon-share\daimon\skills"),
    [string]$PythonExe = "python",
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$ExpectedSha256 = "e6e9323f7cf3149796a07985f43c3dfc74238c8c6b91594d92cf3408e1a28890"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$tmpRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("wrp_gh_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tmpRoot | Out-Null
try {
    $pkgPath = Join-Path $tmpRoot "write-research-paper-patched.skill"
    Write-Host "Downloading package from GitHub..."
    Invoke-WebRequest -UseBasicParsing -Uri $PkgUrl -OutFile $pkgPath

    $hash = (Get-FileHash -Algorithm SHA256 $pkgPath).Hash.ToLowerInvariant()
    if ($hash -ne $ExpectedSha256.ToLowerInvariant()) {
        throw "SHA256 mismatch: expected $ExpectedSha256, got $hash"
    }
    Write-Host "Package SHA256 verified."

    # PowerShell 5.1 Expand-Archive requires .zip extension
    $zipPath = Join-Path $tmpRoot "package.zip"
    Copy-Item $pkgPath $zipPath
    $extractDir = Join-Path $tmpRoot "extracted"
    Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force
    $srcDir = Join-Path $extractDir "write-research-paper"
    if (-not (Test-Path (Join-Path $srcDir "SKILL.md"))) {
        throw "Invalid package: missing write-research-paper/SKILL.md"
    }

    New-Item -ItemType Directory -Force -Path $SkillsRoot | Out-Null
    $destDir = Join-Path $SkillsRoot "write-research-paper"
    if (Test-Path $destDir) {
        $backupRoot = Join-Path (Split-Path $SkillsRoot -Parent) "skill-backups"
        New-Item -ItemType Directory -Force -Path $backupRoot | Out-Null
        $backupDir = Join-Path $backupRoot ("write-research-paper-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
        Move-Item $destDir $backupDir
        Write-Host "Backed up existing skill to: $backupDir"
    }
    Copy-Item $srcDir $destDir -Recurse
    Write-Host "Installed skill to: $destDir"

    if (-not $SkipTests) {
        $py = Get-Command $PythonExe -ErrorAction SilentlyContinue
        if ($null -eq $py) {
            Write-Host "WARNING: Python '$PythonExe' not found. Run tests after installing Python 3.10+ and: pip install pypdf reportlab"
        } else {
            Push-Location (Join-Path $destDir "scripts")
            try {
                & $PythonExe -m unittest discover -s tests
                if ($LASTEXITCODE -ne 0) {
                    Write-Host "Self-test failed (usually missing dependencies). Run: $PythonExe -m pip install pypdf reportlab"
                    exit 1
                }
                Write-Host "Self-test passed (all unit tests OK)."
            } finally {
                Pop-Location
            }
        }
    }
    Write-Host "Installation finished. Restart Kimi desktop or open a NEW conversation to use write-research-paper."
} finally {
    if (Test-Path $tmpRoot) { Remove-Item $tmpRoot -Recurse -Force -ErrorAction SilentlyContinue }
}
