<#
.SYNOPSIS
  Build Freefall.exe, the hold-to-talk app for Windows x64, and its zip.
.DESCRIPTION
  Needs uv (https://docs.astral.sh/uv). Writes out\Freefall\ and
  out\Freefall-<version>-windows-x64.zip here. It builds files; it does not
  sign, upload, install or publish anything.
#>
$ErrorActionPreference = "Stop"
$Root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..\..\..\..")).Path
$Out = Join-Path $PSScriptRoot "out"
$Venv = Join-Path $Out "venv"
$Python = Join-Path $Venv "Scripts\python.exe"

function Invoke-Step([scriptblock] $Step, [string] $What) {
  & $Step
  if ($LASTEXITCODE -ne 0) { throw "$What failed" }
}
if (-not (Test-Path -LiteralPath $Python)) {
  Invoke-Step { uv venv --quiet --python 3.13 $Venv } "uv venv"
}
Invoke-Step { uv pip install --quiet --python $Python --reinstall-package freefall "$Root[voice,local-stt,app]" pyinstaller==6.22.3 } "install"
Invoke-Step { & $Python -m PyInstaller --noconfirm --log-level WARN --distpath $Out --workpath (Join-Path $Out "work") (Join-Path $PSScriptRoot "Freefall.spec") } "PyInstaller"
$Version = & $Python -I -c "import freefall; print(freefall.__version__)"
$Zip = Join-Path $Out "Freefall-$Version-windows-x64.zip"
Invoke-Step { & $Python -I -c "import shutil, sys; shutil.make_archive(sys.argv[1][:-4], 'zip', sys.argv[2], 'Freefall')" $Zip $Out } "zip"
Get-Item -LiteralPath $Zip | Select-Object FullName, Length
