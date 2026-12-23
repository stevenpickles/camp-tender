# Releasing

Versions follow [Semantic Versioning](https://semver.org), written the way
Python packaging requires ([PEP 440](https://peps.python.org/pep-0440/)).
`version` in `pyproject.toml` is the only place the version is written. Before
1.0 the REST, WebSocket and MQTT formats may change in a minor release; the
changelog says so.

`dev` carries the next version with `.dev0`, such as `0.2.0.dev0`: on the way to
0.2.0, and sorting before it, so a development build never looks like a release.
`main` carries a plain `X.Y.Z`, and so does a release branch once it is final.

1. Branch `release/vX.Y.Z` from `dev`.
2. Set the version to `X.Y.Z` (`uv version X.Y.Z`, then `uv lock`). Close the
   `Unreleased` section of `CHANGELOG.md` as `## [X.Y.Z] - YYYY-MM-DD`. Check
   the docs against the code.
3. Have Fable review the branch, then open a PR into `main`. Merge it with a
   merge commit once CI is green.
4. Tag the merge commit on `main` and push the tag:

   ```
   git switch main && git pull --ff-only
   git tag -a vX.Y.Z -m "camp-tender vX.Y.Z"
   git push origin vX.Y.Z
   ```

   Wait for CI on `main` to finish before pushing the tag. The tag starts
   `.github/workflows/release.yml`. It refuses a tag that is not a first-parent
   commit of `main`, does not match `pyproject.toml` and `uv.lock`, or has no
   green CI `gate`.
   Then it runs `make check`, builds, and publishes a GitHub release with the
   changelog entry as its notes.
5. Branch `release/vX.Y.Z-into-dev` from `main`, bump `version` to the next
   minor with `.dev0` (after 0.1.0, `0.2.0.dev0`), run `uv lock`, and open a PR
   into `dev`. Do this straight away, so
   that development builds never carry a version that has already shipped.

A hotfix is the same process with `release/vX.Y.Z` branched from `main`, except
that `dev` keeps its version: in step 5, keep `dev`'s version line in
`pyproject.toml` and `uv.lock`, and take the rest of those two files from `main`.

A release says that the software passed its checks. It does not say the coach
hardware is validated: that is what the M1 to M6 gates record.

## Release candidates

A candidate is a fixed build for a hardware session, so that every gate record
names an exact build. It is published as a pre-release, never as the latest
release, and says no more than a release does.

1. Cut `release/vX.Y.Z` from `dev` and close the changelog entry, as in steps 1
   and 2, but set the version to `X.Y.ZrcN`: `uv version 0.2.0rc1`, then
   `uv lock`. Spell it the PEP 440 way: `0.2.0rc1`, never `0.2.0-rc.1`.
2. Have Fable review the branch, push it, and wait for CI's `gate` on its head.
3. Tag that commit and push the tag:
   `git tag -a vX.Y.ZrcN -m "camp-tender vX.Y.ZrcN"`, then
   `git push origin vX.Y.ZrcN`. The workflow refuses a
   candidate that is not a first-parent commit of `release/vX.Y.Z`, whose
   `pyproject.toml` or `uv.lock` says another version, or that has no green
   `gate`. Its notes are the `X.Y.Z` entry.
4. A problem found on hardware is fixed on `dev` through a feature PR as usual.
   Bring only that fix to the release branch: `git cherry-pick -x` its commits,
   or `git cherry-pick -x -m 1` its merge commit. Never merge `dev` in: the next
   candidate would carry everything merged since the cut, not one fix. Check its
   changelog line sits under `[X.Y.Z]`, set `rcN+1`, and repeat from step 2.
5. When a candidate holds, set the version to `X.Y.Z`, re-date the entry, and go
   on from step 3 of the release.

While a candidate is out, `dev` keeps adding entries to an `[Unreleased]`
section that the release branch has already closed as `[X.Y.Z]`. So after the merge back in
release step 5, compare `dev`'s `CHANGELOG.md` with the tag's
(`git diff vX.Y.Z -- CHANGELOG.md`). Move every line that `vX.Y.Z` does not
contain up under `[Unreleased]`, and delete the second copy of each
cherry-picked fix's lines: `dev`'s `[X.Y.Z]` section must end up identical to
the tag's.

## GitHub rules this depends on

A tag runs the workflow file from the commit it points at, so the checks above
cannot stop someone who can push a tag at a commit with an edited workflow. The
repository's rules have to:

- **Branches `main` and `dev`:** require a pull request and the `gate` status
  check; block force pushes and deletion; no bypass.
- **Tags `v*`:** restrict updates and deletions, and block force pushes, so a
  published version never moves. Restrict creation to the owner if anyone else
  is ever given write access.
  This matters more for candidates: they are built from a release branch, which
  no pull request protects.
