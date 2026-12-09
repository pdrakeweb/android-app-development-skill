# Parallel Development: Feature Workers and a Release Coordinator

An **option** for running many implementation sessions at once, each in its own worktree, with one
coordinator merging, testing and releasing their work through a queue. **It is not the default.**
Most apps in this skill's scope should keep the ordinary flow: one session at a time, or the manual
integration pass in `subagent-delegation.md` (Pattern C).

**Reference implementation:** the `ember` app runs this pattern on a Windows build machine. Its
pieces are named in §8; nothing here is specific to it.

**Contents:** [1 · When to use it](#1--when-to-use-it-and-when-not) ·
[2 · The roles](#2--the-roles) · [3 · Feature Worker rules](#3--feature-worker-rules) ·
[4 · The coordinator runbook](#4--the-coordinator-runbook) ·
[5 · The change-aware suite](#5--the-change-aware-integration-suite) ·
[6 · The watcher](#6--the-watcher) · [7 · Remote Control](#7--starting-workers-from-a-phone-remote-control) ·
[8 · Setting it up](#8--setting-it-up-in-order) · [9 · Traps](#9--traps)

---

## 1 · When to use it, and when not

**Use it when all three hold:**

- One person drives several independent features at once.
- An always-on build machine is available to run the coordinator, its emulator and its builds.
- The features rarely touch the same files.

**Avoid it when any of these hold:**

- **The app is small, or the work is serial.** The pipeline costs more to run than it saves.
- **Features overlap heavily.** The coordinator rejects conflicts it can't resolve safely, and a
  rejected branch costs more time than serial work would have.
- **A change needs a schema migration or touches an invariant.** That wants one careful session,
  in the root checkout, with a human watching (`permissions-storage-cloud.md`).
- **The machine is shared and can't spare an unattended emulator** for minutes at a time.

**What it costs, said before anyone sets it up:**

| Cost | Why |
|---|---|
| Tokens on every headless run | Each integration, and each automatic fix, is a full session nobody is watching |
| A dirty-tree hazard | The coordinator shares the root checkout with interactive sessions (§9) |
| Releases are candidates only | The coordinator proves the JVM tests, the builds and a smoke launch. Testing on real phones stays with the human, before anything reaches a phone (`lifecycle.md` Phase 6) |
| Setup and upkeep | Scheduled tasks, a token, a lock, a queue; each has a trap in §9 |

---

## 2 · The roles

**A session's role comes from where it runs.** `CLAUDE.md` says so first, under a heading every
session reads before anything else ("Your role: check this first").

| Where the session runs | Role | Owns |
|---|---|---|
| A worktree under `.claude/worktrees/` | **Feature Worker** | One feature branch. Fast tests, a rebase, a push, a signal, then stop |
| The repository root | **Release Coordinator** | `main`, the version, tags and releases. Integrating is one slash command |
| Started by another session (the Agent tool), anywhere | **Subagent** | Only the task it was given. Never a worker, even inside a worktree; never queues anything |

**The queue is a set of refs.** A worker signals "ready" by pushing `ready/<branch>` pointing at the
commit it tested. The coordinator takes the oldest by committer time, one at a time.

```text
worker:      commit -> rebase on main -> JVM tests -> push branch -> push ready/<branch> -> stop
watcher:     poll ready/* -> preconditions -> lock -> claude -p "/integrate"
coordinator: merge --no-ff -> change-aware checks -> release   (or revert + report + dequeue)
```

---

## 3 · Feature Worker rules

These go in `CLAUDE.md`, in the role section. Workers read them from committed `main` (§9).

- **Fast JVM unit tests only.** Name every test task, including pure-JVM modules (§9). No emulator,
  no instrumented tests, no release builds, no test that spends API credit. The coordinator runs
  all of those centrally.
- **Keep edits to shared files minimal:** the version catalog, root and app build files, settings,
  `gradle.properties`, the manifest. Touch one only when the feature can't work without it, with
  the smallest edit.
- **Never touch the version.** The coordinator bumps it on every release; two workers bumping it is
  a guaranteed conflict.
- **Say so in the commit message** when the branch adds a database version or anything else that
  collides by design. The coordinator needs to know before it merges.
- **When the feature is done and the tests pass:**
  1. Commit everything. Leave nothing uncommitted.
  2. `git fetch origin main`, `git rebase origin/main`, and run the tests again.
  3. `git push -u origin HEAD`, then `git push --force origin HEAD:refs/heads/ready/<branch>`.
  4. Tell the person the branch is queued. Stop: no further changes, commits or pushes.
- **If `INTEGRATION_FAILURE.md` is on the branch,** the coordinator rejected it. Read it, fix the
  cause, `git rm` the report, and queue again. **Skip the rebase** if the report says the branch was
  reverted on `main`: the coordinator reapplies its earlier merge itself (§4).

---

## 4 · The coordinator runbook

A slash command (`.claude/commands/integrate.md`) that processes **exactly one** queued branch and
stops. It usually runs headless with nobody watching, so it is written to be followed literally.

**Before anything else, stop and change nothing if any of these fail:**

- The working directory is the repository root, on `main`.
- No tracked file is modified (`git status --porcelain --untracked-files=no` prints nothing).
- No input file waits that would make a test spend API credit.
- The integration lock is held by the watcher, or free.
- `main` fast-forwards to `origin/main`. Never force-push `main`.

**Then, one branch:**

1. **Pick** the oldest `ready/*` ref. Keep its SHA: merge what the worker signalled, not the branch
   tip, which may have moved.
2. **Reapply an earlier revert first.** If this pipeline reverted the branch before, revert that
   revert. Otherwise git treats the old merge as done, and only the new commits come back.
3. **Merge** with `--no-ff` and a fixed subject (`Integrate <branch> (ready <sha>)`), so later runs
   can find it with `--grep`.
   - **Resolve a conflict** only when both sides' intent is clear and both can be kept: adjacent
     edits, imports, list entries, docs, and the version (keep `main`'s).
   - **Reject instead** when it touches an invariant, a database schema or migration, signing, or
     more than a handful of files, or when resolving means rewriting either side's logic.
4. **Run the change-aware suite** (§5). Its exit code decides the path: pass, the change failed, or
   infrastructure failed.
5. **On failure, keep `main` green:**
   - `git revert -m 1` the merge, and revert any reapply from step 2. `main` returns to exactly its
     content before the run; check with `git diff --stat <pre-merge> HEAD`. Push.
   - Write `INTEGRATION_FAILURE.md` onto the feature branch: the failed step, whether it was
     reverted on main, the failing tests with their assertions and stack tops, the log tail, and how
     to queue again. Commit it from a temporary detached worktree, never the worker's own.
   - Delete the `ready/` ref.
6. **On an infrastructure failure** (the emulator didn't boot, the SDK is missing), drop only this
   run's own commits with `git reset --keep`, and leave the ref queued for a retry.
7. **On success:**
   - Delete the `ready/` ref, push `main`, remove the merged worktree (never `--force`), and
     `git branch -d` the branch.
   - **If nothing reaches the app** (docs, tooling, the pipeline itself), stop: no bump, no tag, no
     build.
   - Otherwise **bump the version** with a script: `versionName`'s patch, and `versionCode` with it
     (derived, per `releasing.md` §1). Commit by explicit path, tag, build the bundle and the APK,
     then push `main` and the tag together. A failed release build drops the bump and the tag and
     leaves the feature merged: its tests passed.
8. **Append one line to a history file on every path,** including the stops:
   `<UTC time> | <branch> | <outcome> | <detail>`, with a fixed set of outcome words. The watcher
   reads it.

---

## 5 · The change-aware integration suite

**Run only the checks the merge's changed files can affect.** A suite that runs everything on a
README edit burns emulator time and teaches everyone to ignore it.

- Map paths to checks with an ordered rule list; the first match wins. App assets the app reads
  (prompts written in Markdown, for instance) come before the docs rule.
- **A path no rule knows runs everything.** Fail closed.
- **Docs-only merges run nothing and cut no release.**
- Write down what ran and why (`PLAN.txt`), and whether the change reaches the app (`RELEASE.txt`).
  The runbook reads the second to decide whether to release.
- **Three exit codes:** 0 passed, 1 the change failed (revert it), 2 infrastructure (retry it). One
  failure code makes the coordinator revert good features for a flaky emulator.

**The central checks are the ones workers must not run:**

| Check | Why it is central |
|---|---|
| Debug **and** release-variant unit tests, every module named | Release-variant tests fail where debug passes (§9) |
| Debug build, plus a shrunk build | R8 breaks what the debug build hides |
| A headless emulator smoke test: install, launch, empty crash buffer, process alive | One emulator, owned by the coordinator, on its own port (`windows-toolchain-and-emulators.md` §4) |
| Content or asset validators the app ships | They change rarely and run fast |

- **Refuse to run while any input would spend API credit.** Check it in the suite itself, not only
  in the runbook.
- Plant a failure in the suite once and watch it revert a branch before trusting it
  (`testing-and-bugs.md` §6).

---

## 6 · The watcher

A script started at login that polls for `ready/*` refs and runs the coordinator headless:
`claude -p "/integrate"`.

- **One watcher per machine** (a named mutex), **one integration at a time** (a lock file held with
  an exclusive OS lock, so it frees itself if the process dies).
- **Check the coordinator's preconditions itself** before starting Claude. A run that would stop at
  step 0 still costs a session's tokens.
- **Back off when a run changes nothing.** Go straight to the next branch only if this one left the
  queue; otherwise wait a poll.
- **Cap attempts per ref and SHA** (two is enough). After that, log "blocked" once and skip it until
  the worker pushes a new commit.
- **Start a fixer when a worker is gone.** If a branch was reverted or rejected and no live session
  works in its worktree (it was archived), start a headless Feature Worker there with a prompt to
  read the report, fix, test and requeue, or write "Fixer notes" and stop. At most two per branch.
  If a live session is in that worktree, leave it alone: two agents in one worktree collide.
- **Unattended auth:** a long-lived token from `claude setup-token`, stored encrypted for this user
  only (DPAPI on Windows), and passed only to the watcher's own headless runs. Interactive sessions
  and Remote Control keep the normal sign-in.
- Log every decision to one file, and each run's output to its own.

---

## 7 · Starting workers from a phone: Remote Control

```text
claude remote-control --spawn worktree --no-create-session-in-dir --permission-mode auto --capacity 6
```

- `--spawn worktree` gives every session started from the phone or claude.ai its own worktree, so it
  is a Feature Worker.
- **`--no-create-session-in-dir` is required.** Without it a session starts in the repository root,
  and that is a second Release Coordinator beside the watcher.
- **Capacity caps concurrent workers.** Each runs its own Gradle daemon; size it to the machine's
  memory, not its cores.
- Wrap it in a launcher that restarts it after a network drop, with a back-off.
- **Stop it with Ctrl+C, never a kill** (§9).

---

## 8 · Setting it up, in order

1. **Write the role section in `CLAUDE.md`** (§2, §3).
2. **Write the runbook** as a project slash command (§4), and the suite (§5) with its rule list.
3. **`.gitignore`** the worktrees folder and a pipeline output folder outside `.claude/` (logs,
   state, the lock, release copies, temporary report worktrees).
4. **`.worktreeinclude`** the git-ignored files a worker needs to build: `local.properties`, local
   secrets. Never personal data or build outputs.
5. **Commit all of it to `main` and push.** Workers read `CLAUDE.md` from committed `main`.
6. Write the version-bump script and the watcher (§6). Run the watcher once by hand (`-Once`) with
   one real branch queued.
7. Store the `setup-token` token encrypted.
8. Register the watcher and the Remote Control launcher as login tasks. Write the stop script
   first (§9).
9. Queue a docs-only branch and a branch with a planted failing test. Confirm the first merges with
   no release and the second is reverted with a report.

**In `ember`:** `CLAUDE.md` ("Your role: check this first"), `.claude/commands/integrate.md`,
`.claude/scripts/integration-suite.ps1` and `bump-version.ps1`, `.claude/watch-releases.ps1`,
`.claude/start-remote-server.ps1`, `.claude/stop-services.ps1`, `.claude/install-autostart.ps1`,
`.worktreeinclude`, `.gitignore`.

---

## 9 · Traps

Every one of these happened while building the reference implementation.

### Tests

- **A bare `testDebugUnitTest` skips pure-JVM modules** (`:core:test`). Name every module in the
  worker rules and in the suite.
- **`testReleaseUnitTest` can fail where debug passes.** Run both centrally.
- **A test that spends API credit is gated on input files.** The suite and the watcher must refuse
  to run while such a file exists.

### Worktrees and roles

- **`.worktreeinclude` applies only to worktrees Claude Code creates,** not to a plain
  `git worktree add`. A script that makes one (the fixer) copies those files itself.
- **Workers read `CLAUDE.md` from committed `main`.** Commit the pipeline before spawning any.
- **Remote Control without `--no-create-session-in-dir`** puts a session in the root: a second
  coordinator.

### The shared root checkout

- **Never `git reset --hard`, `git clean` or `git checkout -- .`** in the coordinator. Someone may be
  editing tracked files in the root. Use `git reset --keep`, which refuses rather than destroys.
- **Commit by explicit path** (`git commit -- <files>`), never `-a`. A release commit once swept in
  someone's uncommitted edits.

### Headless runs

- **Headless `claude -p` is refused writes under `.claude/`**, first through Write and Edit, then
  through Bash too. Keep logs, state, the lock and release copies in a git-ignored folder outside it.
- **A PowerShell one-item array unwraps** into its single element. A one-ref queue became a
  hashtable, attempts never counted, and a refusal turned into a run every 20 seconds. Wrap every
  collection in `@()`.

### Windows services

- **Windows Terminal ignores `-WindowStyle Hidden`** and opens a visible window. Launch login tasks
  through `conhost.exe --headless pwsh ...`.
- **`Stop-ScheduledTask` then kills only the console host** and leaves the scripts running with no
  console. Stop them with a script, and stop the watcher only while it holds no integration.

### Remote Control

- **Never kill `claude remote-control`.** It stays registered with Anthropic, and every new server
  for that folder fails with exit 69 ("already served") until its environment is deleted
  (`DELETE /v1/environments/bridge/<id>`).
- **Stop it with Ctrl+C.** On Windows, deliver it by attaching to its console from a helper process
  (`AttachConsole`, `GenerateConsoleCtrlEvent`); a second Ctrl+C if the first only asks to confirm.
- **Find a stale environment by elimination.** Desktop-app sessions report their own; the stale one
  is what remains. Never guess: deleting the wrong one cuts off live sessions.

### A shared or streamed workstation

- Run the watcher at low priority; Gradle, the emulator and Claude inherit it.
- Keep the CI emulator headless (`-no-window`), on its own port, and off the cores reserved for
  people and streams. Shut it down after each run. `start-emulator.ps1` and `stop-emulator.ps1` do this
  (`windows-toolchain-and-emulators.md` §4 and §8); pass `-OwnerPid` from a script outside Claude Code.
- Delay login tasks a minute, so the desktop and streaming settle first.
