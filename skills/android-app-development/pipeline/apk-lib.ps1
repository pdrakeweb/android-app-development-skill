# What the pipeline's Android checks share: the SDK's tools, what an APK says it is, and what a launch or an install means.
# Dot-sourced by the scripts beside it; tested by tools/test-pipeline-kit.ps1. PowerShell 7.

function Get-AndroidSdk([string]$root = (Get-Location).Path) {
    foreach ($s in $env:ANDROID_HOME, $env:ANDROID_SDK_ROOT) { if ($s -and (Test-Path $s)) { return $s } }
    $line = @(Get-Content (Join-Path $root 'local.properties') -ErrorAction SilentlyContinue | Where-Object { $_ -match '^sdk\.dir=' })[0]
    if (-not $line) { throw 'no Android SDK: ANDROID_HOME is not set, and local.properties has no sdk.dir' }
    $line -replace '^sdk\.dir=', '' -replace '\\\\', '\' -replace '\\:', ':'
}
# The newest build tools. By number: "9.0.0" sorts after "36.0.0" as text.
function Get-BuildTools([string]$sdk) {
    $bt = Get-ChildItem (Join-Path $sdk 'build-tools') -Directory | Sort-Object { try { [version]$_.Name } catch { [version]'0.0' } } | Select-Object -Last 1
    if (-not $bt) { throw "no build-tools under $sdk" }
    $bt.FullName
}

# Makes the phone when it isn't there. Returns what's wrong, or nothing.
function Confirm-Avd([string]$sdk, [string]$avd, [string]$image, [string]$device, [string]$log) {
    $emulator = Join-Path $sdk 'emulator/emulator.exe'
    if (-not (Test-Path $emulator)) { return "Missing: $emulator" }
    if (& $emulator -list-avds | Where-Object { $_.Trim() -eq $avd }) { return }
    Write-Host "Making the phone $avd"
    'no' | & (Join-Path $sdk 'cmdline-tools/latest/bin/avdmanager.bat') create avd -n $avd -k $image -d $device *> $log
    # avdmanager's exit code isn't to be trusted: look for the phone.
    if (-not (& $emulator -list-avds | Where-Object { $_.Trim() -eq $avd })) { "Couldn't make the phone $avd from $image. See $log" }
}

# What "aapt2 dump badging" and "apksigner verify --print-certs" say, as one object.
function ConvertTo-ApkInfo([string]$badging, [string]$certs) {
    $p = [regex]::Match($badging, "package: name='([^']*)' versionCode='([^']*)' versionName='([^']*)'")
    $s = [regex]::Match($certs, 'SHA-256 digest:\s*(\S+)')
    [pscustomobject]@{ Package = $p.Groups[1].Value; Code = $p.Groups[2].Value; Name = $p.Groups[3].Value
        Debuggable = $badging -match '(?m)^application-debuggable'; Signer = $s.Groups[1].Value.ToLower() }
}
function Get-ApkInfo([string]$apk, [string]$tools) {
    $ErrorActionPreference = 'Continue'
    ConvertTo-ApkInfo ((& (Join-Path $tools 'aapt2.exe') dump badging $apk 2>&1 | ForEach-Object { "$_" }) -join "`n") ((& (Join-Path $tools 'apksigner.bat') verify --print-certs $apk 2>&1 | ForEach-Object { "$_" }) -join "`n")
}
# What's wrong with an APK, or nothing: @{ Exit; Why }. The wrong key is the machine's fault (2), the rest the build's (1).
function Get-ApkProblem($apk, [string]$package, [string]$version, $before, [switch]$SameCode) {
    if (-not $apk.Package) { return @{ Exit = 1; Why = "aapt2 can't read it" } }
    if ($apk.Package -ne $package) { return @{ Exit = 1; Why = "it is $($apk.Package), not $package" } }
    if ($version -and $apk.Name -ne $version) { return @{ Exit = 1; Why = "it says version $($apk.Name), not $version" } }
    if ($apk.Debuggable) { return @{ Exit = 1; Why = 'it is debuggable' } }
    if (-not $apk.Signer) { return @{ Exit = 2; Why = 'it is not signed' } }
    if (-not $before) { return }
    if ($apk.Signer -ne $before.Signer) { return @{ Exit = 2; Why = "it is signed with another key than $($before.Name): it can't be installed over it" } }
    # A pre-release has the release's own code, so the next release still installs over it.
    if ($SameCode -and $apk.Code -ne $before.Code) { return @{ Exit = 1; Why = "its versionCode is $($apk.Code), not $($before.Name)'s $($before.Code)" } }
    if (-not $SameCode -and [long]$apk.Code -le [long]$before.Code) { return @{ Exit = 1; Why = "its versionCode is $($apk.Code), and $($before.Name) already has $($before.Code)" } }
}

# ---- the smoke test's judgement ----
# It waits for the app to open, not for a time: a test that looked once, 15 s after the launch, on a computer at 97%, blamed a
# feature for a phone that had not got round to it. A crash still fails at once.
$SmokeBusy = 85      # percent: over this, other work has the computer

