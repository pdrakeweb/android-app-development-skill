# How long work at the emulators' own priority, on their own processors, waits for one. Started and stopped by device-test.ps1,
# which gives it their processors and priority. Windows.
#   pwsh -NoProfile -File load-probe.ps1 -Csv <file> -OwnerPid <pid>
# Every 5 seconds it keeps one processor busy for a tenth of a second, and writes "<unix time>,<percent of that tenth it waited>".
# From the cycles it was given, not from a clock: a clock can't tell work from waiting. Ends with its owner.
param([Parameter(Mandatory)] [string]$Csv, [Parameter(Mandatory)] [int]$OwnerPid, [double]$Every = 5)
$ErrorActionPreference = 'Stop'
Add-Type @'
using System; using System.Diagnostics; using System.Runtime.InteropServices;
public static class LoadProbe {
  [DllImport("kernel32")] static extern IntPtr GetCurrentThread();
  [DllImport("kernel32")] static extern bool QueryThreadCycleTime(IntPtr t, out ulong c);
  static double hertz;
  static ulong Cycles() { ulong c; if (!QueryThreadCycleTime(GetCurrentThread(), out c)) throw new Exception("no cycle count"); return c; }
  // Busy for this long, in slices of a millisecond. The fastest slice so far was never interrupted: it says how many cycles a
  // second there are.
  public static double Waited(double seconds) {
    var w = Stopwatch.StartNew(); ulong first = Cycles(), c = first; double at = 0;
    while (at < seconds) {
      double t = at; while (t - at < 0.001) t = w.Elapsed.TotalSeconds;
      ulong n = Cycles(); if (t - at < 0.002) hertz = Math.Max(hertz, (n - c) / (t - at)); at = t; c = n;
    }
    return hertz <= 0 ? 0 : Math.Max(0, Math.Min(100, 100 * (1 - (c - first) / (at * hertz))));
  }
}
'@
$null = [LoadProbe]::Waited(0.1)      # learns the clock
while (Get-Process -Id $OwnerPid -ErrorAction SilentlyContinue) {
    '{0},{1:0}' -f [DateTimeOffset]::Now.ToUnixTimeSeconds(), [LoadProbe]::Waited(0.1) | Add-Content $Csv
    Start-Sleep -Milliseconds ([int]($Every * 1000))
}
