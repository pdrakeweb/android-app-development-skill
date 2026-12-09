# Working on this skill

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
