# start-emulator.ps1 -- the one way to start an Android emulator on Windows, with or without a window.
#
# Use this instead of calling emulator.exe yourself. A bare start runs at normal priority on every
# core, competes with the people using the machine, and belongs to nobody once its session ends.
# This one:
#   1. stops emulators that were left behind, and reports the others (see stop-emulator.ps1);
#   2. gives it cores sized from how many emulators have to run and how many cores there are, always
#      leaving the lowest-numbered ones to people's apps. If that does not fit, a job of one shares
#      the emulators' cores, a job of two needs -BothAtOnce, and a job of three or more is refused;
#      starts it there at low priority, reads both back from emulator.exe and its qemu-system
#      child, and stops the emulator if they did not take;
#   3. records who started it, and leaves a small watcher that stops it when its session is
#      archived or gone, or when Android inside it has died;
#   4. waits until Android is really up, and stops the emulator if that takes too long;
#   5. with a window: puts it fully on screen (fit-emulator-windows.ps1).
#
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File start-emulator.ps1 -Avd Pixel10Test -Port 5554
#             [-Headless] [-Extra "-no-audio -no-snapshot-load"] [-TimeoutSec 600]
#             [-Emulators 2 [-BothAtOnce]] [-Cpus 4-7] [-Priority BelowNormal|Idle] [-OwnerPid <pid>] [-Adopt]
#
#   -Emulators how many this job runs at once, this one included. Say it on the first start, so it
#              is sized, or refused, for all of them. Those already running are counted anyway.
#   -BothAtOnce  only for a test of two devices talking to each other, never for convenience: start
#              both even if they do not fit, on as many of people's cores as are missing. Say it on
#              the first start; it holds for the second.
#   -Cpus      default: ANDROID_EMULATOR_CPUS, else this machine's profile, else sized (above).
#   -OwnerPid  for a script outside Claude Code: the process whose end means the emulator is free.
#   -Adopt     take over one already running on -Port. Only after its owner or the person agrees.
#
# Stop it with stop-emulator.ps1 -Port <port>, in a finally.
# Exit code: 0 booted (and on screen), 1 window not on screen, 2 not booted or no window,
#            3 setup, or the port is someone else's, 4 low priority did not take,
#            5 two or more do not fit beside those already running. A job of one never gets this.
# After 4, or 2 for not booting, the emulator has been stopped.
# Windows only. Keep this file ASCII-only (Windows PowerShell 5.1).

param(
    [Parameter(Mandatory = $true)][string]$Avd,
    [Parameter(Mandatory = $true)][int]$Port,
    [string]$Extra = "",
    [int]$TimeoutSec = 600,
    [switch]$Headless,
    [ValidateRange(1, 16)][int]$Emulators = 1,
    [switch]$BothAtOnce,
    [string]$Cpus = "",
    [ValidateSet("BelowNormal", "Idle")][string]$Priority = "BelowNormal",
    [int]$OwnerPid = 0,
    [switch]$Adopt,
    [int]$WatchEverySec = 300
)

. (Join-Path $PSScriptRoot "emulator-lib.ps1")
$fit = Join-Path $PSScriptRoot "fit-emulator-windows.ps1"
$stop = Join-Path $PSScriptRoot "stop-emulator.ps1"
foreach ($f in $EmulatorExe, $Adb, $fit, $stop) { if (-not (Test-Path $f)) { "Missing: $f"; exit 3 } }
if ($Port % 2 -or $Port -lt 5554 -or $Port -gt 5584) { "Use an even port from 5554 to 5584: adb finds emulators again by scanning only those."; exit 3 }
if (-not (& $EmulatorExe -list-avds | Where-Object { $_.Trim() -eq $Avd })) { "No AVD named '$Avd'."; exit 3 }
if ($Extra -match '(^|\s)-no-window\b') { $Headless = $true; $Extra = $Extra -replace '(^|\s)-no-window\b', '' }
if ($BothAtOnce -and $Emulators -lt 2) { $Emulators = 2 }
$me = Get-Me $OwnerPid

# An emulator launched while the adb daemon is down never registers with it. Start the daemon before
# lowering this process: it is shared, and would inherit the low priority.
[void](Invoke-Adb "start-server" 30)

