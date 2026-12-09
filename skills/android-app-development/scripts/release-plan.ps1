# The arithmetic behind a release queue (references/parallel-development.md section 7): what a run will take, whether to
# hold the queue for work that is nearly done, and which release each branch will be in. Functions only, no side effects.
# Needs PowerShell 7. Copy it into the project and dot-source it from the watcher. All times are minutes of wall clock.

function Get-Percentile([double[]]$Values, [double]$P) {
    $v = @($Values | Sort-Object); if (-not $v.Count) { return $null }
    $i = ($v.Count - 1) * $P; $a = [int][Math]::Floor($i); $b = [Math]::Min($a + 1, $v.Count - 1)
    $v[$a] + ($v[$b] - $v[$a]) * ($i - $a)
}
function Get-Median([double[]]$Values) { Get-Percentile $Values 0.5 }

# ---- how long a run takes ----
# $Past is finished releases, oldest first: @{ Minutes; Changes = how many branches; Steps = @{ step = minute it ended } }.
# Leave out failed runs, runs that cut no release, and runs something unusual disturbed.

# @{ One = minutes with one branch; Extra = minutes for each further branch }.
# One is the 60th percentile, not the median, because runs go over by more than they come in under.
function Get-RunModel($Past) {
    $p = @($Past | Where-Object { $_ }); if (-not $p.Count) { return @{ One = 10.0; Extra = 1.2 } }
    $single = Get-Median ([double[]]@($p | Where-Object { $_.Changes -eq 1 } | Select-Object -Last 7 | ForEach-Object { $_.Minutes }))
    $extra = if ($null -ne $single) { Get-Median ([double[]]@($p | Where-Object { $_.Changes -gt 1 } | Select-Object -Last 7 | ForEach-Object { ($_.Minutes - $single) / ($_.Changes - 1) })) }
    $extra = if ($null -eq $extra) { 1.2 } else { [Math]::Min(3.0, [Math]::Max(0.3, $extra)) }
    $ones = [double[]]@($p | Select-Object -Last 10 | ForEach-Object { $_.Minutes - $extra * ($_.Changes - 1) })
    @{ One = [Math]::Max(1.0, (Get-Percentile $ones 0.6)); Extra = $extra }
}

# The full length to expect of the run under way. Each finished step says more than the plan did: from there, take what
# was left in past runs. While a step is overdue, the end moves with it.
# $Done: step -> minute it ended. $Planned: One + Extra * (branches - 1). $StepNames: the steps every release has, in order.
function Get-RunLength($Past, $Done, [double]$Elapsed, [double]$Planned, [string[]]$StepNames) {
    $left = {
        param($step)
        $v = @($Past | Where-Object { $_ -and $_.Steps -and $_.Steps[$step] } | Select-Object -Last 7 | ForEach-Object { $_.Minutes - $_.Steps[$step] })
        if ($v.Count -ge 3) { Get-Median ([double[]]$v) }
    }
    $length = $Planned; $at = -1
    for ($i = 0; $i -lt $StepNames.Count; $i++) {
        $ended = if ($Done) { $Done[$StepNames[$i]] }
        if ($ended) { $at = $i; $l = & $left $StepNames[$i]; if ($null -ne $l) { $length = $ended + $l } }
    }
    $next = if ($at + 1 -lt $StepNames.Count) { & $left $StepNames[$at + 1] }
    [Math]::Max($length, $Elapsed + $(if ($null -ne $next) { $next } else { 0.25 }))
}

