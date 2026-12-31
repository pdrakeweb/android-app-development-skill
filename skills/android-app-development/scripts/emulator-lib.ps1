# emulator-lib.ps1 -- shared by start-emulator.ps1 and stop-emulator.ps1. Dot-sourced, not run.
#
# Three jobs: choose the cores an emulator may use, record who started it, and decide whether a
# running emulator is in use, broken, or left behind.
#
# Records: ~/.android/emulator-owners/emulator-<port>.json, shared by every project and session of
# this user. Stops are logged in log.txt beside them.
# Keep this file ASCII-only (Windows PowerShell 5.1).

$OwnerDir = Join-Path $HOME ".android\emulator-owners"
$ClaudeDir = if ($env:CLAUDE_CONFIG_DIR) { $env:CLAUDE_CONFIG_DIR } else { Join-Path $HOME ".claude" }
$Sdk = if ($env:ANDROID_HOME) { $env:ANDROID_HOME } else { Join-Path $env:LOCALAPPDATA "Android\Sdk" }
$Adb = Join-Path $Sdk "platform-tools\adb.exe"
$EmulatorExe = Join-Path $Sdk "emulator\emulator.exe"
$BootMinutes = 10     # younger than this, an emulator that does not answer is still booting
$WakeEvent = "winsys-qt::sWakeEvent"     # shared by all headless emulators in this Windows session; see Reset-WakeEvent
$ThreadsEach = 4      # CPUs to allow per emulator: a busy one used about 3, and the usual AVD has 4 virtual CPUs
$CpuCount = [Math]::Min(64, [Environment]::ProcessorCount)     # one processor group is all an affinity mask covers
$IdleMinutes = 60     # a paused session keeps its emulator this long after its last activity

function Write-Log([string]$text) {
    New-Item -ItemType Directory -Force $OwnerDir | Out-Null
    Add-Content (Join-Path $OwnerDir "log.txt") ("{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $text)
}

# adb can hang on a wedged emulator, so every call has a time limit. Returns $null on a timeout.
function Invoke-Adb([string]$arguments, [int]$seconds = 20) {
    $info = New-Object Diagnostics.ProcessStartInfo $Adb, $arguments
    $info.UseShellExecute = $false; $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true; $info.RedirectStandardError = $true
    $p = [Diagnostics.Process]::Start($info)
    $out = $p.StandardOutput.ReadToEndAsync(); $err = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit($seconds * 1000)) { try { $p.Kill() } catch { Write-Log "adb $arguments timed out and could not be ended: $_" }; return $null }
    # A daemon started by this call can hold the pipes open, so do not wait for them without a limit.
    if (-not $out.Wait(2000)) { return "" }
    [void]$err.Wait(500)
    $out.Result.Trim()
}

# --- Cores ------------------------------------------------------------------------------------

function ConvertTo-CpuList([string]$text) {
    $list = @()
    foreach ($part in ($text -split "[,\s]+" | Where-Object { $_ })) {
        if ($part -match '^(\d+)-(\d+)$') { $list += [int]$Matches[1]..[int]$Matches[2] }
        elseif ($part -match '^\d+$') { $list += [int]$part }
        else { throw "Cannot read '$part' in the CPU list '$text'." }
    }
    @($list | Sort-Object -Unique)
}

# Which logical CPUs belong to which core.
function Get-CpuTopology {
    if (-not ("EmuCpuSets" -as [type])) {
        Add-Type -TypeDefinition @"
using System; using System.Collections.Generic; using System.Runtime.InteropServices;
public static class EmuCpuSets {
    [DllImport("kernel32.dll")] static extern bool GetSystemCpuSetInformation(IntPtr info, uint length, out uint needed, IntPtr process, uint flags);
    public static List<int[]> Read() {
        var rows = new List<int[]>(); uint n;
        GetSystemCpuSetInformation(IntPtr.Zero, 0, out n, IntPtr.Zero, 0);
        if (n == 0) return rows;
        IntPtr b = Marshal.AllocHGlobal((int)n);
        try {
            if (!GetSystemCpuSetInformation(b, n, out n, IntPtr.Zero, 0)) return rows;
            for (int o = 0; o < n; o += Marshal.ReadInt32(b, o))
                rows.Add(new int[] { Marshal.ReadInt16(b, o + 12), Marshal.ReadByte(b, o + 14), Marshal.ReadByte(b, o + 15) });
        } finally { Marshal.FreeHGlobal(b); }
        return rows;
    }
}
"@
    }
    # Affinity masks cover one processor group, so only group 0 (the first 64 CPUs) is used.
    [EmuCpuSets]::Read() | Where-Object { $_[0] -eq 0 } | ForEach-Object {
        New-Object PSObject -Property @{ Cpu = $_[1]; Core = $_[2] }
    }
}

