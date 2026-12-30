# Runs a project's own test on one or more headless emulators, and says whose fault a failure is.
#   pwsh -NoProfile -File device-test.ps1 -Avd <name> -Run "<command>" [-SetUp "<command>"] [-Phones 2] [-AtLeast 2] [-Port 5560]
# Exit codes: 0 passed; 1 the app's fault; 2 the machine's (give the check "infra": [2, 124]).
#
# -Avd      the phones are <name>_a, <name>_b and so on, made from -Image when they aren't there. For this only: they get wiped.
# -Run      the test. It ends with 0; 1 when something failed that a starved phone could explain (a wait ran out); 3 when it can't
#           (a crash, or a page that finished loading and said something else); 2 when it couldn't get to an answer.
# -SetUp    brings new phones to where the test starts: the app installed, signed in, paired. They are then saved, and until the
#           month ends each run starts from there. Without it, every run starts from new phones.
# -Phones   how many. Four is two pairs, so that two parts of a test can run at once. -AtLeast is what it can do with: with too
#           little memory for all of them (5 GB each), or no processors to spare, it starts that many instead.
# -Alone    the phones never talk to each other, so they needn't be able to.
#
# Both commands read DEVICE_SERIALS ("emulator-5560,emulator-5562"), and the pipeline's own variables.
# A worker runs it through the pipeline's yield command, so that it makes way for an integration.
param(
    [Parameter(Mandatory)] [string]$Avd,
    [Parameter(Mandatory)] [string]$Run,
    [string]$SetUp,
    [ValidateRange(1, 4)] [int]$Phones = 2,
    [int]$AtLeast = 0,
    [int]$Port = 5560,
    [switch]$Alone,
    [string]$Image = 'system-images;android-36;google_apis;x86_64',
    [string]$Device = 'pixel_7',
    [int]$BootTimeoutSeconds = 900,
    [double]$Minutes = 90,            # only a backstop: the test itself stops when nothing has moved for some minutes
    [string]$LogDir = $env:PIPELINE_LOGS
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'apk-lib.ps1'); . (Join-Path $PSScriptRoot 'device-lib.ps1')
$tools = Join-Path $PSScriptRoot '../scripts'; $snapshot = 'pipeline_ready'
if (-not $LogDir) { $LogDir = Join-Path ([IO.Path]::GetTempPath()) "device-test-$PID" }
New-Item -ItemType Directory -Force $LogDir | Out-Null; $emulatorLog = Join-Path $LogDir 'emulator.log'
if (-not $AtLeast -or $AtLeast -gt $Phones) { $AtLeast = $Phones }

# Not the change's fault. $busy: it was this computer's load, so the pipeline waits for a calmer one before the next run.
class MachineTrouble : Exception { [bool]$Busy; MachineTrouble([string]$why, [bool]$busy) : base($why) { $this.Busy = $busy } }
function Stop-Test([string]$why, [switch]$Busy) { throw [MachineTrouble]::new($why, $Busy) }
function Write-Busy([string]$why) { if ($env:PIPELINE_BUSY) { Set-Content $env:PIPELINE_BUSY $why } }

# One of the project's commands. Its exit code, or 2 when it ran out of time.
function Invoke-Test([string]$line, [datetime]$until) {
    $code = "`$ErrorActionPreference = 'Stop'; `$global:LASTEXITCODE = 0`ntry { & {`n$line`n}; exit `$LASTEXITCODE } catch { Write-Host `"`$_`"; exit 2 }"
    $i = [Diagnostics.ProcessStartInfo]::new((Get-Process -Id $PID).Path); $i.UseShellExecute = $false; $i.WorkingDirectory = (Get-Location).Path
    foreach ($a in '-NoProfile', '-NonInteractive', '-EncodedCommand', [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($code))) { $i.ArgumentList.Add($a) }
    $p = [Diagnostics.Process]::Start($i)
    if (-not $p.WaitForExit([int][Math]::Max(1000, ($until - (Get-Date)).TotalMilliseconds))) { $p.Kill($true); Write-Host "Stopped after $Minutes minutes."; return 2 }
    $p.ExitCode
}
# What the phones couldn't help, since $since.
function Get-Trouble([datetime]$since) { @{ Starved = Get-Starvation $load $since; Apart = $(if (-not $Alone) { Get-ReachProblem $adb $serials }) } }

