# For watcher.tick: when one headless emulator quits cleanly, an emulator bug leaves a "quit" signal on that all the others share,
# and each then uses a full core while idle. Turning it off fixes that without a restart (windows-toolchain-and-emulators.md s8).
# Runs inside the watcher, so it can use its Log. Any other emulator work on every poll goes here too.
param([string]$Name = 'winsys-qt::sWakeEvent')
$e = $null
if (-not [Threading.EventWaitHandle]::TryOpenExisting($Name, [ref]$e)) { return }   # no headless emulator is open
try {
    if (-not $e.WaitOne(0)) { return }
    Start-Sleep 2   # let the one that's quitting see it first
    $null = $e.Reset()
    if (Get-Command Log -ErrorAction SilentlyContinue) { Log 'EMULATOR: cleared the quit signal that keeps idle emulators busy.' }
} finally { $e.Dispose() }
