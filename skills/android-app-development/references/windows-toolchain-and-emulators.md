# Windows Toolchain and Emulator Setup

How to go from a **fresh Windows machine with nothing installed** to phone, tablet, and Wear OS
emulators all booting and running an APK — without Android Studio. Every command here was actually
run, across the `vitals-watch`, `field-assistant`, and `panel-remote` projects; the gotchas are the
ones that cost real time, not theoretical ones.

Paths below use Git Bash (`/c/...`). In PowerShell the same paths are `C:\...`. Windows binaries
(`adb.exe`, `emulator.exe`, `aapt2.exe`, `gh.exe`) never understand an MSYS-style `/c/...` path —
see §6.

**Contents:** [§0 Android CLI first](#0--try-android-cli-first) · [§1 Install](#1--install-the-toolchain) ·
[§2 Project setup](#2--project-level-setup) · [§3 AVDs](#3--avds-for-phone-tablet-and-wear-os) ·
[§4 Boot/install/launch](#4--booting-installing-and-launching) · [§5 Verify](#5--verify-its-actually-running) ·
[§6 Windows path traps](#6--windows-specific-path-and-shell-gotchas) ·
[§7 Emulator networking limits](#7--emulator-networking-limitations-know-these-before-you-debug-the-wrong-thing) ·
[§8 Shutdown](#8--shutting-down), and
[idle emulators that use a full core](#an-idle-headless-emulator-that-uses-a-full-core) · [§9 Scope](#9--scope-of-this-document)

---

## 0a · Almost none of this is the user's job

**This document is written for you, not for whoever asked for the app.** Read that before pasting
any of it at them. Most of what follows is yours to run — and with `winget`, that now includes the
installs themselves:

```bash
winget install Git.Git
winget install EclipseAdoptium.Temurin.17.JDK
winget install GitHub.cli        # only if publishing releases
```

**Explain each one before you run it, then run it** — why it's needed, that you're using winget,
and that a permission prompt is coming (`user-calibration.md` §12). Do not hand someone a download
page for something a package manager installs.

**What genuinely needs the person:**

1. **Approving those permission prompts.**
2. **Enabling Windows Hypervisor Platform** — a Windows feature rather than a package, so it needs
   an elevated shell. Discover the feature name instead of guessing
   (`Get-WindowsOptionalFeature -Online`), then either run it elevated or walk them through *Turn
   Windows features on or off*.
3. **The reboot** after that.
4. **Plugging in a phone and enabling USB debugging**, only if testing on real hardware.

Everything else — SDK packages, licences, emulators, booting, building, installing, launching,
reading logs — is yours to run.

**How much to narrate depends on who you're talking to** (`user-calibration.md` §8 and §12): at
novice levels explain each install before running it and take the four human steps one at a time;
at professional level, point at this file and `${CLAUDE_SKILL_DIR}/scripts/preflight.sh` and ask what already exists.

Two things to say out loud at any level, because both cost real time and neither is the user's
fault:

- **The reboot after enabling Windows Hypervisor Platform is not optional.** Without it the emulator
  is not merely slow — it looks hung, and it looks like a broken install.
- **On Windows, `android emulator` does not work** (§0). That is a limitation of Google's tool, not
  something they did wrong. Say so, or a beginner will assume they broke it.

## 0 · Try Android CLI first

Most of §1 is automatable. Google's **Android CLI** installs the SDK component-by-component,
scaffolds projects, deploys, and manages AVDs — install it first (`ecosystem.md` §1), then:

```bash
android sdk install platforms/android-37 build-tools/36.0.0   # takes package arguments
android create
android run
```

**On Windows two limitations shape the whole approach: `android emulator` is disabled, and
downloading the CLI from PowerShell is not supported** — the install runs from `cmd.exe`
(`ecosystem.md` §1). So on Windows the split is:

| Job | Use |
|---|---|
| SDK install, scaffolding, deploy, docs, skills | **Android CLI** (§0) |
| **Creating and booting AVDs** | **The manual path below** (§3–§4) |

On macOS and Linux, `android emulator` covers the AVD half too and §3 becomes a fallback.

The manual path below is the supported route for the emulator half of the job on Windows, and the
§6–§7 gotchas apply no matter which tool created the AVD.

---

## 1 · Install the toolchain

Nothing here needs Android Studio, and on Windows most of it is `winget` rather than a download.
Announce each install before running it (`user-calibration.md` §12) — say what it buys, that you're
using winget, and that a permission prompt is coming.

### 1.1 JDK 17

Modern Android Gradle builds (AGP 8.x, `jvmToolchain(17)`) pin JDK 17. A newer JDK is **not** a
drop-in substitute — it fails at Gradle configuration time, often with an error that never names
the JDK as the cause.

```bash
java -version        # want 17.x
```

```powershell
winget install EclipseAdoptium.Temurin.17.JDK
```

Falls back to <https://adoptium.net/temurin/releases/?version=17> (Windows x64 `.msi`) only if
`winget` isn't on the machine — check with `winget --version` before promising it.

A 17.0.x build is what these instructions assume.

**Only Android Studio's JDK on the machine** (no `java` on `PATH`, bundled JBR newer than 17)?
Nothing needs installing if the build pins its output. Confirm once on a real JDK 17, in CI.

```bash
export JAVA_HOME="/c/Program Files/Android/Android Studio/jbr"
```

```kotlin
kotlin { compilerOptions { jvmTarget.set(JvmTarget.JVM_17); freeCompilerArgs.add("-Xjdk-release=17") } }
tasks.withType<JavaCompile>().configureEach { options.release.set(17) }
```

### 1.2 Git for Windows

Supplies Git Bash, which every command in this document assumes.

```powershell
winget install Git.Git
```

Fallback: <https://git-scm.com/download/win>.

### 1.3 Android SDK command-line tools

Download the Windows **command line tools only** package from
<https://developer.android.com/studio#command-line-tools-only>, then:

```bash
SDK=/c/Users/$USER/AppData/Local/Android/Sdk

# The nesting matters: cmdline-tools/latest/bin/sdkmanager.bat, not cmdline-tools/bin/.
mkdir -p "$SDK/cmdline-tools"
unzip commandlinetools-win-*.zip -d "$SDK/cmdline-tools"
mv "$SDK/cmdline-tools/cmdline-tools" "$SDK/cmdline-tools/latest"
```

If `sdkmanager` complains it can't find itself, this nesting is almost always why — it must sit at
`cmdline-tools/latest/bin/`.

### 1.4 Core SDK packages

```bash
SDKM="$SDK/cmdline-tools/latest/bin/sdkmanager.bat"

"$SDKM" --licenses          # accept all; the build refuses without this

yes | "$SDKM" \
  "platform-tools" \
  "emulator" \
  "platforms;android-36" \
  "build-tools;36.0.0"
```

`platform-tools` gives you `adb`; `build-tools` gives you `aapt2` (inspect APK badging/manifest)
and `apksigner` (verify signatures). Bump `android-36` / `36.0.0` to whatever `compileSdk` the
project actually declares — check `gradle/libs.versions.toml` first rather than assuming.

### 1.5 Hardware acceleration — use WHPX

```bash
"$SDK/emulator/emulator.exe" -accel-check
```

If it fails, enable **Windows Hypervisor Platform** in *Turn Windows features on or off*, then
reboot. Without it the emulator is not "a bit sluggish" — it is unusably slow, to the point of
looking hung.

**WHPX is the right answer, and the only one with a future.** Two dead ends to avoid:

- **HAXM is deprecated** (Intel discontinued it). From emulator **36.2.x.x** the emulator no longer
  uses it at all.
- **AEHD — the Android Emulator hypervisor driver — is sunset on 2026-12-31.** It still works until
  then. Do not install it on a new machine; you would be adopting something with a published expiry
  date. If an older setup guide tells you to install AEHD, that guide is stale.

### 1.6 GitHub CLI — only if you'll publish releases

```powershell
winget install GitHub.cli
```

Then `gh auth login`. Fallback: <https://cli.github.com/>.

### 1.7 Gradle — nothing to install

The wrapper is committed to every project in this corpus. Use `./gradlew`, never a system Gradle —
a mismatched system Gradle is a common source of "works on one machine" build failures.

**New repository, no wrapper, no Gradle installed:** download the distribution zip, check it
against the published `.sha256`, and run
`gradle wrapper --gradle-version X.Y.Z --gradle-distribution-sha256-sum <hash>` from it.

### Set once per shell

```bash
SDK=/c/Users/$USER/AppData/Local/Android/Sdk
ADB="$SDK/platform-tools/adb.exe"
SDKM="$SDK/cmdline-tools/latest/bin/sdkmanager.bat"
AVDM="$SDK/cmdline-tools/latest/bin/avdmanager.bat"
EMU="$SDK/emulator/emulator.exe"
```

A working baseline for comparison: adb 1.0.41, emulator 36.5.11.0,
JDK 17.0.19. **Gradle and AGP are not pinned here** — they belong to the project's version catalog,
and the current values live in `platform-currency.md` §1 (as of 2026-09-04: AGP 9.4.0 on Gradle
9.6.0). `${CLAUDE_SKILL_DIR}/scripts/preflight.sh` checks this machine against them.

---

## 2 · Project-level setup

### `local.properties`

Not committed (and must not be — it's machine-specific). Create it in the repo root:

```bash
echo "sdk.dir=C:/Users/$USER/AppData/Local/Android/Sdk" > local.properties
```

> **Forward slashes, always.** A Java `.properties` file treats `\` as an escape character, so a
> Windows path written with single backslashes decodes to nonsense and the build fails with
> `java.io.IOException: The filename, directory name, or volume label syntax is incorrect` —
> which names neither the file nor the SDK, and can eat half an hour before you think to check
> this specific file.

### Builds at low priority, once for the whole machine

On a machine that people or emulators share, add one line to `~/.gradle/gradle.properties`. That's the user's own file, not
the repository's: it covers every project, and a teammate's build machine isn't slowed by it.

```properties
org.gradle.priority=low
```

Back the file up first, append, and keep what's there: signing settings often live in it.

- **The build still uses every core.** Low priority only decides who waits when the machine is full.
- **On Windows, low is `BelowNormal`** (read from the daemon's process, Gradle 9.6.1 and 9.9.4). That is the priority
  `start-emulator.ps1` gives emulators, so the two share evenly. At normal priority, a full build took the emulators' few
  cores whole: Android called a healthy app "not responding", and two checks of a release failed.
- **It's the floor, not the whole answer.** It covers the builds of every project on the machine, whoever starts them. For a
  build that must give way to emulators, use the `Idle` recipe in §4, "Builds rank below emulators". Ten low-priority
  builds at once, beside a game, still made one emulator's app take 13-23 s to open.
- **It counts for daemons started from then on.** A build that asks for low priority starts a new daemon instead of using a
  normal one. The old ones, and a Kotlin daemon already running, keep their priority until they end. Don't stop daemons
  that belong to another session.
- **Check it:** run any build, then `Get-Process java | Select-Object Id, PriorityClass, StartTime`. The newest daemon says
  `BelowNormal`. For one build only: `./gradlew --priority low <task>`.
- Untested on macOS and Linux, where the setting exists too.

---

## 3 · AVDs for phone, tablet, and Wear OS

### General rules, true across every AVD you create

- **Prefer a Google Play / Google APIs image over bare AOSP**, unless you have a specific reason
  not to. Anything that touches Play Services (Wearable Data Layer, Play Store–gated APIs) fails
  silently — or fails loudly in a way that looks like your bug — on an AOSP image. Check
  `tag.id` in `~/.android/avd/<name>.avd/config.ini`: it must read `google_apis` or
  `google_apis_playstore`.
- **Match the image ABI to the host CPU.** `abi.type` must be `x86_64` on an Intel/AMD machine.
  An `arm64-v8a` image on an x86_64 host is software-emulated and effectively unusable — this is
  a different problem from ARM *app* translation (next point).
- **If the APK ships only `arm64-v8a` native libraries** (common for anything wrapping a
  vendor SDK or loading native code from a `static {}` block), you need a system image with ARM
  translation built in — the `google_apis_playstore` x86_64 images at **API 35/36** have this.
  Older or non-Playstore images will crash the app at launch with no useful log line the first
  time you hit a native call. **Always confirm the app actually launches on a new AVD before
  trusting any other result from it.**
- `avdmanager create avd` sometimes omits CPU keys a working AVD created through Android Studio's
  Device Manager has. If a manually-created x86_64 AVD behaves oddly (won't boot, or boots but
  is unusably slow), append these to its `config.ini`:
  ```bash
  printf 'hw.cpu.arch=x86_64\nhw.cpu.ncore=4\n' >> ~/.android/avd/<name>.avd/config.ini
  ```

### An emulator with an account signed in is a prepared fixture

Signing a Google account into an emulator is a long manual flow, and typing the person's
credentials is theirs to do, not the agent's. It is done **once**.

- An AVD keeps its user data, accounts included, unless it is wiped (`-wipe-data`) or started
  `-read-only`. `-no-snapshot` only forces a cold boot. `pm clear <package>` does not remove the
  device's account.
- A second signed-in emulator needs no second login: shut both down, copy the signed-in `.avd`
  folder over the other, delete `*.lock`, `hardware-qemu.ini`, `snapshots/` and
  `emu-launch-params.txt` in the copy, and fix `AvdId` and `avd.ini.displayname` in its
  `config.ini`. The two share one `android_id`; that was harmless for sync tests.
- Use a dedicated test account. Signing in pulls that account's mail and contacts into the
  emulator.
- Record in `EMULATOR.md` which AVDs carry which account, and never wipe them.
- The first sign-in screen ("Sign in with ease") has no text field; the way on is SKIP, on the
  bottom row (see "An emulator a person must use" in §4).

### No `avdmanager` on the machine

Android Studio's SDK may have no `cmdline-tools`. An AVD can be made by hand: a folder
`~/.android/avd/<name>.avd/` holding a copy of an existing AVD's `config.ini` with `AvdId` and
`avd.ini.displayname` changed, and `<name>.ini` beside it with `path`, `path.rel` and `target`.
The emulator creates the disk images on first boot. Name AVDs after the project.

### 3.1 Phone

```bash
yes | "$SDKM" "system-images;android-36;google_apis_playstore;x86_64"

echo no | "$AVDM" create avd \
  -n Pixel10Test \
  -k "system-images;android-36;google_apis_playstore;x86_64" \
  -d pixel_9_pro
```

`pixel_9_pro` (1280×2856 @ density 480) is dimensionally identical to a Pixel 10 Pro, so it's the
standard phone stand-in with no skin or density tuning needed.

**Stress-testing display-size settings** (a user raising the OS "display size" slider effectively
raises density and shrinks available dp) without creating more AVDs:

```bash
"$ADB" -s <avd-serial> shell wm density 540    # then 600 to go further; `wm density reset` to restore
```

Restart the activity after changing density so the layout re-inflates.

### 3.2 Tablet

```bash
yes | "$SDKM" "system-images;android-36-ext19;google_apis_playstore;x86_64"

echo no | "$AVDM" create avd \
  -n MyAppTab \
  -k "system-images;android-36-ext19;google_apis_playstore;x86_64" \
  -d pixel_tablet
```

`pixel_tablet` (2560×1600 @ density 320) is the standard large-screen stand-in — use it to exercise
`isScreenLarge()` / `WindowSizeClass`-driven layout branches, tablet-specific navigation, and
multi-pane UI.

### 3.3 Wear OS watch, at each API level that matters

Test at every Wear OS version the target watch actually runs, not just the newest — watch hardware
gets OS updates slowly and users are commonly a version or two behind `targetSdk`.

```bash
yes | "$SDKM" \
  "system-images;android-33;android-wear;x86_64" \
  "system-images;android-34;android-wear;x86_64" \
  "system-images;android-36;android-wear-signed;x86_64"

echo no | "$AVDM" create avd -n Wear33 -d wearos_small_round \
  -k "system-images;android-33;android-wear;x86_64"
echo no | "$AVDM" create avd -n Wear34 -d wearos_small_round \
  -k "system-images;android-34;android-wear;x86_64"
echo no | "$AVDM" create avd -n Wear36 -d wearos_small_round \
  -k "system-images;android-36;android-wear-signed;x86_64"
```

> **The package name changes across releases: don't assume it.** It's `android-wear` at API 33
> and 34, but **`android-wear-signed`** at API 36. Run
> `"$SDKM" --list | grep android-wear` to find the current name rather than copying an old one
> forward.

`wearos_small_round` is 384×384 — smaller than most current round watches (commonly 432×432 or
480×480), which makes it a *harsher* layout test than the hardware. That's the right direction:
it catches content the bezel would clip on a real device before you ever see it on one. Each image
is roughly 1–1.5 GB.

---

## 4 · Booting, installing, and launching

**If `phone list` works on this PC, borrow a phone** (`phone-fleet.md`) and skip the starting and stopping below. The manager
counts an emulator started beside it, but cannot lend it or clean it up.

### Boot

**Rule (Windows): every emulator start goes through `start-emulator.ps1`,** with a window or without.
Never run a bare `emulator -avd`.

```bash
EMUS="${CLAUDE_SKILL_DIR}/scripts"
powershell -NoProfile -ExecutionPolicy Bypass -File "$EMUS/start-emulator.ps1" -Avd Pixel10Test -Port 5554 -Headless -Extra "-no-audio"
```

Leave out `-Headless` when a person needs to see it. A cold boot can take longer than a tool call's
time limit: run it in the background. It exits 0 only when Android is up.

**Why:** tests can wait; people using the machine shouldn't. Five emulators started bare, at normal
priority on every core, took a large share of a shared workstation all day. Most had been left behind
days earlier, by sessions that were gone.

| It does | Why |
|---|---|
| Counts the emulators already running, and says when there is no room for more | Emulators squeezed onto the same few cores starve each other, and the tests fail for no fault of the app |
| Puts `emulator.exe` **and** its `qemu-system-*` child on their cores at `BelowNormal`, reads both back, and stops the emulator if that didn't take | The child does the work, and appears a moment after the launcher. A pin nobody checks fails silently |
| Records who started it, in `~/.android/emulator-owners/` | A later session can tell "in use" from "left behind" |
| Stops emulators left behind before starting another, and reports the rest | See §8 |
| Leaves a small watcher running beside it | It stops the emulator if its session is archived or Android inside it dies |
| Starts the adb daemon first, at normal priority | An emulator launched while adb is down never registers, which looks like a hang. The daemon is shared, so it must not inherit the low priority |

**Which cores,** first match wins:

1. `-Cpus 4-7`, then the `ANDROID_EMULATOR_CPUS` variable.
2. The machine's own profile, if the `home-lab-workstation` skill is installed: a line such as
   `- Emulators: CPUs <first>-<last>`. Without one, a line that names an allowed pool, such as `- Allowed pool for background
   work: CPUs 16-23`, is used the same way: a fixed range, not sized. **For sizing, have neither line.** If the range
   can't be used, the script warns and goes on to 3. `fenced-load.conf` is another file: its `POOL` is for deliberate load and
   isn't used, and its `RESERVED` CPUs are left alone too. If `RESERVED` can't be read, the script warns and starts anyway.
3. Otherwise sized when it starts, from need and supply:
   - **Need:** the emulators this job runs at once (`-Emulators 2`; say it on the first start) plus those
     already running, any project's, times 4 logical CPUs. **Why 4:** one measured while busy used about
     3, and the usual AVD has 4 virtual CPUs, so it can peak there. Leave test AVDs at 4: one with more
     still counts as 4.
   - **Supply:** the lowest-numbered third of the CPUs always stays with people's apps: at least 4, but
     never more than half of the machine. Emulators get whole cores from the top down, as many as needed.

| Logical CPUs | Left to people | One emulator | Two | Room for | One more when full | Two more when full, `-BothAtOnce` |
|---|---|---|---|---|---|---|
| 4 | 0-1 | 2-3, slowly | `-BothAtOnce`: 0-3 | none at full speed | 2-3 | 0-3 |
| 8 | 0-3 | 4-7 | `-BothAtOnce`: 0-7 | 1 | 4-7 | 0-7 |
| 12 | 0-3 | 8-11 | 4-11 | 2 | 4-11 | 0-11 |
| 16 | 0-5 | 12-15 | 8-15 | 2 | 6-15 | 0-15 |
| 24 | 0-7 | 20-23 | 16-23 | 4 | 8-23 | 0-23 |
| 32 | 0-11 | 28-31 | 24-31 | 5 | 12-31 | 4-31 |
| 64 | 0-21 | 60-63 | 56-63 | 10 | 22-63 | 16-63 |

These are for two CPUs per core. Without SMT, a range can differ by one CPU. Above 64 CPUs, Windows splits the machine into
groups and only the first is used.

**When it doesn't fit:**

| This job runs | What happens |
|---|---|
| One emulator | It always starts, however many are running. It shares the emulators' cores, and says that it will be slow and why |
| Two | Nothing starts (exit 5). Run them one after the other. **If the test needs both, add `-BothAtOnce`** |
| Three or more | Nothing starts (exit 5). Run fewer at once and the rest in turn |

- **`-BothAtOnce` is for a test of two devices talking to each other,** never for convenience. It takes only
  as many of people's CPUs as are missing, highest-numbered first, and prints which. The emulators stay at
  low priority, so people's apps still come first.
- **Say `-Emulators 2`, and `-BothAtOnce` if needed, on the first start.** Once that is accepted, the second
  isn't refused, even if someone else's emulator started in between.
- **A range you chose is used whole.** `-BothAtOnce` may go beyond a profile's range, but never beyond
  `-Cpus` or the variable: there the emulators share, and the script says that it's tight.
- **Emulators already running are counted, never moved:** they belong to their owners.
- **Run two at once only when the test is about two devices talking to each other.** Two Android versions
  can be tested one after the other.

Copy `start-emulator.ps1`, `stop-emulator.ps1`, `emulator-lib.ps1` and `fit-emulator-windows.ps1` into
each project's `tools/`, and make them the start and stop commands in its `EMULATOR.md`, so a session
without this skill gets them too.

**On macOS and Linux** there is no helper yet, and these are untested here. Start the adb daemon, then
launch detached with `nohup nice -n 10 "$EMU" ... &` (Linux: add `taskset -c <cpus>`), check the child
with `ps -o pid,ni,args`, and stop it in a `trap`.

Without `-port`, ports are assigned in even pairs from 5554 upward in **boot order, not per-AVD**. The
launcher always pins one, from 5554 to 5584. Before doing anything destructive to a specific instance,
confirm which AVD it actually is:

```bash
"$ADB" -s emulator-5554 emu avd name
```

**Two emulators given the same port both keep running.** The second has no port at all: adb never lists
it, and its serial reaches the first one. Two sessions did this to each other by accident. The scripts
check which process owns the port before they trust a serial.

**Use `-Headless` for scripted runs.** `adb`, `uiautomator dump`, `screencap` and logcat need no
window. On a machine with a locked desktop, a windowed emulator crashed and then hung in graphics
start-up three times; the same AVD booted at once with `-no-window` (cause inferred, fix
observed). An emulator a person must use does need a window, placed and sized for them.

**If the machine seems too small, measure who uses the CPU before suggesting hardware.** Look for emulators
left behind (§8) and builds at the emulators' priority first. If people also use the machine, a separate
build machine beats more cores.

**If an emulator does not appear, look before blaming load:** free memory, cores, and the tail of
the emulator's own output. Three ran together without trouble on a machine first assumed full.

### Builds rank below emulators

Lowest first: builds, then emulators (`BelowNormal`), then people's apps. A build may use every core, but
gives way. **`org.gradle.priority=low` isn't enough on Windows:** it makes the daemon `BelowNormal`, the same
as an emulator, so they tie. For a build that runs beside emulators, use `Idle` and a daemon of its own:

```powershell
$me = Get-Process -Id $PID; $was = $me.PriorityClass
try {
    $me.PriorityClass = 'Idle'
    & .\gradlew.bat '-Dorg.gradle.priority=normal' "-Dorg.gradle.daemon.registry.base=$HOME\.gradle\daemon-idle" assembleRelease
} finally { $me.PriorityClass = $was }
exit $LASTEXITCODE
```

Measured on Windows 11 with Gradle 9.6.1, by reading the daemon and a process it started:

| Started from | `org.gradle.priority` | The daemon and its children |
|---|---|---|
| `Normal` shell | `low` | `BelowNormal` |
| `Idle` shell | `low` | **`BelowNormal`:** the setting raises it |
| `Idle` shell | `normal` | `Idle`: it inherits |
| `Idle` shell, a `Normal` daemon already warm | `normal` | **`Normal`:** a daemon keeps the priority it started with |

- **Hence the separate registry.** It keeps this build off a warm daemon with a higher priority, and other
  builds off the `Idle` one. It costs one more daemon's memory. Stop it with the same `-D` and `--stop`.
- **Quote the `-D` arguments** in Windows PowerShell, which otherwise splits them at the dot.
- **Don't use `start /low /b /wait`:** it returned 0 for a failed build.
- **Start adb first** (`adb start-server`). A daemon that the build starts would be `Idle` too, and every
  session shares it.
- **The Kotlin daemon is shared the same way.** One was seen at `Normal` while the Gradle daemons were
  `BelowNormal`. `-Pkotlin.compiler.execution.strategy=in-process` should keep compiling inside the
  `Idle` daemon. That is from Kotlin's documentation, not measured here.
- **Not measured:** how much an `Idle` build slows down on a busy machine.

### Wait for boot — on the property, never on a guessed sleep

A device (especially a watch) can sit in `adb devices` as `offline` for a long stretch before it's
actually usable, so waiting for it to merely *appear* isn't enough:

```bash
until [ "$("$ADB" -s emulator-5558 shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ]; do
  sleep 5
done
"$ADB" devices -l
```

First boot of a cold AVD is a few minutes; later boots resume from a snapshot in seconds.

### Multiple devices need `-s`

```bash
PHONE="-s emulator-5554"                          # Pixel10Test, booted with -port 5554 above
WATCH="-s emulator-5558"                          # Wear34
"$ADB" $PHONE shell getprop ro.build.version.sdk  # confirm which API you're actually talking to
```

Every `adb` command without `-s` fails with *"more than one device/emulator"* the moment a second
one is running. Name the two separately rather than reusing one variable — installing the phone
build onto the watch reports `Success` and then fails in ways that look like app bugs.

### Emulator windows: always on screen

Started bare on Windows, an emulator's window opens off the right edge of the desktop, every time.
`start-emulator.ps1` places it, and exits 1 if it is not fully on screen. People look at the screen
while work runs, and cannot reach a window that is off it.

| Need | Do |
|---|---|
| Start one | `start-emulator.ps1 -Avd <name> -Port <port>` |
| Check all | `fit-emulator-windows.ps1 -Check` (exit 1 if any is off screen) |
| Move yours | `fit-emulator-windows.ps1 -Port <port>` |
| Tidy all, side by side | `fit-emulator-windows.ps1` (also moves other sessions' windows) |

What does **not** work: `window.x` / `window.y` in `emulator-user.ini` (ignored), and any
`emulator.exe` option (there is none for position).

**Why it came back once:** this was first written as a step to run after boot, only when a person
had to use the emulator. The next project's own start command skipped it, and the same windows
opened at the same x=1374 twelve days later. A placement step separate from the launch gets
forgotten; keep it inside the launch. `android-guardrails.js` flags a bare launch.

Two emulators started from a shell opened at x=1374, y=-120 on a 1707x960 display: off the right
edge and above the top. The saved position in `emulator-user.ini` was not honoured. Moved on
screen, each was 949 pixels tall where 912 were usable, so the bottom row of the phone screen sat
behind the taskbar. Google's sign-in page has its only buttons on that row; the person saw a page
with "no input" and believed it was stuck.

- Decide before launching: a person needs a window; switching from `-no-window` means a restart.
- Say where the windows are. The scripts use the monitor's **working area** (screen minus taskbar)
  and keep the aspect ratio. Over remote desktop the usable area can be smaller than the display (inferred).
- **When a person says a screen has no buttons or is stuck, look before advising:** a screenshot
  and a `uiautomator dump`. The dump listed SKIP and NEXT with bounds outside the visible area.
- While the person does a manual step, check the device directly (accounts present, focused
  activity, screen text) instead of asking them to describe it.

### Emulators that are not yours

Another session, or the person, may start emulators mid-run; every `adb` call without a serial
then fails with *"more than one device/emulator"*.

- Start yours on an explicit port (`-port 5560`) and `export ANDROID_SERIAL=emulator-5560` before
  any `adb` call or Gradle `connected*` task. Say so in the script header.
- Stop only yours (§8). Never install on, restart or stop another.
- Before using any attached device, establish whose it is. A headless `emulator-5554` that the
  session had not started was most likely Android Studio's embedded emulator. Make dedicated AVDs
  instead of borrowing it.
- Starting an AVD a second time with `-read-only` fails with "Another emulator instance is
  running" if the first instance runs without that flag.
- At the end, stop only what you started, and tell the person if anything else changed. One
  session's own shutdown was followed by the disappearance of an emulator it had not started,
  cause unknown; that was reported rather than left unsaid.

### Install and launch

```bash
"$ADB" $PHONE install -r path/to/app-debug.apk
"$ADB" $PHONE shell am start -n com.example.app/com.example.app.MainActivity
```

> **The component name is not always what you'd guess.** `applicationId` and the Kotlin package
> the activity actually lives in can differ (a multi-module app is a common case: `applicationId`
> is the root ID, but `MainActivity` lives in a `.app` or `.wear` sub-package). The obvious
> `com.example.app/.MainActivity` fails with `Error type 3 … Activity class does not exist`
> **after** install already reported `Success` — which reads exactly like a launch crash when the
> app never started at all. If unsure, use the shape-independent launcher-intent form instead:
> ```bash
> "$ADB" $PHONE shell monkey -p com.example.app -c android.intent.category.LAUNCHER 1
> ```

Grant a runtime permission directly instead of hunting for the system dialog in a script:

```bash
"$ADB" $PHONE shell pm grant com.example.app android.permission.POST_NOTIFICATIONS
```

Do **not** dismiss a permission dialog with `input keyevent 4` (back) if you do need to interact
with it — back can exit the whole app to the launcher instead of just the dialog.

---

## 5 · Verify it's actually running

`Success` from `install` says nothing about whether the app runs.

```bash
"$ADB" $PHONE shell ps -A | grep example                                   # alive?
"$ADB" $PHONE shell dumpsys activity activities | grep topResumedActivity  # foreground?
"$ADB" $PHONE logcat -d -b crash | tail -30                                # empty is the pass
"$ADB" $PHONE exec-out screencap -p > screen.png                           # what it looks like
```

Watch-specific false alarms:
- **First boot lands on the Wear setup wizard** ("Hello"), and a screenshot taken right after
  `am start` may show that instead of your app. Check `topResumedActivity` before concluding
  anything — the app can already be the resumed activity, underneath the wizard.
- **"Waiting for your settings from the phone"** (or equivalent) is the *correct* state on an
  unpaired watch emulator if the app depends on a paired phone for config. Pairing is a separate
  manual step through the Wear companion app flow, not something a script can trigger.

---

## 6 · Windows-specific path and shell gotchas

- **Windows binaries can't read Git Bash (MSYS) paths.** `adb.exe`, `gh.exe`, `aapt2.exe` are
  native Windows executables — an MSYS-style `/c/Users/...` path means nothing to them.
  ```bash
  "$ADB" install /c/Users/me/out.apk     # fails: "No such file or directory"
  "$ADB" install "C:/Users/me/out.apk"   # works
  ```
  Always hand these tools a `C:/...`-style path (quoted, so any space survives).

- **Git Bash rewrites device-side paths that look like Unix absolute paths.** A command like
  `adb shell uiautomator dump /sdcard/ui.xml` gets its `/sdcard/...` argument silently rewritten to
  a Windows path before it ever reaches the emulator, and the failure doesn't look path-related.
  Prefix the command with `MSYS_NO_PATHCONV=1`, or quote the entire remote command as one argument
  passed to `adb shell`.
  **Set it on the one command, never `export` it.** Exported, it also stops the conversions that
  are needed: `node "$HERE/fake-server.js"` got a `/c/...` path it could not open, the test
  servers never started, and 9 of 11 steps failed against good code.

- **`adb shell run-as cat <file>` corrupts binary files** through CRLF translation on the way back
  to a Windows shell. Use `adb exec-out` instead for anything binary (a database file, an image).

- **A release build is not debuggable.** `adb shell run-as` and pulling app data don't work against
  a release APK at all. Verify a release build through the UI/logcat, and switch to a debug build
  when you need to inspect on-device files directly.

- **Apostrophes break heredocs and `node -e` bodies in Git Bash.** Write scripts, commit messages
  and pull-request bodies to a file: `node script.js`, `git commit -F`, `gh pr create --body-file`.

- **`python` on stock Windows is the Microsoft Store stub.** `node` is more often really there;
  check with `--version` before writing a helper.

- **`/tmp` in Git Bash is not a path a native program can open.** Use `$TEMP` or the project.

- **Quote Gradle `-P` properties in PowerShell:** `.\gradlew assembleRelease '-Pname.sub=1'`.
  Unquoted, PowerShell splits the argument at the dot, and Gradle reports
  `Task '.sub=1' not found`.

---

## 7 · Emulator networking limitations (know these before you debug the wrong thing)

The standard Android emulator's networking is **SLIRP NAT**, and it has two limits that show up as
mysterious app bugs if you don't know them going in:

- **No inbound UDP without an existing outbound mapping.** Anything that depends on a server
  *pushing* UDP packets at the emulator unprompted (raw RTP media, some device-discovery replies)
  will see the guest receive nothing, ever — not intermittently, categorically. This is a property
  of the emulator's NAT, not a bug in whatever app or server you're testing. The fix is a real
  device on real Wi-Fi (no NAT in the way), or a bridged-network Android VM (e.g. Genymotion) —
  never "keep debugging the standard AVD," which cannot succeed no matter what changes.
- **No multicast, so no mDNS/NSD discovery either.** The standard AVD's NAT doesn't bridge
  multicast traffic, so `_something._tcp`/`_something._udp` service discovery (Network Service
  Discovery, Bonjour/mDNS-style protocols) never reaches the guest and never leaves it. If a
  feature is supposed to auto-discover something on the LAN, test it on a real device on the same
  network, or inject the target address manually as a fallback path for emulator testing.

On the **host** side, on Windows specifically:
- **The Wi-Fi network profile must be Private, not Public**, for mDNS/multicast traffic to work at
  all — Windows blocks it outright on a Public profile, and the symptom looks exactly like an app
  discovery bug.
- **Windows Firewall needs explicit inbound allow rules** for whatever ports/protocols a local
  test server uses (a companion emulator, a mock server, a real accessory on the LAN) — allow the
  actual process (Python interpreter, your server binary) through, not just the port.
- **Port 8554 is generally unusable for a local server you want an AVD to reach**, because the
  Android Emulator's own QEMU process binds `127.0.0.1:8554` for its internal gRPC console
  service and pre-empts that exact port on the emulator's own host-loopback NAT — a client on the
  guest gets an instant EOF that looks like the server never even started. Pick a different port
  for anything you stand up locally for the emulator to talk to.

Reach a host-side server from inside the emulator one of two ways. **They are not interchangeable.**

| Route | Address in the app | Android treats it as |
|---|---|---|
| Host alias | `http://10.0.2.2:<port>/` | A **local-network** address |
| `adb reverse tcp:<port> tcp:<port>` | `http://127.0.0.1:<port>/` | Loopback |

At `targetSdk` 37 on API 37, the alias needs `ACCESS_LOCAL_NETWORK` (`target-sdk-gotchas.md`).
Without it a connection gets **no reply and no error**, only a timeout.

- Standing in for a LAN server: use the alias and `adb shell pm grant <pkg>
  android.permission.ACCESS_LOCAL_NETWORK`; `pm revoke` tests the denied path.
- Standing in for a public server: use `adb reverse`. It stays reachable when the permission is
  denied, as a cloud endpoint would.
- The system `DownloadManager` cannot use the alias at all (`permissions-storage-cloud.md`).

### What the emulator can prove for on-device AI

| | On the stock emulator |
|---|---|
| Gemini Nano | **No.** Reports unavailable; needs a supported phone |
| Downloaded model on LiteRT-LM | **Yes**, on CPU: the runtime ships `x86_64`. A 347 MB model loaded in 3 s |
| GPU back ends, arm64 code, memory limits | **No.** Needs the phone |
| "Wi-Fi only" download rules | Pass untested: the default network is unmetered |
| Offline | **Yes.** `adb shell cmd connectivity airplane-mode enable`; `adb` keeps working |

---

## 8 · Shutting down

**Stop every emulator you started, when the work that needed it ends.** Don't leave one for next time:
it keeps using the CPU, and the next boot resumes from its snapshot anyway.

| When | Do |
|---|---|
| A script used one | `stop-emulator.ps1 -Port <port>` in its `finally` (bash: `trap ... EXIT`) |
| Before you report the work finished, or a session is archived | `stop-emulator.ps1 -Mine` |
| Something looks wrong, or the machine is slow | `stop-emulator.ps1 -List`: health, owner, priority and cores of each |
| Some were left behind | `stop-emulator.ps1 -Sweep` (`start-emulator.ps1` does this first, every time) |

**`adb devices` is not a health check.** Two abandoned emulators said `device` while Android inside them
was dead, one using most of a core. `sys.boot_completed` stays `1` too. An emulator is broken, and gets
stopped, when:

- it hasn't booted in time;
- adb says `offline` or `unauthorized`, or doesn't list it;
- adb says `device`, but `adb shell service check activity` answers `not found`.

**Left behind or only paused?**

| Its owner | The scripts |
|---|---|
| Is running, or was active in the last hour | Leave it alone |
| Was archived or deleted | Stop it |
| Isn't running, and has been idle for over an hour | Stop it if headless. With a window, report it: a person may be using it |
| Is unknown | Report it. **Ask the person,** then `-Port <port> -EvenIfNotMine` |

- **A session whose process has ended may still be open.** The desktop app ends idle sessions' processes
  to free memory, one after under three minutes, and starts them again later.
- **Don't rely on a hook to clean up on archive.** None is documented to fire then, and a paused session
  has no process to run one. That's why each emulator has its own watcher. It checks every 5 minutes,
  and needs to see a broken emulator twice before stopping it.
- **Why an emulator disappeared** is in `~/.android/emulator-owners/log.txt`.

**Never `adb kill-server`, and never kill `qemu` or `emulator` by name.** Other sessions and people have
emulators too. The scripts use `adb -s <serial> emu kill`, which worked even on an `unauthorized` one,
then end only the processes whose start time and command line match.

### An idle headless emulator that uses a full core

**Symptom (Windows):** Android inside is 98-100% idle, but each `-no-window` emulator uses 1.0 to 1.4 cores, even
while paused. **Cause:** a bug in the emulator, set off when another headless emulator quits cleanly.

**`stop-emulator.ps1` clears it after every emulator it stops,** so the fix below is for emulators that were stopped
some other way. If the reset fails, the stop still counts, and the script says so. A project with an older copy of the
scripts in its `tools/` needs the new `emulator-lib.ps1`.

**Check.** It changes nothing. Run it in PowerShell, as the same user and in the same Windows login session:

```powershell
$e = [Threading.EventWaitHandle]::OpenExisting('winsys-qt::sWakeEvent'); $e.WaitOne(0); $e.Dispose()
```

`True`: every headless emulator in the session is spinning. `False`: none is. An error: none is open.

**Fix.** No restart and no administrator rights:

```powershell
$e = [Threading.EventWaitHandle]::OpenExisting('winsys-qt::sWakeEvent'); $e.Reset(); $e.Dispose()
```

- **It reaches every headless emulator in that login session,** other projects' included. It only stops the spin: two
  that had been up for over 30 hours kept running and answering adb.
- **It comes back at the next clean quit that doesn't go through the script,** a bare `adb emu kill` for example. Run
  the fix after it, or on every poll of something already running (below).
- **Reset only after the quitting process has gone.** A reset within microseconds of another emulator's quit could
  leave that one stuck on exit (inferred, never seen).
- **Closing every headless emulator in the session also clears it** (from the report below).

**From a script that already polls,** such as a release watcher (`parallel-development.md` §6):

```powershell
function Clear-EmulatorQuitSignal([string]$name = 'winsys-qt::sWakeEvent') {
    $e = $null
    if (-not [Threading.EventWaitHandle]::TryOpenExisting($name, [ref]$e)) { return }   # no headless emulator is open
    try {
        if (-not $e.WaitOne(0)) { return }
        Start-Sleep 2            # let the emulator that is quitting see it first
        $null = $e.Reset()
        'EMULATOR: cleared the shared quit signal.'   # send this to the script's log
    } finally { $e.Dispose() }
}
```

- **Call it in its own `try`/`catch`,** and log an error, so a failure can't stop the poll.
- **Run it in the emulators' login session.** A Windows service, or a task set to run whether or not the user is
  logged on, is in another session and can't see the event.

**Why it happens:**

- The headless window loop only waits for "quit", on a Windows event with a fixed name and manual reset. All headless
  emulators in a login session therefore share one event.
- A clean quit signals it, and the emulator never resets it. The others then spin, and so does any started while one is still open.
- Read in source, in `winsys-headless.cpp` of `platform/external/qemu`: the same code is in the 33, 34, 35.1, 35.6 and
  36.1 release branches and in `emu-main-dev` (December 2026). Updating probably doesn't help (inferred).
- Also from source: force-killed emulators don't set it off, and windowed ones neither cause it nor suffer from it.
- Found independently, with the same cause: <https://github.com/ModAVD/ModAVD/issues/296> (in Chinese).

**Measured** on emulator 37.2.13 with WHPX. One emulator was given a private event and nothing else changed:

| State | Cores |
|---|---|
| Shared event, signalled | 1.18-1.23 |
| Private event, not signalled | 0.20-0.21 |
| Private event, signalled | 1.42 |
| Private event, reset | 0.18 |
| Reset, screen off | 0.06 |

With two emulators on one private event, B used 0.10 cores, 1.05 after A quit cleanly, and 0.12 after a reset.

On the real shared event, a reset took two emulators that had been up for more than 31 and 34 hours from 1.35 and 1.33
cores to 0.35 and 0.39 (20-second samples). The event was still clear 20 seconds later.

With the script: stopping a third emulator signalled the shared event, the script cleared it 2.7 seconds later, and the
other two used the same as before (0.39 and 0.43 cores, then 0.43 and 0.42).

With a release watcher clearing it on every poll: over seven releases, each ending its test emulator with a bare
`adb emu kill`, it cleared the event seven times. Two long-running emulators stayed at about 0.4-0.5 cores each,
down from about 1.35.

**Common advice that didn't fix it (measured).** The spinning thread stayed at 0.91-1.00 cores throughout:

| Change | Total cores, idle |
|---|---|
| None | 1.20-1.22 |
| Audio off | 1.20-1.25 |
| Hardware GPU on | 1.15-1.21 |
| Audio, sensors, GPS and camera off | 1.05-1.20 |
| All of those off, GPU on | 1.02-1.10 |
| Audio, sensors, GPS and camera off (second round's baseline) | 1.05-1.11 |
| The same, and Wi-Fi off | 1.05-1.07 |
| The same, and Bluetooth and UWB off | 1.05-1.06 |
| The same, and `-cores 1` (not confirmed inside the guest) | 1.04-1.07 |
| The same, and Wi-Fi, Bluetooth and UWB off | 1.06-1.17 |

Turning off what a test doesn't need is still reasonable. It just isn't a fix for this.

#### Pausing an emulator you still need

**Default: reset the event and leave it running.** Once the spin is fixed, pausing saves only another 0.1-0.2 cores,
and it leaves the guest's clock wrong. Without the fix it saves almost nothing (0.96-1.01 cores while paused).

Measured with the spin fixed: one emulator on 8 logical CPUs at Idle priority, API 36 `google_apis` x86_64, 4 virtual
cores, 2 GB of guest RAM.

| Option | Cores | Memory held | Back in use | What breaks |
|---|---|---|---|---|
| Leave it running | 0.1-0.25 (0.06 with the screen off) | About 3.5 GB | At once | Nothing |
| `adb emu avd pause`, then `resume` | 0.01-0.02 | The same | adb 0.1 s, app 0.2-0.4 s | The guest clock stays behind by the paused time |
| Snapshot, quit, start from it | 0 | None; 2.5 GB on disk | Save 2 s, quit 1-2 s, then adb 5.6-7.8 s, app 5.8-8.6 s | Everything written after the snapshot, and port forwards. The clean quit makes the others spin |
| Suspend the process from Windows | 0 | The same | adb under 0.1 s | The process is unresponsive, and the clock was corrected inconsistently |

- **What survived `avd pause`:** the app process, the adb connection, a port forward and the simulated Wi-Fi addresses.
  Two emulators could ping each other again in under 0.1 s after 60 s, with one or both paused.
- **`adb devices` still says `device` while paused,** so it can't tell you that an emulator is paused.

**Not tested:**

- emulator versions other than 37.2.13;
- how emulators behave in the long term after a reset;
- a reset at the same moment as another emulator's quit;
- pauses over 2 minutes, app-level discovery or pairing after a pause, or Bluetooth after a pause.

---

## 9 · Scope of this document

This covers **toolchain installation and emulator mechanics only**. For the audit/fix/test
workflow that runs on top of a working emulator, see `testing-and-bugs.md`; for what a
device-specific system image can and can't prove about real hardware, treat any AVD result as
provisional until confirmed on the real device it stands in for — see `bootstrapping.md` for why
real-hardware testing is a required, not optional, late step.