# Whole cores for this many emulators, from the top of the machine down. The lowest-numbered third is
# always left for people's apps: at least 4 CPUs, but never more than half of the machine.
# $reserved: more CPUs to leave alone. Room: how many emulators fit. Cpus: the range for $emulators.
function Select-EmulatorCpus($topology, [int]$emulators, $reserved = @()) {
    $total = @($topology).Count
    $keep = [Math]::Min([Math]::Floor($total / 2), [Math]::Max(4, [Math]::Ceiling($total / 3)))
    $kept = 0; $free = @()
    foreach ($core in @($topology | Group-Object Core | Sort-Object { ($_.Group | Measure-Object Cpu -Minimum).Minimum })) {
        $ids = @($core.Group | ForEach-Object { $_.Cpu })
        if ($kept -lt $keep) { $kept += $ids.Count }
        elseif (-not @($ids | Where-Object { $reserved -contains $_ })) { $free = @(, $ids) + $free }
    }
    $picked = @()
    foreach ($ids in $free) { if ($picked.Count -ge $emulators * $ThreadsEach) { break }; $picked += $ids }
    New-Object PSObject -Property @{
        Cpus = @($picked | Sort-Object); Supply = @($free | ForEach-Object { $_ } | Sort-Object)
        Room = [int][Math]::Floor(@($free | ForEach-Object { $_ }).Count / $ThreadsEach)
    }
}

# $want CPUs or more: $range, then whole cores from the rest of the machine, highest-numbered first.
function Add-PeoplesCpus($topology, $range, [int]$want) {
    $all = @($range)
    foreach ($core in @($topology | Group-Object Core | Sort-Object { ($_.Group | Measure-Object Cpu -Minimum).Minimum } -Descending)) {
        if ($all.Count -ge $want) { break }
        $all += @($core.Group | ForEach-Object { $_.Cpu } | Where-Object { $all -notcontains $_ })
    }
    @($all | Sort-Object)
}

function Format-Cpus($cpus) {
    $runs = @()
    foreach ($c in @($cpus | Sort-Object)) {
        if ($runs.Count -and $runs[-1][1] -eq $c - 1) { $runs[-1][1] = $c } else { $runs += , @($c, $c) }
    }
    @($runs | ForEach-Object { if ($_[0] -eq $_[1]) { "$($_[0])" } else { "$($_[0])-$($_[1])" } }) -join ","
}

# Total: how many emulators the machine must carry once this one is up. Job: the most this job runs
# at once. $port is the one being started, so it is not counted as running.
# Agreed: an earlier start of this job was accepted for all of them, so the rest are not refused.
function Get-EmulatorNeed($live, $me, [int]$port, [int]$jobNeeds = 1) {
    $mine = 0; $others = 0; $agreed = 0; $both = $false
    foreach ($e in @($live | Where-Object { $_ -and $_.Port -ne $port })) {
        $r = Get-LiveRecord $e
        if ($r -and (Test-Mine $r $me)) {
            $mine++; $agreed = [Math]::Max($agreed, [int]$r.emulators)
            if ($r.bothAtOnce) { $both = $true }
        } else { $others++ }
    }
    $job = [Math]::Max($jobNeeds, $mine + 1)
    $isAgreed = $mine -gt 0 -and $agreed -ge $job
    New-Object PSObject -Property @{ Total = $others + $job; Job = $job; Others = $others; Mine = $mine; Agreed = $isAgreed; BothAtOnce = ($both -and $isAgreed) }
}

