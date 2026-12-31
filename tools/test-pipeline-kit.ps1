# Checks skills/android-app-development/pipeline/ without a phone or an SDK: the verdicts, the watching with a made-up adb, what an
# APK may be, the schema rule on a throwaway repository, and the settings to start from. PowerShell 7.
#   pwsh -NoProfile -File tools/test-pipeline-kit.ps1
# With APP_DEVELOPMENT_SKILL_DIR set to a version that has the pipeline skill, the settings are also read by the pipeline itself.
$ErrorActionPreference = 'Stop'
$kit = Join-Path (Split-Path $PSScriptRoot -Parent) 'skills/android-app-development/pipeline'
. (Join-Path $kit 'apk-lib.ps1'); . (Join-Path $kit 'device-lib.ps1')
$script:bad = 0
function Check([string]$name, $got, $want = $true) {
    if ("$got" -eq "$want") { Write-Host "ok    $name" } else { $script:bad++; Write-Host "FAIL  $name`: got '$got', want '$want'" }
}
$app = 'com.example.app'
function Verdict { Get-SmokeVerdict -Package $app @args }
$room = 40; $full = 97
Check 'open and staying open passes' (Verdict -Running $true -Started $true -Shown 11 -Seconds 14 -Busy $room) 'ok'
Check "open for a moment isn't enough" (Verdict -Running $true -Started $true -Shown 3 -Seconds 9 -Busy $room) 'wait'
Check 'a crash fails at once' (Verdict -Crash "FATAL EXCEPTION: main`nProcess: $app, PID: 1" -Seconds 2 -Busy $room) 'crash'
Check "a crash is the app's fault on a full computer too" (Verdict -Crash "Process: $app, PID: 1" -Seconds 2 -Busy $full) 'crash'
Check 'a crash of its second process counts' (Verdict -Crash "Process: ${app}:sync, PID: 1" -Seconds 2 -Busy $room) 'crash'
Check "another app's crash doesn't" (Verdict -Crash 'Process: com.google.android.gm' -Running $true -Started $true -Shown 11 -Seconds 20 -Busy $room) 'ok'
Check 'nor one of an app whose name starts the same' (Verdict -Crash "Process: $app.debug, PID: 1" -Running $true -Started $true -Shown 11 -Seconds 20 -Busy $room) 'ok'
Check 'not started after 15 s, computer full: wait' (Verdict -Seconds 15 -Busy $full) 'wait'
Check 'nor after 5 minutes' (Verdict -Seconds 300 -Busy $full) 'wait'
Check "never, computer full: not the app's fault" (Verdict -Seconds 601 -Busy $full) 'starved'
Check 'never, computer with room' (Verdict -Seconds 121 -Busy $room) 'never'
Check 'gone without a crash' (Verdict -Started $true -Seconds 121 -Busy $room) 'stopped'
Check 'running, and nothing to see' (Verdict -Running $true -Started $true -Seconds 121 -Busy $room) 'blank'
Check 'every verdict that ends it has its words' @('crash', 'blank', 'stopped', 'never', 'starved' | Where-Object { -not $SmokeWords[$_] }).Count 0
Check "only the computer's fault is exit 2" (($SmokeWords.Keys | Where-Object { $SmokeWords[$_][0] -eq 2 }) -join ',') 'starved'

# Watching, on a phone that answers from a script: each look takes the next answer, and the last one stays.
function Phone([object[]]$looks) {
    $at = @{ i = -1; looks = $looks }
    { $a = "$args"
        if ($a -match 'pidof') { if ($at.i -lt $at.looks.Count - 1) { $at.i++ }; return $at.looks[$at.i].id }
        if ($a -match '-b crash') { return $at.looks[$at.i].crash }
        if ($a -match 'ActivityTaskManager') { return $at.looks[$at.i].log } }.GetNewClosure()
}
$up = @{ id = '71'; log = "I/ActivityTaskManager: Displayed $app/.MainActivity for user 0: +13s" }
function Watch($adb, [double]$load) { (Wait-App -Adb $adb -Serial 'x' -Package $app -Load { Start-Sleep -Milliseconds 40; $load }.GetNewClosure() -Limits @{ Stay = 0.2; Limit = 0.6; BusyLimit = 1.5 }).Verdict }
Check 'a slow start is waited for' (Watch (Phone (@(@{}) * 6 + @{ id = '71' } + $up)) 97) 'ok'
Check 'a start that never comes, computer full' (Watch (Phone @(@{})) 97) 'starved'
Check 'a start that never comes, computer with room' (Watch (Phone @(@{})) 20) 'never'
Check 'a crash after the page came up' (Watch (Phone @($up, $up, @{ crash = 'FATAL EXCEPTION: main', "Process: $app, PID: 71" })) 20) 'crash'
Check 'started again and again is never "stayed up"' (Watch (Phone (1..200 | ForEach-Object { @{ id = "$_"; log = $up.log } })) 20) 'blank'

