# Is this APK what it says it is? Run on the built release before anything leaves the machine.
#   pwsh -NoProfile -File check-apk.ps1 -Package <id> [-Apk <file or pattern>] [-Prerelease]
# Its package, its version (PIPELINE_VERSION), that it isn't debuggable, and that it's signed with the last release's key and can
# be installed over it (the .apk in PIPELINE_PREVIOUS). With -Prerelease: PIPELINE_ARTIFACT, and the release's own versionCode.
# Exit codes: 0 right; 1 the build's fault; 2 the wrong key or no tools, the machine's. The last line says what's wrong.
param([Parameter(Mandatory)] [string]$Package, [string]$Apk, [switch]$Prerelease)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'apk-lib.ps1')
if (-not $Apk) { $Apk = if ($Prerelease) { $env:PIPELINE_ARTIFACT } else { 'app/build/outputs/apk/release/*.apk' } }
$found = @(Get-ChildItem $Apk -File -ErrorAction SilentlyContinue)
if ($found.Count -ne 1) { Write-Host "Expected one APK at $Apk, found $($found.Count)."; exit 1 }
try { $tools = Get-BuildTools (Get-AndroidSdk) } catch { Write-Host "$($_.Exception.Message)"; exit 2 }
$last = @(if ($env:PIPELINE_PREVIOUS) { Get-ChildItem $env:PIPELINE_PREVIOUS -Filter *.apk -File })[0]
if ($Prerelease -and -not $last) { Write-Host "there is no kept APK of the latest release to compare the key and versionCode with (release.artifacts)"; exit 1 }
$info = Get-ApkInfo $found[0].FullName $tools
$bad = Get-ApkProblem $info $Package $env:PIPELINE_VERSION $(if ($last) { Get-ApkInfo $last.FullName $tools }) -SameCode:$Prerelease
if ($bad) { Write-Host "$($found[0].Name): $($bad.Why)"; exit $bad.Exit }
Write-Host "$($found[0].Name): $($info.Package) $($info.Name) ($($info.Code)), signed$(if ($last) { ' with the same key as ' + $last.Name })"
exit 0