# -Cpus, then ANDROID_EMULATOR_CPUS, then this machine's profile, each used whole. Otherwise sized
# from need and supply. $emulators: all that must run. $job: how many of those are this job's.
# Problem: why they do not fit ("" when they do). Then a job of one shares the range, a job of two is
# refused unless $bothAtOnce, which borrows people's CPUs, and a job of three or more is refused.
function Get-EmulatorCpus([string]$Cpus = "", [int]$emulators = 1, [int]$job = 1, [bool]$bothAtOnce = $false, [bool]$agreed = $false) {
    $source = ""; $list = @(); $reserved = @(); $supply = @(); $room = 0; $warning = ""
    $profileFile = Join-Path $ClaudeDir ("skills\home-lab-workstation\machines\{0}.md" -f $env:COMPUTERNAME.ToLower())
    $loadConf = if ($env:FENCED_LOAD_CONFIG) { $env:FENCED_LOAD_CONFIG } else { Join-Path $HOME ".config\fenced-load\fenced-load.conf" }
    if ($Cpus) { $list = ConvertTo-CpuList $Cpus; $source = "-Cpus" }
    elseif ($env:ANDROID_EMULATOR_CPUS) { $list = ConvertTo-CpuList $env:ANDROID_EMULATOR_CPUS; $source = "ANDROID_EMULATOR_CPUS" }
    $chosen = [bool]@($list).Count     # by whoever started it, so a poor fit is said, not refused
    if (-not $chosen -and (Test-Path $profileFile)) {
        $text = Get-Content $profileFile -Raw
        if ($text -match '(?im)^[-*\s]*Emulators?\b[^\r\n]*?\bCPUs?\s+\**(\d[\d, -]*)' -or
            $text -match '(?im)\ballowed pool\b[^\r\n]*?:\s*(?:CPUs?\s+)?\**(\d[\d, -]*)') {
            try { $list = @(ConvertTo-CpuList $Matches[1]) } catch { $list = @() }
            if (@($list | Where-Object { $_ -ge $CpuCount }).Count) { $list = @() }
            $source = "the machine profile"
            # A broken range is no reason to refuse: size the cores as if there were none, and say so. No range at all is normal.
            if (-not @($list).Count) { $warning = "The machine profile ($profileFile) gives emulator CPUs that can't be used here, so they were sized instead. Correct the line, or take it out: - Emulators: CPUs <first>-<last>" }
        }
    }
    if (@($list).Count) { $supply = $list; $room = [int][Math]::Floor(@($list).Count / $ThreadsEach) }
    else {
        # That file's POOL is for deliberate load, not for emulators. Its RESERVED is for people.
        if (Test-Path $loadConf) {
            # Written by hand: RESERVED=0-15, "0-15", 0 - 15, with or without a comment after it.
            foreach ($line in Get-Content $loadConf) {
                if ($line -notmatch '^\s*RESERVED\s*=([^#;]*)') { continue }
                $said = $Matches[1] -replace '["'']', '' -replace '\s*-\s*', '-'
                try { $reserved = @(ConvertTo-CpuList $said) }
                catch { $warning = "$warning RESERVED in $loadConf can't be read ($($said.Trim())), so emulators may get CPUs it keeps for people. Write it as RESERVED=<first>-<last>.".Trim() }
            }
        }
        $topology = @(Get-CpuTopology)
        if (-not $topology) { throw "Windows did not report its cores. Pass -Cpus." }
        $sized = Select-EmulatorCpus $topology $emulators $reserved
        $list = $sized.Cpus; $supply = $sized.Supply; $room = $sized.Room; $source = "sized for $emulators at once"
    }
    $problem = ""; $borrowed = @()
    if ($emulators -gt $room) {
        $problem = "$emulators at once need $($emulators * $ThreadsEach) CPUs; $source gives emulators $(@($supply).Count)$(if (@($supply).Count) { " (CPUs $(Format-Cpus $supply))" }), enough for $room.$(if ($chosen) { ' That is fine if the others are on different CPUs.' })"
        # Everything is reserved: one emulator still starts, on the last cores.
        $want = if ($bothAtOnce -and $job -eq 2) { $emulators * $ThreadsEach } elseif (-not @($supply).Count) { $ThreadsEach } else { 0 }
        if ($want -and -not $chosen) {
            $before = @($supply); $list = @(Add-PeoplesCpus @(Get-CpuTopology) $before $want)
            $borrowed = @($list | Where-Object { $before -notcontains $_ })
        }
    }
    [long]$mask = 0
    foreach ($c in $list) {
        if ($c -ge $CpuCount) { throw "CPU $c (from $source) does not exist here." }
        $mask = $mask -bor ([long]1 -shl $c)
    }
    if ($mask -eq 0) { throw "No CPUs left for emulators (from $source)." }
    $refuse = $problem -and -not $chosen -and -not $agreed -and ($job -gt 2 -or ($job -eq 2 -and -not $bothAtOnce))
    New-Object PSObject -Property @{ Mask = $mask; Cpus = ($list -join ","); Source = $source; Room = $room; Problem = $problem; Warning = $warning; Borrowed = $borrowed; Refuse = [bool]$refuse }
}