# Is the model better than a plain median on your own history? Predicts each run from the runs before it only.
# Returns the average miss in minutes: @{ Runs; Median; Model; After = step -> miss once that step has ended }.
# Try a new formula here first, and keep it only if it wins.
function Get-RunBacktest($Past, [string[]]$StepNames, [int]$Skip = 3) {
    $p = @($Past | Where-Object { $_ }); $median = @(); $model = @(); $after = [ordered]@{}
    for ($i = [Math]::Max(1, $Skip); $i -lt $p.Count; $i++) {
        $before = @($p[0..($i - 1)]); $run = $p[$i]; $done = @{}
        $m = Get-RunModel $before; $planned = $m.One + $m.Extra * ($run.Changes - 1)
        $median += [Math]::Abs($run.Minutes - (Get-Median ([double[]]@($before | Select-Object -Last 7 | ForEach-Object { $_.Minutes }))))
        $model += [Math]::Abs($run.Minutes - $planned)
        foreach ($s in $StepNames) {
            if (-not ($run.Steps -and $run.Steps[$s])) { continue }
            $done[$s] = $run.Steps[$s]
            $after[$s] = @($after[$s] | Where-Object { $null -ne $_ }) + [Math]::Abs($run.Minutes - (Get-RunLength $before $done $run.Steps[$s] $planned $StepNames))
        }
    }
    $avg = { param($x) if (@($x).Count) { [Math]::Round((@($x) | Measure-Object -Average).Average, 2) } }
    foreach ($s in @($after.Keys)) { $after[$s] = & $avg $after[$s] }
    @{ Runs = $model.Count; Median = (& $avg $median); Model = (& $avg $model); After = $after }
}

# ---- when a worker will be done ----

# How far off workers' estimates have been: the median of actual/estimated over the last 10, kept within 0.5 to 3.
# 1 until there are three samples.
function Get-EstimateCorrection([double[]]$Ratios) {
    $r = @($Ratios | Select-Object -Last 10)
    if ($r.Count -lt 3) { return 1.0 }
    [Math]::Min(3.0, [Math]::Max(0.5, (Get-Median $r)))
}

# Minutes until a registered worker is expected to queue, or $null when it isn't worth counting on. Once it's late, the
# best guess is a quarter of the time it has already taken; at twice its estimate, stop expecting it.
function Get-RemainingMinutes([double]$Estimate, [double]$Elapsed, [double]$Correction = 1.0) {
    $expected = [Math]::Max(1.0, $Estimate * $Correction)
    if ($Elapsed -lt $expected) { return [Math]::Max(1.0, $expected - $Elapsed) }
    if ($Elapsed -ge 2 * $expected) { return $null }
    [Math]::Max(2.0, 0.25 * $Elapsed)
}

# ---- go or hold ----

# $Queue:    @{ Branch; Urgency (asap|normal|can-wait); Release ($false: docs or tooling); Waited; Solo }, oldest first
# $Incoming: @{ Branch; Urgency; Remaining }
# $Cycle:    minutes for a release with one branch (Get-RunModel's One)
# Returns @{ Go = the branches to integrate now (may be empty); WaitFor = branches held for; WaitMinutes; Why }
#
# Going now finishes what's queued after one cycle, and whatever arrives meanwhile waits for that cycle to end and then
# needs a second one. Waiting r minutes delays each queued branch by r, spares the arrivals that wait, and saves one
# whole cycle. Wait only when the saving is larger.
function Get-ReleaseDecision($Queue, $Incoming, [double]$Cycle, [bool]$ReleaseNow = $false) {
    $q = @($Queue | Where-Object { $_ }); $in = @($Incoming | Where-Object { $_ })
    $go = { param($items, $why) @{ Go = @($items | ForEach-Object { $_.Branch }); WaitFor = @(); WaitMinutes = 0; Why = $why } }
    if (-not $q.Count) { return (& $go @() 'nothing queued') }

    $asap = @($q | Where-Object { $_.Urgency -eq 'asap' -and -not $_.Solo })
    if ($asap.Count) { return (& $go $asap 'marked as soon as possible, so nothing else goes with it') }
    # A batch that failed is retried one branch at a time, to find the one at fault.
    $solo = @($q | Where-Object { $_.Solo } | Sort-Object { $_.Urgency -ne 'asap' } -Stable)
    if ($solo.Count) { return (& $go @($solo[0]) 'its batch failed, so each branch is tested alone') }
    if ($ReleaseNow) { return (& $go $q 'you asked to release now') }

    $rel = @($q | Where-Object { $_.Release })
    if (-not $rel.Count) { return (& $go $q "doesn't reach the app, so there's no release to share") }

    $weight = @{ 'asap' = 3.0; 'normal' = 1.0; 'can-wait' = 0.25 }
    $cap = @{ 'normal' = 2 * $Cycle; 'can-wait' = 6 * $Cycle }   # longest any queued branch is ever held
    $delayPerMinute = 0.0; $room = [double]::MaxValue
    foreach ($b in $rel) {
        $delayPerMinute += $weight[$b.Urgency]
        $room = [Math]::Min($room, $cap[$b.Urgency] - $b.Waited)
    }
    $best = $null
    $sorted = @($in | Sort-Object { $_.Remaining })
    for ($k = 0; $k -lt $sorted.Count; $k++) {
        $r = [double]$sorted[$k].Remaining
        if ($r -gt $room) { break }
        $spared = 0.0
        for ($i = 0; $i -le $k; $i++) { $spared += $weight[$sorted[$i].Urgency] * ([Math]::Max($Cycle, $r) - $r) }
        $net = $spared + $Cycle - $delayPerMinute * $r
        if ($net -gt 0 -and (-not $best -or $net -gt $best.Net)) { $best = @{ Net = $net; R = $r; K = $k } }
    }
    if (-not $best) {
        $why = if (-not $in.Count) { 'no other work is registered' }
               elseif ($sorted[0].Remaining -gt $room -and $sorted[0].Remaining -lt $Cycle) { 'a queued branch has been held long enough' }
               else { 'the next work is too far off to be worth the delay' }
        return (& $go $q $why)
    }
    # Docs and tooling branches take a minute or two and cut no release, so they don't wait with the rest.
    $quick = @($q | Where-Object { -not $_.Release })
    if ($quick.Count) { return (& $go $quick "doesn't reach the app, so it needn't wait for the next release") }
    $names = @($sorted[0..$best.K] | ForEach-Object { $_.Branch })
    @{ Go = @(); WaitFor = $names; WaitMinutes = $best.R; Why = "sharing one release with $($names -join ', ') saves a $([Math]::Round($Cycle))-minute cycle" }
}

