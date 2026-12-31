# What a test on several emulators has to know that isn't the app: is there room for them, did they get the processor, can they
# reach each other, and may a saved set be used again. Dot-sourced by device-test.ps1; tested by tools/test-pipeline-kit.ps1.
$PhoneGb = 5        # one emulator took 3 to 6 GB of memory; with less than this for each, a computer ran out
$WaitedAt = 35      # percent of the time an emulator's work waited for a processor. Over it, a slow app and a starved one look the same

# ---- room ----

# Free memory in GB. The lower of what's free now and what Windows can still promise: it can have the first and be out of the second.
function Get-FreeGb { $o = Get-CimInstance Win32_OperatingSystem; [Math]::Min($o.FreePhysicalMemory, $o.FreeVirtualMemory) / 1MB }
# How many phones to start: all that were asked for, else the fewest the test can do with. Without room for those: one is never
# refused, two only start when the caller said -EvenIfFull, and more don't (0).
function Select-PhoneCount([int]$Wanted, [int]$AtLeast, [double]$Free, [bool]$EvenIfFull, [double]$Each = $PhoneGb) {
    foreach ($n in $Wanted, $AtLeast) { if ($n -ge 1 -and $Free -ge $n * $Each) { return $n } }
    if ($AtLeast -eq 1 -or ($AtLeast -eq 2 -and $EvenIfFull)) { return $AtLeast }
    0
}
# What start-emulator.ps1 is told about the others. -BothAtOnce takes people's processors, so only for two that talk to each other.
function Get-StartOptions([int]$Count, [bool]$Alone) { if ($Count -gt 1) { '-Emulators'; $Count; if ($Count -eq 2 -and -not $Alone) { '-BothAtOnce' } } }

# ---- the processor the phones didn't get ----

# load-probe.ps1 writes "<unix time>,<percent waited>" from the phones' own processors, at their priority. That is what a phone
# feels: a computer at 100% starves nobody when what fills it gives way. A look that never came waited all of its time: a probe
# that gets no turn at all writes nothing. In words, or nothing: then it's no excuse.
function Get-Starvation([string]$Csv, [datetime]$Since, [datetime]$Now = (Get-Date), [double]$Limit = $WaitedAt, [int]$Every = 5) {
    if (-not $Csv -or -not (Test-Path $Csv)) { return }
    $from = [DateTimeOffset]::new($Since).ToUnixTimeSeconds(); $last = $from
    $lines = @(Get-Content $Csv | Where-Object { $_ -match '^\d+,\d+$' } | ForEach-Object { , [long[]]($_ -split ',') } | Where-Object { $_[0] -ge $from })
    $looks = @(foreach ($l in $lines + , @([DateTimeOffset]::new($Now).ToUnixTimeSeconds(), -1)) {
        if ($l[0] - $last -gt 3 * $Every) { @(100) * [int][Math]::Floor(($l[0] - $last) / $Every - 1) }
        if ($l[1] -ge 0) { $l[1] }; $last = $l[0]
    })
    if (-not $looks.Count) { return }
    $waited = ($looks | Measure-Object -Average).Average
    if ($waited -gt $Limit) { 'the phones waited {0:N0}% of the time for a processor (over {1}% is too little to go by)' -f $waited, $Limit }
}

# ---- can they reach each other ----

function Get-PhoneAddress($Adb, [string]$Serial) { [regex]::Match("$(& $Adb -s $Serial shell ip -f inet addr show wlan0 2>$null)", 'inet (\d+\.\d+\.\d+\.\d+)').Groups[1].Value }
# In pairs: the first with the second, the third with the fourth. In words, or nothing when they all can.
function Get-ReachProblem($Adb, [string[]]$Serials, [int]$Tries = 3, [int]$Pause = 5) {
    for ($i = 0; $i + 1 -lt $Serials.Count; $i += 2) {
        $a = $Serials[$i]; $b = $Serials[$i + 1]; $ok = $false
        for ($t = 1; $t -le $Tries -and -not $ok; $t++) {
            $to = Get-PhoneAddress $Adb $b
            $ok = $to -and "$(& $Adb -s $a shell ping -c 1 -W 5 $to 2>$null)" -match '\b1 (packets )?received'
            if (-not $ok -and $t -lt $Tries) { Start-Sleep $Pause }
        }
        if (-not $ok) { return "$a and $b can't reach each other over the emulators' Wi-Fi" }
    }
}