# Sets affinity and priority, reads both back, and returns what did not take (nothing = success).
function Set-BackgroundPolicy($ids, [long]$mask, [string]$priority) {
    foreach ($id in $ids) {
        try {
            $p = Get-Process -Id $id -ErrorAction Stop
            $p.ProcessorAffinity = [IntPtr]$mask
            $p.PriorityClass = $priority
            $p = Get-Process -Id $id -ErrorAction Stop
            if ([long]$p.ProcessorAffinity -ne $mask) { "$($p.ProcessName) ($id) has affinity 0x{0:X}, not 0x{1:X}" -f [long]$p.ProcessorAffinity, $mask }
            if ("$($p.PriorityClass)" -ne $priority) { "$($p.ProcessName) ($id) has priority $($p.PriorityClass), not $priority" }
        } catch { "process ${id}: $($_.Exception.Message)" }
    }
}

# --- Processes and records --------------------------------------------------------------------

# A pid is reused after its process ends; the pid with its start time is not.
function Get-StartStamp([int]$id) {
    try { (Get-Process -Id $id -ErrorAction Stop).StartTime.ToUniversalTime().Ticks.ToString() } catch { "" }
}
function Test-SameProcess($id, $stamp) { [bool]($id -and $stamp -and ((Get-StartStamp $id) -eq "$stamp")) }

# Does this process really answer on its port? An emulator given a port that is taken keeps running
# without one: adb never lists it, and its serial belongs to the other emulator.
function Test-OwnsPort($emulator) {
    [bool](Get-NetTCPConnection -State Listen -LocalPort $emulator.Port -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -eq $emulator.Qemu })
}

# Every running emulator, from the processes. adb alone misses the ones it has lost.
function Get-LiveEmulators {
    foreach ($q in @(Get-CimInstance Win32_Process -Filter "Name LIKE 'qemu-system%'")) {
        $cmd = "$($q.CommandLine)"
        $port = 0
        if ($cmd -match '\s-ports?\s+"?(\d+)') { $port = [int]$Matches[1] }
        else {
            $port = [int](Get-NetTCPConnection -State Listen -OwningProcess $q.ProcessId -ErrorAction SilentlyContinue |
                Where-Object { $_.LocalPort -ge 5554 -and $_.LocalPort -le 5682 -and $_.LocalPort % 2 -eq 0 } |
                Sort-Object LocalPort | Select-Object -First 1 -ExpandProperty LocalPort)
        }
        $avd = if ($cmd -match '\s(?:-avd\s+|@)"?([^\s"]+)') { $Matches[1] } else { "" }
        $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($q.ParentProcessId)"
        $launcher = if ($parent -and $parent.Name -eq "emulator.exe" -and $parent.CreationDate -le $q.CreationDate) { [int]$parent.ProcessId } else { 0 }
        New-Object PSObject -Property @{
            Port = $port; Serial = "emulator-$port"; Avd = $avd; Qemu = [int]$q.ProcessId; Launcher = $launcher
            Started = $q.CreationDate; Headless = [bool]($cmd -match '\s-no-window\b' -or $q.Name -match 'headless')
        }
    }
}

function Get-RecordPath([int]$port) { Join-Path $OwnerDir "emulator-$port.json" }
function Get-Record([int]$port) {
    $f = Get-RecordPath $port
    if (Test-Path $f) { try { Get-Content $f -Raw | ConvertFrom-Json } catch { $null } }
}

