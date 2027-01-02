---
name: android-app-development
version: 0.27.0
description: Android specifics for building native Android apps (Kotlin, Jetpack Compose, Hilt) end to end, on top of the app-development process skill — an intake interview with Android's questions, a spec, a plan approved before any code, an adversarial audit, an agent-executable test suite, and a beta release. Requires the app-development skill, which it loads first. Use when starting a new Android app, resuming or reviewing an existing one, setting up an Android toolchain or phone/tablet/Wear OS emulator, auditing before release, writing agent-executable test scenarios, triaging a bug report from real hardware, or specifying permissions, storage, or cloud sync. Do NOT use for iOS, Flutter, React Native or other cross-platform frameworks, for general Kotlin or JVM questions unrelated to an Android app, or for a one-off Android API question that needs an answer rather than a project.
license: Apache-2.0
compatibility: Builds Android apps with the JDK, Android SDK command-line tools and an emulator or device. The bundled scripts are bash and need adb, aapt2 and apksigner on PATH. Android CLI's emulator command does not work on Windows; AVDs are created manually there.
allowed-tools: Bash(${CLAUDE_SKILL_DIR}/scripts/preflight.sh *), Bash(${CLAUDE_SKILL_DIR}/scripts/verify-install.sh *), Bash(${CLAUDE_SKILL_DIR}/scripts/verify-artifact.sh *)
---

# Android App Development (Claude Code)

This skill is the **Android half** of a pair. The process (who you are talking to, the interview, the
phases and their gates, parallel Feature Workers with one Release Coordinator, the audit method, release
discipline) lives in the **`app-development`** skill. This one adds what is true only on Android: the
version pins and breaking changes, the toolchain and emulators, permissions and storage, Play and signing,
the Android test formats, and the scripts and hooks that make those checks deterministic.

It is deliberately **not an Android API reference.** Google ships official, maintained agent skills for
the API-level ground truth that goes stale in ninety days — install those and defer to them
(`references/ecosystem.md`). When one of them disagrees with something written here, it wins.

## Required companion: load `app-development` first

**Before doing anything else in an Android project, invoke the `app-development` skill** (the Skill tool,
by name). It loads the process spine and reports its base directory; its `references/` are read from
there. Every pointer written `app-development:<file>.md` in this skill means that skill's
`references/<file>.md`. If the skill is not available, **stop and tell the person it is required**:

```
/plugin marketplace add pdrakeweb/app-development-skill
/plugin install app-development@pdrakeweb-app
```

On claude.ai or Claude Desktop, upload `app-development.zip` from its
[releases](https://github.com/pdrakeweb/app-development-skill/releases/latest) as well. (A plugin install
of this skill pulls it in on its own.) This skill's `references/` files with the same names as the
general skill's are **overlays**: read the general file first, then the overlay for what changes on
Android.

## Start here: someone asked for an Android app