$T = Join-Path ([IO.Path]::GetTempPath()) "kit-test-$PID"; New-Item -ItemType Directory -Force $T | Out-Null
$saved = @{}; foreach ($v in 'ANDROID_HOME', 'ANDROID_SDK_ROOT', 'PIPELINE_BASE_VERSION') { $saved[$v] = [Environment]::GetEnvironmentVariable($v); [Environment]::SetEnvironmentVariable($v, $null) }
try {
    function Install([string[]]$answers) {
        $at = @{ i = -1 }
        $r = Install-Apk -Adb { if ($at.i -lt $answers.Count - 1) { $at.i++ }; $answers[$at.i] }.GetNewClosure() -Serial 'x' -Apk 'a.apk' -Log "$T/i.log" -Tries 3 -Pause 0
        if ($r) { $r.Exit } else { 0 }
    }
    Check 'installed' (Install 'Success') 0
    Check 'still booting, then installed' (Install 'adb.exe: failed to install a.apk: Error: device is still booting.', 'Success') 0
    Check "still booting for ever: not the app's fault" (Install 'Error: device is still booting.') 2
    Check 'an APK Android refuses is' (Install 'Failure [INSTALL_PARSE_FAILED_MANIFEST_MALFORMED: x]') 1
    Check "another key over it: how it was built, not the feature's" (Install 'Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: x]') 2

    # Whose phone is on the port.
    $script:asked = 0
    Check 'our phone says our name' (Test-AvdSays { 'app_ci', 'OK' } 'app_ci' 0)
    Check 'an answer that comes late is waited for' (Test-AvdSays { if (++$script:asked -lt 3) { '' } else { "app_ci`r`nOK" } } 'app_ci' 0)
    Check "someone else's is not ours" (Test-AvdSays { 'other_phone', 'OK' } 'app_ci' 0) 'False'
    Check 'nor one with a longer name' (Test-AvdSays { 'app_ci_2', 'OK' } 'app_ci' 0) 'False'
    Check 'nor one that says nothing' (Test-AvdSays { } 'app_ci' 0) 'False'

    # What an APK may be.
    $badging = "package: name='$app' versionCode='42' versionName='1.5.0' platformBuildVersionName='16'`nsdkVersion:'28'"
    $a = ConvertTo-ApkInfo $badging "Signer #1 certificate DN: CN=x`nSigner #1 certificate SHA-256 digest: AABB01"
    Check 'read from the tools' "$($a.Package) $($a.Code) $($a.Name) $($a.Debuggable) $($a.Signer)" "$app 42 1.5.0 False aabb01"
    function Problem($change, [string]$version = '1.5.0', $before = @{ Name = '1.4.9'; Code = '41'; Signer = 'aabb01' }, [switch]$Pre) {
        $x = $a.psobject.Copy(); foreach ($k in $change.Keys) { $x.$k = $change[$k] }
        $r = Get-ApkProblem $x $app $version $before -SameCode:$Pre; if ($r) { $r.Exit } else { 0 }
    }
    Check 'right' (Problem @{}) 0
    Check 'the first release has nothing before it' (Problem @{} '1.5.0' $null) 0
    Check 'the wrong version' (Problem @{ Name = '1.4.9' }) 1
    Check 'another app' (Problem @{ Package = 'x' }) 1
    Check 'debuggable' (Problem @{ Debuggable = $true }) 1
    Check "not signed: the machine's fault" (Problem @{ Signer = '' }) 2
    Check 'another key: the same' (Problem @{ Signer = 'ff' }) 2
    Check 'a versionCode already used' (Problem @{ Code = '41' }) 1
    Check 'codes are compared as numbers' (Problem @{ Code = '100' } '1.5.0' @{ Name = '1'; Code = '99'; Signer = 'aabb01' }) 0
    Check "a pre-release has the release's own code" "$(Problem @{ Code = '41' } -Pre) $(Problem @{} -Pre)" '0 1'

    'sdk.dir=C\:\\Users\\me\\Sdk' | Set-Content "$T/local.properties"
    Check 'the SDK from local.properties' (Get-AndroidSdk $T) 'C:\Users\me\Sdk'
    New-Item -ItemType Directory "$T/build-tools/9.0.0", "$T/build-tools/36.0.0" -Force | Out-Null
    Check 'the newest build tools, by number' (Split-Path (Get-BuildTools $T) -Leaf) '36.0.0'
    Check 'no APK is an error, not a pass' $(& pwsh -NoProfile -File "$kit/check-apk.ps1" -Package $app -Apk "$T/*.apk" | Out-Null; $LASTEXITCODE) 1

    # A pre-release with a newer database than the release.
    $r = "$T/r"; New-Item -ItemType Directory "$r/app/schemas/db" -Force | Out-Null; Push-Location $r
    try {
        function G { $null = git -c user.name=t -c user.email=t@localhost @args 2>&1 }
        G init -b main; '{}' | Set-Content app/schemas/db/9.json; G add -A; G commit -m a; G tag v1.0.0; $env:PIPELINE_BASE_VERSION = '1.0.0'
        & pwsh -NoProfile -File "$kit/refuse-schema.ps1" | Out-Null; Check 'the same database: fine' $LASTEXITCODE 0
        '{}' | Set-Content app/schemas/db/10.json; G add -A; G commit -m b
        $said = & pwsh -NoProfile -File "$kit/refuse-schema.ps1"; Check 'a newer one is refused, with the numbers' "$LASTEXITCODE $("$said" -match 'version 10, and v1\.0\.0 has 9')" '1 True'
    } finally { Pop-Location }

    # ---- a test on several phones: whose fault, room, reach, the saved ones ----
    function Fault { $v = Get-DeviceVerdict @args; "$($v.Exit)$(if ($v.Busy) { ' busy' })" }
    Check 'passed is passed, however busy it was' (Fault 0 'starved' '') 0
    Check "a wait that ran out, on phones with room: the app's" (Fault 1 '' '') 1
    Check "the same on starved phones: the machine's, and it waits" (Fault 1 'starved' '') '2 busy'
    Check "the same when they can't reach each other" (Fault 1 '' 'apart') '2 busy'
    Check "a crash or a page with other words: the app's, starved or not" (Fault 3 'starved' 'apart') 1
    Check "a test that didn't get to an answer is no failed app" "$(Fault 2 '' '') $(Fault -1 '' '') $(Fault 9 'starved' '')" '2 2 2 busy'
    Check 'memory for two pairs, for one, for none' "$(Select-PhoneCount 4 2 20) $(Select-PhoneCount 4 2 19.9) $(Select-PhoneCount 4 2 9.9)" '4 2 0'
    Check 'and never fewer than the test can do with' (Select-PhoneCount 4 4 19.9) 0
    Check 'one phone is never refused' "$(Select-PhoneCount 1 1 0.5) $(Select-PhoneCount 2 1 4)" '1 1'
    Check 'two are, unless the caller insists; four are either way' "$(Select-PhoneCount 2 2 9) $(Select-PhoneCount 2 2 9 $true) $(Select-PhoneCount 4 2 9 $true) $(Select-PhoneCount 4 4 9 $true)" '0 2 2 0'
    Check "people's processors only for two that talk to each other" "$((Get-StartOptions 1 $false) -join ' ')|$((Get-StartOptions 2 $false) -join ' ')|$((Get-StartOptions 2 $true) -join ' ')|$((Get-StartOptions 4 $false) -join ' ')" '|-Emulators 2 -BothAtOnce|-Emulators 2|-Emulators 4'

    $csv = "$T/load.csv"; $now = Get-Date; $s0 = [DateTimeOffset]::new($now).ToUnixTimeSeconds()
    Check 'no measure is no excuse' "$(Get-Starvation $csv $now)$(Get-Starvation '' $now)" ''
    foreach ($c in @(@('waited 60%', 60, 5, 'yes'), @('waited 35%: not over it', 35, 5, 'no'), @('got no turn at all for most of it', 4, 90, 'yes'))) {
        25..0 | ForEach-Object { "$($s0 - $c[2] - 5 * $_),$($c[1])" } | Set-Content $csv
        Check "the phones $($c[0])" $(if (Get-Starvation $csv $now.AddMinutes(-2) $now) { 'yes' } else { 'no' }) $c[3]
    }
    @(60..25 | ForEach-Object { "$($s0 - 5 * $_),90" }) + @(24..0 | ForEach-Object { "$($s0 - 5 * $_),3" }) | Set-Content $csv
    Check 'the phones waited, but before this test began' "$(Get-Starvation $csv $now.AddMinutes(-2) $now)" ''
    # Phones on a made-up network: who is up, by the last number of the address.
    function Net([string[]]$up) { { $a = "$args"
        if ($a -match '-s emulator-(\d+) shell ip') { return "    inet 10.0.2.$([int]$Matches[1] - 5500)/24 brd 10.0.2.255 scope global wlan0" }
        if ($a -match 'ping .* 10\.0\.2\.(\d+)$') { if ($up -contains "$([int]$Matches[1] + 5500)") { '1 packets transmitted, 1 received, 0% packet loss' } else { '1 packets transmitted, 0 received, 100% packet loss' } } }.GetNewClosure() }
    $four = 'emulator-5560', 'emulator-5562', 'emulator-5564', 'emulator-5566'
    Check 'phones that reach each other' "$(Get-ReachProblem (Net 5562, 5566) $four 1 0)" ''
    Check 'a second pair that does not' (Get-ReachProblem (Net 5562) $four 2 0) "emulator-5564 and emulator-5566 can't reach each other over the emulators' Wi-Fi"
    Check 'a phone with no address yet' ((Get-ReachProblem { } $four 1 0) -match 'emulator-5560 and emulator-5562')
    Check 'one phone has nobody to reach' "$(Get-ReachProblem { throw 'asked' } $four[0] 1 0)" ''

    $saved = [pscustomobject]@{ month = '2020-05'; avds = 'x_a', 'x_b'; ports = 5560, 5562 }; $may = [datetime]'2020-05-31'
    function Usable($with = $saved, [int]$phones = 2, [datetime]$at = $may, $lost = '', $taken = 0) { $r = Get-SavedProblem $with $phones $at { param($a) $a -ne $lost }.GetNewClosure() { param($p) $p -ne $taken }.GetNewClosure(); if ($r) { $r } else { 'yes' } }
    Check 'the saved phones, in their month and on their ports' (Usable) 'yes'
    Check 'the next month they are made again' ((Usable -at $may.AddDays(1)) -match 'from 2020-05')
    Check 'never on another port' ((Usable -taken 5562) -match 'port 5562, which a phone was saved on, is taken')
    Check 'nor with one of them gone' ((Usable -lost 'x_b') -match 'x_b has lost its snapshot')
    Check 'nor for another number of phones' ((Usable -phones 4) -match '2 phones were saved')
    Check 'nor before there are any' (Usable $null) 'no saved phones yet'
    $file = "$T/saved.json"; 'old' | Set-Content $file
    Check 'half a set is not kept' "$((Save-Phones { if ("$args" -match '5562') { 'KO: disk full' } else { 'OK' } } $saved.avds $saved.ports 's' $file $may) -match 'emulator-5562: KO') $(Test-Path $file)" 'True False'
    Check 'a whole one is' "$(Save-Phones { 'OK' } $saved.avds $saved.ports 's' $file $may)$(Usable (Get-Content $file -Raw | ConvertFrom-Json))" 'yes'

    if ($IsWindows) {
        # The probe, for real: beside nothing, and beside a thread that wants the same processor at a higher priority.
        # At a lower priority it can get no turn at all, so that shows as looks that never came.
        function Probe([switch]$Crowded) {
            $csv = "$T/probe-$([bool]$Crowded).csv"; $last = [IntPtr]([long]1 -shl ([Math]::Min(62, [Environment]::ProcessorCount - 1))); $busy = $null; $p = $null
            function Pinned([string]$arguments, [string]$priority) { $i = [Diagnostics.ProcessStartInfo]::new((Get-Process -Id $PID).Path, $arguments); $i.UseShellExecute = $false; $x = [Diagnostics.Process]::Start($i); $x.ProcessorAffinity = $last; $x.PriorityClass = $priority; $x }
            try {
                $p = Pinned "-NoProfile -File `"$kit/load-probe.ps1`" -Csv `"$csv`" -OwnerPid $PID -Every 1" 'BelowNormal'
                $until = (Get-Date).AddSeconds(90); while (-not (Test-Path $csv) -and (Get-Date) -lt $until) { Start-Sleep -Milliseconds 300 }
                if ($Crowded) { $busy = Pinned '-NoProfile -Command "$t = [Diagnostics.Stopwatch]::StartNew(); while ($t.Elapsed.TotalSeconds -lt 60) { }"' 'Normal'; Start-Sleep 3 }
                $from = Get-Date; Start-Sleep 15
                "$(Get-Starvation $csv $from -Limit -1 -Every 1)" -replace '\D*(\d+)%.*', '$1'
            } finally { foreach ($x in $p, $busy) { if ($x -and -not $x.HasExited) { $x.Kill() } } }
        }
        $alone = Probe; $crowded = Probe -Crowded
        Write-Host "      the probe waited $alone% beside what else this computer does, $crowded% beside a busy thread on its processor"
        Check 'the probe feels a crowded processor' ([int]$crowded -gt $WaitedAt)
        Check 'memory can be read' ((Get-FreeGb) -gt 0)
    }
    if ($IsWindows) {
        # The two scripts whole, with a made-up SDK and made-up emulator scripts: copies of them, so that nothing real can be reached.
        $fake = "$T/fake"; New-Item -ItemType Directory -Force "$fake/pipeline", "$fake/scripts", "$fake/sdk/platform-tools", "$fake/sdk/emulator" | Out-Null
        Copy-Item "$kit/*.ps1" "$fake/pipeline"; foreach ($exe in 'platform-tools/adb.exe', 'emulator/emulator.exe') { Copy-Item "$env:SystemRoot/System32/where.exe" "$fake/sdk/$exe" }
        'param([string]$Avd, [int]$Port, [switch]$Headless, [string]$Extra, [int]$TimeoutSec, [int]$OwnerPid, [int]$Emulators, [switch]$BothAtOnce)', "Add-Content '$fake/said.txt' `"start `$Avd `$Emulators `$BothAtOnce`"; exit 0" | Set-Content "$fake/scripts/start-emulator.ps1"
        "param([int]`$Port, [int]`$OwnerPid); Add-Content '$fake/said.txt' 'stop'; exit 0" | Set-Content "$fake/scripts/stop-emulator.ps1"
        "function Get-AndroidSdk { '$fake/sdk' }; function Confirm-Avd { }; function Test-AvdSays { `$true }; function Install-Apk { throw 'a mistake in here' }" | Add-Content "$fake/pipeline/apk-lib.ps1"
        'function Get-FreeGb { [double]$env:FAKE_FREE }' | Add-Content "$fake/pipeline/device-lib.ps1"
        'x' | Set-Content "$fake/app.apk"
        $said = "$(& pwsh -NoProfile -File "$fake/pipeline/smoke-test.ps1" -Package $app -Avd x -Apk "$fake/app.apk" -LogDir "$fake/logs" 2>&1)"
        Check 'a smoke test that breaks is no pass' "$LASTEXITCODE $($said -match 'itself failed.*a mistake in here')" '2 True'
        Check 'and its phone is stopped' (Get-Content "$fake/said.txt" -Tail 1) 'stop'
        # Through cmd, into a file: that is when a child's words turn into XML.
        function Device([string]$free, [string]$more) {
            $env:FAKE_FREE = $free; $env:PIPELINE_BUSY = "$fake/busy.txt"; Remove-Item "$fake/busy.txt", "$fake/said.txt" -ErrorAction SilentlyContinue
            & cmd /c "pwsh -NoProfile -File `"$fake/pipeline/device-test.ps1`" -Avd x -Alone -LogDir `"$fake/logs`" $more > `"$fake/out.txt`" 2>&1"
            $code = $LASTEXITCODE; $env:PIPELINE_BUSY = $null; "$code $(Test-Path "$fake/busy.txt")"
        }
        $hello = '-Run "Write-Host hello; Write-Error -ErrorAction Continue oops; exit 0"'
        Check 'two phones, start to end' (Device 64 "-Phones 2 $hello") '0 False'
        Check 'each started and stopped, and not on people''s processors' ((Get-Content "$fake/said.txt") -join ', ') 'start x_a 0 False, start x_b 0 False, stop, stop'.Replace(' 0 ', $(if ((Get-Command "$fake/scripts/start-emulator.ps1").Parameters.ContainsKey('Emulators')) { ' 2 ' } else { ' 0 ' }))
        $out = Get-Content "$fake/out.txt" -Raw
        Check 'what the test says stays plain text' "$($out -match '(?m)^hello') $($out -match 'oops') $($out -match 'CLIXML|<Obj')" 'True True False'
        Check 'one phone starts with little memory' (Device 2 "-Phones 1 $hello") '0 False'; Check 'and it says so' ((Get-Content "$fake/out.txt" -Raw) -match 'WARNING: 2 GB of memory')
        Check 'two do not: the machine''s fault' (Device 6 "-Phones 2 $hello") '2 True'; Check 'and it says how to' ((Get-Content "$fake/out.txt" -Raw) -match '-EvenIfFull starts them anyway')
        Check 'unless it is told to' (Device 6 "-Phones 2 -EvenIfFull $hello") '0 False'
        Check 'a wait that ran out is then the machine''s fault' (Device 6 '-Phones 2 -EvenIfFull -Run "exit 1"') '2 True'
        Check 'and a crash still the app''s' (Device 6 '-Phones 2 -EvenIfFull -Run "exit 3"') '1 False'
    }
    # Without an SDK, it ends as the machine's fault and starts nothing.
    Push-Location (New-Item -ItemType Directory "$T/none")
    try { $said = & pwsh -NoProfile -File "$kit/device-test.ps1" -Avd nobody -Run 'exit 1' -LogDir "$T/none/logs"; Check "no SDK is the machine's fault" "$LASTEXITCODE $("$said" -match 'no Android SDK')" '2 True' } finally { Pop-Location }

    # The shared quit signal, under a name of the test's own.
    if ($IsWindows) {
        $name = "kit-test-$PID"; $e = [Threading.EventWaitHandle]::new($true, 'ManualReset', $name)
        try { & "$kit/tick.ps1" -Name $name; Check 'the quit signal is turned off' $e.WaitOne(0) 'False' } finally { $e.Dispose() }
        & "$kit/tick.ps1" -Name "$name-none"; Check 'with no emulator open, nothing happens' $true
    }

    # The settings to start from.
    $s = Get-Content "$kit/settings.json" -Raw | ConvertFrom-Json -AsHashtable
    Check 'nothing is turned on for them' "$($s.release.enabled) $($s.prerelease.enabled)" 'False False'
    foreach ($m in [regex]::Matches((Get-Content "$kit/settings.json" -Raw), '\{kit\}/([\w.-]+)')) { Check "it runs $($m.Groups[1].Value), which ships" (Test-Path "$kit/$($m.Groups[1].Value)") }
    $gen = $env:APP_DEVELOPMENT_SKILL_DIR; $common = if ($gen) { Join-Path $gen '../pipeline/scripts/common.ps1' }
    if ($common -and (Test-Path $common)) {
        . $common
        Check 'the pipeline takes them' (@(Test-Settings (Merge-Settings (Get-DefaultSettings) $s)) -join '; ') ''
        $gradle = "android {`n    defaultConfig {`n        versionCode = 41`n        versionName = `"1.4.2`"`n"
        Check 'and finds the version' "$((Get-VersionPattern $s.version.pattern).Match($gradle).Groups['version'].Value) $((Get-CodePattern $s.version.code).Match($gradle).Groups['code'].Value)" '1.4.2 41'
        $scan = Join-Path (Split-Path $common) 'check-scripts.ps1'
        if (Test-Path $scan) { $said = @(& pwsh -NoProfile -File $scan -Path (Split-Path $PSScriptRoot -Parent) 6>&1); Check 'no script overwrites its own parameters' "$LASTEXITCODE $($said | Select-Object -SkipLast 1)" '0 ' }
    } else { Write-Host '      app-development with a pipeline skill not found: the settings were not read by it' }
} finally {
    foreach ($v in $saved.Keys) { [Environment]::SetEnvironmentVariable($v, $saved[$v]) }
    Remove-Item $T -Recurse -Force -ErrorAction SilentlyContinue
}
if ($script:bad) { Write-Host "$script:bad FAILED"; exit 1 }
'ALL PASSED'