$lines = @(Invoke-Sweep $me)
if ($lines) { "Already running:"; $lines }

function Stop-AndExit($emulator, [string]$reason, [int]$code) {
    $reason
    if ($emulator) { if (Stop-OneEmulator $emulator $reason) { "It has been stopped." } else { "IT COULD NOT BE STOPPED: $($emulator.Serial), process $($emulator.Qemu)." } }
    exit $code
}

# One start at a time from counting the emulators to this one being counted, or two sessions starting
# together would each size for themselves alone. Released when the block ends, whichever way it does.
$turn = New-Object Threading.Mutex $false, "android-emulator-start"
$held = $true
try { $held = $turn.WaitOne(180000); if (-not $held) { "Another emulator start has held the queue for 3 minutes; carrying on without a turn." } } catch [Threading.AbandonedMutexException] { "The last start ended early; carrying on." }
try {
    $e = Get-LiveEmulators | Where-Object { $_.Port -eq $Port } | Sort-Object { -not (Test-OwnsPort $_) } | Select-Object -First 1
    if (-not $e -and (Get-NetTCPConnection -State Listen -LocalPort $Port, ($Port + 1) -ErrorAction SilentlyContinue)) { "Port $Port or $($Port + 1) is in use by another program. Choose another."; exit 3 }
    $need = Get-EmulatorNeed @(Get-LiveEmulators) $me $Port $Emulators
    $both = [bool]$BothAtOnce -or $need.BothAtOnce
    try { $cores = Get-EmulatorCpus $Cpus $need.Total $need.Job $both $need.Agreed } catch { "Cannot choose cores: $($_.Exception.Message)"; exit 3 }
    if ($cores.Warning) { "WARNING: $($cores.Warning)" }
    if ($cores.Refuse -and -not $e) {
        "DOES NOT FIT: $($cores.Problem) Running now: $($need.Others) of other sessions, $($need.Mine) of this one."
        if ($need.Job -eq 2) {
            "Not started. Run the two one after the other, or wait for one to stop."
            "Only if this test is about two devices talking to each other: -BothAtOnce starts both anyway, on people's cores too."
        } else { "Not started. Run fewer at once and the rest in turn, or wait for one to stop. -BothAtOnce covers two, not $($need.Job)." }
        exit 5
    }
    if ($cores.Problem) { "TIGHT: $($cores.Problem) Running now: $($need.Others) of other sessions, $($need.Mine) of this one. Expect it to be slow, and do not blame the app for a timeout." }
    if ($cores.Borrowed) { "BORROWED from people's apps: CPUs $(Format-Cpus $cores.Borrowed), at $Priority so those apps still come first." }
    if ($e) {
        $record = Get-LiveRecord $e
        if ($e.Avd -ne $Avd) { "Port $Port is in use by '$($e.Avd)'. Choose another."; exit 3 }
        if (-not $Adopt -and -not ($record -and (Test-Mine $record $me))) { "Port $Port is already running '$Avd', and this session did not start it. Choose another port and AVD, or ask and pass -Adopt."; exit 3 }
        "Using the one already running on port $Port."
    } else {
        # A new log each time: a helper process can hold the last one open after its emulator has ended,
        # and then the redirection fails and nothing starts.
        New-Item -ItemType Directory -Force $OwnerDir | Out-Null
        Remove-Item (Join-Path $OwnerDir "emulator-$Port.*.out.txt") -Force -ErrorAction SilentlyContinue
        $log = Join-Path $OwnerDir ("emulator-$Port.{0:yyyyMMdd-HHmmss}.out.txt" -f (Get-Date))
        $arguments = "-avd $Avd -port $Port -no-boot-anim $(if ($Headless) { '-no-window ' })$Extra".Trim()
        "Starting: emulator $arguments"
        # Children inherit affinity and a low priority class, so the emulator is out of the way from its
        # first instruction. This process is put back straight afterwards.
        $self = Get-Process -Id $PID
        $oldMask = $self.ProcessorAffinity; $oldPriority = $self.PriorityClass
        $launched = Get-Date
        try {
            $self.ProcessorAffinity = [IntPtr]$cores.Mask; $self.PriorityClass = $Priority
            if ($Headless) {
                # cmd does the redirection. Start-Process -Redirect* would hand the emulator this shell's
                # own handles, and the calling tool would wait until the emulator exits.
                Start-Process cmd.exe -ArgumentList "/d /c `"`"$EmulatorExe`" $arguments > `"$log`" 2>&1`"" -WindowStyle Hidden
            } else { Start-Process $EmulatorExe -ArgumentList $arguments -WindowStyle Minimized }
        } catch { "Could not start the emulator at low priority: $($_.Exception.Message)"; exit 4 }
        finally { $self.PriorityClass = $oldPriority; $self.ProcessorAffinity = $oldMask }

        # emulator.exe only launches qemu-system-*, which does the work and appears a moment later.
        $deadline = (Get-Date).AddSeconds(60)
        while (-not $e -and (Get-Date) -lt $deadline) {
            Start-Sleep -Milliseconds 500
            $e = Get-LiveEmulators | Where-Object { $_.Port -eq $Port -and $_.Avd -eq $Avd -and $_.Started -ge $launched.AddSeconds(-1) } | Select-Object -First 1
        }
        if (-not $e) {
            "The emulator's qemu-system process never appeared."
            if ($Headless -and (Test-Path $log)) { Get-Content $log -Tail 15 }
            # A launcher that is still there is ours if it is for this AVD and port and newer than the launch.
            Get-CimInstance Win32_Process -Filter "Name='emulator.exe'" |
                Where-Object { $_.CommandLine -match "-avd $([regex]::Escape($Avd)) -port $Port\b" -and $_.CreationDate -ge $launched.AddSeconds(-1) } |
                ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
            exit 2
        }
    }

    Save-Record $e $me $cores $Priority $need.Job $both
} finally { if ($held) { $turn.ReleaseMutex() }; $turn.Dispose() }
$ids = @($e.Qemu, $e.Launcher | Where-Object { $_ })
$bad = @(Set-BackgroundPolicy $ids $cores.Mask $Priority)
if ($bad) { Stop-AndExit $e "Low priority did not take: $($bad -join '; ')." 4 }
"On CPUs $(Format-Cpus ($cores.Cpus -split ',' | ForEach-Object { [int]$_ })) (from $($cores.Source)) at $Priority, read back from $($ids.Count) processes."

