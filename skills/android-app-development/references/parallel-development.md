# Parallel Development: Feature Workers and a Release Coordinator

An **option** for running many implementation sessions at once, each in its own worktree, with one
coordinator merging, testing and releasing their work through a queue. **It is not the default.**
Most apps in this skill's scope should keep the ordinary flow: one session at a time, or the manual
integration pass in `subagent-delegation.md` (Pattern C). A single session working on `main` needs
none of this.

**Reference implementation:** the `ember` app runs this pattern on a Windows build machine. Its
pieces are named in §12. Its scripts are PowerShell and its process handling is Windows-only; it
hasn't been run on macOS or Linux.

**Contents:** [1 · When to use it](#1--when-to-use-it-and-when-not) ·
[2 · The roles](#2--the-roles) · [3 · Feature Worker rules](#3--feature-worker-rules) ·
[4 · The coordinator runbook](#4--the-coordinator-runbook) ·
[5 · The change-aware suite](#5--the-change-aware-integration-suite) ·
[6 · The watcher](#6--the-watcher) ·
[7 · Several changes in one release](#7--several-changes-in-one-release) ·
[8 · Reporting outcomes](#8--reporting-outcomes-to-workers-and-the-owner) ·
[9 · Headless sign-ins](#9--what-each-headless-sign-in-can-do) · [10 · The board](#10--the-board) ·
[11 · Remote Control](#11--starting-workers-from-a-phone-remote-control) ·
[12 · Setting it up](#12--setting-it-up-in-order) · [13 · Traps](#13--traps)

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
| Tokens on every headless run | Each integration, and each automatic fix, is a full session nobody is watching. Each message and upload is a short one |
| A dirty-tree hazard | The coordinator shares the root checkout with interactive sessions (§13) |
| Releases are candidates only | The pipeline covers unit tests, builds and one emulator launch. A person still owes the rest (§4) |
| Setup and upkeep | Scheduled tasks, a token, a lock, a queue; each has a trap in §13 |

**Build it in layers.** §2 to §6 are the pipeline. Add §7 when finished branches queue behind each
other's release builds, §8 when the owner keeps asking what happened, and §10 when more is in flight
than they can keep track of.

**How far each part is proven** in the reference implementation:

| Part | Evidence |
|---|---|
| One branch at a time: release, revert, reapply, conflict rejection, automatic fix, upload | Real runs |
| Telling workers their outcome | Real runs |
| Batching, and holding for a worker | Three real batches of three to five branches. Two were held for work that then arrived and shared the release. The coordinator resolved their merge conflicts |
| An infrastructure failure: undone, left queued, retried | One real run. The retry was released |
| Queueing a tagged commit, then a fresh branch (§3) | **One real release,** with the worker's session open on its next branch |
| Moving older release files aside (§8) | One real release |
| Learned run estimates (§7) | Tests, and a replay of 17 recorded releases. **Only just live** |
| Splitting a failed batch, `asap`, `release-now` | Tests and a rehearsal with a stand-in for Claude (§12). **Not yet proven in production** |

---

## 2 · The roles

**A session's role comes from where it runs.** `CLAUDE.md` says so first, under a heading every
session reads before anything else ("Your role: check this first").

| Where the session runs | Role | Owns |
|---|---|---|
| A worktree under `.claude/worktrees/` | **Feature Worker** | One branch per change. Fast tests, a rebase, one queue command, then free for the next change |
| The repository root | **Release Coordinator** | `main`, the version, tags and releases. Integrating is one slash command |
| Started by another session (the Agent tool), anywhere | **Subagent** | Only the task it was given. Never a worker, even inside a worktree; never queues anything |

**The queue is a set of tags.** A worker signals "ready" by tagging the commit it tested
`ready/<branch>` on origin, through a script (§3). The watcher picks which go next, oldest first; the
coordinator takes exactly those commits.

```text
worker:      register -> build -> rebase on main -> JVM tests -> queue this commit -> fresh branch, next change
watcher:     poll ready/* -> preconditions -> go or hold -> lock -> claude -p "/integrate <branch>@<sha> ..."
coordinator: merge all -> change-aware checks once -> one release   (or undo, report, dequeue)
watcher:     tell each worker its outcome -> start a fixer if nobody owns a failure
```

---

## 3 · Feature Worker rules

These go in `CLAUDE.md`, in the role section. Workers read them from committed `main` (§13).

- **Register the work before building it,** if the pipeline batches releases (§7).
- **Fast JVM unit tests only.** Name every test task, including pure-JVM modules (§13). No emulator,
  no instrumented tests, no release builds, no test that spends API credit. The emulator and release
  checks belong to the coordinator; paid tests stay with the owner.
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
  3. `work.ps1 queue` (below). Never push a `ready/` ref by hand.
  4. Tell the person the branch is queued. Commit nothing more to it.
- **The next change doesn't wait for the last one,** but don't start one unasked. `main` doesn't have
  the queued change yet: if the next one builds on it, wait for the outcome (§8), then rebase first.
- **If `INTEGRATION_FAILURE.md` is on the branch,** the coordinator rejected it. Read it, fix the
  cause, `git rm` the report, and queue again. **Skip the rebase** if the report says the branch was
  reverted on `main`: the coordinator reapplies its earlier merge itself (§4).

### Queue an exact commit, then move on

**Why:** when the signal was a branch, a worker had to sit idle until its outcome arrived, or risk
its next commits slipping into the release. A tag names one tested commit, so the session is free.

`work.ps1 queue` does these in order:

1. **Refuse** if there are uncommitted changes, an `INTEGRATION_FAILURE.md`, no commits that `main`
   lacks, or a different commit of this branch already queued. Changing queued work takes an explicit
   `-Replace`.
2. **Record the branch, commit and worktree** in the shared pipeline folder. The worktree is about to
   leave this branch, and the outcome has to find it (§8).
3. **Push the branch, then the tag** `ready/<branch>` at that exact commit, with
   `--force-with-lease`.
4. **Switch the worktree to a fresh branch** from the latest `main`, under a name never used before.
   A fixer's worktree (§6) is for one job and stays where it is.

**To change something already queued:** switch back to its branch, commit, test, and queue with
`-Replace`.

**Moving to this from `ready/` branches:** accept both while older checkouts exist, and let the tag
win. Workers follow the `CLAUDE.md` and scripts of the `main` they branched from.

---

## 4 · The coordinator runbook

A slash command (`.claude/commands/integrate.md`) that processes **exactly one batch**, often a batch
of one, and stops. The watcher names the batch: `/integrate <branch>@<sha> ...`. Run by hand with no
arguments, it takes the oldest queued branch. It usually runs headless with nobody watching, so it is
written to be followed literally.

**Before anything else, stop and change nothing if any of these fail:**

- The working directory is the repository root, on `main`.
- No tracked file is modified (`git status --porcelain --untracked-files=no` prints nothing).
- No input file waits that would make a test spend API credit.
- The integration lock is held by the watcher, or free.
- `main` fast-forwards to `origin/main`. Never force-push `main`.

**Push nothing to `main` until the suite has passed on the whole batch.** That is what lets a failed
batch be undone without a trace. (A branch that fails alone is the exception: step 6.)

**For each branch, in order:**

1. **Check its tag** still points at the SHA the watcher named. If not, the worker changed its mind:
   skip it. Merge that SHA, not the branch tip, which may have moved.
2. **Reapply an earlier revert first.** If this pipeline reverted the branch before, revert that
   revert. Otherwise git treats the old merge as done, and only the new commits come back.
3. **Merge** with `--no-ff` and a fixed subject (`Integrate <branch> (ready <sha>)`), so later runs
   can find it with `--grep`.
   - **Resolve a conflict** only when both sides' intent is clear and both can be kept: adjacent
     edits, imports, list entries, docs, and the version (keep `main`'s).
   - **Reject instead** when it touches an invariant, a database schema or migration, signing, or
     more than a handful of files, or when resolving means rewriting either side's logic.
   - **A rejected branch goes back alone,** with a report; the rest of the batch goes on. If it
     conflicts with another branch of the batch, the report names that branch.

**Then, once for the batch:**

4. **Run the change-aware suite** (§5) over the whole range. Its exit code decides the path.
5. **Several branches failed together:** don't guess which is at fault. `git reset --keep` to the
   commit before the batch, leave every ref queued, and give each the outcome `split`. The watcher
   then sends them one at a time, and only the one that fails alone goes back to its worker.
6. **One branch failed alone:**
   - `git revert -m 1` the merge, and revert any reapply from step 2. `main` returns to exactly its
     content before the run; check with `git diff --stat <pre-merge> HEAD`. Push the merge and its
     revert together.
   - Write `INTEGRATION_FAILURE.md` onto the feature branch: the failed step, whether it was
     reverted on main, the failing tests with their assertions and stack tops, the log tail, and how
     to queue again. Commit it from a temporary detached worktree, never the worker's own.
   - Dequeue it, as in step 8.
7. **The machine failed** (the emulator didn't boot, the SDK is missing, the disk or network gave
   out): that isn't the branch's fault. Drop only this run's own commits with `git reset --keep`,
   leave the tags queued for a retry, and write no failure report.
8. **On success:**
   - **Push `main` first, then dequeue,** through a script. Delete each tag only if it still holds the
     commit you handled, so work queued again meanwhile isn't lost:
     `git push --force-with-lease=refs/tags/ready/<branch>:<sha> origin :refs/tags/ready/<branch>`
   - **Remove merged worktrees through a helper script** that never forces, and first checks no live
     session is open there (§8 says how). **Why:** one release removed the folder an open desktop
     session was working in.
     - **If that session has moved to a fresh branch,** delete only the merged branch.
     - **With no session there,** the worktree goes only if it is clean and has no commits `main` lacks.
   - **If nothing reaches the app** (docs, tooling, the pipeline itself), stop: no bump, no tag, no
     build.
   - Otherwise **bump the version once**, however many branches there are, with a script:
     `versionName`'s patch, and `versionCode` with it (derived, per `releasing.md` §1). Commit by
     explicit path, tag, build the bundle and the APK, then push `main` and the tag together. A
     failed release build drops the bump and the tag and leaves the features merged: their tests
     passed.
9. **Append one history line per branch on every path,** including the stops:
   `<UTC time> | <branch> | <outcome> | <detail>`, with a fixed set of outcome words. The watcher
   reads it, and each worker is told its own outcome.

**The report says what a person still owes.** Before a release goes to anyone's phone, someone runs
the multi-device journey, if the app has one, and installs the release over the previous one with
data in place. **Installing on the real phones is the last check, not a step before it**
(`lifecycle.md` Phase 6).

---

## 5 · The change-aware integration suite

**Run only the checks the merge's changed files can affect.** **Why:** a suite that runs everything
on a README edit holds up the queue for nothing. In the reference implementation a docs-only merge
takes under a minute, and a release about ten.

- Map paths to checks with an ordered rule list; the first match wins. App assets the app reads
  (prompts written in Markdown, for instance) come before the docs rule.
- **A path no rule knows runs everything.** Fail closed.
- **Docs and tooling merges cut no release.** Docs run nothing; tooling runs its own tests, if any.
- Write down what ran and why (`PLAN.txt`), and whether the change reaches the app (`RELEASE.txt`).
  The runbook reads the second to decide whether to release.
- **Give it a plan-only mode.** The watcher asks the same rules whether a queued branch needs a
  release (§7), so the two can't disagree.
- **Three exit codes:** 0 passed, 1 the change failed, 2 infrastructure (retry it). One failure code
  makes the coordinator revert good features for a flaky emulator.

**The central checks are the ones workers must not run:**

| Check | Why it is central |
|---|---|
| Debug **and** release-variant unit tests, every module named | Release-variant tests fail where debug passes (§13) |
| Debug build, plus a shrunk build | R8 breaks what the debug build hides |
| A headless emulator smoke test: install, launch, empty crash buffer, process alive | One emulator, owned by the coordinator, on its own port (`windows-toolchain-and-emulators.md` §4) |
| Content or asset validators the app ships | They change rarely and run fast |

- **Refuse to run while any input would spend API credit.** Check it in the suite itself, not only
  in the runbook.
- Plant a failure in the suite once and watch it revert a branch before trusting it
  (`testing-and-bugs.md` §6).

---

## 6 · The watcher

A script started at login that polls for `ready/*` tags, decides what goes next, and runs the
coordinator headless: `claude -p "/integrate <branch>@<sha> ..."`.

- **Fetch the tags into a namespace of your own:**
  `git fetch --prune --no-tags origin '+refs/tags/ready/*:refs/<app>/ready/*'`. Dequeued ones then
  disappear, and none lands among the version tags. Pass `--match 'v*'` to `git describe` too.
- **One watcher per machine** (a named mutex), **one integration at a time** (a lock file held with
  an exclusive OS lock, so it frees itself if the process dies).
- **Check the coordinator's preconditions itself** before starting Claude. A run that would stop at
  its first step still costs a session's tokens.
- **Back off when a run changes nothing.** Plan again at once only if a branch left the queue or a
  batch was split; otherwise wait a poll.
- **Cap attempts per ref and SHA** (two is enough). After that, log "blocked" once and **leave that
  branch out** until its worker queues a new commit. **Why:** the first version always took the
  oldest branch, so a stuck one blocked everything behind it until a person looked.
- **Run the integration in the background** and keep polling while it runs. Read the queue with
  `git ls-remote` then, so nothing touches refs the integration is using. **Why:** when the watcher
  blocked on a 17-minute run, five branches that finished during it were all recorded as arriving in
  the second it ended, so their measured times came out too long.
- **Start a fixer when nobody owns a failure.** If a branch was reverted or rejected and no live
  session is in the worktree that queued it, start a detached, windowless headless Feature Worker
  there, at most twice per branch. Its prompt: read the report, fix, test and requeue; if it can't
  fix it with confidence, write "Fixer notes" in the report and stop. **Why:** workers get archived
  once they have queued, and a rejected branch then waits for nobody. If a live session is in that
  worktree, message it instead (§8): two agents in one worktree collide.
- **Stop it only while no integration holds the lock.** The stop script takes the lock first, waiting
  for a running integration to finish, so it can't cut a merge short. **If it gives up waiting and
  leaves the watcher running, it leaves the scheduled task alone too** (§13).
- Log every decision to one file, and each run's output to its own.

---

## 7 · Several changes in one release

**Why:** every release costs a full cycle of tests and builds. Branches finished minutes apart each
pay for their own, and the later ones wait through the earlier ones' cycles. So the watcher learns
what is coming, holds briefly when that pays, and releases together. The first real batch put five
branches through in one 15-minute run; one at a time, each would have cost about ten.

### Workers register what's coming

A script the worker runs once it knows what the work involves, before it starts building:

```text
work.ps1 start -Minutes 20 -Summary "Sort saved routes by distance" -Urgency normal
work.ps1 update -Minutes 10      # 10 more minutes from now
work.ps1 urgency -Urgency asap   # also works after queueing
work.ps1 cancel
work.ps1 queue                   # done: queue this commit (§3)
work.ps1 release-now             # release everything queued, without waiting
```

- It writes one JSON file **per branch**, not per worktree, in the shared, git-ignored pipeline
  folder, found from any worktree through `git rev-parse --git-common-dir`. **Why:** a worktree now
  has one change queued and the next in progress.
- **Estimates are wall-clock minutes at Claude's speed, tests included.** **Why:** left alone, Claude
  estimates like an engineering manager, in days. Even when told, the median of 19 pieces of work took
  40% of its estimate. Three guards:
  - The script refuses anything over 240 minutes.
  - It prints recent estimated and actual minutes every time.
  - The watcher multiplies estimates by the median actual/estimated ratio of the last 10, from 3
    samples on, kept within 0.5 to 3. Replayed over those 19, that cut the average miss from 12.8
    minutes to 4.7. A floor of 0.2 did no better than 0.5.
- **Urgency comes from the owner's words, never the worker's opinion.** Put example phrases in
  `CLAUDE.md`: "I need this now" or "hotfix" is `asap`; "no rush" or "whenever" is `can-wait`;
  anything else is `normal`. **Why:** only the owner knows who is waiting for it.

**Who counts as coming:** only a worker whose session is open and busy. The session registry (§8) has
`status` and `statusUpdatedAt`.

- One idle for over 3 minutes is waiting for the owner, and has no meaningful finish time.
- Work whose worktree is now on another branch is set aside. Don't hold the queue for it.
- A late one is expected after another quarter of its elapsed time, and given up on at twice its
  corrected estimate.

### When to wait is arithmetic, not a model call

A pure function with its own tests, run on every poll. **Why:** a model call every minute would cost
tokens to give a less repeatable answer, and this one explains itself in a log line.

**It ships with this skill:** `${CLAUDE_SKILL_DIR}/scripts/release-plan.ps1` has the decision, the
estimates and the forecast (§10) as functions, for PowerShell 7. Copy it into the project and load it
from the watcher.

With **C** the minutes a release with one branch takes, holding the queue **r** minutes for the next
arrivals:

- **costs** r for each queued branch;
- **saves** one whole cycle, C, plus C − r for each arrival that would otherwise sit through the cycle
  already running (nothing extra once r passes C).

**Hold only if the saving is larger.** Weigh each branch's minutes by urgency: asap 3, normal 1,
can-wait 0.25. With C = 10, one arrival, and everything normal:

| Queued | Hold if the arrival is due in |
|---|---|
| 1 | under 10 minutes |
| 2 | under about 6½ |
| 3 | under 5 |

- **Every hold has a cap:** 2 cycles, or 6 if the branch can wait.
- **`asap` goes at once,** with nothing that isn't also `asap`, so no ordinary branch can fail it.
- **Changes that don't reach the app never wait.** They have no release to share.
- **A running integration is never interrupted,** even for `asap`.

### Run times are learned, and corrected during the run

**Record every run** in a CSV that survives restarts: when it finished, its full minutes (merge, tests,
builds, upload, notices), its kind (release, merge or failed), how many branches, and when each step
ended, in minutes from the start.

- **Read step times from the log files' last-write times,** one log per step. The suite needs no
  changes, and past runs can be filled in from their old logs.
- **Only releases count.** **Why:** docs-only and early-failing runs took under 3 minutes against 8 to
  17 for a release, and would pull C down until holding never paid.
- **Give a run that something unusual disturbed its own kind,** so it stops counting. Don't delete it.

**Before a run:** expected minutes = one branch + extra × (branches − 1).

- **Extra** is the median, over recent batches, of (the batch − a typical single run) ÷ (branches − 1),
  kept within 0.3 to 3.
- **One branch** is the 60th percentile of the last 10 releases, after taking the extra off each. This
  is C. **Why not the median:** runs go over by more than they come in under.
- With no history, assume 10 minutes and 1.2.

**During a run, each step that ends corrects it:** the new length is when that step ended, plus the
median time left after it in the last 7 releases (3 at least).

- **While a step is overdue, the end moves with it:** never earlier than now plus what is usually left
  after that step. **Why:** a stuck emulator should show as a later finish, not as a countdown stuck
  at zero.
- **Leave out the newest log of a run in progress.** Its step may not have ended.

**Replan on every poll.** "Expected in v1.4.2" is a forecast, not a promise.

**Test a new formula on recorded runs before using it.** Predict each run from the runs before it
only, and keep the formula if it wins. `Get-RunBacktest` in the shipped script does this. In the
reference implementation, over 14 releases predicted that way (a small sample):

| Prediction | Average miss, minutes |
|---|---|
| Median of the last 7 releases | 1.9 |
| This formula, at the start | 1.5 |
| After the unit tests | 1.3 |
| After the builds | 1.1 |
| After the emulator install | 1.0 |

---

## 8 · Reporting outcomes to workers and the owner

**Why:** a worker moves on once it has queued. Without a report, neither it nor the owner learns what
happened until someone reads the logs.

**Finding the worker.** Claude Code's session registry, `~/.claude/sessions/<pid>.json`, records each
session's `cwd`, `name`, `kind` and `status`. A session is live if its `cwd` is the worktree or inside
it, and that process is running. It is Claude Code's own file, so check the fields after an update.

- **Look up the worktree before integrating,** by its branch or else from what `work.ps1 queue`
  recorded (§3). **Why:** the worker is usually on its next branch by then, and a merged worktree with
  no session in it is removed.
- **Send the message from a short headless run** limited to the messaging tools
  (`ListAgents,SendMessage`, plus `ToolSearch` if they load on demand), on a small model. Have it
  answer `SENT` or `FAILED <reason>`, and log anything but `SENT` as a failure.

**What the worker does with it** is written in `CLAUDE.md`, so a message from another session is never
the only authority. **It is a report to verify, not an order:**

| Outcome | The worker |
|---|---|
| Released or merged | Checks with git (`git merge-base --is-ancestor <sha> origin/main`, and the tag), push-notifies the owner, says so in its session, and carries on with its next change, if it has one |
| Reverted or rejected | Puts this before its next change: commits what it has, switches back to the rejected branch, pulls `INTEGRATION_FAILURE.md`, fixes the cause, and queues again. If it can't with confidence, it push-notifies the owner that the branch needs them |

**Push notifications to the owner come from desktop sessions only.** **Why:** PushNotification from a
headless run fails with "Remote Control is inactive".

- The worker sends its own.
- With no worker open, the watcher messages the desktop session open at the repository root, which
  sends it. That needs a "push relay" rule in `CLAUDE.md`: what the message looks like, send it once,
  verbatim, and carry on.
- With neither open, log the unsent text.

**Release files for sideloading** can go to a shared Google Drive folder through the Drive connector.

- **Pass a file reference, not the content:** `sha256:<hex>:<absolute path>` in place of the base64.
  **Why:** a 6 MB APK would otherwise have to pass through the model.
- **Check the APK's `versionName` and `versionCode` first** (`aapt2 dump badging`), and the uploaded
  size after. A mislabelled build can't be diagnosed later (`releasing.md` §1).
- The watcher does this, not the coordinator, because of sign-ins (§9). Retry a failed upload hourly.
- **Keep only the latest release and its files at the top of the folder.** Everything older, with its
  notes and reports, goes in an "Older releases" subfolder. **Why:** whoever installs from a phone
  should see one APK, the right one. Do this whenever Drive is how builds reach the phones.
  - The same run moves them, and only after the upload is confirmed.
  - It moves files that carry a lower version number in their name, and nothing else. **Never a
    folder,** above all one holding signing keys.
  - A late retry of an older version goes straight to the subfolder.

---

## 9 · What each headless sign-in can do

| | `claude setup-token` token | The normal sign-in |
|---|---|---|
| Works unattended | Yes | Until it expires; `claude auth login` renews it |
| claude.ai connectors (Drive, Gmail) | **No** | Yes |
| ListAgents and SendMessage to local sessions | Yes | Yes |

- **Give each headless job the sign-in it needs.** Integrations, fixers and messages use the token; an
  upload through a connector uses the normal sign-in, with only that connector's tools allowed.
  **Why:** the coordinator runs on the token, so it can build a release but not upload it.
- **Fail loudly.** A failed upload logs the likely cause and the command that fixes it.
- **Store the token encrypted for this user only** (DPAPI on Windows). Set it in the environment for
  the watcher's own runs and remove it afterwards. Interactive sessions and Remote Control keep the
  normal sign-in.

---

## 10 · The board

One HTML page that answers "what is happening?" at a glance: lanes for in progress, queued, testing,
needs a fix and done; the current plan ("Holding until about 10:52: sharing one release with X"); and
a release log.

**Three boxes at the top:** the latest release, the next one with its countdown, and how old the data
is. **Why:** the same facts in one line of phrases were hard to pick out.

**Every card leads with a short title,** with the branch name under it. **Why:** branch names alone
don't tell the owner what was done.

- The title is the worker's registered summary, or else the subject of the branch's first own commit,
  cut short.
- Titles are 5 to 7 words, and the registration script refuses more than 8. **Why:** left alone,
  workers write whole sentences.

**The local copy is the live one.** On every poll the watcher writes `board-data.js`
(`window.__BOARD__ = ...`) beside a git-ignored copy of the page, with a desktop shortcut to it.

- **The page loads that script again every 15 seconds** and redraws in place, keeping scroll position
  and opened details. Use a script tag: browsers block `fetch()` of local files.
- **Build the data into the page as well.** **Why:** Claude's browser pane shows a local file as a
  frozen copy that can't load a second one, so the owner saw an empty board.
- **Serve it over HTTP too, for that pane.** An ordinary browser refreshes the file by itself.
  - **Loopback only, under a random key in the path,** which keeps out other accounts and web pages.
    Serve the board's own files and nothing else.
  - **Bind to `127.0.0.1`, and check what is really listening.** .NET's `HttpListener` given a
    `localhost` prefix listens on every interface. A `TcpListener` on the loopback address doesn't.
  - **Don't let a connection that sends nothing block the rest.** Browsers open spare ones.
  - **A copy that can't refresh says so,** shows clock times instead of countdowns, and links to the
    live address.
- **Write to a temporary file and move it,** so the page never reads half of it. Escape `<` in the
  JSON, so no text in it can end the script.
- **Include a "checked" time,** so the page can warn when the watcher has stopped. Otherwise a dead
  watcher looks like a quiet one.
- **Refresh it every 30 seconds during a run** (§6). **Why:** a watcher that waits for the run leaves
  the board frozen for the whole integration.

**It forecasts releases:** "Next release: v1.4.2, about 11:41, with 2 changes", and on every card the
version it is expected in, beside its state ("held to share a release", "waiting for this run",
"up next").

- **Countdowns and progress bars run in the page,** from start and end times in the data. Each refresh
  corrects them, so they can jump; that is fine.
- **Give the next release a bar before its tests start, too.** Fill it from when its first work began,
  or from the last release if that is later, to its expected time. (Designed, but not yet live in the
  reference implementation, which shows the bar only during the run.)
- **Replay the same wait decision forward** (§7), with the registered finish times and the learned run
  times. **Why:** a separate estimate would sooner or later disagree with what the watcher does.
- Keep it a pure function with tests.
- Work that is waiting on the owner gets no forecast.

**Make names into links.** A branch opens its worktree in VS Code
(`vscode://file/<path>?windowId=_blank`), or its GitHub page if it has no worktree. A commit hash opens
the commit on GitHub.

**A claude.ai artifact can show the same page elsewhere,** reading from a page database. **Its limit:
the database asks for approval on every write, and nothing unattended may answer that.** Not a
headless run, not auto mode, and not a relay through another session: all three were refused, as
undermining oversight. So a session the owner is using updates the artifact when they ask. Don't look
for a way around the approval; use the local copy for live data.

---

## 11 · Starting workers from a phone: Remote Control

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
- **Stop it with Ctrl+C, never a kill** (§13).

---

## 12 · Setting it up, in order

1. **Write the role section in `CLAUDE.md`** (§2, §3).
2. **Write the runbook** as a project slash command (§4), and the suite (§5) with its rule list.
3. **`.gitignore`** the worktrees folder and a pipeline output folder outside `.claude/`, such as
   `.pipeline/` (logs, state, the lock, release copies, temporary report worktrees).
4. **`.worktreeinclude`** the git-ignored files a worker needs to build: `local.properties`, local
   secrets. Never personal data or build outputs.
5. **Commit all of it to `main` and push.** Workers read `CLAUDE.md` from committed `main`.
6. Write the queue and dequeue scripts (§3, §4), the version bump, the worktree-removal helper and the
   watcher (§6).
7. **Rehearse it without Claude** (below). Then run the watcher once by hand (`-Once`) with one real
   branch queued.
8. Store the `setup-token` token encrypted (§9).
9. Register the watcher and the Remote Control launcher as login tasks. Write the stop script
   first (§6, §13).
10. Queue a docs-only branch and a branch with a planted failing test. Confirm the first merges with
    no release and the second is reverted with a report.
11. Add batching (§7), outcome reports (§8) and the board (§10) when they earn their place. Rehearse
    each before it goes live.

### Rehearse the pipeline without Claude

Run the watcher's `-Once` in a throwaway repository with its own bare origin, fake session files, and
a stand-in `claude` script that does real git merges. It covers holding, batching, a split, urgency
and docs in under a minute, for no tokens.

- **Why:** it caught the watcher logging the wrong reason for a decision.
- **Seed the run-time file with realistic releases.** The stand-in's runs take no time, so C falls to
  nearly zero and holding switches itself off.
- **Rehearse the empty queue too.** **Why:** every rehearsal had something queued, so a bug that failed
  each idle poll went live.
- **It proves the plumbing, not the judgement.** Conflict resolution and failure reports still need
  real runs.

### Change the pipeline while it's live

The watcher runs from the same checkout it integrates in, so an edit there can stop the queue (§13).

1. **Prepare and rehearse on copies,** outside the checkout.
2. **Stop the watcher only while it is idle** (§6).
3. **Require a clean checkout, level with `origin/main`.**
4. **Three-way merge the edits into what is there now,** and stop on a conflict. **Why:** a release may
   have changed those files since the copies were taken, and copying over them would undo it.
5. Parse every script and run the tests.
6. Commit by explicit path, and push.
7. **Restart the watcher in a `finally`,** so a failed step can't leave it stopped. Then read its log.

**In `ember`:** `CLAUDE.md` ("Your role: check this first"), `.claude/commands/integrate.md`,
`.claude/watch-releases.ps1`, `.claude/start-remote-server.ps1`, `.claude/stop-services.ps1`,
`.claude/install-autostart.ps1`, `.claude/board/index.html`, `.worktreeinclude`, `.gitignore`, and in
`.claude/scripts/`: `integration-suite.ps1`, `bump-version.ps1`, `remove-worktree.ps1`, `work.ps1`,
`dequeue.ps1`, `release-plan.ps1` and `test-release-plan.ps1`.

---

## 13 · Traps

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
- **A fixer's new worktree can start from a stale local branch.** The failure report is pushed to
  origin, but `git worktree add <path> <branch>` checks out the local branch. One fixer found no
  report there and never started.
  - Fetch the branch, then `git merge --ff-only refs/remotes/origin/<branch>` in the worktree, whether
    it is new or already existed.
  - If it can't fast-forward, log that and leave the branch for the owner. Never reset it: it may hold
    work that was never pushed.
  - If the fetch fails, log that and stop. Otherwise the log blames a missing report.

### The shared root checkout

- **Never `git reset --hard`, `git clean` or `git checkout -- .`** in the coordinator. Someone may be
  editing tracked files in the root. Use `git reset --keep`, which refuses rather than destroys.
- **Commit by explicit path** (`git commit -- <files>`), never `-a`. A release commit once swept in
  someone's uncommitted edits.

### Headless runs

- **Headless `claude -p` is refused writes under `.claude/`**, first through Write and Edit, then
  through Bash too. One release's records had to be finished by hand because of it. Keep logs, state,
  the lock and release copies in a git-ignored folder outside it.
- **A PowerShell one-item array unwraps** into its single element. A one-ref queue became a
  hashtable, attempts never counted, and a refusal turned into a run every 20 seconds. Wrap every
  collection in `@()`.
- **An empty PowerShell result can arrive as one blank item.** Passed to a function it becomes `$null`,
  and piping `$null` runs the loop once, even inside `@()`. Every poll of an empty queue failed on it.
  Filter first: `$refs | Where-Object { $_ } | ForEach-Object { ... }`.
- **`.Count` and `.Length` exist on every PowerShell object.** A hashtable without a `Length` key still
  answers `$h.Length` with 1. Don't use either name for an optional key.
- **A command that prints one line returns a string,** so `(git ...)[0]` is its first character. Use
  `@(git ...)[0]`.
- **`[Math]::Min(3, 0.4)` is 0.** A whole-number first argument can pick the integer version, which
  rounds the other. Write `3.0`. It turned a replay of the estimates (§7) into a wrong result.

### Windows services

- **Windows Terminal ignores `-WindowStyle Hidden`** and opens a visible window. Launch login tasks
  through `conhost.exe --headless pwsh ...`.
- **`Stop-ScheduledTask` then ends only the console host,** and takes the script's console with it. The
  script may run on unseen, or die the next time it touches the console. A stop script once left a
  busy watcher running on purpose, then tidied up its task, and the watcher died at the end of that
  run. Stop the script first, and end the task only once its process is gone.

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
- **Experiments must not compete with the pipeline.** While emulator CPU tests ran on the pipeline
  emulator's cores, one release's emulator took almost 6 minutes to get going instead of about 1, and
  the next run's never booted in time. Run side experiments one emulator at a time, at the lowest
  priority, and shut them down whenever the pipeline's emulator is running.