**When the request is "build me an Android app" — or anything that amounts to starting a new app — do not
scaffold, do not choose dependencies, and do not write code.** Run the intake interview
(`app-development:intake-interview.md`, with this skill's Android questions in `references/intake-interview.md`),
then follow the phases in `app-development:lifecycle.md` with `references/lifecycle.md` for what each phase
means on Android. The phase table, with each phase's artifact and exit gate, is in the `app-development`
skill's `SKILL.md`; none of it is repeated here.

**Building a library** whose repository already holds its design? Skip the interview: the library path is
in `app-development:lifecycle.md`, with its Android rows in `references/lifecycle.md`.

## Before you scaffold: the version pins

A cold session working from training data will scaffold a project that does not build. **Verified 2026-09-04** — full detail, deadlines and breaking changes in `references/platform-currency.md`:

| | Pin |
|---|---|
| AGP | **9.4.0** |
| Gradle | **9.6.0** (AGP 9.4's minimum — 9.1 is not enough) |
| JDK | **17** |
| SDK Build Tools | **36.0.0** |
| compileSdk | **37** — Android 17 is stable; track the newest stable SDK |
| targetSdk | **36** — what Play requires; moves only when tested |
| minSdk | **28** (corpus floor) |
| Wear OS / Automotive targetSdk | **35** · TV / XR: **34** |

**These two numbers are not opposites, and the naming misleads everyone.** `minSdk` is the oldest
Android that can install the app — the compatibility dial. `targetSdk` is which Android's *behaviour
rules* the app follows, and raising it does **not** drop older devices. `targetSdk 36` + `minSdk 28`
is the normal configuration: it follows current rules *and* runs on a 2018 phone. Never ask a user
for either number — ask how old a phone it must work on (`intake-interview.md` Q4) and translate
(`platform-currency.md` §9).

Three consequences that bite immediately, all detailed in `platform-currency.md`:

- **AGP 9 is a hard break, not a bump.** Built-in Kotlin (you no longer apply the Kotlin Android plugin), the old variant API removed, and `kapt` incompatible with built-in Kotlin — which this skill's Hilt default walks straight into, so move to KSP. Install Google's `agp-9-upgrade` skill rather than hand-writing this.
- **targetSdk 36 has been required by Play since 2026-08-31** — with an extension available and a different rule for existing apps, both in `platform-currency.md` §5, which owns every deadline in this skill. At 36, edge-to-edge can no longer be opted out of, and predictive back is on by default — so `onBackPressed()` is never called on Android 16+, which silently deletes any unsaved-work guard built on it.
- **If this date is more than a month or two old, re-verify before scaffolding.** `platform-currency.md` §2 says how, in three steps.

## When to use which reference

**This skill's references** (Android only, or an overlay on a general file):

| Situation | Reference |
|---|---|
| Android's additions to the intake interview: form factors, how old a phone, device capabilities, who gets the APK | `references/intake-interview.md` |
| What each lifecycle phase means on Android: the compatibility table, module purity, install check, scenario format, APK beta | `references/lifecycle.md` |
| Pinning versions, choosing dependencies that work together, checking a Play deadline, or diagnosing an AGP 9 / API 36 breakage | `references/platform-currency.md` |
| Raising `targetSdk`, or an app that "worked yesterday" broke after a target bump or an Android update | `references/target-sdk-gotchas.md` |
| Choosing a Google skill to defer to, using Android CLI, or picking a test/device-control tool | `references/ecosystem.md` |
| Starting a new app, or splitting a sub-project out of a monorepo | `references/bootstrapping.md` |
| Several sessions or projects on one Windows PC need emulators; "the emulator is in use"; builds in one line; phone tests here or on GitHub | `references/phone-fleet.md` |
| Setting up a machine, or creating/booting phone, tablet, or Wear OS emulators; an idle emulator that uses a full CPU core | `references/windows-toolchain-and-emulators.md` |
| Android glossary in plain words, and toolchain setup by audience level | `references/user-calibration.md` |
| Material roles, theme generation, Compose and JVM design tooling | `references/design-phase.md` |
| Building or reviewing a screen on Android: bottom bar, no pop-up messages, work that outlives the screen, app lock, screenshots and clipboard, upgrades and Auto Backup | `references/product-ux.md` |
| adb test plans, scripted journeys, screenshot testing, what the JVM can prove, MASVS | `references/testing-and-bugs.md` |
| Signing, a tag-triggered APK build, publishing outside Play; an app that updates itself from a shared Drive folder (§5) | `references/releasing.md` |
| Specifying permissions, local storage, downloads, or cloud backup/sync; sending user data to a user-configured server; on-device AI | `references/permissions-storage-cloud.md` |
| What the coordinator owns on an Android build machine: the emulator, Gradle, the signed build | `references/parallel-development.md` |
| Gradle output filtering, `qrun`, build-intermediate deny globs | `references/context-economy.md` |
| Sync between a group's own devices on Android: the Keystore key, NSD and the multicast lock, Nearby Connections permissions, the Storage Access Framework, sharing the sync file, WorkManager, the Android 14 unlock broadcast | `references/device-sync.md` |

**The general skill's references** (read through `app-development`; the process is the same on every platform):
`user-calibration.md`, `intake-interview.md`, `design-phase.md`, `product-ux.md`, `ai-features.md`, `lifecycle.md`, `testing-and-bugs.md`,
`releasing.md`, `subagent-delegation.md`, `parallel-development.md`, `context-economy.md`, `engagement.md`, `device-sync.md`.

## House rules worth stating explicitly

The general house rules (named invariants, no silent no-ops, fail closed, an exit code is a claim, context is
a budget, calibrate to the person, explain-propose-act) are in `app-development`'s `SKILL.md` and apply
here unchanged. The ones below are Android's:

- **Personal, non-distributed APKs bake in live credentials on purpose.** This is a documented exception, not an oversight an audit should keep re-flagging — but confirm this framing explicitly with whoever's asking before assuming it, since it does NOT apply to anything that will be distributed, shared, or published (see `permissions-storage-cloud.md` for the boundary and what still needs protecting even in a personal build). Distribution also raises a **developer-verification** question — `platform-currency.md` §6.
- **A denied permission degrades a feature; it never produces a dead control.** Classify every permission essential or enhancing — enhancing is the default and the burden of proof is on calling anything essential — request it from the feature that needs it rather than at startup, then make denial leave the workflow completing, say plainly what is missing, and offer an inline retry that still works after the prompt is permanently spent. It is the readiest way an app grows one: the control is right there, it looks live, and the permission behind it is gone (`permissions-storage-cloud.md`).
- **Emulators stay out of people's way, and never outlive the work.** Automated tests can wait; people using the machine shouldn't. On Windows start every one with `start-emulator.ps1` (cores sized from the emulators needed and the cores there are, the lowest-numbered left to people, low priority, all checked; one always starts, and two that don't fit need `-BothAtOnce`), stop it in a `finally`, and run `stop-emulator.ps1 -Mine` before you finish or the session is archived. Builds run at low priority too, set once for the whole machine (§2). That only ties them with the emulators: start a build that runs beside one from an `Idle` shell, with a daemon of its own (§4, "Builds rank below emulators"). Never stop one you didn't start without asking (`windows-toolchain-and-emulators.md` §4 and §8).
- **Every implementation pass ends with a real build and a real run on an emulator**, not "should work now." `${CLAUDE_SKILL_DIR}/scripts/verify-install.sh` makes the check deterministic instead of a claim (`references/lifecycle.md`, Phase 3).
- **Exit codes on this toolchain lie in specific ways.** The SDK CLI returns 9 on success and 0 after installing nothing, a build piped through `tail` reports tail's status, a nested comment deletes every Gradle task below it. Assert on the artifact — the package directory, the APK, the registered task, the `failures=` count (`app-development:testing-and-bugs.md` §6, with Android's cases in `references/testing-and-bugs.md`).
- **Explain, propose, act, on Windows:** `winget install Git.Git` beats "go download Git" (`app-development:user-calibration.md` §12, `references/windows-toolchain-and-emulators.md`).

## Deterministic checks

Prose instructions get skipped on turn forty. These do not — run them instead of asserting the outcome:

| Script | Answers |
|---|---|
| `${CLAUDE_SKILL_DIR}/pipeline/` | The Android checks for the app-development plugin's `pipeline` skill: smoke test, tests on several emulators, APK check, pre-release check, and settings to start from (`references/parallel-development.md` §12) |
| `${CLAUDE_SKILL_DIR}/scripts/preflight.sh` | Does this machine's toolchain match the pins above, and what does the project actually declare? |
| `${CLAUDE_SKILL_DIR}/scripts/verify-install.sh` | Did the APK install, launch, reach the foreground, and survive without crashing? **Wipes the app's data first** — pass `--keep-data` when that matters (`lifecycle.md` Phase 3) |
| `${CLAUDE_SKILL_DIR}/scripts/verify-artifact.sh` | Does the release APK carry a v2+ signature, and the ABIs and targetSdk you expected? The signature check is unconditional; ABI and targetSdk are only *asserted* when you pass `--expect-abi` / `--expect-target`, and only reported otherwise. It reads APKs, not `.aab` bundles |
| `node ${CLAUDE_SKILL_DIR}/scripts/qrun.js -- <command>` | What failed, in a few lines, without the rest of the log entering context? Runs any command, prints a one-line result or only the failure blocks, saves the full log, and exits with the command's own code. Copy it into a project as `tools/qrun.js`; with the plugin installed, Gradle output is filtered automatically (`context-economy.md` §3) |
| `${CLAUDE_SKILL_DIR}/phone-fleet/phone` | Windows: whose turn is it for a phone? Owns the emulators, lends clean ones to every session, and lines up builds. **The first use on a PC asks the person questions:** read `references/phone-fleet.md` §2 before you run it. When it is set up, use it and not the two scripts below |
| `${CLAUDE_SKILL_DIR}/scripts/start-emulator.ps1` | Windows: is this emulator booted, **on cores sized to fit beside the others, at low priority**, with an owner on record, and with its window on screen if it has one? Use it for every emulator start, headless (`-Headless`) or not |
| `${CLAUDE_SKILL_DIR}/scripts/stop-emulator.ps1` | Windows: which emulators are running, whose are they, and are they healthy (`-List`)? Stops yours (`-Port`, `-Mine`) and those left behind (`-Sweep`), never anyone else's |
| `${CLAUDE_SKILL_DIR}/scripts/fit-emulator-windows.ps1` | Are the emulator windows a person must use fully on screen and inside the usable area? Windows only; moves and resizes them, then prints where each ended up |
