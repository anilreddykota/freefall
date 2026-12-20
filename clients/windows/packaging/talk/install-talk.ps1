<#
.SYNOPSIS
  Install the Freefall.exe that build-talk.ps1 built, for this user, and point
  the desktop and sign-in shortcuts at it. Needs no administrator rights.
  To uninstall, delete the folder and the two shortcuts.
#>
param([switch] $NoDesktop, [switch] $NoStartup)
$ErrorActionPreference = "Stop"
$Source = Join-Path $PSScriptRoot "out\Freefall"
$Target = Join-Path $env:LOCALAPPDATA "Programs\Freefall"
$Exe = Join-Path $Target "Freefall.exe"
if (-not (Test-Path -LiteralPath (Join-Path $Source "Freefall.exe"))) { throw "Run build-talk.ps1 first" }
if (Get-Process -Name Freefall -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Exe }) {
  throw "Close Freefall first: the X on its bar"
}
if ((Test-Path -LiteralPath $Target) -and -not (Test-Path -LiteralPath $Exe)) { throw "$Target holds something else" }
robocopy $Source $Target /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "copying failed ($LASTEXITCODE)" }
$global:LASTEXITCODE = 0
$Shell = New-Object -ComObject WScript.Shell
$Folders = @()
if (-not $NoDesktop) { $Folders += "Desktop" }
if (-not $NoStartup) { $Folders += "Startup" }
foreach ($Name in $Folders) {
  $Link = $Shell.CreateShortcut((Join-Path $Shell.SpecialFolders.Item($Name) "Freefall.lnk"))
  $Link.TargetPath = $Exe
  $Link.Arguments = ""
  $Link.WorkingDirectory = $Target
  $Link.IconLocation = "$Exe,0"
  $Link.WindowStyle = 1
  $Link.Description = "Hold Ctrl+Space and speak"
  $Link.Save()
  Write-Output "$Name shortcut: $($Link.FullName)"
}
Write-Output "Installed: $Exe"