# ---- what to expect ----

# The releases to expect, by replaying Get-ReleaseDecision forward: registered work arrives when it's due, and each release
# takes one cycle plus $Extra for each branch after the first. $Running is $null, or @{ Branches; Release; Elapsed;
# RunMinutes (optional, from Get-RunLength) } for the integration under way.
# Returns @{ Branches; Start; Ready } for each release, in order: when its tests start and when it's out, from now.
function Get-ReleaseForecast($Queue, $Incoming, [double]$Cycle, [bool]$ReleaseNow = $false, $Running = $null, [double]$Extra = 0) {
    $quick = 2.0   # a run that cuts no release
    $q = @($Queue | Where-Object { $_ } | ForEach-Object { $_.Clone() })
    $in = @($Incoming | Where-Object { $_ } | Sort-Object { $_.Remaining })
    $now = 0.0
    if ($Running) {
        $length = if (-not $Running.Release) { $quick } elseif ($Running.RunMinutes) { $Running.RunMinutes } else { $Cycle }
        $now = [Math]::Max($(if ($Running.RunMinutes) { 0.1 } else { 1.0 }), $length - $Running.Elapsed)
        if ($Running.Release) { @{ Branches = @($Running.Branches); Start = -$Running.Elapsed; Ready = $now } }
    }
    $start = 0.0   # when the Waited values in $q were true
    for ($step = 0; $step -lt 40 -and ($q.Count -or $in.Count); $step++) {
        foreach ($b in $q) { $b.Waited += $now - $start }; $start = $now
        foreach ($w in @($in | Where-Object { $_.Remaining -le $now + 0.01 })) {
            $q += @{ Branch = $w.Branch; Urgency = $w.Urgency; Waited = $now - $w.Remaining; Release = $true; Solo = $false }
        }
        $in = @($in | Where-Object { $_.Remaining -gt $now + 0.01 })
        if (-not $q.Count) { $now = $in[0].Remaining; continue }
        $later = @($in | ForEach-Object { @{ Branch = $_.Branch; Urgency = $_.Urgency; Remaining = $_.Remaining - $now } })
        $d = Get-ReleaseDecision $q $later $Cycle $ReleaseNow
        if (-not $d.Go.Count) { $now += $d.WaitMinutes; continue }
        $release = [bool]($q | Where-Object { $d.Go -contains $_.Branch -and $_.Release })
        $began = $now; $now += $(if ($release) { $Cycle + $Extra * (@($d.Go).Count - 1) } else { $quick })
        if ($release) { @{ Branches = $d.Go; Start = $began; Ready = $now } }
        $q = @($q | Where-Object { $d.Go -notcontains $_.Branch }); $ReleaseNow = $false
    }
}
