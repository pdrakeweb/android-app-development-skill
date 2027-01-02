# The phone manager: test phones shared by every session on a PC

One program, `phone`, owns the Android emulators on a Windows PC and lends them to sessions, one at a time, for any
project. It also puts Gradle builds in one line, and can run a project's phone tests on GitHub when no phone here is free.

**Use it when** more than one session, worktree or project on a Windows PC needs emulators, or when "the emulator is in
use" keeps coming up. **Don't** for one app in one session, for Wear OS, TV, tablets or foldables, for anything that must
be seen in a window, or on macOS and Linux: use `start-emulator.ps1` (`windows-toolchain-and-emulators.md` §4).

**What is proven:** it has run since December 2026 on one Windows 11 PC (24 processors, several projects at once).
**Not proven:** other PCs. Tell the person so the first time, and report what `phone doctor` finds.

## 1 · Is it there already?

Run `phone list`. If it answers, go to §3. If `phone` is not found, look for `~/.config/phone-fleet/bin/phone` and call it
by that path. If neither is there, do §2.

## 2 · First use on a PC: ask, then set up

**Everything about this PC or a project goes in `~/.config/phone-fleet/config.toml`.** Nothing of it belongs in the
program, in a repo or in this skill. `borrow`, `build` and `test` refuse (code 3) until that file is there.

1. **See what the PC has.** It needs Python 3.12 or newer on PATH, and changes nothing:

   ```bash
   "${CLAUDE_SKILL_DIR}/phone-fleet/phone" setup --json
   ```

2. **Ask the person the questions in `questions`,** in that order, with the question tool, two to four at a time. Each
   comes with a suggested answer: make it the first option. `how` says what to explain and how the answer is written.
   The first one is always how many processors stay reserved for people and are never used for emulators. Explain it in
   their words: more for a PC that is also used for games, streaming or calls, fewer for one that only builds.
   - Something in `missing`, or an Android version they want that is not installed, is a **download**. Name it and its
     size, and wait for a yes.
   - GitHub minutes cost money beyond the free allowance. Leave it at 0 unless they say yes.
3. **Save the answers.** What you leave out gets the suggested value:

   ```bash
   "${CLAUDE_SKILL_DIR}/phone-fleet/phone" setup --set 'people_cpus="0-7"' most=4 'androids=[12, 17]' builds=2
   ```

4. **Install the program outside the plugin's folder:** `"${CLAUDE_SKILL_DIR}/phone-fleet/phone" install`. **Why:** a plugin
   update replaces that folder while the phones go on running. It prints where the command is. Adding that folder to the
   user's PATH changes their Windows settings, so ask first; without it, use the full path.
5. **Check:** `phone doctor`. Fix what it calls bad and run it again. Then borrow one phone and give it back. The first
   start of each phone is a full boot and takes minutes; later ones load a clean snapshot in well under one.
6. **Tell the other sessions.** One line in each project's `CLAUDE.md`: "Emulators come from `phone borrow`; never start
   one yourself." An emulator that something else starts counts towards the limits, but is left alone.

To change an answer later, run `phone setup --set key=value`, then `phone stop-service`. Lent phones keep running.
After a plugin update, run step 4 again. It refuses while someone waits, a phone is starting or a build is running.

## 3 · Every day

```bash
phone borrow --android 17          # waits its turn, then prints the loan, such as L12
phone exec L12 -- ./gradlew :app:connectedDebugAndroidTest
phone exec L12 -- adb install app-debug.apk
phone return L12                   # always, also when the test failed
phone build -- ./gradlew :app:assembleDebug
```

- **Run everything for a phone through `phone exec`.** It sets the serial and the adb port. The fleet has an adb server of
  its own, so a bare `adb devices` does not show these phones, and a bare `adb` may reach someone else's.
- **Borrow in the background if your tool has a time limit,** or give `--wait-at-most 10m`.
- **Build before you borrow.** A loan is for 30 minutes; `--minutes N` asks for more and `phone renew` extends it.
- **Two phones that talk to each other:** `--count 2 --why "pairing"`. Never borrow one and then the other: two sessions
  that do that can wait for each other for ever.
