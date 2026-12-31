# Builds dist\rigmon-<version>.zip from the tagged commit.
#
# The zip comes from git, never from the working folder, so what ships is
# exactly what was committed: no private config, no logs, no stray files.
# It refuses to build unless everything is committed, HEAD carries the tag
# v<version>, and the tests and the linter pass.
#
#   powershell -ExecutionPolicy Bypass -File tools\build_release.ps1

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

function Stop-Build([string]$reason) {
    Write-Host "[STOP] $reason" -ForegroundColor Red
    exit 1
}

$git = (Get-Command git -ErrorAction SilentlyContinue).Source
if (-not $git) { $git = "$env:ProgramFiles\Git\cmd\git.exe" }
if (-not (Test-Path $git)) { Stop-Build 'Git is not installed.' }

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { Stop-Build 'No .venv. Run setup_venv.bat first.' }

$source = [IO.File]::ReadAllText((Join-Path $root 'rigmon\version.py'))
$version = [regex]::Match($source, '__version__ = "([^"]+)"').Groups[1].Value
if (-not $version) { Stop-Build 'No version found in rigmon\version.py.' }
$tag = "v$version"
Write-Host "RigMon $version"

if (& $git status --porcelain) { Stop-Build 'There are uncommitted changes. Commit them first.' }
if (@(& $git tag --points-at HEAD) -notcontains $tag) {
    Stop-Build "The current commit is not tagged $tag. See docs\DEVELOPMENT.md."
}

& $python -m ruff check . --no-cache --quiet
if ($LASTEXITCODE) { Stop-Build 'ruff found problems.' }
& $python -m pytest -q -p no:cacheprovider -W ignore
if ($LASTEXITCODE) { Stop-Build 'Tests failed.' }

$dist = Join-Path $root 'dist'
New-Item -ItemType Directory -Force $dist | Out-Null
$zip = Join-Path $dist "rigmon-$version.zip"
& $git archive --format=zip --prefix=rigmon/ -o $zip $tag
if ($LASTEXITCODE) { Stop-Build 'git archive failed.' }

# Belt and braces: the archive can only hold committed files, and none of
# these are ever committed.
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = [IO.Compression.ZipFile]::OpenRead($zip)
$names = @($archive.Entries | ForEach-Object { $_.FullName })
$archive.Dispose()
$private = '(^|/)(config|config_watcher|config_updater_(prod|dev))\.ini$|(rigmon_state|rigmon_history|pool_baseline)\.json$|\.log|\.lnk$|/sensors/|/\.venv'
$leaks = @($names | Where-Object { $_ -match $private })
if ($leaks) {
    Remove-Item $zip
    Stop-Build "Private files in the archive: $($leaks -join ', ')"
}

$hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
[IO.File]::WriteAllText("$zip.sha256", "$hash  rigmon-$version.zip`n")
Write-Host "Built $zip"
Write-Host "SHA256 $hash"
