# The Project Lifecycle on Android

Android overlay for `app-development:lifecycle.md`. Read that first; this file adds only what is Android-specific. It is organised by phase: each `## N` below is the "Phase N on Android" fill-in for the point where the general file says *the platform skill supplies*. Phases 0 and the loop-exit rule have nothing Android-specific. `## 8` is the library path.

**Contents**

1. [Phase 1 on Android: the spec](#1--phase-1-on-android-the-spec)
1b. [Phase 1b on Android: design](#1b--phase-1b-on-android-design)
2. [Phase 2 on Android: the plan](#2--phase-2-on-android-the-plan)
3. [Phase 3 on Android: implement](#3--phase-3-on-android-implement)
4. [Phase 4 on Android: test scenarios](#4--phase-4-on-android-test-scenarios)
5. [Phase 5 on Android: audit](#5--phase-5-on-android-audit)
6. [Phase 6 on Android: beta release](#6--phase-6-on-android-beta-release)
7. [Phase 7 on Android: handoff](#7--phase-7-on-android-handoff)
8. [The library path on Android](#8--the-library-path-on-android)

---

## 1 · Phase 1 on Android: the spec

**Compatibility targets (spec item 2).** `minSdk` / `targetSdk` / `compileSdk` / JDK / Gradle / AGP, and where each is declared (a version catalog, so nothing can drift). Name the real target hardware and the shipping ABI. **Take the values from `platform-currency.md` §1 and record the date you verified them**, rather than from memory — and if the distribution answer (Q10) is Play, note that `targetSdk` 36 is a *policy* constraint with a date attached, not a preference (§5 there).

**Permission table (spec item 7).** The permissions reference is `permissions-storage-cloud.md`.

**`docs/DECISIONS.md` source table: the Android examples.**

| Source | Example |
|---|---|
| **User (words)** | *"Android 14+."* |
| **Assumed** | Oldest phone set to Android 12 because the question went unanswered |

## 1b · Phase 1b on Android: design

- **Semantic tokens alongside the Material roles.** In the corpus a single `surfaceVariant` was carrying control keys, cards and a progress track, which want opposite things under a high-contrast palette (`design-phase.md` §2).
- **Skipping the phase** is reasonable for a single-screen utility with stock Material 3 and no semantic colour — propose it and get a yes (the gate rule is in `app-development:lifecycle.md`).
- **Contrast asserted in a unit test** runs on the JVM (`design-phase.md` §5).
- **The UI elements are composables in one shared file, with a preview per state,** built as the plan's first slice, before any feature screen (`design-phase.md` §5a).

## 2 · Phase 2 on Android: the plan

**The pure-Kotlin domain module.** Decide it in the plan: no `android.*`, no `androidx.*` — because retrofitting purity onto a domain module that has accumulated Android imports is far more painful than starting clean, and every audit in this corpus flags such an import as Critical.

## 3 · Phase 3 on Android: implement

- **Real build, real run on an emulator.** **Run `${CLAUDE_SKILL_DIR}/scripts/verify-install.sh <apk> <package>`** — this is where what it does is written down, and the other references point here. It **clears the app's data first** (an empty first install is the cheapest test of the no-value-from-nothing rule; pass `--keep-data` when that matters), asserts on `Success` rather than trusting the exit code, clears the crash buffer before launching, launches, confirms a live PID and the foreground activity, then reads the crash buffer scoped to that PID — the buffer is system-wide, so an unscoped read fails good builds on an unrelated vendor crash. Exit codes: 0 pass, 1 usage/env, 2 install, 3 launch, 4 crash. That turns "I tested it" from a claim into an exit code. See `windows-toolchain-and-emulators.md` for the emulator mechanics and `bootstrapping.md` for the architecture defaults.
- **Run `${CLAUDE_SKILL_DIR}/scripts/preflight.sh` once at the start of a cold session.** A JDK, Gradle or AGP mismatch produces configuration-time errors that never name the real cause, and an AGP 8-era scaffold does not build at all under AGP 9 (`platform-currency.md` §3).
- **"Do not believe a build because it exited 0", Android's examples.** The SDK CLI returns 9 on success and 0 after installing nothing. Assert on the artifact (`testing-and-bugs.md` §6).
- **Pin every version in one place:** a Gradle version catalog, so the Kotlin compiler and its annotation processors cannot drift apart.
- **An early build for the owner's phone** (`app-development:lifecycle.md`, Phase 3). Put the APK where the phone can
  fetch it, such as a shared drive folder or a GitHub release, with the version in the file name
  (`App-0.3.0-beta.apk`). The owner allows installs from that app once. Sign every build that goes to their phone
  with the release key and raise `versionCode` each time, so each one installs over the last and keeps their data.
  A debug-signed build can't update a release-signed one, and uninstalling to get past that deletes their data. Run
  the Phase 6 artifact check first, and keep the previous build to hand in case of a regression.

**Exit gate, Android reading:** `${CLAUDE_SKILL_DIR}/scripts/verify-install.sh` exits 0 for the built APK, and at least one Phase 4 scenario covering the new feature's primary path has run with a recorded PASS.

## 4 · Phase 4 on Android: test scenarios

### Pick the format first

**Default to Journeys (`src/journeysTest/*.journey.xml`) for feature-behaviour scenarios.** Same idea as the Markdown format below, but machine-parseable, reportable as ordinary JUnit/Gradle tests, and runnable both in Android Studio and locally against your own agent via `fornewid/journeys-test`. Wiring in `ecosystem.md` §3.

**Keep the Markdown ADB format for what Journeys cannot express** — and check this list before assuming a scenario fits:

| Keep as an ADB test | Because |
|---|---|
| Runtime permission grant/deny | Journeys grant all app permissions by default, so the denial path is never exercised and the test passes for the wrong reason (`ecosystem.md` §3) |
| Fault injection against a peer | Needs a scriptable way to make the peer refuse/hang/starve/vanish |
| LAN / discovery / real-rig work | *"The emulator does not support IGMP"*, so multicast discovery against real LAN hardware needs a device rig ([emulator networking](https://developer.android.com/studio/run/emulator-networking-address)). Outbound TCP and UDP work fine; inbound needs explicit redirection |
| ARM verification, artifact shape | `${CLAUDE_SKILL_DIR}/scripts/verify-artifact.sh`, not a UI flow |
| Toolchain and build-config guards | Not a device behaviour |
| Soak (fd/thread/memory before-after) | Needs process-level measurement |

The third format, launch extras in and one log line out, is `testing-and-bugs.md` §3a.

### `tests/README.md` on Android

- **Arch tags**: `any` / `arm64` / `device`. An x86_64 emulator pass is not evidence for an `arm64`-tagged test.
- **Shared variables** exported once — `ADB`, `PKG`, `ACT`, `APK`.
- **Common commands**: build, install (**asserting on `Success`** — `adb install` reports failure on stderr, so an unasserted pipeline makes a rejected install look identical to a good one), reset to first-run state (`pm clear`), launch, force-stop, screenshot via `exec-out`, foreground check via `topResumedActivity`, UI dump, input injection, crash check.

### Coverage rows, Android readings

| Area | What it pins on Android |
|---|---|
| Toolchain guards | Plugin conflicts, wrapper/AGP version pairings |
| Artifact shape | The APK carries every shipping ABI; signature version; release-build size and dex count |
| Empty and first-run state | Screenshot test: `testing-and-bugs.md` §3b |
| Platform behaviour at `targetSdk` 36 | Insets handled with edge-to-edge forced on; predictive back leaves no orphaned `onBackPressed()` guard; a portrait-locked layout survives a landscape tablet window (`platform-currency.md` §4) |

## 5 · Phase 5 on Android: audit

- **Finding vocabulary:** use **MASVS control IDs** where the app holds sensitive data (`testing-and-bugs.md` §1b).
- Google's `r8-analyzer`, `android-profiler` and `android-intent-security` skills cover release quality, performance and the intent surface — areas with no equivalent here (`ecosystem.md` §2).
- The read-only review and scoped fix-agents use `app-development:subagent-delegation.md`.

## 6 · Phase 6 on Android: beta release

- **Distribution identity.** Intake Q10's answer also determines whether **developer verification** applies (`platform-currency.md` §6). ADB sideloading to your own device is unaffected; a **limited distribution account** — no ID, no fee, up to 50 devices — covers "a handful of named people"; Play means the `targetSdk` policy deadlines bind.
- **Release build, never debug — especially to a watch.** In this corpus a debug watch APK (33 MB of dex across 16 files) would not install on real hardware; minified it was 2.8 MB in one dex. **`${CLAUDE_SKILL_DIR}/scripts/verify-artifact.sh <apk> --release` does the artifact check in one command** — ABIs, `targetSdk`, signature scheme, dex count, and whether the build is still debuggable.
- **Signature:** verify that a v2 signature is present — v1-only fails to install on modern API levels. The script prints the certificate SHA-256 for the same-key comparison between a watch and its phone app.
- **Wear OS, if in scope:** 64-bit is required by Play since 2026-09-15 for anything shipping native code (both 32- and 64-bit, not a replacement), and Watch Face Format is required for watch faces. `targetSdk` floor is 35, not 36 (`platform-currency.md` §7).
- **Keep-rule discipline for R8.** Anything reflective or serialized needs keep rules, and a stripped serializer is a classic silent failure — it surfaces as a wrong user-facing message about a file that is perfectly intact. Re-run the round-trip test after any keep-rule change.
- **Building and publishing the artifact** is `app-development:releasing.md` (version single-sourcing, tag-triggered CI) plus this skill's `releasing.md` (signing with a keystore in CI, APK/AAB; §5, an app outside Play that updates itself from a shared folder).
- **Automate the upload if this goes to Play more than once.** **Gradle Play Publisher** builds, uploads and promotes bundles and listings with `track`, `releaseStatus`, `userFraction` and `updatePriority` config. **Pin the right major: GPP 3.13.0 for AGP 7–8, 4.x for AGP 9+** — with the pins in `platform-currency.md` that means 4.x. `fastlane supply` is the established alternative. (`gplay`, a newer Go CLI positioned for agentic flows, is unproven — don't put a release path on it yet.) No Google skill covers Play submission mechanics; `play/play-policy-insights` checks policy before you submit (`ecosystem.md` §2).
- **Diagnostics:** the `adb` commands used to diagnose something belong in `docs/DEBUGGING.md` the same day they were useful.

## 7 · Phase 7 on Android: handoff

**`docs/EMULATOR.md`** is the environment document: compatibility targets, the full toolchain install, the verified emulator matrix, and the build/install/launch sequence. This skill's `windows-toolchain-and-emulators.md` is the generic version to adapt.

## 8 · The library path on Android

The general table is in `app-development:lifecycle.md` ("When the thing being built is a library"). The Android fill-ins:

| Phase | On Android |
|---|---|
| 0, 1 | **Ask for the Maven namespace before the first source file** (it becomes every package name), and before changing the public API's shape |
| 3 | Prove an empty multi-module build first (`platform-currency.md` §10). Guard the pure-Kotlin core against Android and network imports, and show the guard failing |
| 4 | A sample app for `verify-install.sh` and scripted journeys (`testing-and-bugs.md` §3) |
| 5 | A read-only review anchored on the invariants (`app-development:subagent-delegation.md`, Pattern B2) |
| 6 | Publish to local Maven and build a separate example project against the published artifacts. Check what each adds to an app's size |
