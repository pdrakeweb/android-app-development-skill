# The Intake Interview — Android overlay

Android overlay for `app-development:intake-interview.md`. Read that first; this file adds only what is Android-specific.

**How it slots in.** Question numbers are the general file's numbers, so `Q4` means the same thing in
both. The general file leaves Q3, Q4 and Q8 as slots: ask them from here, at that point in the
sequence and in the same batches of 2–4. The other sections here add to the general question of the
same number (Q0, Q2, Q5, Q7, Q10) or to the dynamic follow-ups. Settle Q0 first, as the general file says:
infer it when you already know, ask it alone when you don't.

**These questions get rows in the interview record too** (`app-development:intake-interview.md`, "The
interview record"). Q3, Q4 and Q8 have their own rows; every follow-up row below that fires goes in
`Triggers`, with an `F` row for each. The check there covers both files' questions, and it must pass before
the spec is written.

**Contents**

- [0 · Question 0, in Android words](#0--question-0-in-android-words)
- [2 · What feel should it have? — Android readings](#2--what-feel-should-it-have--android-readings)
- [3 · Which form factors, and which is primary?](#3--which-form-factors-and-which-is-primary)
- [4 · How old a phone does this need to work on?](#4--how-old-a-phone-does-this-need-to-work-on)
- [5 · What visual style? — Android readings](#5--what-visual-style--android-readings)
- [7 · What data does it hold? — Android backup](#7--what-data-does-it-hold--android-backup)
- [8 · What device capabilities does it need?](#8--what-device-capabilities-does-it-need)
- [10 · Who gets the APK, and how?](#10--who-gets-the-apk-and-how)
- [Dynamic follow-ups — Android rows](#dynamic-follow-ups--android-rows)

---

## 0 · Question 0, in Android words

> Before we start — how much software or Android experience do you have? I'll match how much I
> explain to your answer and pick sensible defaults for anything you'd rather not decide. No wrong
> answer, and you can tell me to speed up or slow down at any point.

**Novice** (never written code) · **Beginner** (some scripts or tutorials) · **Intermediate**
(can program, new to Android) · **Advanced** (professional developer, other platforms) ·
**Professional app developer**.

At Intermediate/Advanced, a strong engineer new to Android knows what a build system is and does not
know what an AVD is — and will not ask, because asking feels like admitting ignorance in their own
field. The glossary is `user-calibration.md` §7.

---

## 2 · What feel should it have? — Android readings

| Option | Android reading |
|---|---|
| **Native app** | Standard Material 3 |
| **Background operator** | Foreground service |

---

## 3 · Which form factors, and which is primary?

Phone · tablet / large screen · Wear OS watch · Android Auto · TV · foldable.

Then, per factor: **is it a full app, a companion, or a glanceable surface?** A watch that is a
sensor source with a two-button UI is a completely different build from a watch that is the primary
interface. Ask up front — discovering a Wear module is needed halfway through is one of the failure
modes `bootstrapping.md` calls out by name.

If a watch is in scope, also ask now: **does it work standalone, or does it require the phone?** —
because "waiting for your settings from the phone" being correct-behaviour-not-a-bug has to be
decided before the first test run, not after.

---

## 4 · How old a phone does this need to work on?

**Ask it in those words. Never ask the user for `minSdk` or `targetSdk`** — those are outputs of
this question, not inputs to it, and asking for them is how an interview stalls.

Offer these, and say which you'd pick:

| Option | Means | Cost |
|---|---|---|
| **Just my own device(s)** | Whatever you actually carry | Cheapest. Modern APIs available, one device to test |
| **Anything from the last ~5 years** | Roughly Android 12 and up | The usual default. Little extra work |
| **Anything still in real use** | Roughly Android 9 and up | Some features need a fallback path; more testing |
| **A specific old device I own** | Named hardware sets the floor | Whatever that device runs decides it — ask which |

"You choose" is a legitimate answer: pick **anything from the last ~5 years**, say you picked it,
and record it as your decision. `platform-currency.md` §9 maps each answer to the actual number.

Then, separately: **which specific device(s) will you actually test on?** (*"a Wear OS 4
smartwatch"*, *"a 12-inch Android tablet"*, *"my current-generation Pixel"*). The named device
matters more than any number. Ask with it: **do you test on it by hand, or can it stay plugged into the build
machine with USB debugging on, and from what date?** Until then only an emulator is available, and everything it
can't prove (speed, the secure chip, video decoding, vendor behaviour) waits. The named device decides:

- **which Android versions must actually be tested**, not just declared supported;
- **the shipping ABI** — the chip type the app's native code is built for. If it ships to ARM
  hardware, say so in the spec in those words: an x86_64 emulator is then a convenience, not a
  verification target, and every test needs an arch tag (see `windows-toolchain-and-emulators.md`
  and `app-development:lifecycle.md` Phase 4);
- whether a real-hardware test pass is required before "done" can be claimed. It usually is.

> **The misconception worth heading off, because it is nearly universal.**
> This becomes two numbers, and they do *not* do the same job:
>
> - **`minSdk` — the oldest Android that can install the app.** This is the compatibility dial, and
>   it is the only one this question sets. Lower means more devices and more work.
> - **`targetSdk` — which Android's *behaviour rules* the app follows.** It is **not** a floor, and
>   raising it does **not** drop older devices. An app with `targetSdk 36` and `minSdk 28` still
>   installs and runs on a 2018 phone.
>
> So "target the newest Android" and "support older Androids" are **not opposites** — a normal app
> does both at once, and that is the expected configuration, not a compromise. `targetSdk` is also
> barely a choice: Play requires 36 for anything published (`platform-currency.md` §5). If a user
> says they want to "support older phones", they are talking about `minSdk`; confirm that reading
> back to them in plain words rather than assuming either way.

---

## 5 · What visual style? — Android readings

"Native platform design system" in the general style list means **Native Material 3** on Android.

---

## 7 · What data does it hold? — Android backup

Anything past "preferences only" also pulls in:

- **Is anything here eligible for Google's automatic cloud backup, and should it be?** Decide
  `allowBackup` / `dataExtractionRules` deliberately, per store. The default has silently synced
  device identifiers before.

The general file's backup/export/restore question, on Android, is answered in
`permissions-storage-cloud.md`. The Auto Backup mechanics are in `product-ux.md` §10.

---

## 8 · What device capabilities does it need?

Sensors (heart rate/body) · location · camera/mic · Bluetooth · LAN/network discovery ·
notifications · background execution · file access.

**Do not ask, per capability, what should happen when it is denied.** That is the right question at
the wrong altitude — it hands the user a design problem you can solve better from the answer to Q1.

Instead, **classify each capability yourself and confirm the split.** Reason from the app's stated
purpose: **ESSENTIAL** means the core purpose is impossible without it (a camera app without
`CAMERA`); **ENHANCING** means a feature degrades but the app stays genuinely useful. Enhancing is
the default and the burden of proof is on calling something essential
(`permissions-storage-cloud.md`).

Play it back in plain words, not jargon:

> I read **camera** as essential — without it there is no app — and **location** and
> **notifications** as enhancing: the app works, those two features don't. Correct?

Record the classification **and the reasoning** in the spec, not just the answer. A permission
called essential because it was convenient to code against is how an app becomes uninstallable in
practice for anyone who declines one prompt.

The classification then decides the rest, so you don't need to ask it: enhancing permissions get the
four-part degradation contract, essential ones get an explaining screen with a way forward, and every
request fires from the feature that needs it rather than at startup. All of that is
`permissions-storage-cloud.md`.

This is also the question that prevents the single most-repeated bug in the corpus: a permission
declared in the manifest and never requested at runtime, so the feature installs, launches, looks
healthy and never functions.

Network discovery (mDNS/NSD) and inbound UDP get one extra note at intake, not at debug time: they
**need a real-device test rig**, because the emulator does not support IGMP and so cannot see multicast traffic from hardware on the LAN. Outbound TCP and UDP from the emulator work normally — it is discovery specifically that breaks.

---

## 10 · Who gets the APK, and how?

Only you, sideloaded · a handful of named people · a GitHub releases beta · Play Store · undecided.

On top of what the general file says this answer decides (whether live credentials may be baked into
the build — the boundary is in `permissions-storage-cloud.md`), it also decides:

- **which distribution identity is needed.** Developer verification is rolling out (first countries
  2026-09-30, global through 2027). ADB sideloading to your own device is unaffected; a **limited
  distribution account** covers "a handful of named people" with no government ID, no fee, and up
  to 50 devices; Play means the `targetSdk` policy deadlines bind from day one. For "a handful of
  named people", **offer the limited distribution account as the default** rather than a GitHub
  releases page — it is the instrument built for that answer. See `platform-currency.md` §6.
- **signing**: whether a real keystore is needed now, and (if there's a watch or a companion) that
  both modules must use the *same* key or the pairing silently fails.
- **whether release/R8 builds are on the critical path from day one.** They are for anything going
  to a watch — a debug build has failed to install on real watch hardware in this corpus.

---

## Dynamic follow-ups — Android rows

Rows for the general file's trigger table:

| An answer of… | asks next |
|---|---|
| **Photos, video, audio or documents the person already has** | Which formats must play? What a phone can decode varies by model, and an emulator's decoders aren't a phone's. For one the phone can't: say which format it is and stop, or bundle a software decoder (a larger app, more battery, a licence to follow)? |
| **Files arrive from other apps** | From the share sheet, from tapping a file, or only from a picker inside the app? If the app can be locked: hold the file open until it is unlocked, or copy it into private storage first (`product-ux.md` §11)? A promise that nothing is stored unencrypted rules the plain copy out. Should the app offer to delete the original? It often can't: the sender lends access to read, not to delete |
| **It locks, or encrypts with a key kept in the phone** | Is fingerprint or face enough on its own, or an addition to a PIN? What happens on a phone without a separate secure chip: carry on with weaker protection and say so, or refuse? The key doesn't survive a move to a new phone, so what opens the data there? Are screenshots always blocked, or is there a setting (`product-ux.md` §9)? "Always" also blanks the test screenshots, so plan how tests see the screen |
| **A promise about the network** | No `INTERNET` permission at all, which Android then enforces, or the permission for named uses, which only your own checks enforce? Libraries can add the permission to the merged manifest and can carry connection code the app never calls. Does that unused code break the promise, or is it enough that nothing calls it? |
| **Backup or sync through a cloud folder** | Which app provides the folder, and is it on every phone? Does it work with Android's folder picker (Google Drive does: `device-sync.md` §6)? Check a claim that it doesn't on a phone, not in a forum post |
| **Installed outside Play, and updated later** | How does each person get version two: a shared Drive folder the app reads (`releasing.md` §5), public releases, or by hand? A private GitHub repository needs an account and access for everyone who installs. Who creates the signing key, and where is its second copy? **Every update must carry the same key.** Without it, everyone has to uninstall, which deletes the app's data. Settle this before the first build someone keeps |
| **Watch in scope** | Which Wear OS versions does the target watch *actually run* today? Tiles or complications? What shows when unpaired? Is the watch a sensor source or the primary UI? Battery expectations for continuous sensing? |
| **Background operator** | What wakes it (schedule, sensor, push, boot)? Foreground-service type? What must survive Doze and reboot? What's the user-visible evidence it's running — and what does it show when it has silently stopped? |
| **Kiosk** | Orientation locked? Screen kept on? What happens on an incoming call or a system dialog? Is there a way out of the kiosk, and who's allowed to take it? **If a tablet is in scope, do not plan on a manifest orientation lock** — at `targetSdk` 36 those restrictions are ignored on screens ≥600dp, so a portrait-locked design gets a landscape window anyway. A temporary opt-out property exists and stops working at `targetSdk` 37, so it buys migration time and is not a design (`platform-currency.md` §4). Decide the adaptive layout now, not after the first tablet screenshot |
| **Native code or a vendor SDK** | Which ABIs ship? 16 KB page support (required for native `.so`)? On Wear OS, both 32- and 64-bit are required by Play since 2026-09-15. An x86_64 emulator pass is not evidence for an `arm64` target |
| **Any runtime permission at all** | Which are essential and which enhancing, and does the user agree with the split? Which feature does each one fire from — and if the answer is "app startup", which feature was it supposed to be? What does each denial leave working? Has anyone checked the *permanently* denied state, where the system prompt never appears again? (`permissions-storage-cloud.md`) |