# The record counts only if it describes the process that is running now.
function Get-LiveRecord($emulator) {
    $r = Get-Record $emulator.Port
    if ($r -and $r.qemuPid -eq $emulator.Qemu -and (Test-SameProcess $r.qemuPid $r.qemuStart)) { $r }
}

# The desktop app keeps one file per session, which says whether it is archived. Undocumented, so
# nothing depends on finding it.
function Find-SessionFile([string]$hostSession) {
    if (-not $hostSession) { return "" }
    foreach ($root in (Join-Path $env:APPDATA "Claude\claude-code-sessions"), (Join-Path $env:LOCALAPPDATA "Claude-Data\*\claude-code-sessions")) {
        $f = Get-ChildItem (Join-Path $root "*\*\$hostSession.json") -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($f) { return $f.FullName }
    }
    ""
}

# Who is calling. Claude Code sets the session variables; without them it is the given or parent process.
function Get-Me([int]$ownerPid = 0) {
    $named = $true
    $id = $ownerPid
    if (-not $id -and $env:CLAUDE_PID) { $id = [int]$env:CLAUDE_PID }
    if (-not $id) {
        $named = $false
        $id = $PID
        if ([Environment]::CommandLine -match '(start|stop)-emulator\.ps1') { $id = [int](Get-CimInstance Win32_Process -Filter "ProcessId=$PID").ParentProcessId }
    }
    New-Object PSObject -Property @{
        ownerPid = $id; ownerStart = (Get-StartStamp $id); ownerNamed = $named
        session = $(if ($ownerPid) { "" } else { "$env:CLAUDE_CODE_SESSION_ID" })
        hostSession = $(if ($ownerPid) { "" } else { "$env:CLAUDE_CODE_HOST_SESSION_ID" })
    }
}

function Save-Record($emulator, $me, $cpus, [string]$priority, [int]$job = 1, [bool]$bothAtOnce = $false) {
    New-Item -ItemType Directory -Force $OwnerDir | Out-Null
    $record = [ordered]@{
        serial = $emulator.Serial; port = $emulator.Port; avd = $emulator.Avd; headless = $emulator.Headless
        qemuPid = $emulator.Qemu; qemuStart = (Get-StartStamp $emulator.Qemu)
        launcherPid = $emulator.Launcher; launcherStart = $(if ($emulator.Launcher) { Get-StartStamp $emulator.Launcher } else { "" })
        session = $me.session; hostSession = $me.hostSession; sessionFile = (Find-SessionFile $me.hostSession)
        ownerPid = $me.ownerPid; ownerStart = $me.ownerStart; ownerNamed = $me.ownerNamed
        project = (Get-Location).Path; recorded = (Get-Date).ToUniversalTime().ToString("o"); cpus = $cpus.Cpus; priority = $priority
        emulators = $job; bothAtOnce = $bothAtOnce
    }
    $f = Get-RecordPath $emulator.Port
    $record | ConvertTo-Json | Set-Content "$f.tmp" -Encoding UTF8
    Move-Item "$f.tmp" $f -Force
}

function Test-Mine($record, $me) {
    if ($record.session -and $me.session) { return $record.session -eq $me.session }
    [bool]($record.ownerPid -eq $me.ownerPid -and "$($record.ownerStart)" -eq "$($me.ownerStart)")
}

# --- In use, broken or left behind ------------------------------------------------------------