$exit = 2; $started = @(); $probe = $null; $load = Join-Path $LogDir 'load.csv'; $until = (Get-Date).AddMinutes($Minutes)
Remove-Item $load -Force -ErrorAction SilentlyContinue      # another check's, in the same folder
try {
    try { $sdk = Get-AndroidSdk } catch { Stop-Test $_.Exception.Message }
    $env:ANDROID_HOME = $sdk; $adb = Join-Path $sdk 'platform-tools/adb.exe'
    $names = @('a', 'b', 'c', 'd' | Select-Object -First $Phones | ForEach-Object { "${Avd}_$_" })
    foreach ($n in $names) { $bad = Confirm-Avd $sdk $n $Image $Device (Join-Path $LogDir 'create-avd.log'); if ($bad) { Stop-Test $bad } }

    # Before anything boots: a phone that starts on a full computer takes 20 minutes to fail.
    $free = Get-FreeGb; $count = Select-PhoneCount $Phones $AtLeast $free
    if (-not $count) { Stop-Test ("{0:N0} GB of memory free, and {1} phone(s) need {2}" -f [Math]::Floor($free), $AtLeast, ($AtLeast * $PhoneGb)) -Busy }

    $avdHome = if ($env:ANDROID_AVD_HOME) { $env:ANDROID_AVD_HOME } else { Join-Path $HOME '.android/avd' }
    $isFree = { param($p) -not (Get-NetTCPConnection -State Listen -LocalPort $p, ($p + 1) -ErrorAction SilentlyContinue) }
    # Older copies of start-emulator.ps1 don't size the cores for more than one.
    $sizes = (Get-Command (Join-Path $tools 'start-emulator.ps1')).Parameters.ContainsKey('Emulators')

    while ($true) {
        $names = @($names | Select-Object -First $count)
        # The record is the first phone's, so it goes when that phone does.
        $record = Join-Path $avdHome "$($names[0]).avd/pipeline-ready.json"
        $saved = try { Get-Content $record -Raw -ErrorAction Stop | ConvertFrom-Json } catch { $null }
        $why = if (-not $SetUp) { 'no -SetUp' } else { Get-SavedProblem $saved $count (Get-Date) { param($a) Test-Path (Join-Path $avdHome "$a.avd/snapshots/$snapshot") } $isFree }
        $ports = if (-not $why) { @($saved.ports) } else { @($Port..5584 | Where-Object { $_ % 2 -eq 0 -and (& $isFree $_) } | Select-Object -First $count) }
        if ($ports.Count -lt $count) { Stop-Test "no $count free ports from $Port to 5584" }
        Write-Host $(if ($why) { "New phones on $($ports -join ', '): $why" } else { "The phones saved in $($saved.month), on $($ports -join ', ')" })
        # A wipe takes the snapshot with it.
        if ($why) { Remove-Item $record -Force -ErrorAction SilentlyContinue }
        $from = if ($why) { '-no-snapshot -wipe-data' } else { "-snapshot $snapshot -no-snapshot-save" }
        $refused = $false
        for ($i = 0; $i -lt $count; $i++) {
            $more = if ($sizes -and $count -gt 1) { @('-Emulators', $count) + @(if ($count -eq 2) { '-BothAtOnce' }) } else { @() }
            $started += $ports[$i]
            $out = @(& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $tools 'start-emulator.ps1') -Avd $names[$i] -Port $ports[$i] -Headless -Extra "-no-audio $from" -TimeoutSec $BootTimeoutSeconds -OwnerPid $PID @more 2>&1 | ForEach-Object { "$_" })
            $code = $LASTEXITCODE; $out | Add-Content $emulatorLog
            if ($code -eq 5) { $refused = $true; break }      # no processors for that many
            if ($code) { Stop-Test "$($names[$i]) didn't start on $($ports[$i]): $($out[-1])" -Busy:((Get-ComputerLoad) -gt $SmokeBusy) }
            $serial = "emulator-$($ports[$i])"
            if (-not (Test-AvdSays { & $adb -s $serial emu avd name 2>$null } $names[$i])) { Stop-Test "$serial is someone else's phone, not $($names[$i])" }
        }
        if (-not $refused) { break }
        if ($count -le $AtLeast) { Stop-Test "no processors for $count phones: $($out[-1])" -Busy }
        Write-Host "No processors for $count phones, so $AtLeast."; $count = $AtLeast
    }
    $serials = @($ports | ForEach-Object { "emulator-$_" }); $env:DEVICE_SERIALS = $serials -join ','

    # On the first phone's own processors, at its priority.
    $info = [Diagnostics.ProcessStartInfo]::new((Get-Process -Id $PID).Path); $info.UseShellExecute = $false; $info.CreateNoWindow = $true
    foreach ($a in '-NoProfile', '-File', (Join-Path $PSScriptRoot 'load-probe.ps1'), '-Csv', $load, '-OwnerPid', "$PID") { $info.ArgumentList.Add($a) }
    $phone = Get-CimInstance Win32_Process -Filter "Name LIKE 'qemu-system%'" | Where-Object { $_.CommandLine -match "-port $($ports[0])\b" } | Select-Object -First 1
    $probe = [Diagnostics.Process]::Start($info)
    if ($phone) { $its = Get-Process -Id $phone.ProcessId; $probe.ProcessorAffinity = $its.ProcessorAffinity; $probe.PriorityClass = $its.PriorityClass }
    $first = (Get-Date).AddMinutes(3); while (-not (Test-Path $load) -and -not $probe.HasExited -and (Get-Date) -lt $first) { Start-Sleep 1 }
    if ($probe.HasExited) { Write-Host "load-probe.ps1 ended by itself, so nothing here can tell a starved phone from a slow app." }
    elseif (-not (Test-Path $load)) { Stop-Test "nothing at the phones' priority got a processor for 3 minutes" -Busy }

    if (-not $Alone) { $apart = Get-ReachProblem $adb $serials 12; if ($apart) { Stop-Test $apart } }

    $code = 0; $since = Get-Date
    if ($why -and $SetUp) {
        Write-Host 'Setting the phones up'; $code = Invoke-Test $SetUp $until
        if (-not $code) {
            $bad = Save-Phones $adb $names $ports $snapshot $record (Get-Date)
            Write-Host $(if ($bad) { "Not saved, so the next run sets them up again: $bad" } else { 'Saved for the rest of the month' })
        }
    }
    if (-not $code) { $since = Get-Date; $code = Invoke-Test $Run $until }
    $t = if ($code) { Get-Trouble $since } else { @{} }
    $v = Get-DeviceVerdict $code $t.Starved $t.Apart
    if ($v.Busy) { Write-Busy $v.Busy }
    $exit = $v.Exit; Write-Host "$count phone(s): $($v.Why)"
} catch [MachineTrouble] {
    if ($_.Exception.Busy) { Write-Busy $_.Exception.Message }
    Write-Host "Not the app's fault: $($_.Exception.Message)"
} catch {
    Write-Host "A mistake in device-test.ps1, or an SDK it doesn't know: $($_.Exception.Message) ($($_.InvocationInfo.ScriptLineNumber))"
} finally {
    if ($probe -and -not $probe.HasExited) { $probe.Kill() }
    # Only the ones this run started: stop-emulator.ps1 refuses anyone else's.
    foreach ($p in $started) { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $tools 'stop-emulator.ps1') -Port $p -OwnerPid $PID *>> $emulatorLog }
}
exit $exit