- **A clean phone again, without giving it back:** `phone reset L12`.
- **A test that restarts the phone** needs `--restarts` when you borrow. Otherwise a restart counts as a lost phone: code 2.
- **A large on-device model** needs `--screen big`: 8 GB of memory instead of 2 to 4. There is one such phone for each Android.
- **Outside Claude Code,** set `PHONE_SESSION` to a name for the session, and `PHONE_SESSION_PID` to a process that lives
  as long as it does. Phones come back when that process ends.

| Code of `phone` | Means | Do |
|---|---|---|
| 0 | It worked | |
| 1 | Tests failed (`phone test` only) | Read the failures: this is the app |
| 2 | The phone, the connection or the manager failed | **Never report it as a pass or as an app failure.** Run it again; then `phone doctor` |
| 3 | Refused | Read the reason. Don't work around it by starting an emulator |
| 4 | `--wait-at-most` is over | Wait longer, or go on with other work |

`phone exec` and `phone build` end with the code of the command they ran. With `--json`, `phone exec` tells the two apart.

## 4 · Settings for a project

These go at the end of `config.toml`; write them by hand, after asking.

**Phone tests of one commit, here or on GitHub.** `phone test --project Example --commit <full sha> --android 12,17`:

```toml
[[tests]]
project = "Example"                 # the name of the repo's folder
repo = "owner/name"
build = [":app:assembleDebug", ":app:assembleDebugAndroidTest"]
run = [":app:connectedDebugAndroidTest"]
```

- Here, it tests the current folder, which must be exactly at that commit. On GitHub, the commit must be pushed.
- **For GitHub,** set `github_minutes`, sign in with `gh auth login`, and merge `templates/phone-test.yml` (beside the program)
  into the project's default branch as `.github/workflows/phone-test.yml`. **Say what a run costs and get a yes** before the
  first one. The workflow has read-only rights and no secrets. In a public repo, anyone can read its results.
- It refuses a commit that comes from someone else's fork.

**A real phone.** Only one that the person names for testing, never their everyday phone:

```toml
[[real_phones]]
name = "Test phone"
serial = "..."                      # from `adb devices`; it stays in this file
android = 14
projects = ["Example"]              # who may borrow it
app_ids = { Example = ["com.example.app", "com.example.app.test"] }   # what each may install
```

Between loans it removes the apps that were installed during the loan. It never wipes the phone. Don't connect a real phone
on a PC where you don't trust every Windows account: adb has no password.

**Two phones that keep a state your project set up,** such as two paired phones:

```toml
[[kept]]
project = "Example"
name = "pair"
android = 16
screen = "normal"
port = 5676                         # even, one of the last ten pairs; the second phone takes the next even one
```

`phone borrow --count 2 --kept pair --why "pairing"`, set them up, `phone keep L12`. Later loans start from there.

## 5 · What to know when something is odd

- **"Not set up on this PC yet":** §2. Don't write the file without asking the questions.
- **Every phone fails to start:** nearly always virtualization or the SDK. `phone doctor` says which.
- **It waits though few phones run:** memory. 10 GB must stay free after each start. A busy processor holds nothing back.
- **Only Android 12, 16 and 17 images are known.** Another version is refused. For those, use `start-emulator.ps1`.
- **Each phone has a port of its own.** An emulator's Wi-Fi hardware address follows from its port, and a snapshot keeps the
  old one: on another port, Wi-Fi does not work, and nothing says so.
- **"The phone's clock is 6 seconds behind" beside a loan:** nothing could set it on that image, and up to 30 seconds off it is lent
  all the same. Ask again if your test compares times between phones.
- **Logs** are in `~/.config/phone-fleet/service.log` and `logs/`.
- **Never** run `adb kill-server`, or end `qemu`, `emulator` or `java` by name: other sessions are using them.
