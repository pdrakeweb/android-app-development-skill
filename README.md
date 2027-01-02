# android-app-development — a Claude Code plugin

> **This is the Android half of a pair.** The platform-neutral process — calibration, the interview
> method, the phases and gates, parallel Feature Workers with one Release Coordinator, the audit
> method, subagent patterns, context economy, release discipline — lives in
> [`app-development`](https://github.com/pdrakeweb/app-development-skill), which this plugin requires.
> Files here with the same names as that skill's are **overlays**: they hold only what is Android-specific.

A guided workflow for building native Android apps with Claude Code: it turns "build me an Android
app" into a structured interview, a spec, a plan you approve before any code is written, an
agent-executable test suite, an adversarial audit, and a beta release.

It is deliberately **opinionated**. Everything here is distilled from sessions that produced a
working APK, a merged fix, or a documented finding — not from generic Android advice. Where a rule
seems oddly specific, it's because something broke that way once.

## What this is, and what it is not

It is a **process spine**: the gates, the order of work, and the failure modes that recur across
projects. It is **not** an Android API reference, and it deliberately does not try to be one — that
knowledge goes stale in ninety days, and Google now ships [official, maintained agent
skills](https://github.com/android/skills) for it.

So this plugin **routes to those instead of duplicating them.** `references/ecosystem.md` maps each
phase to the Google skill that owns it — `agp-9-upgrade` at scaffold time, `edge-to-edge` for any
UI, `r8-analyzer` before release. **When a Google skill disagrees with something written here, it
wins.** Install this one *alongside* them, not instead of them.

## What's in it

| File | Covers |
|---|---|
| `SKILL.md` | Entry point: loading `app-development` first, the version pins, the reference index, Android's house rules |
| `references/platform-currency.md` | Dated version pins, a process for choosing dependencies that work together, the AGP 9 break, API 36 behaviours that break working apps, Play deadlines, developer verification |
| `references/target-sdk-gotchas.md` | What breaks when `targetSdk` goes up, API 31 through 37, plus manufacturer battery behaviour no target warns about |
| `references/ecosystem.md` | Android CLI, the per-phase Google-skill routing table, Journeys, MCP device control, prior art |
| `references/bootstrapping.md` | Starting a project, or extracting one from a monorepo; architecture defaults |
| `references/windows-toolchain-and-emulators.md` | Toolchain install without Android Studio, and phone/tablet/Wear OS emulators |
| `references/permissions-storage-cloud.md` | Runtime permissions, local storage, schema/migration discipline, sync, downloads, cloud and LLM hardening, hybrid inference |
| `references/intake-interview.md` | Overlay: form factors, how old a phone, device capabilities, who gets the APK, Android follow-ups |
| `references/lifecycle.md` | Overlay: what each phase means on Android: the compatibility table, module purity, the install check, Journeys or ADB, the APK beta, a library path |
| `references/user-calibration.md` | Overlay: the Android glossary in plain words, toolchain setup by audience level |
| `references/design-phase.md` | Overlay: Material roles, theme generation, Compose and JVM design tooling |
| `references/product-ux.md` | Overlay: navigation, snackbars, work that outlives the screen, app lock, screenshots and clipboard, upgrade and Auto Backup checks, graphics for TalkBack, the Android lines of the self-review |
| `references/testing-and-bugs.md` | Overlay: ADB test plans, scripted journeys, screenshot testing, what the JVM can prove, MASVS, adaptive layout |
| `references/releasing.md` | Overlay: `versionCode` and `versionName`, signing in CI, a tag-triggered APK build, repo hygiene for Gradle |
| `references/phone-fleet.md` | The phone manager: emulators shared by every session on a Windows PC, its first questions, and its commands |
| `phone-fleet/` | The phone manager itself (Python 3.12, no packages). Its tests are in `tools/phone-fleet-tests/` |
| `references/parallel-development.md` | Overlay: what an Android release coordinator also owns: the emulator, Gradle, the signed build |
| `references/context-economy.md` | Overlay: deny globs for Gradle intermediates, filtering Gradle output, `qrun` |
| `references/device-sync.md` | Overlay: the Keystore key, NSD and the multicast lock, Nearby Connections permissions by API level, SAF folder writes, sharing the sync file on every launcher alias, WorkManager, the unlock broadcast on Android 14 |
| `scripts/` | Deterministic checks — preflight, install verification, artifact inspection, emulator start/stop/fit — and `qrun.js`, a wrapper that prints only what failed |
| `hooks/` | PostToolUse hooks (never blocking): advisory guardrails, and a filter that cuts Gradle output to failures and a summary |

The process itself — interview method, phases, audit, subagent patterns, the parallel pipeline, release
discipline — is in `app-development`'s references, not repeated here.

## The process it runs

```
0 Interview  →  1 Spec  →  1b Design  →  2 Plan  →  3 Implement  →  4 Test scenarios
                                                          ↑              ↓
                                                          └── 5 Audit & fix ──→  6 Beta  →  7 Handoff
```

Phase 2's gate is the important one: **the plan is approved before any implementation code is
written.** Reordering a plan is cheap; reordering a codebase is not.

## Installing

**As a Claude Code plugin (recommended):**

```
/plugin marketplace add pdrakeweb/app-development-skill
/plugin marketplace add pdrakeweb/android-app-development-skill
/plugin install android-app-development@pdrakeweb-android
```

The first line registers the marketplace that holds the required `app-development` plugin; installing
this plugin then installs that one as its dependency. Claude Code needs a version that supports plugin
dependencies.

This is the path that gets you the `scripts/` and the guardrail hooks as well as the skill itself.

**As a Claude Desktop / claude.ai skill:** download `android-app-development.zip` from the
[latest release](../../releases/latest), **and `app-development.zip` from the
[`app-development` releases](https://github.com/pdrakeweb/app-development-skill/releases/latest)** — uploaded
skills have no dependency mechanism, so both are needed — then go to **Settings → Capabilities →
Skills → Upload a skill** for each.

**From source:**

```bash
./build.sh                       # macOS / Linux / Git Bash
```

```powershell
.\build.ps1                      # Windows
.\deploy.ps1 -RestartClaude      # installs into Claude Desktop and restarts it
```

Both produce the same payload and run the same validations — name rules, description length, and
version agreement between `SKILL.md` and `plugin.json`. `build.sh` is what CI runs, so those checks
are enforced on every push rather than only when someone happens to build on Windows.

`deploy.ps1` registers the skill in Claude Desktop's `manifest.json`. That step matters: Claude
Desktop only loads skills listed there, so copying the files alone leaves the skill invisible.

### Optional companion: the `council` skill

At novice and beginner levels this skill does more than translate vocabulary — for decisions that
are **expensive to reverse** (local-only vs cloud sync, on-device vs cloud AI, whether this needs a
backend at all, how far back to support old phones), it researches the choice and brings back a
recommendation rather than handing the user a menu they can't evaluate.

The [`council`](https://github.com/pdrakeweb/council-skill) skill is what backs that up. It convenes
sub-agents who debate in clean parallel contexts, cross-examine each other, and return a verdict
with an explicit confidence level — which is the right shape for a recommendation the user cannot
audit themselves. It is **optional**: without it, the same rigour happens inline with web search,
just with fewer agents.

**Installing it:**

```
/plugin marketplace add pdrakeweb/council-skill
/plugin install council@pdrakeweb-council
```

Or build and upload it — clone [`pdrakeweb/council-skill`](https://github.com/pdrakeweb/council-skill),
run `./build.sh --zip` (Windows: `.\build.ps1 -Zip`), then **Settings → Capabilities → Skills →
Upload a skill**.

It is genuinely optional: with `council` absent, the skill runs the same research inline with web
search and reaches a recommendation the same way — just with fewer agents arguing about it.

### About the hooks

The plugin ships a `PostToolUse` hook that flags known silent-failure patterns — an `adb install`
whose result isn't asserted, an `onBackPressed()` override that `targetSdk` 36 will never call, an
empty `catch` block, `fallbackToDestructiveMigration`. It is **advisory only**: it always exits 0
and never blocks a tool call, because a guardrail that blocks on a false positive just trains you
to disable it. Requires `node` on `PATH`. Delete `hooks/` if you don't want it.

A second hook, `gradle-quiet.js`, lowers what a session costs. A raw Gradle run is usually the
largest thing a session puts into context, and every later turn pays to re-read it. The hook
rewrites Gradle output from the Bash and PowerShell tools before the model sees it: a passing build
becomes its summary lines, a failing build keeps every failed task's output, every compiler error
and the failure report. In testing a 56 KB task listing came back as 2 KB. The full output is
always saved and its path printed, output of 40 lines or fewer is left alone, anything the hook
does not recognise is left alone, and `GRADLE_RAW` anywhere in a command turns it off for that run.
`references/context-economy.md` covers the rest: keeping `CLAUDE.md` short, and deny rules that
keep the file tools out of build intermediates.

## Validating the repo

```bash
bash tools/validate-repo.sh
```

Checks what the house rules imply: shell and hook syntax, the guardrail hook's actual behaviour
(fires on a real pattern, stays silent on the correct form, survives malformed input), JSON
validity of every manifest, `SKILL.md` frontmatter against Anthropic's naming and description
rules, version drift between `SKILL.md` and `plugin.json`, and docs integrity — every referenced
file exists, every `§N` cross-reference resolves, code fences balance, and every script the docs
promise actually ships.

CI runs the same script on every push and pull request, plus `shellcheck` and a smoke test that the
shipped scripts fail cleanly on bad input. Nothing here is bundled into the skill package.

## Scripts

Run them instead of asserting the outcome. Paths below are from the repo root; **inside the skill
they are referenced as `${CLAUDE_SKILL_DIR}/scripts/...`**, which resolves wherever the skill is
installed — a bare `scripts/...` would resolve against the user's own project, which frequently has
a `scripts/` directory of its own.

| Script | Answers |
|---|---|
| `skills/android-app-development/scripts/preflight.sh [dir]` | Does this machine's toolchain match the pins, and what does the project actually declare? |
| `skills/android-app-development/scripts/verify-install.sh <apk> <pkg>` | Did it install, launch, reach the foreground, and survive without crashing? |
| `skills/android-app-development/scripts/verify-artifact.sh <apk> [--release]` | Right ABIs, `targetSdk`, v2+ signature, and not accidentally debuggable? |
| `skills/android-app-development/scripts/start-emulator.ps1` | Windows: start an emulator at low priority, on cores sized from how many must run and how many there are, with an owner on record and its window on screen; fails if any of that is not so |
| `skills/android-app-development/scripts/stop-emulator.ps1` | Windows: list emulators with their health and owner; stop yours and those left behind, never anyone else's |
| `skills/android-app-development/phone-fleet/phone` | Windows: lends test phones to sessions in turn, and lines up builds. `phone setup` shows what to ask first |
| `skills/android-app-development/scripts/fit-emulator-windows.ps1` | Windows: are the emulator windows a person must use on screen and inside the usable area? |

## A note on the examples

The examples cite three apps — `vitals-watch` (phone + Wear OS health alerts), `field-assistant`
(offline-capable tablet assistant with on-device/cloud model routing), and `panel-remote`
(LAN remote control for networked equipment). These are generalized, renamed stand-ins for real
private projects. The lessons and failure modes are real; the names and identifying details are not.

Techniques for circumventing another vendor's licensing, DRM, or device pairing are deliberately
excluded — see the closing section of `app-development:testing-and-bugs.md` (§7).

## Releasing

Tag it; CI does the rest.

```bash
git tag v0.2.0 && git push origin v0.2.0
```

The `release` workflow validates the repo, builds the package, **refuses to publish if the tag
disagrees with the version in `SKILL.md`**, and attaches the zip to a GitHub Release. It can also
be run manually from the Actions tab.

## Currency

The version pins in `SKILL.md` and `references/platform-currency.md` were **verified 2026-09-04**
against developer.android.com. They have a shelf life measured in weeks. `platform-currency.md` §2
says how to re-verify in three steps, and `scripts/preflight.sh` checks a machine and a project
against them. If this repo's pins are stale, that file is the one to fix.

## Licence

Apache 2.0 — see [LICENSE](LICENSE).
