# Calibrating to the Person You're Talking To — Android overlay

Android overlay for `app-development:user-calibration.md`. Read that first; this file adds only what is Android-specific.

Section numbers match the general file, so `§7` means the same slot in both: the general file holds
the method and the platform-neutral glossary terms, and each section here adds the Android words,
examples and commands for it. The glossary in §7 is the full Android list; the naming rule that
governs it is in `app-development:user-calibration.md` §7.

**Contents**

- [1 · The question, in Android words](#1--the-question-in-android-words)
- [2 · The five levels, in Android words](#2--the-five-levels-in-android-words)
- [3 · The calibration table — Android row](#3--the-calibration-table--android-row)
- [4 · Two axes — the Android corner](#4--two-axes--the-android-corner)
- [5 · Re-calibrating — Android signals](#5--re-calibrating--android-signals)
- [6 · Recording it — the Android example](#6--recording-it--the-android-example)
- [7 · Plain-language glossary](#7--plain-language-glossary) — every Android term this skill uses
- [8 · Toolchain setup](#8--toolchain-setup)
- [9 · The persona — Android fluency](#9--the-persona--android-fluency)
- [10 · ELI5 — Android examples](#10--eli5--android-examples)
- [11 · Council — Android decisions](#11--council--android-decisions)
- [12 · Explain, propose, act — Android additions](#12--explain-propose-act--android-additions)

---

## 1 · The question, in Android words

Get this wrong in either direction and the project stalls: a novice buried in `targetSdk` and ABIs
abandons the interview, and a professional Android developer told what an APK is stops trusting
you.

The Q0 wording on Android, for when you can't already tell (`app-development:user-calibration.md` §1):

> Before we start — how much software or Android experience do you have? I'll match how much I
> explain to your answer, and pick sensible defaults for anything you'd rather not decide. There's
> no wrong answer here, and you can tell me to speed up or slow down at any point.

---

## 2 · The five levels, in Android words

| | Level | Sounds like |
|---|---|---|
| **L3** | **Intermediate** | "I can program, but Android is new to me." |
| **L4** | **Advanced — professional software developer** | "I write software for a living, just not for Android." |
| **L5** | **Professional app developer** | "I ship Android or mobile apps professionally." |

(L1 and L2 are worded the same on every platform.)

Neither L3 nor L4 necessarily knows what AGP, an AVD, an ABI, or `minSdk` is. The mistake is treating
"knows how to program" as "knows Android" — they are unrelated, and Android's vocabulary is unusually
opaque even to strong engineers from other platforms.

---

## 3 · The calibration table — Android row

The general table's *Platform words* row, on Android:

| | **L1 Novice** | **L2 Beginner** | **L3 Intermediate** | **L4 Pro SWE** | **L5 Pro Android** |
|---|---|---|---|---|---|
| **Android words** (APK, AVD, ABI, `minSdk`) | Effect first, term once in parentheses (§7) | Explain every time | Explain on first use | Explain on first use | Use freely |

At L2 the extra questions are the form-factor question (`intake-interview.md` Q3) and visual style.

---

## 4 · Two axes — the Android corner

The high-programming / low-Android corner is an experienced backend, web, or systems engineer
building their first Android app. For them:

- **Explain** every Android-specific term on first use anyway — `minSdk` vs `targetSdk`, what an AVD
  is, why an ABI matters, what R8 does. They will not ask, because asking feels like admitting
  ignorance in their own field.
- **Be explicit about which Android conventions are non-obvious rather than bad.** Much of Android
  looks arbitrary from outside; saying "this is genuinely odd, here's why it exists" preserves trust
  better than presenting it as normal.

The split profile, stated back:

> treat them as L4 on programming and L2 on Android, and say so: *"I'll skip the general
> software explanations and flag the Android-specific things as they come up — tell me if I get that
> balance wrong."*

---

## 5 · Re-calibrating — Android signals

The Android readings of the general signal table:

| Observable signal | Move |
|---|---|
| Uses a precise Android term unprompted ("I'd rather use a bound service") | **Up**, on Android. Stop explaining that layer |
| Corrects you on an Android detail | **Up**, and take the correction seriously |
| Pastes a stack trace, a logcat dump, or a build error | **Up** on tooling at least |

---

## 6 · Recording it — the Android example

The `CLAUDE.md` block from the general file's §6, as written for an Android project:

```markdown
## Who this is for
Audience level: L4 on programming, L2 on Android (§4 split).
Explain Android-specific terms on first use; general programming terms are fine.
Adjusted from L2/L2 after session 3 — corrected me on coroutine scoping twice.
Vocabulary they've earned: minSdk, APK, emulator, R8.
What they care about: monthly cost, works offline, no account.
```

---

## 7 · Plain-language glossary

Every Android term this skill uses, in one line each. Platform-neutral terms (Sideload, Real device,
Debug build, Release build, Stack trace, Domain module, Monorepo, ADR, Journeys, Regression test,
Fault injection) are in `app-development:user-calibration.md` §7, together with the **naming rule**
that governs this whole glossary: at L1–L2 lead with the right-hand column and name the real term
once, in parentheses; at L3–L4 lead with the term and give the plain version once; at L5 use the
term. The right-hand column may not lean on another term from this glossary.

### Things the user will actually see or hold

| Term | Say instead |
|---|---|
| **APK** | The app file that gets installed on a phone |
| **AAB** (Android App Bundle) | The upload format the Play Store wants; it builds the right app file for each phone |
| **Emulator / AVD** (Android Virtual Device) | A simulated phone running on your computer |
| **Keystore / signing** | The digital signature proving the app came from you. Lose it and you can't update the app |

### Version and compatibility

| Term | Say instead |
|---|---|
| **API level** | Android's version number for developers (36 = Android 16) |
| **`minSdk`** | The oldest Android version that can install the app |
| **`targetSdk`** | Which Android version's rules the app follows. **Not** a compatibility floor |
| **`compileSdk`** | Which version's toolkit the app is built against. Invisible to users |
| **ABI** | The chip type the app's low-level code is built for (most phones: `arm64-v8a`) |
| **16 KB pages** | A newer memory layout; only matters if the app ships low-level native code — including native code inside a dependency or SDK, not just code you wrote |

### Build tooling

| Term | Say instead |
|---|---|
| **Gradle** | The tool that turns the source code into an app file |
| **AGP** (Android Gradle Plugin) | The Android-specific part of that build tool |
| **KGP / KMP** | Kotlin's build plugin / sharing code across platforms |
| **JDK** | The Java toolkit the build runs on |
| **SDK** | Android's development toolkit |
| **NDK** | The extra toolkit needed only for low-level native code |
| **Version catalog** | One file listing every version, so nothing drifts out of sync |
| **`sdkmanager` / `avdmanager`** | Command-line tools that install Android pieces / create simulated phones |
| **R8 / ProGuard / minify** | Shrinks and obfuscates the app for release |
| **Keep rule** | An instruction telling the release-time size-reducer not to delete something it cannot see is being used |
| **dex** | The compiled-code files inside an app package |
| **Jetifier** | An obsolete compatibility shim for pre-AndroidX libraries; off by default and going away — if you find it switched on, turn it off |

### Running and debugging

| Term | Say instead |
|---|---|
| **ADB** (Android Debug Bridge) | The command-line tool for talking to a phone or emulator from your computer |
| **logcat** | The phone's running log of what apps are doing |
| **`aapt2` / `apksigner`** | Tools that inspect an app file / check its signature |
| **USB debugging** | A phone setting that lets your computer install and inspect apps |
| **WHPX** | The Windows feature that makes the emulator run at usable speed — the one to turn on |
| **AEHD / HAXM** | Older emulator accelerators installed as drivers rather than Windows features; both are being retired, so move to WHPX |

### Architecture and code

| Term | Say instead |
|---|---|
| **Jetpack Compose** | The modern way to build Android screens |
| **Hilt** | A library that wires the app's pieces together |
| **Room** | The app's local database |
| **DataStore** | Where small settings and preferences are saved |
| **`WindowSizeClass`** | How the app decides whether it's on a phone-sized or tablet-sized screen |
| **Insets** | The screen areas covered by system bars, notches and the keyboard |
| **Edge-to-edge** | Drawing under the status and navigation bars. Now mandatory |
| **Predictive back** | The swipe-back gesture that previews where you're going |
| **Doze** | Android's battery saving mode, which pauses background work |

### Testing and release

| Term | Say instead |
|---|---|
| **Roborazzi / screenshot test** | Saves a picture of each screen and warns when it changes unexpectedly |
| **MASVS / MASTG** | An industry security checklist with stable numbered items |
| **mDNS / NSD** | How apps find devices on the local network automatically |
| **GPP** (Gradle Play Publisher) | A tool that uploads releases to the Play Store for you |
| **Developer verification** | Google's identity check for developers whose apps get installed on ordinary Android phones; rolling out by country. It does not affect putting your own app on your own phone over a cable |

---

## 8 · Toolchain setup

**The important fact: almost none of `windows-toolchain-and-emulators.md` is work for the user.** It
is work for *you*. Only a handful of steps genuinely need a human, because they involve a download, a
system dialog, a reboot, or physical hardware.

With a package manager, the list of genuinely human steps is short — shorter than it looks from the
length of that file. Install the tools for them (`app-development:user-calibration.md` §12),
announcing each one before you run it:

```bash
winget install Git.Git                              # version history
winget install EclipseAdoptium.Temurin.17.JDK       # the Java toolkit the build needs
winget install GitHub.cli                           # only if publishing releases
android sdk install                                 # SDK pieces, no manual download
```

In the general level table, "the platform skill's preflight check" is
`${CLAUDE_SKILL_DIR}/scripts/preflight.sh`, and "the toolchain reference" is
`windows-toolchain-and-emulators.md`. At L1–L2, confirm with the script rather than asking "did that
work?"; at L5, point at the reference and the script, and ask only whether their setup already
exists.

Two things worth saying at **every** level, because both cost real time:

- **The reboot after enabling Windows Hypervisor Platform is not optional.** Without it the emulator
  is not merely slow, it looks hung.
- **On Windows, `android emulator` does not work** — emulators are created manually there
  (`ecosystem.md` §1). This is a limitation of the tool, not something the user did wrong; say so,
  or an L1–L2 user will assume they broke it.

At L1–L2, prefer **Android CLI** (`ecosystem.md` §1) for everything it covers. Fewer moving parts
means fewer places for a novice-facing setup to fail in a way neither of you can diagnose.

---

## 9 · The persona — Android fluency

The Android row of the persona table:

| Dimension | Read it from | Why it matters on its own |
|---|---|---|
| **Android fluency** | Do they know what an APK or an emulator is? | Independent of the above (§4). The usual gap |

"Vocabulary they've earned", on Android: when someone uses `minSdk` correctly after you explained it
once, that word is theirs now — append it to the `CLAUDE.md` block and stop explaining it.

The state-back sentence, on Android:

> Sounds like you're comfortable with the coding side and Android is the new part — so I'll skip the
> general programming background and flag the Android-specific things as they come up. Tell me if I
> over- or under-explain and I'll adjust.

The interrogation to avoid, on Android: "On a scale of 1–5, how would you rate your Gradle
knowledge?"

---

## 10 · ELI5 — Android examples

Worked examples in the general file's shape, using Android terms:

> **How old a phone it runs on (`minSdk`)** — "Every phone runs a version of Android, like a car
> model year. You're picking the oldest one you still want to support. Older means more people can
> use it, but a bit more work for me. I'd go with 'anything still in real use' — that's the floor
> this skill starts from — unless you have an older tablet you want this on."

> **Emulator** — "A pretend phone on your computer. I use it to try the app hundreds of times
> without touching your actual phone. It's very good, but not perfect — near the end we'll try the
> real thing too, because some problems only show up there."

(In the general **Release vs debug build** example, the "simulated device" is "the emulator" here.)

---

## 11 · Council — Android decisions

Android entries for the "when to convene one" table:

| Convene a council | Just decide |
|---|---|
| How far back to support old phones (`minSdk`), when they own an old device | Whether to use a version catalog (yes) |
| Distribution: sideload vs limited-distribution vs Play | |

---

## 12 · Explain, propose, act — Android additions

- **L4 wording:** "Installing Git and JDK 17 via winget — approve the prompts."
- **Destructive commands, on Android:** `pm clear`, deleting a build, resetting a device.
- **Elevation, on Android:** enabling Windows Hypervisor Platform is a Windows *feature*, not a
  package: it needs an elevated shell. Don't guess the feature name — discover it
  (`Get-WindowsOptionalFeature -Online` and look for the hypervisor entry).
- **Physical hardware, on Android:** plugging in a phone, enabling USB debugging, tapping "allow" on
  the device's own pairing dialog.
- **Registering as a developer:** `platform-currency.md` §6.

Installer examples that belong to the Android toolchain:

| Platform | Use | Examples from this skill |
|---|---|---|
| **Windows** | `winget` | `winget install EclipseAdoptium.Temurin.17.JDK` |
| **macOS** | `brew` | `brew install --cask temurin@17` |
| **Android SDK pieces** | `android sdk install`, or `sdkmanager` | Never a manual download when the CLI covers it (`ecosystem.md` §1) |
