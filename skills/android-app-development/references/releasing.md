# Building and Publishing an Android Release

Android overlay for `app-development:releasing.md`. Read that first; this file adds only what is Android-specific.

Section numbers match the general file's, so `§N` means the same section in both. Read §1 at scaffold
time and §4 on day one, as the general file says.

**Contents:** [1 · Version single-sourcing](#1--version-single-sourcing) ·
[2 · Tag-triggered release builds](#2--tag-triggered-release-builds) ·
[3 · Signing in CI](#3--signing-in-ci) ·
[4 · Repo hygiene that only breaks on CI](#4--repo-hygiene-that-only-breaks-on-ci)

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
