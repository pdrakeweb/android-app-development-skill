# The pipeline's smoke test: installs an APK on a headless emulator of the project's own, opens it, and sees it stay open.
#   pwsh -NoProfile -File smoke-test.ps1 -Package <id> -Avd <name> [-Apk <file>] [-Port 5580] [-Image <system image>]
# Exit codes: 0 it opened and stayed open; 1 the app's fault; 2 the machine's (give the check "infra": [2]).
#
# -Apk      a path, or a pattern that fits one file. Default: the release build when the pipeline is releasing, else the debug one.
# -Avd      a phone for this only: the app is uninstalled from it first, data and all. Made from -Image if it isn't there.
# -Port     tried first. When someone else's phone has it, another free one is used.
# The emulator is started and stopped by scripts/start-emulator.ps1 and stop-emulator.ps1, so it stays on a few cores at low
# priority and never takes over, or stops, a phone that someone else started.
param(
    [Parameter(Mandatory)] [string]$Package,
    [Parameter(Mandatory)] [string]$Avd,
    [string]$Apk,
    [int]$Port = 5580,
    [string]$Image = 'system-images;android-36;google_apis;x86_64',
    [string]$Device = 'pixel_7',
    [int]$BootTimeoutSeconds = 900,   # as long as it takes on a full computer; a phone that boots sooner isn't waited for
    [string]$LogDir = $env:PIPELINE_LOGS
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'apk-lib.ps1')
function End([int]$code, [string]$why) { Write-Host $why; $script:exit = $code }
$script:exit = 2      # until something says otherwise: a mistake in here is never a pass
if (-not $LogDir) { $LogDir = Join-Path ([IO.Path]::GetTempPath()) "smoke-$PID" }
New-Item -ItemType Directory -Force $LogDir | Out-Null
try { $sdk = Get-AndroidSdk } catch { Write-Host "$($_.Exception.Message)"; exit 2 }
$adb = Join-Path $sdk 'platform-tools/adb.exe'; $emulator = Join-Path $sdk 'emulator/emulator.exe'
foreach ($f in $adb, $emulator) { if (-not (Test-Path $f)) { Write-Host "Missing: $f"; exit 2 } }
if (-not $Apk) { $Apk = if ($env:PIPELINE_LEVEL) { 'app/build/outputs/apk/release/*.apk' } else { 'app/build/outputs/apk/debug/*.apk' } }
$found = @(Get-ChildItem $Apk -File -ErrorAction SilentlyContinue)
if ($found.Count -ne 1) { Write-Host "Expected one APK at $Apk, found $($found.Count)."; exit 1 }
$Apk = $found[0].FullName

$bad = Confirm-Avd $sdk $Avd $Image $Device (Join-Path $LogDir 'create-avd.log'); if ($bad) { Write-Host $bad; exit 2 }

# These two run in Windows PowerShell, as they say. Their exit 3 is "that port is someone else's".
$tools = Join-Path $PSScriptRoot '../scripts'; $serial = ''
$env:ANDROID_HOME = $sdk
foreach ($p in @($Port) + @(5578, 5576, 5574, 5572, 5570, 5568, 5566, 5564, 5562, 5560 | Where-Object { $_ -ne $Port })) {
    $out = @(& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $tools 'start-emulator.ps1') -Avd $Avd -Port $p -Headless -Extra '-no-audio -no-snapshot-save' -TimeoutSec $BootTimeoutSeconds -OwnerPid $PID 2>&1 | ForEach-Object { "$_" })
    $code = $LASTEXITCODE; $out | Add-Content (Join-Path $LogDir 'emulator.log')
    if ($code -eq 0) { $serial = "emulator-$p"; $Port = $p; break }
    if ($code -ne 3) { Write-Host "The phone didn't start: $($out[-1])"; exit 2 }
    Write-Host "Port $p isn't free: $($out[-1])"
}
if (-not $serial) { Write-Host 'No port from 5560 to 5580 is free for a phone.'; exit 2 }
try {
    if (-not (Test-AvdSays { & $adb -s $serial emu avd name 2>$null } $Avd)) { End 2 "$serial is not $Avd but someone else's phone. Nothing was installed on it."; return }
    # The release and debug builds are signed differently: a leftover install of the other kind would refuse the update.
    & $adb -s $serial uninstall $Package *> $null
    $bad = Install-Apk $adb $serial $Apk (Join-Path $LogDir 'install.log')
    if ($bad) { End $bad.Exit $bad.Why; return }
    & $adb -s $serial logcat -c
    # Not judged by its exit code: a starved phone refuses it for a while. Wait-App asks again, and says if it never opens.
    & $adb -s $serial shell monkey -p $Package -c android.intent.category.LAUNCHER 1 *> $null
    $r = Wait-App $adb $serial $Package
    $log = Join-Path $LogDir 'smoke-logcat.txt'
    & $adb -s $serial logcat -d *>&1 | Set-Content $log
    "$($r.Text)`n--- crash buffer ---`n$($r.Crash)" | Add-Content $log
    # The pipeline then waits for a calmer computer before the next run, and this one doesn't count.
    if ($r.Verdict -eq 'starved' -and $env:PIPELINE_BUSY) { Set-Content $env:PIPELINE_BUSY $r.Text }
    if ($r.Verdict -eq 'ok') { End 0 "$Package opened and stayed open: $($r.Text)" }
    else { if ($r.Crash) { Write-Host $r.Crash }; End $SmokeWords[$r.Verdict][0] "$Package`: $($SmokeWords[$r.Verdict][1]) ($($r.Text)). Log: $log" }
} catch {
    End 2 "smoke-test.ps1 itself failed, so nothing was tested: $($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
} finally {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $tools 'stop-emulator.ps1') -Port $Port -OwnerPid $PID *>> (Join-Path $LogDir 'emulator.log')
    exit $script:exit
}
