# stop-emulator.ps1 -- stop emulators safely: yours, or ones left behind. Nobody else's.
#
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File stop-emulator.ps1 <one of>
#
#   -List          report every running emulator: health, owner, priority and cores. Stops nothing.
#   -Mine          stop every emulator this session started. Run it before the session ends.
#   -Port 5560     stop this one, if this session started it. Put it in the script's finally.
#   -Sweep         stop the ones left behind (owner archived or gone) and your own broken ones;
#                  report the rest. start-emulator.ps1 does this first, every time.
#   -Port 5560 -EvenIfNotMine    stop one you do not own. Only after the person has said yes.
#
# -Watch is internal: start-emulator.ps1 leaves one running per emulator, so an emulator is stopped
# even when its session is archived without a chance to clean up.
#
# It uses "adb emu kill" by serial, then ends only the processes it identified. Never use
# "adb kill-server" or kill qemu by name instead: other sessions and people have emulators too.
# After each stop it resets the event that headless emulators share. Otherwise one clean quit leaves the
# others using a full core each while idle.
# Exit code: 0 done, 1 something could not be stopped, 3 refused or bad arguments.
# Windows only. Keep this file ASCII-only (Windows PowerShell 5.1).

param(
    [int]$Port = 0, [switch]$Mine, [switch]$Sweep, [switch]$List, [switch]$EvenIfNotMine,
    [int]$OwnerPid = 0,
    [switch]$Watch, [int]$QemuPid = 0, [int]$EverySec = 300
)
. (Join-Path $PSScriptRoot "emulator-lib.ps1")
if (-not (Test-Path $Adb)) { "Missing: $Adb"; exit 3 }

if ($Watch) {
    $strikes = 0
    while ($true) {
        Start-Sleep -Seconds $EverySec
        # Finish when the emulator has gone, or the record now describes another one.
        $record = Get-Record $Port
        if (-not $record -or $record.qemuPid -ne $QemuPid -or -not (Test-SameProcess $record.qemuPid $record.qemuStart)) { exit 0 }
        $e = Get-LiveEmulators | Where-Object { $_.Qemu -eq $QemuPid } | Select-Object -First 1
        if (-not $e) { continue }
        $v = Get-Verdict $e $record     # judged as its owner would
        # Twice in a row: one failed check can be a reboot or a busy machine.
        if ($v.Health -eq "broken") { $strikes++ } else { $strikes = 0 }
        $left = $v.Action -eq "stop" -and $v.OwnerState -ne "held"
        if ($left -or $strikes -ge 2) {
            $why = if ($strikes -ge 2) { "$($v.Problem), twice" } else { $v.Why }
            if (Stop-OneEmulator $e "watcher: $why") { exit 0 }
        }
    }
}

$me = Get-Me $OwnerPid
if ($List) {
    $lines = @(Invoke-Sweep $me -DryRun)
    if ($lines) { $lines } else { "No emulator is running." }
    exit 0
}
if ($Sweep) {
    $lines = @(Invoke-Sweep $me)
    if ($lines) { $lines } else { "No emulator is running." }
    exit $(if ($SweepFailed) { 1 } else { 0 })
}
if (-not $Port -and -not $Mine) { "Say which: -Port <port>, -Mine, -Sweep or -List."; exit 3 }

$failed = 0; $refused = 0; $found = 0
foreach ($e in @(Get-LiveEmulators | Where-Object { $Mine -or $_.Port -eq $Port })) {
    $record = Get-LiveRecord $e
    $isMine = [bool]($record -and (Test-Mine $record $me))
    if ($Mine -and -not $isMine) { continue }
    $found++
    if (-not $isMine -and -not $EvenIfNotMine) {
        $refused++
        "Refused: $($e.Serial) ($($e.Avd)) was started by $(if ($record) { $record.project } else { 'someone unknown: it has no record' }). Ask the person first."
        continue
    }
    if (Stop-OneEmulator $e $(if ($isMine) { "by its owner" } else { "by another session, with -EvenIfNotMine" })) { "$($e.Serial) ($($e.Avd)) stopped." }
    else { $failed++; "$($e.Serial) ($($e.Avd)) COULD NOT BE STOPPED." }
}
if (-not $found) { if ($Mine) { "This session has no emulator running." } else { "No emulator is running on port $Port." } }
if ($failed) { exit 1 }
if ($refused) { exit 3 }
exit 0