# held: in use. archived / gone: left behind. unclear: ask a person.
# A missing process is not enough: the desktop app ends the process of an idle session to free
# memory, and starts it again when the person comes back.
function Get-OwnerState($record) {
    if ($record.sessionFile) {
        if (Test-Path $record.sessionFile) {
            $archived = $false
            try { $archived = (Get-Content $record.sessionFile -Raw | ConvertFrom-Json).isArchived -eq $true } catch { $archived = $false }
            if ($archived) { return "archived", "its session was archived" }
        } elseif (Test-Path (Split-Path $record.sessionFile)) { return "archived", "its session was deleted" }
    }
    if (Test-SameProcess $record.ownerPid $record.ownerStart) { return "held", "its owner is running" }
    if (-not $record.session) {
        if ($record.ownerNamed) { return "gone", "process $($record.ownerPid), which owned it, has ended" }
        return "unclear", "the shell that started it has ended, and it belongs to no Claude session"
    }
    foreach ($f in @(Get-ChildItem (Join-Path $ClaudeDir "sessions\*.json") -ErrorAction SilentlyContinue)) {
        try { $s = Get-Content $f.FullName -Raw | ConvertFrom-Json } catch { continue }
        if ($s.sessionId -eq $record.session -and (Get-Process -Id $s.pid -ErrorAction SilentlyContinue)) { return "held", "its session is running" }
    }
    $transcript = Get-ChildItem (Join-Path $ClaudeDir "projects\*\$($record.session).jsonl") -ErrorAction SilentlyContinue | Sort-Object LastWriteTimeUtc | Select-Object -Last 1
    if (-not $transcript) { return "unclear", "its session is not running and has no transcript here" }
    $idle = [int]((Get-Date).ToUniversalTime() - $transcript.LastWriteTimeUtc).TotalMinutes
    if ($idle -lt $IdleMinutes) { return "held", "its session is paused, last active $idle min ago" }
    "gone", "its session is not running and was last active $idle min ago"
}

# ok, booting or broken. "device" in adb devices is not health: Android can be dead behind it.
function Get-Health($emulator) {
    $problem = ""
    if (-not (Test-OwnsPort $emulator)) {
        $problem = "it does not own port $($emulator.Port), so adb cannot reach it"
        if (((Get-Date) - $emulator.Started).TotalMinutes -lt $BootMinutes) { return "booting", $problem }
        return "broken", $problem
    }
    $line = @("$(Invoke-Adb 'devices')" -split "\r?\n" | Where-Object { $_ -match "^$($emulator.Serial)\s" })
    $state = if ($line) { ($line[0] -split "\s+")[1] } else { "not listed by adb" }
    if ($state -ne "device") { $problem = "adb: $state" }
    else {
        # "Service activity: not found" also contains "found".
        $answer = Invoke-Adb "-s $($emulator.Serial) shell service check activity" 30
        if ($answer -eq $null) { $problem = "adb says device, but a shell command timed out" }
        elseif ($answer -notmatch 'activity:\s+found') { $problem = "adb says device, but Android's activity service is not running" }
    }
    if (-not $problem) { return "ok", "" }
    if (((Get-Date) - $emulator.Started).TotalMinutes -lt $BootMinutes) { return "booting", $problem }
    "broken", $problem
}

# What a sweep may do about one emulator: keep, stop, or ask.
function Get-Verdict($emulator, $me) {
    $health, $problem = Get-Health $emulator
    $record = Get-LiveRecord $emulator
    $mine = $false; $owner = "unknown"; $state = "unknown"
    if (-not $record) { $action = "ask"; $why = "no record of who started it" }
    else {
        $mine = Test-Mine $record $me
        $owner = if ($mine) { "this session" } else { "$($record.project)" }
        $state, $why = Get-OwnerState $record
        $action = "keep"
        if ($state -eq "archived") { $action = "stop" }
        elseif ($state -eq "gone") {
            $action = "stop"
            if (-not $emulator.Headless) { $action = "ask"; $why += ", but it has a window a person may be using" }
        }
        elseif ($state -eq "unclear") { $action = "ask" }
        elseif ($mine -and $health -eq "broken") { $action = "stop"; $why = $problem }
    }
    New-Object PSObject -Property @{ Emulator = $emulator; Record = $record; Mine = $mine; Owner = $owner; OwnerState = $state; Health = $health; Problem = $problem; Action = $action; Why = $why }
}

function Format-Verdict($v) {
    $e = $v.Emulator
    $age = (Get-Date) - $e.Started
    $cpu = "?"
    try {
        $p = Get-Process -Id $e.Qemu -ErrorAction Stop
        $cpu = "{0}, 0x{1:X}" -f $p.PriorityClass, [long]$p.ProcessorAffinity
    } catch { $cpu = "ended or not readable" }
    "  {0} {1}: {2}{3}, up {4:N1} h, {5}, owner: {6}. {7}: {8}" -f $e.Serial, $e.Avd, $v.Health,
        $(if ($v.Problem) { " ($($v.Problem))" }), $age.TotalHours, $cpu, $v.Owner, $v.Action.ToUpper(), $v.Why
}

