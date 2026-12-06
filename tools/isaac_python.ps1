# Run a script with Isaac Sim's Python and its USD libraries, without starting Kit (docs/stage-8.md).
#   tools\isaac_python.ps1 tools\usd_check.py runs\s5_concurrent\replay_view_18.5-23.5.usda
# Set ISAACSIM to another install folder if Isaac Sim is not in C:\isaacsim.
param([Parameter(Mandatory = $true, Position = 0)][string]$Script, [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest)
$root = if ($env:ISAACSIM) { $env:ISAACSIM } else { "C:\isaacsim" }
$libs = Get-ChildItem -Directory (Join-Path $root "extscache") -Filter "omni.usd.libs-*" | Select-Object -First 1
if (-not $libs) { Write-Error "omni.usd.libs not found under $root\extscache"; exit 2 }
$env:PYTHONPATH = $libs.FullName
$env:PATH = (Join-Path $libs.FullName "bin") + ";" + $env:PATH
& (Join-Path $root "python.bat") $Script @Rest
exit $LASTEXITCODE
