# Auditing, Testing, and Fixing Bugs on Android

Android overlay for `app-development:testing-and-bugs.md`. Read that first; this file adds only what is Android-specific. Section numbers match the general file, so `§N` names the same topic in both. Sections the general file fully covers have no entry here.

**Contents**

1. [Android defect classes](#1--android-defect-classes) — Android spellings and extra classes
   - [1b. MASVS and the quality guidelines](#1b--masvs-and-the-quality-guidelines)
2. [A worked fix-agent dispatch](#2--a-worked-fix-agent-dispatch)
3. [ADB-based test plans](#3--adb-based-test-plans) — Journeys and the ADB harness
   - [3a. Scripted journeys](#3a--scripted-journeys-adb-mechanics)
   - [3b. Screenshot testing](#3b--screenshot-testing-tools)
   - [3c. The `.env` snippet](#3c--the-env-snippet)
   - [3d. JVM vs device](#3d--what-the-jvm-can-prove-and-what-needs-a-device)
4. [Real-hardware bug reports](#4--real-hardware-bug-reports-on-android)
5. [Adaptive-layout review](#5--adaptive-layout-review-on-android)
6. [Verify the artifact: Android and Gradle rows](#6--verify-the-artifact-android-and-gradle-rows)

## 1 · Android defect classes

The general file's classes, in Android's words and with the Android-only extras. The block format's `CATEGORY` list uses `ANR` for the general file's `Hang`.

- **Crash / panic paths** — unchecked nulls, `!!`, unsafe casts without `is` checks, IndexOutOfBounds, unhandled coroutine exceptions, naked `launch{}` swallowing crashes, state observers firing after lifecycle DESTROYED, ConcurrentModificationException.
- **ANR risks** — blocking I/O or DB queries on Main, synchronous `SharedPreferences.commit()`, long computation without yielding.
- **Memory leaks** — Context held in singletons/ViewModels, unregistered listeners/BroadcastReceivers, Handler + anonymous Runnable holding an Activity, unrecycled bitmaps, coroutine scopes outliving their owner.
- **Lifecycle violations** — fragment transactions after `onSaveInstanceState`, ViewModel holding View refs, flows collected outside lifecycle scope.
- **Architecture anti-patterns** — business logic in Activity/Fragment/Composable, God classes (>500 lines), missing loading/error/success states, hardcoded user-facing strings.
- **Security** — exported components without permission checks, WebView JS on untrusted URLs, injectable queries (FTS `MATCH` is a common blind spot).
- **Dead controls, especially permission-shaped ones** — check every enhancing permission against the four-part degradation contract, and check that an inline retry branches on permanent denial rather than calling `launch()` into a prompt that will never appear (`permissions-storage-cloud.md`).
- **Android API misuse** — deprecated APIs, missing runtime permission requests (declaring a dangerous permission in the manifest has not been enough since **API 23**), missing notification channels, `FileUriExposedException`, wrong `FLAG_ACTIVITY_*` use.
- **Build/dependency issues** — version conflicts, missing R8/ProGuard keep rules for reflection/serialization, debug code leaking into release, wrong minSdk assumptions.
- **Platform-currency breakage** — the API 36 behaviours in `platform-currency.md` §4, which produce defects that look like ordinary bugs: an `onBackPressed()` override that is never called (so an unsaved-work guard is silently gone), content drawing under the system bars because insets aren't handled, a portrait-locked layout handed a landscape tablet window. Treat a surviving `onBackPressed()` at `targetSdk` 36 as **High** — it is a guard that fails open and silently, which is this corpus's defining failure mode.
- **Actions that cancel themselves** — work started in a composable's coroutine scope is cancelled when that composable leaves. Ask of every button: can this action make its own screen or form go away, or replace the object the screen is keyed on (`key(engine) { Screen() }`)? If so it belongs to the activity or view model scope.
- **Secret fields and restores** — see `permissions-storage-cloud.md`.

## 1b · MASVS and the quality guidelines

- **OWASP MASVS / MASTG** for security findings. Controls carry stable IDs (`MASVS-STORAGE-1`, `MASVS-PLATFORM-2`), and the **MAS Checklist** maps every MASVS control to its MASTG test cases. MASTG v2.0.0 is the first stable non-beta release of the modularised framework, with machine-readable components cross-linked across MASVS, MASWE, tests and techniques. Note v2.0.0 **dropped the L1/L2/R verification levels** in favour of MAS Testing Profiles — if you inherit a doc citing "MASVS-L2", it predates that change.
- **Core app quality** and **Wear OS app quality** for everything else. Each requirement has a unique ID (`WO-V1`, `WO-P2`) explicitly intended for team communication, and failing them is a documented cause of Play submission rejection — so these are release-gating, not stylistic.
- `MASVS-STORAGE-1` means the same thing in every session, to every subagent, forever.
- Google's `security/android-intent-security` skill covers the intent surface specifically (`ecosystem.md` §2).

## 2 · A worked fix-agent dispatch

The level of specificity that makes scoped fixes work (condensed from an actual fix-agent dispatch):

> CRIT-004: `stream()` (callbackFlow) calls `sessionMutex.lock()` outside the `try`, and the only `unlock()` is inside `awaitClose{}` within `finally`. On error/cancellation paths the global mutex can be held far too long or never released, stalling all inference. Restructure so `unlock()` is in a `finally` that always runs, independent of `awaitClose`. [... exact code skeleton follows ...] Verify the lock is acquired exactly once and released exactly once on every path (normal completion, early return after an error frame, thrown exception, and collector cancellation).

## 3 · ADB-based test plans

**First, check whether this should be a Journey instead.** Google's Journeys format (`*.journey.xml`) expresses the same thing as the Markdown scenarios — but machine-parseable, CI-reportable, and runnable in both Android Studio and, via `fornewid/journeys-test`, against a local device using Claude Code as the executor. `ecosystem.md` §3 has the wiring.

**Journeys are the default for feature-behaviour scenarios.** The Markdown ADB format stays the format for what Journeys cannot express — and that list is real, not a hedge:

- **runtime-permission grant/deny states**, because Journeys grant all app permissions by default and silently defeat exactly the test you were writing (`ecosystem.md` §3 states the limit and what to do about it). The deny-everything scenario this requires is described in `app-development:testing-and-bugs.md` §3; the gap between never-asked and permanently-denied is covered in `permissions-storage-cloud.md`.
- fault injection against an external peer — refuse, hang, starve, disappear;
- LAN rig work, and anything needing a real device on real Wi-Fi (§7 of the toolchain reference);
- ARM-target verification and artifact-shape checks — `${CLAUDE_SKILL_DIR}/scripts/verify-artifact.sh`;
- toolchain and build-config guards;
- soak tests comparing fd/thread/memory before and after.

The scenario block is defined once, in `app-development:lifecycle.md` Phase 4.

- **No-crash check:** **run `${CLAUDE_SKILL_DIR}/scripts/verify-install.sh` rather than re-deriving the sequence by hand** — it exits non-zero on each distinct failure, and `lifecycle.md` Phase 3 describes exactly what it does, including the data wipe it performs by default. The crash buffer is system-wide, so an unscoped read fails good builds on someone else's crash, and it must be cleared *before* launch or a previous run's crash reads as this one's.
- **Tool paths** are `ADB=...`, `APK=...`, `PKG=...`, exported once at the top of the harness.
- **Tap coordinates from a UI dump** are the most fragile part of this harness. Before writing one, consider `android layout` / `android screen resolve` from the Android CLI, or an MCP device-control server — `ecosystem.md` §4 ranks the options.
- **The emulator instruction:** *"Use the android simulator that we've used for our other android apps to run the apk"* — i.e., standardize on one emulator/AVD across projects rather than reconfiguring per-app, and *"After running all the fixes launch the APK in the emulator... and perform a full functionality test of every feature and function"* as the closing step of every implementation pass.

## 3a · Scripted journeys: ADB mechanics

For the method (launch parameters in, one log line out) see `app-development:testing-and-bugs.md` §3a. On Android the launch parameters are launch extras and the result line goes to logcat: a bash script runs `adb shell am start` per scenario, waits for the line and asserts on it.

- Pin the device with `ANDROID_SERIAL` (`windows-toolchain-and-emulators.md` §4).
- `adb shell` re-splits arguments: pass the remote command as one quoted string.
- `am force-stop` does **not** cancel `DownloadManager` downloads, so it tests kill-survival.
- Airplane mode (`cmd connectivity airplane-mode enable`) is a real offline state. Restore it in a `trap`.
- To tap, find the control by its text in a `uiautomator dump`, not by coordinates. Press Back to hide the keyboard only if `dumpsys input_method` shows `mInputShown=true`; otherwise Back closes the app.
- **`uiautomator dump` sees only the top window.** With a system sheet over the app, every check on the app's text fails although the app is right; the keyboard's suggestion strip and autofill dropdowns are never in it. Screenshot (`adb exec-out screencap -p`) before concluding, and dismiss a sheet before asserting.
- **Never tap an unidentified chip on the keyboard strip.** It also offers the clipboard, which held an account password the person had just pasted elsewhere.
- A longer wait for the first step after `adb install` than between warm steps.
- **Simulate a restored database without root** on a debug build: `am force-stop`, then `run-as <pkg> cp databases/app.db* files/bak/`, and copy back later. The `-wal` and `-shm` files go with the `.db`, or recent writes are missing.

## 3b · Screenshot testing tools

| Tool | Runs on | Pixel diff | Use when |
|---|---|---|---|
| **Roborazzi** | Host JVM via Robolectric | Yes | **The default for an agent loop.** Works with Hilt and complex components as ordinary JVM unit tests — no emulator, so no flakiness and no device contention |
| **Paparazzi** | Host JVM, no device | Yes | Pure Compose/View rendering, no Android runtime needed |
| Compose preview screenshots on device | Real device/emulator | No built-in diff | You specifically need system bars and true runtime behaviour |

Record with `./gradlew recordRoborazziDebug`, verify with `./gradlew verifyRoborazziDebug`. **For a headless agent session with no display, Roborazzi is the right default** — it is the only option that gives a pixel diff without a device.

## 3c · The `.env` snippet

The Gradle side of the real-service tests in `app-development:testing-and-bugs.md` §3c:

```kotlin
val dotEnv = rootProject.file(".env").takeIf { it.exists() }?.readLines().orEmpty()
    .mapNotNull { l -> l.trim().takeIf { it.isNotEmpty() && !it.startsWith("#") }?.split("=", limit = 2) }
    .filter { it.size == 2 }.associate { it[0].trim() to it[1].trim() }
tasks.withType<Test>().configureEach {
    dotEnv.forEach { (k, v) -> if (System.getenv(k) == null) environment(k, v) }
    inputs.property("envKeys", dotEnv.keys.sorted().joinToString(","))
}
```

## 3d · What the JVM can prove, and what needs a device

Robolectric's SQLite is the real engine: triggers, `RAISE(ABORT, ...)`, `julianday('now')`, foreign keys and `PRAGMA table_info` behaved as on a device (Robolectric 4.17, AGP 9.5.1, JDK 25 host).

| Robolectric on the JVM is enough | Needs an emulator or phone |
|---|---|
| SQLite behaviour, Room, migrations with table rebuilds | Android Keystore (absent under Robolectric): `androidTest` |
| WorkManager scheduling, with `work-testing` | Storage semantics: app-specific external storage has no hard links |
| Pure logic, simulations | Play services, sign-in, autofill, anything a person sees |

- **Keep anything a worker runs in a loop out of the app module.** A JVM test in `:app` compiles the Android app first; after a change to a pure-Kotlin module that is minutes, not seconds. A check that only builds text (a request, a prompt, a report) belongs in the pure module's tests. **Why:** a dry run that printed a prompt took 33 seconds when nothing had changed and up to 9 minutes after a `core` edit, because it lived in `:app`.
- Robolectric tests are JUnit 4. A contract suite that must run there and under JUnit 5 carries no annotations: plain methods that throw `AssertionError`, plus a name-to-check map each framework wraps.
- **Untested, say so:** Android 8.0 and 8.1 ship an old Bouncy Castle under `org.bouncycastle`. Run a bundled crypto provider on the lowest supported API before claiming it.

## 4 · Real-hardware bug reports on Android

The structure in `app-development:testing-and-bugs.md` §4 came from a real Wear OS device test. For its part 4 (diagnostics the reporter can run), the form is *"adb is connected... tell me exactly what to run"*. The `adb` commands used belong in `docs/DEBUGGING.md` the same day.

## 5 · Adaptive-layout review on Android

The named pattern in the example finding is `WindowSizeClass`. Cover, at minimum: adaptive layout across orientations, edge-to-edge/insets handling, tablet space usage, Material 3 component fidelity vs. hand-rolled equivalents, dynamic color, predictive-back behavior, and IME insets on any text-entry screen.

Two of those are no longer stylistic at `targetSdk` 36 and should be graded **P0/P1, not polish**:

- **Edge-to-edge / insets.** It cannot be opted out of, so unhandled insets are content hidden under the system bars, not a margin complaint.
- **Orientation on large screens.** Manifest orientation and aspect-ratio restrictions are ignored on displays ≥600dp smallest width, so a portrait-locked layout *will* be handed a landscape tablet window. Screenshot the tablet rig specifically; the phone rig cannot show this.

`hamen/compose_skill` (`ecosystem.md` §5) runs this exact review as a scored audit with every deduction cited to an official page — worth installing for a UI-heavy app rather than reproducing by hand.

## 6 · Verify the artifact: Android and Gradle rows

Every entry in the general file's table and here was hit on Windows inside one week on a single project. These rows are the Android-toolchain ones, plus the Gradle spellings of the general rows.

| What lied | Observable symptom | The check that catches it |
|---|---|---|
| **SDK CLI exit codes, in both directions** | `sdkmanager --list` and `android --help` return **9 on success**. Worse, `sdkmanager "platforms;android-37.0"` printed *"Package platforms not found. Package android-37.0 not found."* and **exited 0**, having installed nothing | `ls "$ANDROID_HOME/platforms/android-37"` — check the filesystem for the package directory after every SDK install, never the exit code |
| **A nested block comment in a `.kts`** | Gradle configures without complaint and every task declared below the comment simply does not exist — *"Task 'checkCommentHygiene' not found"*, for a task plainly visible in the file | Assert the task is registered: `./gradlew tasks --all \| grep -q checkCommentHygiene`. A task you cannot see in `tasks --all` is not there, whatever the file says |
| **A Gradle task touching `Project` inside `doLast`** | Passes for days, then fails — it only breaks when the build **stores** a new configuration-cache entry, not when it reuses one | Resolve `Project` values into local `val`s at configuration time and close over those. To test it at all, force a cache miss (`--no-configuration-cache`, or change an input) rather than trusting a green run |
| **A JUnit test that does not return `Unit`** | `fun x() = runBlocking { … assertIs<T>(…) }` returns a value, so JUnit ignores it without reporting a skip | `= runBlocking<Unit> { … }` or `= runTest { … }`; compare `@Test` count with tests executed |
| **A dependency with native code** (Android figures) | A library module quietly added 23 MB per ABI to every app using it, 50 MB in an unfiltered APK | `unzip -lv app.apk \| sort -n -r \| head` after adding one; `${CLAUDE_SKILL_DIR}/scripts/verify-artifact.sh --expect-abi` on the release build |

Gradle spellings of the general rows:

- **A build piped through `tail`:** `./gradlew assembleDebug 2>&1 \| tail -120` returns *tail's* status. Use `./gradlew assembleDebug > build.log 2>&1; rc=$?`.
- **A module whose source dir is not picked up:** for a Room module assert the exported schema JSON exists; otherwise assert the expected classes are in the output jar/dex.
- **Counting `<testcase name=` in JUnit XML:** read the `failures=` and `errors=` attributes on `<testsuite>`, or parse for `<failure>`/`<error>` children.
- **A green build with the build cache on:** `clean build` succeeded in 2 seconds with every test task restored from cache; use `--rerun-tasks` for any run that counts as proof, then read the counts in the XML.

Three of these have a documented cause worth knowing:

- **The SDK package syntax changed.** `android sdk install` takes **slash**-separated names —
  `platforms/android-34`, `build-tools/34.0.0`, `system-images/android-35/google_apis/x86_64`
  (<https://developer.android.com/tools/agents/android-cli>). The old `sdkmanager` form is
  semicolon-separated, and the deprecated shim mangles it on the way through. Call
  `android sdk install` directly. The exit-code-9 behaviour is observed on this toolchain; no
  official page documents it.
- **Kotlin nests block comments** — *"Block comments in Kotlin can be nested"*
  (<https://kotlinlang.org/docs/basic-syntax.html>). A glob or a `/*` written inside KDoc opens a
  comment that never closes. In a `.kt` file that usually errors; in `build.gradle.kts` the script
  just ends early and Gradle proceeds with whatever it managed to read.
- **The configuration cache cannot serialize a script object.** Referencing `rootDir`, or anything
  else hanging off `Project`, from inside `doLast` captures one. Gradle documents the execution-time
  restrictions at
  <https://docs.gradle.org/current/userguide/configuration_cache_requirements.html> — that page was
  not reachable to quote from here, so treat the mechanism above as observed behaviour and the page
  as the authority.

The general file's "a guard never seen failing is not a guard" section applies unchanged; its two corpus examples are the `.kts` comment truncation and the configuration-cache bug above.
