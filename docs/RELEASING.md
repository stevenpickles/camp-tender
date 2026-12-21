# Releasing

Versions follow [Semantic Versioning](https://semver.org). `version` in
`pyproject.toml` is the only place the version is written. Before 1.0 the REST,
WebSocket and MQTT formats may change in a minor release; the changelog says so.

1. Branch `release/vX.Y.Z` from `dev`.
2. Check that `pyproject.toml` says `X.Y.Z`. Close the `Unreleased` section of
   `CHANGELOG.md` as `## [X.Y.Z] - YYYY-MM-DD`. Check the docs against the code.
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
   commit of `main`, does not match `pyproject.toml`, or has no green CI `gate`.
   Then it runs `make check`, builds, and publishes a GitHub release with the
   changelog entry as its notes.
5. Branch `release/vX.Y.Z-into-dev` from `main`, bump `version` to the next
   minor, run `uv lock`, and open a PR into `dev`. Do this straight away, so
   that development builds never carry a version that has already shipped.

A hotfix is the same process with `release/vX.Y.Z` branched from `main`.

A release says that the software passed its checks. It does not say the coach
hardware is validated: that is what the M1 to M6 gates record.

## GitHub rules this depends on

A tag runs the workflow file from the commit it points at, so the checks above
cannot stop someone who can push a tag at a commit with an edited workflow. The
repository's rules have to:

- **Branches `main` and `dev`:** require a pull request and the `gate` status
  check; block force pushes and deletion; no bypass.
- **Tags `v*`:** restrict updates and deletions, and block force pushes, so a
  published version never moves. Restrict creation to the owner if anyone else
  is ever given write access.
