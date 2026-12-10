# test-emulator-lib.ps1 -- which cores, who owns what, and the shared wake event, without starting an emulator.
# Windows only. Not shipped with the skill. Exit code: 0 all passed, 1 something failed.
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("emu-lib-" + [Guid]::NewGuid().ToString("N"))
$env:CLAUDE_CONFIG_DIR = $tmp; $env:COMPUTERNAME = "TESTHOST"
$env:FENCED_LOAD_CONFIG = Join-Path $tmp "fenced-load.conf"; $env:ANDROID_EMULATOR_CPUS = ""
$machines = Join-Path $tmp "skills\home-lab-workstation\machines"
New-Item -ItemType Directory -Force $machines, (Join-Path $tmp "sessions"), (Join-Path $tmp "projects\p"), (Join-Path $tmp "store") | Out-Null
. (Join-Path $PSScriptRoot "..\skills\android-app-development\scripts\emulator-lib.ps1")
$script:failed = 0
function Check([string]$name, $got, $want) {
    if ("$got" -eq "$want") { "ok    $name" } else { $script:failed++; "FAIL  ${name}: got '$got', want '$want'" }
}
function New-Cpus([int]$count, [scriptblock]$core, [scriptblock]$efficiency, [scriptblock]$preference) {
    0..($count - 1) | ForEach-Object { New-Object PSObject -Property @{ Cpu = $_; Core = (& $core $_); Efficiency = (& $efficiency $_); Preference = (& $preference $_) } }
}
$pair = { param($c) $c - $c % 2 }; $zero = { 0 }
try {
    # Cores. In the first case the last core is the most preferred, as on real processors.
    $r = New-Cpus 16 $pair $zero { param($c) @(5, 1, 7, 0, 4, 6, 3, 9)[[Math]::Floor($c / 2)] }
    Check "least preferred whole cores, not the last ones" ((Select-LeastPreferredCpus $r (0..15)) -join ",") "2,3,6,7"
    Check "never a reserved core" ((Select-LeastPreferredCpus $r (8..15)) -join ",") "8,9,12,13"
    $r = New-Cpus 12 { param($c) if ($c -lt 8) { $c - $c % 2 } else { $c } } { param($c) [int]($c -lt 8) } $zero
    Check "efficiency cores first" ((Select-LeastPreferredCpus $r (0..11)) -join ",") "8,9,10,11"
    Check "half of a small machine" (@(Select-LeastPreferredCpus (New-Cpus 4 $pair $zero $zero) (0..3)).Count) 2
    Check "no profile: Windows' ranking" (Get-EmulatorCpus).Source "the cores Windows prefers least"
    "POOL=0-1", "RESERVED=1" | Set-Content $env:FENCED_LOAD_CONFIG
    Check "fenced-load pool without its reserved cores" (Get-EmulatorCpus).Cpus "0"
    "# Host", "- Reserved for people: **CPUs 0-1**. Allowed pool for background work: **1**." | Set-Content (Join-Path $machines "testhost.md")
    Check "profile: allowed pool" (Get-EmulatorCpus).Cpus "1"
    "- Agents run emulators on CPUs 9.", "- Emulators, if limited: CPUs 0-1 (mask 0x3)." | Add-Content (Join-Path $machines "testhost.md")
    Check "profile: its emulator line wins" (Get-EmulatorCpus).Cpus "0,1"
    "nothing useful" | Set-Content (Join-Path $machines "testhost.md"); Remove-Item $env:FENCED_LOAD_CONFIG
    $threw = $false; try { [void](Get-EmulatorCpus) } catch { $threw = $true }
    Check "an unreadable profile stops the start" $threw "True"
    Check "-Cpus overrides it" (Get-EmulatorCpus "1").Cpus "1"

    # Owners.
    $file = Join-Path $tmp "store\local_x.json"
    function New-Record($change) {
        $r = @{ session = "s1"; sessionFile = ""; ownerPid = 999999; ownerStart = "1"; ownerNamed = $true }
        foreach ($k in $change.Keys) { $r[$k] = $change[$k] }
        New-Object PSObject -Property $r
    }
    function State($change) { (Get-OwnerState (New-Record $change))[0] }
    $live = @{ ownerPid = $PID; ownerStart = (Get-StartStamp $PID) }
    Check "owner process running" (State $live) "held"
    Check "a reused pid is not the owner" (State @{ ownerPid = $PID; session = "" }) "gone"
    Check "a shell nobody named has ended" (State @{ session = ""; ownerNamed = $false }) "unclear"
    Check "no process and no transcript" (State @{}) "unclear"
    $transcript = Join-Path $tmp "projects\p\s1.jsonl"; "{}" | Set-Content $transcript
    Check "paused a moment ago" (State @{}) "held"
    (Get-Item $transcript).LastWriteTimeUtc = (Get-Date).ToUniversalTime().AddMinutes(-($IdleMinutes + 5))
    Check "not running and long idle" (State @{}) "gone"
    "{`"pid`":$PID,`"sessionId`":`"s1`"}" | Set-Content (Join-Path $tmp "sessions\1.json")
    Check "resumed under another pid" (State @{}) "held"
    '{"isArchived":false}' | Set-Content $file
    Check "open in the app" (State ($live + @{ sessionFile = $file })) "held"
    '{"isArchived":true}' | Set-Content $file
    Check "archived, even with its process still there" (State ($live + @{ sessionFile = $file })) "archived"
    Remove-Item $file
    Check "deleted" (State @{ sessionFile = $file }) "archived"

    # The wake event. Always a private name: the real one belongs to every headless emulator that is open.
    $WakeEvent = "emu-lib-test-" + [Guid]::NewGuid().ToString("N")
    $OwnerDir = Join-Path $tmp "owners"; $log = Join-Path $OwnerDir "log.txt"
    $gone = New-Object PSObject -Property @{ Serial = "emulator-0"; Avd = "Test"; Port = 0; Qemu = 0; Launcher = 0 }
    function Stop-Gone { Stop-OneEmulator $gone "test" 6>$null }
    Check "no event is normal" (Reset-WakeEvent) "none"
    Check "a stop without the event succeeds" (Stop-Gone) "True"
    $event = New-Object Threading.EventWaitHandle $false, ([Threading.EventResetMode]::ManualReset), $WakeEvent
    try {
        Check "an event that is clear is left alone" (Reset-WakeEvent) "clear"
        [void]$event.Set()
        Check "a signalled event is reset" (Reset-WakeEvent) "reset"
        Check "and stays clear" $event.WaitOne(0) "False"
        [void]$event.Set()
        Check "a stop resets it" "$(Stop-Gone) $($event.WaitOne(0))" "True False"
        Check "and logs that" ([bool]((Get-Content $log)[-1] -match "cleared the event")) "True"
        function Reset-WakeEvent { "failed: test" }
        Check "a failed reset is not a failed stop" (Stop-Gone) "True"
        Check "but it is said" ([bool]("$(Stop-OneEmulator $gone 'test' 6>&1)" -match "could not be reset .failed: test")) "True"
        Check "and logged" ([bool]((Get-Content $log)[-1] -match "wake event failed: test")) "True"
    } finally { $event.Dispose() }
} finally { Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue }
if ($script:failed) { "$($script:failed) failed"; exit 1 }
exit 0
