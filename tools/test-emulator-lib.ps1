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
function New-Cpus([int]$count, [int]$perCore) { 0..($count - 1) | ForEach-Object { New-Object PSObject -Property @{ Cpu = $_; Core = $_ - $_ % $perCore } } }
function Range($c) { if (@($c).Count) { "$(@($c)[0])-$(@($c)[-1])" } else { "none" } }
try {
    # Cores: the ranges for 1, 2 and 4 emulators, and how many fit. Above 64 CPUs, Windows splits the
    # machine into groups and only the first is used, so 64 stands for all of those.
    $sizes = @(
        @(4, "2-3 2-3 2-3 fit 0"), @(8, "4-7 4-7 4-7 fit 1"), @(12, "8-11 4-11 4-11 fit 2"), @(16, "12-15 8-15 6-15 fit 2"),
        @(24, "20-23 16-23 8-23 fit 4"), @(32, "28-31 24-31 16-31 fit 5"), @(64, "60-63 56-63 48-63 fit 10"))
    foreach ($s in $sizes) { foreach ($perCore in 1, 2) {
        $t = New-Cpus $s[0] $perCore
        $got = @(foreach ($n in 1, 2, 4) { Range (Select-EmulatorCpus $t $n).Cpus }) -join " "
        Check "$($s[0]) CPUs, $perCore per core" "$got fit $((Select-EmulatorCpus $t 1).Room)" $s[1]
        $bad = @(foreach ($n in 1..20) { $c = (Select-EmulatorCpus $t $n).Cpus
            if (@($c | Where-Object { $_ -lt [Math]::Min(4, $s[0] / 2) }).Count -or @($c | Group-Object { $_ - $_ % $perCore } | Where-Object { $_.Count -ne $perCore }).Count) { $n } })
        Check "$($s[0]) CPUs, $perCore per core: the lowest are left alone, cores stay whole" "$bad" ""
    } }
    $hybrid = 0..11 | ForEach-Object { New-Object PSObject -Property @{ Cpu = $_; Core = $(if ($_ -lt 8) { $_ - $_ % 2 } else { $_ }) } }
    Check "two kinds of core" (Range (Select-EmulatorCpus $hybrid 2).Cpus) "4-11"
    $r = Select-EmulatorCpus (New-Cpus 24 2) 4 (0..15)
    Check "CPUs reserved for people are left alone too" "$(Range $r.Cpus) fit $($r.Room)" "16-23 fit 2"
    $r = Select-EmulatorCpus (New-Cpus 24 2) 1 @(23)
    Check "a core with one reserved CPU is not used" (Range $r.Cpus) "18-21"
    Check "this machine's cores are read" @(Get-CpuTopology).Count ([Math]::Min(64, [Environment]::ProcessorCount))

    # Choosing, on a made-up machine. $cpuCount is the library's own variable.
    $cpuCount = 24
    function Get-CpuTopology { New-Cpus $cpuCount 1 }
    Check "nothing set: sized" (Get-EmulatorCpus).Source "sized for 1 at once"
    $fits = (Get-EmulatorCpus).Room
    Check "as many as fit: no complaint" (Get-EmulatorCpus "" $fits).Problem ""

    # When it does not fit. "Full": as many of other sessions' running as there is room for, at least one.
    # Each: one with none running, one when full, two with none, two when full; then both with -BothAtOnce,
    # as "range+borrowed". R: refused. "!": says it is tight.
    function Show($r) { if ($r.Refuse) { "R" } else { "$(Format-Cpus ($r.Cpus -split ',' | ForEach-Object { [int]$_ }))$(if ($r.Borrowed) { '+' + (Format-Cpus $r.Borrowed) })$(if ($r.Problem) { '!' })" } }
    $full = @(
        @(4, "2-3! 2-3! R R 0-3+0-1! 0-3+0-1!"), @(8, "4-7 4-7! R R 0-7+0-3! 0-7+0-3!"), @(12, "8-11 4-11! 4-11 R 4-11 0-11+0-3!"),
        @(16, "12-15 6-15! 8-15 R 8-15 0-15+0-5!"), @(24, "20-23 8-23! 16-23 R 16-23 0-23+0-7!"),
        @(32, "28-31 12-31! 24-31 R 24-31 4-31+4-11!"), @(64, "60-63 22-63! 56-63 R 56-63 16-63+16-21!"))
    foreach ($s in $full) {
        $cpuCount = $s[0]; function Get-CpuTopology { New-Cpus $cpuCount 2 }
        $running = [Math]::Max(1, (Get-EmulatorCpus).Room)
        $got = @((Get-EmulatorCpus "" 1 1), (Get-EmulatorCpus "" ($running + 1) 1), (Get-EmulatorCpus "" 2 2), (Get-EmulatorCpus "" ($running + 2) 2),
            (Get-EmulatorCpus "" 2 2 $true), (Get-EmulatorCpus "" ($running + 2) 2 $true) | ForEach-Object { Show $_ }) -join " "
        Check "$($s[0]) CPUs, free and full, one and two, -BothAtOnce" $got $s[1]
        Check "$($s[0]) CPUs, full: three are refused, -BothAtOnce or not" "$(Show (Get-EmulatorCpus '' ($running + 3) 3)) $(Show (Get-EmulatorCpus '' ($running + 3) 3 $true))" "R R"
        Check "$($s[0]) CPUs, full: the second of an accepted pair starts" (Get-EmulatorCpus "" ($running + 2) 2 $false $true).Refuse "False"
        Check "$($s[0]) CPUs: one starts with 30 running" (Get-EmulatorCpus "" 31 1).Refuse "False"
    }
    $cpuCount = 4; function Get-CpuTopology { New-Cpus $cpuCount 1 }
    "RESERVED=0-3" | Set-Content $env:FENCED_LOAD_CONFIG
    Check "everything reserved: one still starts, and says what it took" (Show (Get-EmulatorCpus)) "0-3+0-3!"
    Check "CPU lists are printed short" (Format-Cpus 0, 1, 2, 5, 7, 8) "0-2,5,7-8"
    "POOL=0-1", "RESERVED=3" | Set-Content $env:FENCED_LOAD_CONFIG
    Check "fenced-load: its reserved CPUs count, its pool does not" (Get-EmulatorCpus).Cpus "2"
    $cpuCount = 32
    foreach ($line in 'RESERVED=16-31', 'RESERVED="16-31"', "RESERVED = '16-31'", 'RESERVED=16 - 31', 'RESERVED=16-23, 24-31   # people') {
        $line | Set-Content $env:FENCED_LOAD_CONFIG; $r = Get-EmulatorCpus
        Check "fenced-load: $line" "$(Format-Cpus ($r.Cpus -split ',' | ForEach-Object { [int]$_ })) '$($r.Warning)'" "12-15 ''"
    }
    'RESERVED=most of them' | Set-Content $env:FENCED_LOAD_CONFIG; $r = Get-EmulatorCpus
    Check "fenced-load: reserved CPUs it can't read: one starts, with a warning" "$($r.Refuse) $(Format-Cpus ($r.Cpus -split ',' | ForEach-Object { [int]$_ })) $([bool]($r.Warning -match "^RESERVED in .* can't be read \(most of them\)"))" "False 28-31 True"
    $cpuCount = 4; "POOL=0-1", "RESERVED=3" | Set-Content $env:FENCED_LOAD_CONFIG
    $env:ANDROID_EMULATOR_CPUS = "0-1"
    Check "the variable wins over sizing" (Get-EmulatorCpus).Cpus "0,1"
    Check "-Cpus wins over the variable" (Get-EmulatorCpus "1").Cpus "1"
    Check "-BothAtOnce does not go beyond the variable" (Show (Get-EmulatorCpus "" 2 2 $true)) "0-1!"
    Check "nor beyond -Cpus" (Show (Get-EmulatorCpus "1-2" 2 2 $true)) "1-2!"
    $many = Get-EmulatorCpus "" 9 9
    Check "too many on CPUs someone chose: said, not refused" "$($many.Refuse) $([bool]$many.Problem)" "False True"
    "# Host", "- Reserved for people: **CPUs 0-1**. Allowed pool for background work: **1**." | Set-Content (Join-Path $machines "testhost.md")
    Check "the variable wins over the profile" (Get-EmulatorCpus).Cpus "0,1"; $env:ANDROID_EMULATOR_CPUS = ""
    Check "profile: allowed pool" (Get-EmulatorCpus).Cpus "1"
    "- Agents run emulators on CPUs 9.", "- Emulators, if limited: CPUs 0-1 (mask 0x3)." | Add-Content (Join-Path $machines "testhost.md")
    Check "profile: its emulator line wins" (Get-EmulatorCpus).Cpus "0,1"
    Check "profile, full: one more shares its range" (Show (Get-EmulatorCpus "" 5 1)) "0-1!"
    Check "profile: two that do not fit are refused" (Show (Get-EmulatorCpus "" 2 2)) "R"
    Check "profile: -BothAtOnce goes beyond it" (Show (Get-EmulatorCpus "" 2 2 $true)) "0-3+2-3!"
    "nothing useful" | Set-Content (Join-Path $machines "testhost.md"); Remove-Item $env:FENCED_LOAD_CONFIG
    $cpuCount = 8; $one = Get-EmulatorCpus
    Check "a profile without a range: one is sized as usual" (Show $one) "4-7"
    Check "and it says so, and how to add one" ([bool]($one.Warning -match "no emulator CPUs.*add a line.*Emulators: CPUs")) "True"
    Check "two that do not fit are refused" (Show (Get-EmulatorCpus "" 2 2)) "R"
    Check "and start with -BothAtOnce" (Show (Get-EmulatorCpus "" 2 2 $true)) "0-7+0-3!"
    "RESERVED=0-5" | Set-Content $env:FENCED_LOAD_CONFIG
    Check "reserved CPUs are still left alone" (Show (Get-EmulatorCpus)) "6-7!"
    Remove-Item $env:FENCED_LOAD_CONFIG
    foreach ($line in "- Emulators: CPUs 40-47", "- Emulators: CPUs 4 - 7") {
        $line | Set-Content (Join-Path $machines "testhost.md"); $r = Get-EmulatorCpus
        Check "a range that cannot be used ('$line') is the same" "$(Show $r) $([bool]$r.Warning)" "4-7 True"
    }
    "- Reserved for people and streaming: CPUs 0-3.", "- Deliberate load and long background work: CPUs 6-7, fenced-load's POOL." | Set-Content (Join-Path $machines "testhost.md")
    Check "a profile that names CPUs only for load leads to sizing" (Get-EmulatorCpus).Source "sized for 1 at once"
    $threw = $false; try { [void](Get-EmulatorCpus "40") } catch { $threw = $true }
    Check "a CPU typed in -Cpus that does not exist is an error" $threw "True"
    Check "-Cpus overrides the profile, without a warning" "$((Get-EmulatorCpus '1').Cpus)$((Get-EmulatorCpus '1').Warning)" "1"

    # Need: other sessions' emulators, plus the most this job runs at once.
    & {
        $jobSaid = 1; $bothSaid = $false
        $me = "me"; $live = 5554, 5556, 5558 | ForEach-Object { New-Object PSObject -Property @{ Port = $_ } }
        function Get-LiveRecord($e) { if ($e.Port -ne 5558) { @{ who = $(if ($e.Port -eq 5554) { "me" } else { "other" }); emulators = $jobSaid; bothAtOnce = $bothSaid } } }
        function Test-Mine($record, $me) { $record.who -eq $me }
        Check "need: two of others (one unrecorded), one of mine, and this one" (Get-EmulatorNeed $live $me 5560).Total 4
        Check "need: my running one is part of the two this job runs" (Get-EmulatorNeed $live $me 5560 2).Total 4
        Check "need: a job of three" (Get-EmulatorNeed $live $me 5560 3).Total 5
        Check "need: the one already on this port is not counted twice" (Get-EmulatorNeed $live $me 5554).Total 3
        function Pair($n) { "$($n.Job) $($n.Agreed) $($n.BothAtOnce)" }
        Check "job: a second one nobody announced makes it a job of two" (Pair (Get-EmulatorNeed $live $me 5560)) "2 False False"
        $jobSaid = 2
        Check "job: the second of two that were accepted" (Pair (Get-EmulatorNeed $live $me 5560)) "2 True False"
        $bothSaid = $true
        Check "job: -BothAtOnce on the first holds for the second" (Pair (Get-EmulatorNeed $live $me 5560)) "2 True True"
        Check "job: but not for a third" (Pair (Get-EmulatorNeed $live $me 5560 3)) "3 False False"
        Check "need: nothing running" (Get-EmulatorNeed @() $me 5554 2).Total 2
    }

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
