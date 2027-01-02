# Parallel Development on Android: what the coordinator and workers add

Android overlay for `app-development:parallel-development.md`. Read that first; this file adds only what is Android-specific.

Section numbers below match the general file's, so `§N` means the same section in both; sections with
nothing Android-specific are left out. The Android parts of the reference implementation
are Gradle, the emulator and the APK; its pipeline scripts are PowerShell and Windows-only.

**Contents:** [1 · When to use it](#1--when-to-use-it-and-when-not) ·
[3 · Feature Worker rules](#3--feature-worker-rules) ·
[4 · The coordinator runbook](#4--the-coordinator-runbook) ·
[5 · The change-aware suite](#5--the-change-aware-integration-suite) ·
[6 · The watcher](#6--the-watcher) ·
[8 · Reporting outcomes](#8--reporting-outcomes-to-workers-and-the-owner) ·
[11 · Remote Control](#11--starting-workers-from-a-phone-remote-control) ·
[12 · Setting it up](#12--setting-it-up-in-order) · [13 · Traps](#13--traps)

---

## 1 · When to use it, and when not

Where the general file says "test device or emulator", on Android it is the emulator, owned by the
coordinator:

- An always-on build machine is available to run the coordinator, its emulator and its builds.
- **The machine is shared and can't spare an unattended emulator** for minutes at a time.
- In the cost table, "Releases are candidates only": the pipeline covers unit tests, builds and one
  emulator launch, plus the device tests of §4 on minor and major releases once you have written them.
- **A change needs a schema migration or touches an invariant.** That wants one careful session,
  in the root checkout, with a human watching (`permissions-storage-cloud.md`).

---

## 3 · Feature Worker rules

- **Fast JVM unit tests first.** Name every test task, including pure-JVM modules (§13). No release
  builds, no test that spends API credit. The full journey and release checks belong to the coordinator;
  paid tests stay with the owner.
- **Where the phone manager is set up** (`phone-fleet.md`), workers and the coordinator borrow every phone from it, and run
  builds with `phone build`. The rest of this point is for a PC without it.
- **A worker's own emulators** (the general rule) come from a script such as
  `worker-emu.ps1 start|stop|list [-Count 2]`:
  - console ports in a range kept for workers, apart from the coordinator's (the reference implementation
    uses 5560 to 5574);
  - one AVD per port, wiped on every start, and headless (`-no-window`);
  - an owner record per emulator holding the worktree, so `stop` ends only its own;
  - every `adb` call passes `-s emulator-<port>`;
  - started by `start-emulator.ps1`, like the coordinator's. It counts every running emulator, sizes the
    cores, and says when there is no room (`windows-toolchain-and-emulators.md` §4). One emulator always
    starts, slowly if it must. A pair that doesn't fit exits 5: run them in turn, or add `-BothAtOnce` if
    the test is about two devices talking to each other. Don't pass `-Cpus` to get past it.
- **Keep edits to shared files minimal:** the version catalog, root and app build files, settings,
  `gradle.properties`, the manifest. Touch one only when the feature can't work without it, with
  the smallest edit.

- **Design anything on screen first** (the general rule) holds for Compose screens. The layout's pure
  logic is `internal` and tested on the JVM, so a worker without an emulator can still check it
  (`design-phase.md` §5b).

The queue diagram's "fast tests" step is JVM tests on Android.

---

## 4 · The coordinator runbook

- **The version bump:** `versionName` by the release level, and `versionCode` with it (derived, per
  `releasing.md` §1). It is a local commit made before the suite, because the suite builds the release APK
  and bundle (§5). Push it with its tag once they pass.
- **When the machine failed:** the emulator didn't boot, the SDK or the keystore is missing, the disk or
  network gave out.

**What the level script looks for on Android:**

| Level | In the diff |
|---|---|
| Major | A changed version constant in the code that defines a sync, pairing, file or encryption format |
| Minor | A new schema file in Room's exported schema folder |
| Minor | An added `<uses-permission>`, `<activity>`, `<service>`, `<receiver>` or `<provider>` line in the manifest |
| Minor | Two or more new Kotlin files in the UI packages. This stands in for "new screens", so a new shared component counts too |

**The three layers of release tests,** on Android:

- **The core test's upgrade check** is `adb install -r` of the new release APK over the previous one, with
  data in place. Keep each release's APK, so the script has one to start from.
- **The super-suite runs when the diff touches** `minSdk`, `targetSdk` or `compileSdk`; the Android Gradle
  Plugin, Gradle, Kotlin or JDK version; R8 or ProGuard rules; the manifest; Room's exported schemas; or
  encryption, keystore or signing code and config.
- **A test needs one emulator per device in its flow:** two for pairing and sync, one for everything else.
  Test two Android versions one after the other on one emulator's worth of cores. Pass `-Emulators 2` on
  the first start, so that cores for both are found or refused before anything runs, and `-BothAtOnce` for
  a pairing or sync test that has to run even on a full machine.
- **Progress** is a new step in the script's log, or a changed `uiautomator dump`. A system ANR, or a boot
  that is slow but moving, points at a starved machine: exit 2.

---

## 5 · The change-aware integration suite

The central checks, in their Android form (the general table has the generic rows):

| Check | Why it is central |
|---|---|
| Debug **and** release-variant unit tests, every module named | Release-variant tests fail where debug passes (§13) |
| The signed release APK and bundle (`assembleRelease bundleRelease`). `assembleDebug` if there is no release | R8 breaks what the debug build hides |
| A headless emulator smoke test **of that release APK**: install, launch, empty crash buffer, process alive | One emulator, owned by the coordinator, on its own port (`windows-toolchain-and-emulators.md` §4) |

- **No separate shrunk variant.** One that exists only to check R8 is a second R8 run, and its APK isn't
  the one you ship. Build release once, launch that APK, and copy the same files to the release folder.
- **Check the keystore in its own Gradle task, before the build,** and exit 2 if it fails. Inside
  `assembleRelease`, a missing key looks like a broken change.
- **`adb uninstall` the app from the pipeline's emulator before installing.** A debug build left there is
  signed with another key, so the release APK fails with `INSTALL_FAILED_UPDATE_INCOMPATIBLE`. Name the
  emulator with `-s`: uninstalling deletes the app's data.
- **`adb shell pidof <package>` prints nothing when the app isn't running.** In PowerShell that is `$null`,
  and `.Trim()` on it ends the script before it can report the failure. Quote it:
  `$appPid = "$(& $adb -s $serial shell pidof $package)".Trim()`, and treat an empty result as "not running".
- **Workers' emulators can starve the pipeline's.** In one release, with two of them running, the smoke
  test's emulator showed system ANRs, `monkey` injected 0 events and the app never launched. The retry
  passed; the CPU wasn't measured. Treat system ANRs as infrastructure (exit 2), and stop a finished
  worker's emulators before the retry.

---

## 6 · The watcher

- **On Windows, clear the emulators' shared quit signal on every poll,** during a run too. The function is
  in `windows-toolchain-and-emulators.md` §8. **Why:** `stop-emulator.ps1` clears it only for emulators it
  stops. A smoke test that ends with its own `adb emu kill` leaves every other headless emulator using a
  full core.
- **In the reference implementation** it polls every 60 seconds, and every 30 during a run. It cleared the
  signal once in each of the first seven releases.

---

## 8 · Reporting outcomes to workers and the owner

- **Check the APK's `versionName` and `versionCode` first** (`aapt2 dump badging`), and the uploaded
  size after. A mislabelled build can't be diagnosed later (`releasing.md` §1).
- **Verify a release-signed APK before it leaves the machine:** the package id, `versionCode` and
  `versionName` from `aapt2 dump badging`, and the signer from `apksigner verify --print-certs`. Compare
  the signer's SHA-256 with the last release's. A different key can't install over what's on the phone.
- **Fit a test build under the upload tool's size limit by trimming the test variant only.** One cloud
  connector's limit was about 7.5 MB. Keeping only English library strings, dropping native code for
  ABIs no test device uses, and leaving out an SDK's bundled GraalVM native-image config took one build
  from 7.8 MB to 7.0 MB, and it uploaded. Leave release builds as they are.
- **Pass a file reference, not the content:** a 6 MB APK would otherwise have to pass through the
  model. And the folder rule: whoever installs from a phone should see one APK, the right one.

---

## 11 · Starting workers from a phone: Remote Control

- **Capacity caps concurrent workers.** Each runs its own Gradle daemon; size it to the machine's
  memory, not its cores.

---

## 12 · Setting it up, in order

**The Android checks ship with this skill,** in `${CLAUDE_SKILL_DIR}/pipeline/`, for the `pipeline` skill of the
app-development plugin. They run from the plugin, so an update reaches every project.

1. Set the pipeline up in the project with that skill.
2. Copy what you need from `pipeline/settings.json` into the project's `.claude/pipeline.json`. Fill in `<your.app.id>` and
   the emulator's name. **Name every module's test task** (§13): the ones there miss a pure-JVM module.
3. `"kit": "android-app-development"` is what makes `{kit}` find these scripts.

| Script | What it answers |
|---|---|
| `smoke-test.ps1` | Does this APK install, open and stay open on a headless emulator? Exit 2 when the machine was at fault, not the app: a computer too busy to open it, a phone that didn't boot, a port with someone else's phone |
| `device-test.ps1` | Does your own test pass on one phone, a pair or two pairs, and if not, was it the app or the machine? It starts them, from a saved set-up state when it can, runs your script and stops them |
| `check-apk.ps1` | Is the APK the version it should be, not debuggable, signed with the last release's key, and able to go over it? |
| `refuse-schema.ps1` | Would this pre-release upgrade the database past what the release can open? |
| `tick.ps1` | For `watcher.tick`: clears the emulators' shared quit signal (§6) |

- **The Gradle checks run at `Idle`, with a daemon of their own.** **Why:** a build at the emulators' priority takes half of what they
  need, and the `-D` options are what keeps Gradle from raising itself (`windows-toolchain-and-emulators.md` §4).
- **Use an emulator of its own for the smoke test.** It uninstalls the app first, with its data.
- **It asks the phone its name before it installs anything.** **Why:** two emulators can be started on one port. The first gets
  it and the second runs on with none, so by its port alone another project's phone would be used and wiped.
- **It waits for the app to open, not for a time.** **Why:** a check that looked once, 15 seconds after the launch, on a computer
  at 97%, blamed a feature for a phone that hadn't got round to it. A crash still fails at once.
- **The device tests themselves are the project's own** (the three layers in §4): checks with a `layer`, run through
  `device-test.ps1`. See "Tests on several emulators" below.
- **The pre-release build needs your Gradle script's help:** it passes `-Pprerelease=<n>`, and the `versionName` must become
  `<release>.<n>` with the release's own `versionCode`. `check-apk.ps1` refuses anything else.
- **How far it's proven:** the rules are tested with made-up phones and APK details (`tools/test-pipeline-kit.ps1`). The same
  rules ran on real emulators in the reference implementation. **These copies haven't been run on a real emulator or APK yet.**
- **`.worktreeinclude`** the git-ignored files a worker needs to build: `local.properties`, local
  secrets. Never personal data or build outputs.

### Tests on several emulators

`device-test.ps1 -Avd <name> -Phones 2 -SetUp "<command>" -Run "<command>"`. Your commands read the phones from `DEVICE_SERIALS`,
and what to run from the pipeline's `PIPELINE_SUITES`. How the test ends decides who gets the blame:

| Your test ends with | It means | The pipeline hears |
|---|---|---|
| 0 | Passed | 0 |
| 3 | A failure no slow phone explains: a crash, or a page that finished loading and said something else | 1, the app's fault |
| 1 | A failure one could: a wait that ran out | 1. **Or 2, when the phones waited for a processor over 35% of the time, or can't ping each other** |
| 2 or anything else | The test didn't get to an answer | 2 |

- **A 2 for want of processor, memory or Wi-Fi isn't an attempt.** The pipeline runs it again once the computer is calmer, and
  reverts nothing. **Why:** a release test beside a full build failed on two waits, and a good feature was sent back.
- **What the phones waited is measured from their own processors, at their priority** (`load-probe.ps1`). **Why:** a computer at
  100% starves nobody when what fills it gives way, and a phone that gets no turn can't tell.
- **It starts from phones saved as a snapshot,** set up by `-SetUp`. **Why:** setting up a pair through the app's own screens took
  longer than the short core test. Keys in Android's Keystore can't be copied any other way.
  - **Only on the ports they were saved on.** An emulator's Wi-Fi address comes from its port, so on others the pair can't find each
    other. With one of those ports taken, new phones are set up instead.
  - **Made again each month.** Saved phones never test the first run, and get older than any real user's.
  - Have `-SetUp` leave the previous release installed, and `-Run` put the new one over it: that is the update check (§4).
- **Allow about 5 GB of memory for each phone.** One always starts, with a warning when there's less. Two don't, unless the check
  says `-EvenIfFull`; more than two never do. `"roomGb": 10` in the pipeline's `watcher` settings has it wait
  for a pair's worth. With less, one computer ran out, and a boot took 20 minutes to fail.
- **Two pairs, `-Phones 4 -AtLeast 2`, are worth it when there's room:** 18 minutes against 35 for everything, in the reference
  implementation. Your test splits the work over the phones in `DEVICE_SERIALS`. Without the room it gets two.
- **A worker's run makes way for an integration:** `pipeline.ps1 yield -Run "pwsh -NoProfile -File <this script> ..." -Cleanup
  "powershell -NoProfile -ExecutionPolicy Bypass -File <skill>/scripts/stop-emulator.ps1 -Sweep"`, with an `-Avd` name of its own.
- **How far it's proven:** whose fault, room, reach and the saved phones are tested with made-up phones, and the probe on a real
  computer. The reference implementation's own version runs on real emulators. **This script hasn't started one yet:** watch its
  first run.

---

## 13 · Traps

### Tests

- **A bare `testDebugUnitTest` skips pure-JVM modules** (`:core:test`). Name every module in the
  worker rules and in the suite.
- **`testReleaseUnitTest` can fail where debug passes.** Run both centrally.

### A shared or streamed workstation

- Run the watcher at low priority. **Gradle doesn't simply inherit it:** `org.gradle.priority=low` ties
  builds with the emulators, and a warm daemon keeps the priority it started with
  (`windows-toolchain-and-emulators.md` §4, "Builds rank below emulators").
- **Every other project's builds too:** put that line in `~/.gradle/gradle.properties`, once for the whole machine
  (`windows-toolchain-and-emulators.md` §2). The watcher's own priority does nothing about another project's build.
- Keep the CI emulator headless (`-no-window`), on its own port, and off the lowest-numbered cores, which
  are for people and streams. Shut it down after each run. `start-emulator.ps1` and `stop-emulator.ps1` do this
  (`windows-toolchain-and-emulators.md` §4 and §8); pass `-OwnerPid` from a script outside Claude Code.
- **A clean shutdown can make the other headless emulators use a full core each** while idle. `stop-emulator.ps1`
  prevents that; a bare `adb emu kill` doesn't, so the watcher clears it too (§6). The check and the one-line
  fix are in `windows-toolchain-and-emulators.md` §8.
- **Experiments must not compete with the pipeline.** While emulator CPU tests ran on the pipeline
  emulator's cores, one release's emulator took almost 6 minutes to get going instead of about 1, and
  the next run's never booted in time. Run side experiments one emulator at a time, at the lowest
  priority, and shut them down whenever the pipeline's emulator is running.