# What one look means: wait, ok, crash (the app's fault), starved (the computer's), or, on a computer with room, what's wrong.
function Get-SmokeVerdict {
    param(
        [string]$Package,
        [string]$Crash,            # Android's crash buffer
        [bool]$Running,            # the app's process is there now
        [bool]$Started,            # it has been there at some point
        [double]$Shown = -1,       # seconds since its page came up, with the same process since; -1 when it hasn't
        [double]$Seconds,          # since the launch
        [double]$Busy,             # the computer's average load since the launch, in percent
        [double]$Stay = 10,        # how long it must stay up
        [double]$Limit = 120,      # how long to wait on a computer with room
        [double]$BusyLimit = 600   # and on one without
    )
    if ($Crash -match "Process: $([regex]::Escape($Package))(:\S+)?(,|\s|$)") { return 'crash' }
    if ($Running -and $Shown -ge $Stay) { return 'ok' }
    $starved = $Busy -gt $SmokeBusy
    if ($Seconds -lt $(if ($starved) { $BusyLimit } else { $Limit })) { return 'wait' }
    if ($starved) { return 'starved' }
    if ($Running) { 'blank' } elseif ($Started) { 'stopped' } else { 'never' }
}
$SmokeWords = @{
    crash   = 1, 'it crashed after launch (see the crash buffer at the end of the log)'
    blank   = 1, 'it is running, but no page of it came up and stayed'
    stopped = 1, 'it started and is not running any more'
    never   = 1, 'it never started after launch'
    starved = 2, 'it did not open and stay open, on a computer that other work kept busy'
}
# The computer's load over the next two seconds, in percent. Not a performance counter: their names are translated.
function Get-ComputerLoad { Start-Sleep 2; (Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'").PercentProcessorTime }

# Watches the app after its launch until there's a verdict. Returns it with what it saw.
function Wait-App {
    param($Adb, [string]$Serial, [string]$Package, [scriptblock]$Load = { Get-ComputerLoad }, [hashtable]$Limits = @{})
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $loads = [Collections.Generic.List[double]]::new()
    $started = $false; $shownAt = -1.0; $shownPid = ''; $again = 60; $displayed = "Displayed $([regex]::Escape($Package))/"
    while ($true) {
        $loads.Add((& $Load))
        $id = "$(& $Adb -s $Serial shell pidof $Package)".Trim()      # nothing at all when it isn't running
        if ($id) { $started = $true }
        if ($shownPid -and $id -ne $shownPid) { $shownAt = -1.0; $shownPid = '' }
        if ($id -and -not $shownPid -and ((& $Adb -s $Serial logcat -d -s ActivityTaskManager:I) -match $displayed)) { $shownAt = $clock.Elapsed.TotalSeconds; $shownPid = $id }
        $crash = (& $Adb -s $Serial logcat -d -b crash) -join "`n"
        $now = $clock.Elapsed.TotalSeconds
        $busy = ($loads | Measure-Object -Average).Average
        $verdict = Get-SmokeVerdict -Package $Package -Crash $crash -Running ([bool]$id) -Started $started -Shown $(if ($shownPid) { $now - $shownAt } else { -1 }) -Seconds $now -Busy $busy @Limits
        if ($verdict -ne 'wait') {
            return [pscustomobject]@{ Verdict = $verdict; Crash = $crash; Text = "$verdict after $([int]$now) s; pidof $Package`: '$id'; the computer was $([int]$busy)% busy" }
        }
        # A phone that's busy with its own apps can lose the launch.
        if (-not $started -and $now -gt $again) { $again += 60; $null = & $Adb -s $Serial shell monkey -p $Package -c android.intent.category.LAUNCHER 1 }
    }
}

# What "adb install" said: nothing when it worked, else @{ Exit; Why }. A key or a version that can't go over the installed one
# is how the APKs were built, not a feature's fault.
function Get-InstallProblem([string]$output) {
    if ($output -match '(?m)^Success') { return }
    $code = [regex]::Match($output, 'INSTALL_[A-Z_]+|Failure \[[^\]]*\]').Value
    if (-not $code) { $code = $output.Trim(); if ($code.Length -gt 200) { $code = $code.Substring($code.Length - 200) } }
    if ($code -match 'INVALID_APK|PARSE|MANIFEST|NO_MATCHING_ABIS|DUPLICATE|CONFLICTING|OLDER_SDK|MISSING_SHARED_LIBRARY') { return @{ Exit = 1; Why = "Android refuses the APK: $code" } }
    @{ Exit = 2; Why = "couldn't install the APK: $($code -replace '\s+', ' ')" }
}
# An emulator that's still booting, or that adb loses for a moment, is asked again.
function Install-Apk {
    param($Adb, [string]$Serial, [string]$Apk, [string]$Log, [int]$Tries = 12, [int]$Pause = 10)
    for ($i = 1; ; $i++) {
        $out = (& $Adb -s $Serial install -r -t $Apk 2>&1 | ForEach-Object { "$_" }) -join "`n"
        Add-Content $Log $out
        $p = Get-InstallProblem $out
        if (-not $p -or $p.Exit -eq 1 -or $i -ge $Tries) { return $p }
        Start-Sleep $Pause
    }
}

# Is the phone on this serial the one we mean? Two emulators can be started on one port: the first gets it, and the second runs
# on with none. By its port alone, another project's phone would be installed on and wiped. So it's asked its own name.
# $ask gives what "adb -s <serial> emu avd name" says: the name, then OK. adb can lose a phone for a moment on a busy computer,
# and no answer isn't another name: asked three times.
function Test-AvdSays([scriptblock]$ask, [string]$avd, [int]$pause = 2) {
    foreach ($i in 1..3) {
        $answer = @(& $ask) -join "`n"
        if ($answer.Trim()) { return (($answer -split "\r?\n")[0]).Trim() -eq $avd }
        if ($i -lt 3) { Start-Sleep -Seconds $pause }
    }
    $false
}
