param([Parameter(Mandatory=$true)][string]$VerifiedFfmpeg,
      [Parameter(Mandatory=$true)][string]$TrustedSha256)
$ErrorActionPreference = 'Stop'
$base = [Environment]::GetFolderPath('LocalApplicationData')
if (-not $base -or -not [System.IO.Path]::IsPathRooted($base)) { throw 'No local app data directory.' }
$root = Join-Path $base 'AeroGet-OneClick-Integrated-Preview'
$paths = @{APPDATA='Roaming';LOCALAPPDATA='Local';USERPROFILE='Home';HOME='Home'}
$envName = @('APPDATA','LOCALAPPDATA','USERPROFILE','HOME','PYTHONPATH')
$saved = @{}
foreach ($name in $envName) { $saved[$name] = [Environment]::GetEnvironmentVariable($name,'Process') }
$pythonUserPackages = (& python -B -m site --user-site)
if ($LASTEXITCODE -notin @(0,1) -or @($pythonUserPackages).Count -gt 1) { throw 'Unable to resolve Python user packages.' }
try {
    foreach ($path in $paths.Values | Select-Object -Unique) {
        New-Item -ItemType Directory -Path (Join-Path $root $path) -Force | Out-Null
    }
    foreach ($key in $paths.Keys) { [Environment]::SetEnvironmentVariable($key,(Join-Path $root $paths[$key]),'Process') }
    if ($pythonUserPackages -and (Test-Path -LiteralPath $pythonUserPackages -PathType Container)) {
        [Environment]::SetEnvironmentVariable('PYTHONPATH', $pythonUserPackages,'Process')
    } else { [Environment]::SetEnvironmentVariable('PYTHONPATH',$null,'Process') }
    & (Join-Path $PSScriptRoot 'Run-HLS-Preview.ps1') -VerifiedFfmpeg $VerifiedFfmpeg -TrustedSha256 $TrustedSha256
}
finally {
    foreach ($name in $envName) { [Environment]::SetEnvironmentVariable($name,$saved[$name],'Process') }
}