# --- Stopping ---------------------------------------------------------------------------------

# A headless emulator that quits cleanly leaves this shared event signalled, and every other headless
# one then uses a full core while idle. Call it only once the quitting process has gone.
# Returns "none" (no event: no headless emulator is open), "clear", "reset", or "failed: <why>".
function Reset-WakeEvent([string]$name = $WakeEvent) {
    $e = $null
    try {
        if (-not [Threading.EventWaitHandle]::TryOpenExisting($name, [ref]$e)) { return "none" }
        if (-not $e.WaitOne(0)) { return "clear" }
        if ($e.Reset()) { return "reset" }
        "failed: Windows refused the reset"
    } catch { "failed: $($_.Exception.Message)" }
    finally { if ($e) { $e.Dispose() } }
}

# Asks first (emu kill, by serial, which works even when adb says "unauthorized"), then ends only
# the processes it identified. Never adb kill-server, never by process name. True if it is gone.
function Stop-OneEmulator($emulator, [string]$reason) {
    $stamps = @{}
    foreach ($id in $emulator.Qemu, $emulator.Launcher) { if ($id) { $stamps[$id] = Get-StartStamp $id } }
    $alive = { @($stamps.Keys | Where-Object { Test-SameProcess $_ $stamps[$_] }) }
    if (& $alive) {
        # By serial only if the serial is this emulator's; otherwise it would stop someone else's.
        $wait = 0
        if (Test-OwnsPort $emulator) { [void](Invoke-Adb "-s $($emulator.Serial) emu kill" 20); $wait = 60 }     # it may be saving a snapshot
        $deadline = (Get-Date).AddSeconds($wait)
        while ((& $alive) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 500 }
        foreach ($id in (& $alive)) {
            $now = Get-CimInstance Win32_Process -Filter "ProcessId=$id"
            if ($now -and $now.Name -match '^(qemu-system|emulator)' -and $emulator.Avd -and $now.CommandLine -match "\s(-avd\s+|@)`"?$([regex]::Escape($emulator.Avd))(`"|\s|$)") {
                Stop-Process -Id $id -Force -ErrorAction SilentlyContinue
                $reason += "; $($now.Name) $id had to be forced"
            }
        }
        Start-Sleep -Seconds 1
    }
    if (& $alive) { Write-Log "$($emulator.Serial) $($emulator.Avd) COULD NOT BE STOPPED: $reason"; return $false }
    $r = Get-Record $emulator.Port
    if ($r -and $r.qemuPid -eq $emulator.Qemu) { Remove-Item (Get-RecordPath $emulator.Port) -Force -ErrorAction SilentlyContinue }
    # A problem here is reported, but the stop itself still succeeded. Write-Host, because the
    # caller reads this function's output as true or false.
    $wake = Reset-WakeEvent
    if ($wake -eq "reset") { $reason += "; cleared the event that makes other headless emulators spin" }
    elseif ($wake -like "failed*") {
        $reason += "; wake event $wake"
        Write-Host "Other headless emulators may now use a full core each while idle: their shared event could not be reset ($wake)."
    }
    Write-Log "$($emulator.Serial) $($emulator.Avd) stopped: $reason"
    $true
}

# Stops what was left behind, reports the rest. Returns lines to print; $script:SweepFailed counts failures.
function Invoke-Sweep($me, [switch]$DryRun) {
    $script:SweepFailed = 0
    foreach ($e in @(Get-LiveEmulators)) {
        $v = Get-Verdict $e $me
        Format-Verdict $v
        if ($v.Action -eq "stop" -and -not $DryRun) {
            if (Stop-OneEmulator $e $v.Why) { "    stopped." } else { $script:SweepFailed++; "    COULD NOT BE STOPPED." }
        }
    }
    # Records whose emulator has already gone.
    foreach ($f in @(Get-ChildItem (Join-Path $OwnerDir "emulator-*.json") -ErrorAction SilentlyContinue)) {
        try { $r = Get-Content $f.FullName -Raw | ConvertFrom-Json } catch { continue }
        if (-not $DryRun -and -not (Test-SameProcess $r.qemuPid $r.qemuStart)) { Remove-Item $f.FullName -Force -ErrorAction SilentlyContinue }
    }
}