# ---- the saved phones ----
# Setting an app up on two phones through its own screens can take longer than the test. So the phones are saved as emulator
# snapshots once set up, and each run starts from those. Keys in Android's Keystore can't be copied any other way.
#   - only on the ports they were saved on: an emulator's Wi-Fi address comes from its port, so on others the phones look for each
#     other where they no longer are
#   - made again each month: a saved phone never tests the first run, and gets older than any real user's
#   - only the whole set: half of a pair remembers another half

# Why the saved phones can't be used, or nothing.
function Get-SavedProblem($Saved, [int]$Phones, [datetime]$Now, [scriptblock]$HasSnapshot, [scriptblock]$PortFree) {
    if (-not $Saved) { return 'no saved phones yet' }
    if (@($Saved.ports).Count -ne $Phones) { return "$(@($Saved.ports).Count) phones were saved, and this run has $Phones" }
    if ($Saved.month -ne $Now.ToString('yyyy-MM', [cultureinfo]::InvariantCulture)) { return "the saved phones are from $($Saved.month), and are made again each month" }
    foreach ($a in $Saved.avds) { if (-not (& $HasSnapshot $a)) { return "$a has lost its snapshot" } }
    foreach ($p in $Saved.ports) { if (-not (& $PortFree $p)) { return "port $p, which a phone was saved on, is taken" } }
}
# Saves them all, or says why not. The record is written last, so half a set is never taken for a whole one.
function Save-Phones($Adb, [string[]]$Avds, [int[]]$Ports, [string]$Snapshot, [string]$Record, [datetime]$Now) {
    Remove-Item $Record -Force -ErrorAction SilentlyContinue
    foreach ($p in $Ports) {
        $said = "$(& $Adb -s "emulator-$p" emu avd snapshot save $Snapshot 2>&1)"
        if ($said -notmatch '\bOK\b') { return "couldn't save emulator-${p}: $(if ($said) { $said } else { 'no answer' })" }
    }
    @{ month = $Now.ToString('yyyy-MM', [cultureinfo]::InvariantCulture); avds = $Avds; ports = $Ports } | ConvertTo-Json | Set-Content $Record
}

# ---- whose fault ----

# One of the project's commands. Its exit code, or 2 when it threw, or ran past $until. -OutputFormat Text: a command given this way
# otherwise writes to a log as XML, with the computer's and the user's name in it.
function Invoke-Test([string]$Line, [datetime]$Until) {
    $code = "`$ErrorActionPreference = 'Stop'; `$global:LASTEXITCODE = 0`ntry { & {`n$Line`n}; exit `$LASTEXITCODE } catch { Write-Host `"`$_`"; exit 2 }"
    $i = [Diagnostics.ProcessStartInfo]::new((Get-Process -Id $PID).Path); $i.UseShellExecute = $false; $i.WorkingDirectory = (Get-Location).Path
    foreach ($a in '-NoProfile', '-NonInteractive', '-OutputFormat', 'Text', '-EncodedCommand', [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($code))) { $i.ArgumentList.Add($a) }
    $p = [Diagnostics.Process]::Start($i)
    if (-not $p.WaitForExit([int][Math]::Max(1000, ($Until - (Get-Date)).TotalMilliseconds))) { $p.Kill($true); Write-Host 'Stopped: out of time.'; return 2 }
    $p.ExitCode
}

# What the project's own test ended with, and what that means for the change:
#   0  passed
#   1  something failed that a starved phone could explain: a wait that ran out
#   3  something failed that it can't: the app crashed, or a page finished loading and said something else
#   2, or anything else: the test itself didn't get to an answer
function Get-DeviceVerdict([int]$Code, [string]$Starved, [string]$Apart) {
    $trouble = @($Starved, $Apart | Where-Object { $_ }) -join '; '
    if ($Code -eq 0) { return @{ Exit = 0; Busy = ''; Why = 'passed' } }
    if ($Code -eq 3) { return @{ Exit = 1; Busy = ''; Why = "failed by the app's own doing, whatever the computer was at" } }
    if ($Code -eq 1 -and -not $trouble) { return @{ Exit = 1; Busy = ''; Why = 'failed, on phones that had what they needed' } }
    if ($Code -eq 1) { return @{ Exit = 2; Busy = $trouble; Why = "failed, but $trouble. That says nothing about the app: run it again" } }
    @{ Exit = 2; Busy = $trouble; Why = "the test ended with $Code, without an answer$(if ($trouble) { ": $trouble" })" }
}
