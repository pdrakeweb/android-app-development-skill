# Working on this skill

This skill is the Android half of a pair. The platform-neutral process (calibration, the interview method,
the phases and gates, the audit method, subagent patterns, parallel Feature Workers with one Release
Coordinator, context economy, release discipline) lives in
[`app-development`](https://github.com/pdrakeweb/app-development-skill), which this plugin requires.

- **Put a lesson where it is true.** If it would hold on iOS or the web, it is a change to
  `app-development`, not here. A command, tool, version or number that only means something on Android
  stays here.
- **Files here with the same name as one there are overlays.** They hold only what is Android-specific
  and keep the general file's `## N` numbers, so `§N` means the same topic in both.
- **Pointers into the other skill are written `app-development:<file>.md` (and ` §N`).** The validator
  checks them against the release pinned in `.github/workflows/validate.yml` and `release.yml`
  (`ref: vX.Y.Z`). Run it locally with `APP_DEVELOPMENT_SKILL_DIR=<path>/skills/app-development`, or with a
  sibling checkout at `../app-development-skill`. When `app-development` releases a version you need, move
  that pin and the `dependencies` range in `.claude-plugin/plugin.json` and `marketplace.json` together.
- **claude.ai uploads have no dependency mechanism**, so a release note here must say that
  `app-development.zip` has to be uploaded too.

## Tag a new version for every merge

**Every time a PR or branch is merged into `main`, or the skill's abilities change significantly in any
other way, release a new version.** Do it in the same sitting: the merge isn't finished until its tag is
pushed. **Why:** people install tagged releases, so an untagged change never reaches them, and two
different copies can carry the same version number.

1. **Update `main`** and find the last version: `git fetch origin --tags`, then
   `git tag --list 'v*' --sort=-v:refname`.
2. **Pick the next version.** If `main` already declares one higher than the last tag, use that.
   Otherwise:
   - **minor** (0.11.0 to 0.12.0) when the skill can do something new, or its advice changes;
   - **patch** (0.11.0 to 0.11.1) for everything else: fixes, wording, repo tooling.
3. **Set it in both places** if it isn't there yet: `version:` in
   `skills/android-app-development/SKILL.md` and `"version"` in `.claude-plugin/plugin.json`. Commit to
   `main` as `Release vX.Y.Z`. Leave the version alone in feature branches: two branches that both
   change it conflict.
4. **Validate:** `bash tools/validate-repo.sh`. Don't tag if it fails.
5. **Push `main`, then tag that commit:** `git push origin main`, `git tag vX.Y.Z`,
   `git push origin vX.Y.Z`.
6. **Check that it was published:** `gh run list --workflow release.yml --limit 1`, then
   `gh release view vX.Y.Z`. The workflow refuses a tag that disagrees with `SKILL.md`.

- **One version per merge.** When the owner asks for several PRs to be merged together, they share one
  version, tagged after the last.
- **Never move or reuse a pushed tag.** Fix the problem and release the next version.
- **When the owner asks for a merge, that includes its tag.** It doesn't include merging anything else.
- **A tag doesn't update the copy on claude.ai.** Tell the owner that the new zip, attached to the
  GitHub release, still has to be uploaded there (README, "Installing").
