param(
    [string]$VerifiedFfmpeg = '',
    [string]$TrustedSha256 = ''
)
$ErrorActionPreference = 'Stop'
if ([bool]$VerifiedFfmpeg -xor [bool]$TrustedSha256) {
    throw 'Specify both the verified FFmpeg path and an independently trusted SHA-256, or neither.'
}
if ($VerifiedFfmpeg) {
    if ($TrustedSha256 -notmatch '^[A-Fa-f0-9]{64}$') { throw 'Expected SHA-256 must be 64 hex characters.' }
    $absolute = (Resolve-Path -LiteralPath $VerifiedFfmpeg).Path
    if ((Split-Path -Leaf $absolute) -ine 'ffmpeg.exe' -or $absolute -notmatch '^[A-Za-z]:\\') {
        throw 'Use an explicit local ffmpeg.exe file, not a network path, command name or package URL.'
    }
    if ((Get-FileHash -LiteralPath $absolute -Algorithm SHA256).Hash -ine $TrustedSha256) {
        throw 'FFmpeg SHA-256 did not match; the app was not launched.'
    }
}
$oldPath = [Environment]::GetEnvironmentVariable('AEROGET_HLS_LOCAL_FFMPEG','Process')
$oldHash = [Environment]::GetEnvironmentVariable('AEROGET_HLS_LOCAL_FFMPEG_SHA256','Process')
try {
    [Environment]::SetEnvironmentVariable('AEROGET_HLS_LOCAL_FFMPEG',$(if($VerifiedFfmpeg){$absolute}else{$null}),'Process')
    [Environment]::SetEnvironmentVariable('AEROGET_HLS_LOCAL_FFMPEG_SHA256',$(if($VerifiedFfmpeg){$TrustedSha256}else{$null}),'Process')
    & python -B -X utf8 (Join-Path $PSScriptRoot 'launch_aeroget.py')
    if ($LASTEXITCODE -ne 0) { throw "AeroGet preview exited with code $LASTEXITCODE." }
}
finally {
    [Environment]::SetEnvironmentVariable('AEROGET_HLS_LOCAL_FFMPEG',$oldPath,'Process')
    [Environment]::SetEnvironmentVariable('AEROGET_HLS_LOCAL_FFMPEG_SHA256',$oldHash,'Process')
}

