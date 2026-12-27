# Building and Publishing an Android Release

Android overlay for `app-development:releasing.md`. Read that first; this file adds only what is Android-specific.

Section numbers match the general file's, so `§N` means the same section in both. Read §1 at scaffold
time and §4 on day one, as the general file says.

**Contents:** [1 · Version single-sourcing](#1--version-single-sourcing) ·
[2 · Tag-triggered release builds](#2--tag-triggered-release-builds) ·
[3 · Signing in CI](#3--signing-in-ci) ·
[4 · Repo hygiene that only breaks on CI](#4--repo-hygiene-that-only-breaks-on-ci) ·
[5 · An app that updates itself from a shared folder](#5--an-app-that-updates-itself-from-a-shared-folder)

Distribution identity — developer verification, limited distribution accounts, which channel Q10's
answer implies — is decided in `lifecycle.md` Phase 6 and detailed in `platform-currency.md` §6. It
is not repeated here.

---

## 1 · Version single-sourcing

`git tag v0.2.0` on a tree whose Gradle files still say `0.1.0` produces a GitHub Release labelled
**v0.2.0** containing an APK that reports **0.1.0**.

The two version fields are `versionCode` and `versionName`:

> *"The Android system uses the `versionCode` value to protect against downgrades by preventing
> users from installing an APK with a lower `versionCode` than the version currently installed on
> their device."*
>
> *"The `versionName` is the only value displayed to users."*
> — <https://developer.android.com/studio/publish/versioning>

In the general file's rules:

- **The app version is declared in exactly one place** — a version catalog entry. Not in each
  module's `build.gradle.kts`, not in a constant, not in a string resource.
- **`versionCode` is derived from `versionName`, never typed by hand.**
- **`versionCode` may never decrease, so neither may the semver.**
- **Every companion module reads the same value.** Phone and Wear ship as a matched pair.
- **Catalog-declared + tag check** is the "declared entry" approach in the general table.

---

## 2 · Tag-triggered release builds

- **Build the release variant.** A workflow that runs `assembleDebug` because that is what was in
  the scratch script produces an artifact that will not install on a watch and is debuggable in the
  field (`lifecycle.md` Phase 6).

**Gate the workflow on the artifact check, and let it fail the build:**

```yaml
- run: ${CLAUDE_SKILL_DIR}/scripts/verify-artifact.sh app/build/outputs/apk/release/app-release.apk --release
```

It exits non-zero on a wrong ABI set, a wrong `targetSdk`, a missing v2 signature, or a still-debuggable
build.

---

## 3 · Signing in CI

**The keystore goes in as a base64 secret and is decoded at build time.** It is never committed,
never echoed, and never left in an uploaded artifact.

Secrets to create, and how to produce their values:

| Secret | Value |
|---|---|
| `KEYSTORE_BASE64` | `base64 -w0 release.jks` (macOS: `base64 -i release.jks`) |
| `KEYSTORE_PASSWORD` | The store password |
| `KEY_ALIAS` | The alias inside the keystore |
| `KEY_PASSWORD` | The key password |

The decode step writes the file outside the workspace, or into a path the upload step does not glob:

```yaml
- run: echo "${{ secrets.KEYSTORE_BASE64 }}" | base64 -d > "$RUNNER_TEMP/release.jks"
```

- **48 KB is the secret size limit.** A keystore is comfortably inside it; a base64-encoded
  *bundle* of several may not be. **Log redaction** covers workflow logs, not artifacts: it says
  nothing about a keystore you accidentally copied into `build/outputs/` and then uploaded.
- **Never put the credentials in the build file.** Android's own guidance:
  *"the keystore and key password are visible directly in the `build.gradle` file. For improved
  security, you should remove the signing information from your build file"*
  (<https://developer.android.com/build/building-cmdline>). Read them from environment variables in
  `signingConfigs`, so the same build file works locally and in CI with no branch.
- **The same-key rule for companion modules** (phone and Wear): the certificate SHA-256 that
  `verify-artifact.sh` prints is how you confirm two workflows used the same secrets rather than
  assume it.

---

## 4 · Repo hygiene that only breaks on CI

- **`.gitignore` with `*/build/` matches exactly one directory level.** In a multi-module project
  that leaves `build-logic/convention/build/`, `core/ui/build/` and every other nested module's
  output fully untracked-but-exposed — an observed case left 1,671 untracked files, which makes
  `git status` useless and eventually commits build output. Use `**/build/`.
- **`gradlew` committed with CRLF fails on Linux CI** with a bad-interpreter error that names the
  shell, not the line endings. A Windows checkout without `core.autocrlf` handling will do this to
  you. Pin it:

```gitattributes
* text=auto eol=lf
gradlew text eol=lf
*.sh text eol=lf
*.bat text eol=crlf
```

- **`gradlew` committed from Windows has no executable bit**, and Linux CI fails with
  *"Permission denied"*: `git update-index --chmod=+x gradlew`.

---

## 5 · An app that updates itself from a shared folder

For an app outside Play that a few people use: every release APK goes into one cloud folder (Google Drive,
say), each phone picks that folder once, and the app finds, checks and installs newer versions itself. No
server, no store, and no access to the source repository. This section is Android-only; the general file has
no §5.

**Evidence:** *code* means read in one shipping app's source; its naming, version and signer rules have JVM
tests. *Docs* means Android's or Google's own pages, read 2026-12-27. *Inferred* means neither. **The app has
completed an update of itself on a real phone,** as its owner reported on 2026-12-27; the phone, its Android
version and the kind of folder access weren't recorded. Picking the folder from a view-only account is unproven.
Run the path once in your own app before relying on it: an old release, a new one in the folder, Install, and the
data still there.

### Before choosing it

- **Not in a Play build.** Google's policy for `REQUEST_INSTALL_PACKAGES` is aimed at apps that update
  themselves by any method but Play's, and self-updating isn't among its permitted uses
  (<https://support.google.com/googleplay/android-developer/answer/12085295>). If the app ships both ways,
  leave the updater and its permissions out of the Play variant. *Docs.*
- **Developer verification reaches this in 2027.** Today's rules cover only the participating stores. Once they
  cover every install, an unregistered app can't be **updated** either, except over ADB or with the phone's
  advanced flow on (`platform-currency.md` §6). Register the package before then. *Docs.*
- **Everyone who can open the folder has the APK,** so nothing secret may be baked into it
  (`permissions-storage-cloud.md`, "The personal APK").

### The folder and the file name

- **The file name is a contract** between the release step and every installed copy:
  `<App>-<x.y.z>-release.apk`. Match the whole name, allow the " (1)" a second upload adds, and never rename it
  later: installed copies would stop finding updates. *Code.*
- **Share it view-only** with everyone who only installs. The app asks for read access and never writes there.
  The source's spec says viewer access is enough, but no test with a viewer's account is on record: **pick the
  folder from one before telling people it works.** They find it under "Shared with me".
- **Keep the newest release in the folder** and move older ones to a subfolder. The updater lists one level and
  ignores names it doesn't know. *Code.*

### Picking it, once per phone

- `ACTION_OPEN_DOCUMENT_TREE`, then `takePersistableUriPermission` with **read only**. Opening the picker at
  Drive, confirming the choice, checking the grant and re-listing are the same as for sync (`device-sync.md` §6).
- Check at once and say what was found, so a wrong folder shows immediately.
- **The app needs no `INTERNET` permission for this:** the storage app does the downloading. *Inferred;* the
  source app holds that permission for other features.

### Finding a newer version

1. **When:** at every start; on coming back and in the background job, once an hour has passed; and on
   "Check now". One check at a time.
2. **List, and take the highest version by name,** compared number by number (`1.0.10` is above `1.0.9`).
3. **Newer than this copy? Download it** to `noBackupFilesDir` under a temporary name, with a size cap. Rename it
   only after the checks below pass. The copy is needed anyway: `getPackageArchiveInfo` takes a file path.
4. **Give the storage a time limit** (the source: 30 s to list, 5 minutes to download). Its calls can hang.

### Checking the APK before offering it

Read it with `PackageManager.getPackageArchiveInfo`. In this order, and refuse with a sentence that says which
one failed:

| Check | Refuse when |
|---|---|
| Is it an APK? | The result is null: not an app, or only part of one |
| Package name | It isn't `context.packageName` |
| Version name | It isn't exactly `x.y.z` (a pre-release under a release's name) |
| `longVersionCode` | It isn't higher than this copy's: nothing to offer, not an error |
| Signer | The SHA-256 set of `signingInfo.apkContentsSigners` is empty, or differs from the installed copy's |

- **Ask for `GET_SIGNING_CERTIFICATES` and `GET_SIGNATURES` together,** and fall back to `signatures` when
  `signingInfo` is null. A signer that can't be read is a refusal. *Code.*
- **Exact signer equality also refuses a properly rotated key.** Before rotating, ship a version that accepts
  the new certificate. *Inferred from the code.*
- **Android checks again at install** and refuses another key or a lower `versionCode`. These checks exist so
  the person is never offered something that will fail.

### Installing

```xml
<uses-permission android:name="android.permission.REQUEST_INSTALL_PACKAGES" />
<uses-permission android:name="android.permission.UPDATE_PACKAGES_WITHOUT_USER_ACTION" />
<receiver android:name=".update.UpdateReceiver" android:exported="false" />
```

1. **Allowed yet?** `canRequestPackageInstalls()`. If not, explain, open
   `Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES` with `package:<id>`, and check again on resume. The person does
   this once.
2. **The person taps Install.** Create a `MODE_FULL_INSTALL` session with `setAppPackageName` and `setSize`, and
   on API 31+ `setRequireUserAction(USER_ACTION_NOT_REQUIRED)`. Write the file, `fsync`, commit. Abandon the
   session if any step throws.
3. **The result arrives by `PendingIntent`:** an explicit intent, and `FLAG_MUTABLE` on API 31+, because the
   installer adds the status to it.
4. **Always handle `STATUS_PENDING_USER_ACTION`** by starting the intent in `EXTRA_INTENT`. Android before 12
   always asks, and later versions may.
5. **Say what happens:** the app closes while it updates, and the person opens it again.

**When Android 12 and later skip the prompt:** the app updates itself, declares the second permission, and the
**new APK's `targetSdk`** is recent enough for the phone. That floor rises with each version, so an app whose
`targetSdk` stands still starts prompting again. *Docs*
(<https://developer.android.com/reference/android/content/pm/PackageInstaller.SessionParams#setRequireUserAction(int)>).

| Phone runs | 12 (31) | 13 (33) | 14 (34) | 15 (35) | 16 (36) | 17 (37) |
|---|---|---|---|---|---|---|
| New APK targets at least | 29 | 30 | 31 | 33 | 34 | 35 |

### Pre-releases are refused twice

By file name, and again by the version name inside the APK, so a misnamed test build can't get through. A phone
running pre-release `1.10.8.2` counts as `1.10.8`: it is offered `1.10.9`, never the release it was built on.
People install test builds by hand. *Code.* How pre-releases are built and named:
`app-development:parallel-development.md` §4.

### When something goes wrong

| What happened | What the app does |
|---|---|
| Folder moved, deleted or unshared | Says so, and how to pick it again. Check `persistedUriPermissions` before each look |
| Offline, or the storage doesn't answer | Keeps the last problem for the settings screen and tries at the next check. No interruption |
| **A half-uploaded file** | It doesn't parse or doesn't verify, so it is deleted and tried at the next check. *Inferred:* no test with a partial file |
| A bad file with the highest version | **It hides every good release below it,** and is downloaded again at each check. Remove it from the folder. Remembering the refused file's id, size and modified time would stop the repeats; the source doesn't |
| Install fails | One sentence per `STATUS_FAILURE_*` code, most ending with "install it from the folder instead" |
| Installed by hand meanwhile | The waiting file is no newer now, so it is deleted |
| Verification fails (Android 16 QPR2 and later) | `STATUS_FAILURE_ABORTED` with `EXTRA_DEVELOPER_VERIFICATION_FAILURE_REASON`. Read it, or the app reports "cancelled" for something the person didn't cancel. *Docs;* the source doesn't read it yet |

Turning updates off, and erasing the app's data, release the folder grant and delete the waiting file.
