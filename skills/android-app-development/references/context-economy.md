# Context economy on Android

Android overlay for `app-development:context-economy.md`. Read that first; this file adds only what is Android-specific.

Section numbers match the general file's, so `§N` means the same section in both; sections with
nothing Android-specific are left out.

**Contents:** [2 · Deny rules for build output](#2-keep-the-file-tools-out-of-build-output) ·
[3 · Filter Gradle and adb output](#3-filter-build-output-where-it-is-produced) ·
[5 · Retrofitting](#5-retrofitting-an-existing-repository) ·
[6 · Checking that it worked](#6-checking-that-it-worked) ·
[7 · What not to save on](#7-what-not-to-save-on)

## 2. Keep the file tools out of build output

Put this in the project's `.claude/settings.json` and commit it:

```json
{
  "permissions": {
    "deny": [
      "Read(**/build/intermediates/**)",
      "Read(**/build/.transforms/**)",
      "Read(**/build/tmp/**)",
      "Read(**/build/kotlin/**)",
      "Read(**/build/kspCaches/**)",
      "Read(**/build/classes/**)",
      "Read(**/build/libs/**)",
      "Read(**/build/resources/**)",
      "Read(**/.gradle/**)",
      "Read(**/.kotlin/**)",
      "Read(**/node_modules/**)"
    ]
  }
}
```

- **Do not deny all of `build/`.** `build/reports` (lint, test and problem reports),
  `build/test-results`, `build/outputs` (screenshot diffs, the APK path) and `build/generated`
  (KSP and Room output) are what a session needs when something fails. A deny rule cannot be
  overridden by an allow rule, so a blanket deny removes them for good.
- **Check for real source under these names first.** A package or module called `build`, `tmp` or
  `kotlin` under a `build/` path would be hidden: `git ls-files | grep -E '(^|/)build/'` should
  print nothing.

## 3. Filter build output where it is produced

Measured: a `tasks --all` listing was 56 KB and came back as 2 KB; a compile
failure buried in 600 lines of task headers came back as 16 lines with both compiler errors intact.
A Gradle failure is at the end of its output.

There are two tools, and they do the same job at different points:

| | Plugin hook `gradle-quiet.js` | `${CLAUDE_SKILL_DIR}/scripts/qrun.js` |
|---|---|---|
| Who gets it | Anyone with this plugin installed. Nothing to set up | Anyone; copy it into the project as `tools/qrun.js` |
| How | Rewrites Gradle output after the command ran, before the model sees it | Wraps the command: `node tools/qrun.js -- ./gradlew :core:test` |
| Covers | Gradle, from the Bash and PowerShell tools | Any command: Gradle, `adb install`, instrumented tests |
| Full log | Path printed on the last line | `build/qrun/`, path printed |
| Exit code | Untouched, the command already ran | The wrapped command's own |

Use the hook when the plugin is installed and add `qrun.js` to a repository whose other
contributors, CI agents or cloud sessions will not have the plugin. Both keep, on a failure: every
failed task's output, compiler errors with file and line, failed tests with the assertion and first
frames, and the "What went wrong" block. Both print a summary on success. The hook leaves output
of 40 lines or fewer alone, and leaves everything alone when it does not recognise what it was
given. Put `GRADLE_RAW` anywhere in a command to see that run unfiltered.

### The test wrapper on Android

The general skill's test wrapper (`app-development:context-economy.md` §3), for JVM unit tests:

- **Run both module tasks by name:** `./gradlew :core:test :app:testDebugUnitTest --console=plain -q
  --continue --max-workers=2`. A bare `testDebugUnitTest` skips a pure-JVM module, and `--continue`
  lets one module's failures show beside the other's.
- **Read the JUnit XML:** `core/build/test-results/test/TEST-*.xml` and
  `app/build/test-results/testDebugUnitTest/TEST-*.xml`. Count `<testcase>`, `<failure>`, `<error>`
  and `<skipped/>`; the failure's `message` and the first frames of its text under the app's package
  are what to print.
- **Check Gradle's exit code before the reports.** When compilation fails, the last run's XML is
  still there and reads as a pass: report the `e:` lines and exit 2. A `-Module` filter picks one task,
  and `-Tests` passes `--tests` through.
- It takes the place of the hook and `qrun.js` for unit tests. Keep those for everything else Gradle
  prints.

### A Gradle run that hangs after it has finished

The general rule is `app-development:context-economy.md` §3 ("A build that looks busy but has hung"). On
Android it is the Gradle daemon. A run that finds no compatible daemon starts one
(<https://docs.gradle.org/current/userguide/gradle_daemon.html>).

**Measured** on Windows with Gradle 9.6, a fresh private daemon each run:

| How Gradle was run | Result |
|---|---|
| A PowerShell 7 script running `& .\gradlew.bat ... *> $log`, its own output piped | Hung every time (2 of 2 in a minimal script, then once each with two real scripts) |
| The same scripts with the fix below | Finished every time, in 14 to 26 s |
| `gradlew ... \| tail` from Git Bash (`gradlew.bat` twice, the sh `gradlew` once) | 3 of 3 finished, in 23 to 24 s |
| `qrun.js` (Node 24), piped into `tail` twice and not piped twice | 4 of 4 finished, in 23 to 24 s |

The likely reason, not proven: Gradle doesn't pass its own standard handles to the daemon, but the
wrapper's outer pipe is an extra inheritable handle it doesn't know about, and that one gets through. Node
seems to avoid it by not letting children inherit its own standard handles. **Not tested:** PowerShell
piping `gradlew` directly at the prompt, Windows PowerShell 5.1, macOS and Linux.

- **In a PowerShell wrapper, stop children inheriting its output** before it starts Gradle, and keep the
  redirect to a log file:

  ```powershell
  $std = Add-Type -PassThru -Namespace Build -Name Std -MemberDefinition @"
  [DllImport("kernel32.dll")] public static extern IntPtr GetStdHandle(int n);
  [DllImport("kernel32.dll")] public static extern bool SetHandleInformation(IntPtr h, uint mask, uint flags);
  "@
  foreach ($n in -11, -12) { [void]$std::SetHandleInformation($std::GetStdHandle($n), 1, 0) }
  ```

  `-11` and `-12` are standard output and standard error; `1` is the inherit flag. The closing `"@` must
  start its line.
- **A time limit for an unattended caller:** start the process with both streams redirected to files, and
  wait for that process only.

  ```powershell
  $p = Start-Process -FilePath .\gradlew.bat -ArgumentList $gradleArgs -NoNewWindow -PassThru `
        -RedirectStandardOutput $log -RedirectStandardError "$log.err"
  $null = $p.Handle   # read it once, or ExitCode stays empty
  if (-not $p.WaitForExit($limitMs)) { try { $p.Kill($true) } catch { }; exit 124 }
  exit $p.ExitCode
  ```

  **`$p.Kill($true)` stops the process and its children** (PowerShell 7; not in Windows PowerShell 5.1).
  `Stop-Process -Id $p.Id` would stop only the `cmd.exe` running `gradlew.bat`, and the Java process it
  started would keep building after the script returned 124. A daemon this run started may be stopped with
  it, which is fine for a private one.

  **Never `Start-Process -Wait`:** it waits for the process and its descendants
  (<https://learn.microsoft.com/powershell/module/microsoft.powershell.management/start-process>), so the
  daemon would hold it.
- **`gradlew --stop` stops every daemon of that Gradle version,** other sessions' included (the daemon page
  above). Stop only the one you started, by its process id.
- **To test for the hang without disturbing the shared daemon,** give the run its own heap, which makes
  Gradle start a daemon of its own (changed JVM arguments are a different daemon, per the page above):
  `GRADLE_OPTS=-Dorg.gradle.jvmargs=-Xmx1613m`. Put a time limit on it, and stop that daemon afterwards.
- **`qrun.js` didn't hang** in the tests above, piped or not: use it, or the test wrapper with the fix,
  rather than a pipe.

Rules that go in the generated `CLAUDE.md` (the block is in `bootstrapping.md`), in their Android form:

- Never dump a log whole. `adb logcat -d -t 200 *:E`, or a tag or pid filter with a line cap.
- Run unit tests through the test wrapper, never raw `gradlew test`.
- Never pipe `gradlew` into `tail`, `head` or `grep`: the pipe hides Gradle's exit code, and a PowerShell wrapper that
  logs to a file can hang on a fresh daemon (above).
- Scope the build: one module or one test (`:core:test --tests X`) before a full `check`.
- After changing either script, plant a compile error and confirm the error line survives. Check for
  the compiler's own `e: ...File.kt:3:38` line: Gradle repeats the file location in its failure
  report, so a filter that drops every error line still appears to "name the file".

## 5. Retrofitting an existing repository

- **Filter build output** (general §3): install the plugin, or copy `qrun.js` in and add the
  tool-output block to `CLAUDE.md`.

## 6. Checking that it worked

- **Deny rules:** list a denied folder with the file tools and a readable one beside it
  (`build/kotlin` and `build/test-results`). The first should come back empty or refused, the
  second should not.
- **Output filter:** run a long Gradle command (`./gradlew tasks --all`). The output should end
  with a `[gradle-quiet]` line, or `qrun:` should lead it, and be a few dozen lines.

## 7. What not to save on

- **Verification.** `verify-install.sh`, a planted violation, a scenario run. Shorter output from
  a check is the goal; skipping the check is not.