# One watcher per emulator, at normal priority: it sleeps, and an adb daemon it starts must not be slow.
$watch = "-Watch -Port $Port -QemuPid $($e.Qemu) "
if (-not (Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object { "$($_.CommandLine)".Contains($watch) })) {
    Start-Process powershell.exe -WindowStyle Hidden -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$stop`" $watch-EverySec $WatchEverySec"
}

$deadline = (Get-Date).AddSeconds($TimeoutSec)
$placed = [bool]$e.Headless
$booted = $false
while ((Get-Date) -lt $deadline) {
    if (-not (Get-Process -Id $e.Qemu -ErrorAction SilentlyContinue)) {
        "The emulator exited while booting."
        if ($e.Headless -and $log -and (Test-Path $log)) { Get-Content $log -Tail 15 }
        exit 2
    }
    if (-not $placed) {
        & $fit -Port $Port | Out-Null
        $placed = ($LASTEXITCODE -ne 2)
    }
    # Health first: it checks that the serial is this emulator's and not another's.
    if (-not $booted -and (Get-Health $e)[0] -eq "ok") { $booted = "$(Invoke-Adb "-s $($e.Serial) shell getprop sys.boot_completed")" -eq "1" }
    if ($placed -and $booted) { break }
    Start-Sleep -Seconds 2
}
if (-not $booted) { Stop-AndExit $e "Android had not finished booting after $TimeoutSec s ($((Get-Health $e)[1]))." 2 }

$bad = @(Set-BackgroundPolicy $ids $cores.Mask $Priority)
if ($bad) { Stop-AndExit $e "Low priority was lost while booting: $($bad -join '; ')." 4 }

if (-not $e.Headless) {
    # The window can be resized while Android starts, so place it once more and report.
    & $fit -Port $Port
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
"$($e.Serial) is booted. Stop it when the work ends: stop-emulator.ps1 -Port $Port"
exit 0
