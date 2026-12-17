# Releasing AgentFrontier

A release is a version tag `vX.Y.Z` on `main`. The tag carries three distributions, each with its own version:

| Distribution | Version in | Built from |
|---|---|---|
| `agentfrontier` (the core) | `pyproject.toml`, `src/agentfrontier/__init__.py` | the repository root |
| `agentfrontier-capabilities` | `extensions/capabilities/pyproject.toml` and `__init__.py` | `extensions/capabilities` |
| `agentfrontier-synth` | `extensions/synth/pyproject.toml` and `__init__.py` | `extensions/synth` |

The tag names the core version. An extension changes its version only when it changed.

## Make a release

1. Put the changes under `## Unreleased` in [CHANGELOG.md](../CHANGELOG.md) as you go.
2. On a clean `main` that matches `origin/main`, with the `agentfrontier-spec` checkout next to this one:

   ```bash
   python scripts/release.py 0.6.0 --push                        # core only
   python scripts/release.py 0.6.0 --capabilities 0.2.0 --push   # and a new capabilities version
   python scripts/release.py 0.6.0 --floor --push                # the extensions now need core 0.6.0
   ```

   The script compares the vendored spec with the tag in `scripts/spec.lock`, sets the versions, dates the
   changelog section and names the spec tag in it, commits `Release 0.6.0`, tags `v0.6.0` and pushes both. Leave
   out `--push` to look at the commit first, then `git push origin main v0.6.0`.
3. The push starts [release.yml](../.github/workflows/release.yml) (about 3 minutes). It runs the same checks on the
   tagged commit, the tests, builds a wheel and an sdist of each distribution, installs them from the files, and
   publishes the GitHub release with the six files, `SHA256SUMS` and the changelog section as notes.

Versions follow semantic versioning: a new spec minor version or new public API is a minor release, fixes are a
patch. `0.6.0rc1` makes a pre-release, which is not marked latest.

To rebuild an existing tag (a failed run, say): Actions > release > Run workflow, with the tag picked under
"Use workflow from". To withdraw a release, delete it on GitHub; delete the tag too only if nobody has installed it.

## Install a release

```bash
pip install "agentfrontier[postgres]==0.5.0" "agentfrontier-capabilities==0.1.0"
```

or the wheels from the release page, or the tag:
`pip install "agentfrontier @ git+https://github.com/devfrontierai/AgentFrontier.git@v0.5.0"`. Avero's weekly release builds with the latest
AgentFrontier release by default.

## The spec check

`ci.yml`'s `spec-pin` job compares the vendored spec with `scripts/spec.lock`. It needs the `agentfrontier-spec`
repository on GitHub, which is not there yet, so until then the job fails and `scripts/release.py` makes the same
comparison against the local checkout before every release.

## PyPI

The `pypi` job of `release.yml` publishes the three distributions with trusted publishing, so no token is stored in
GitHub. It has been on since 10 Dec 2026 (0.5.0 was the first version on PyPI). The one-time setup, should it need
redoing (a new extension needs step 1 for its own name):

1. On pypi.org, under *Your projects > Publishing*, add a pending trusted publisher for each of `agentfrontier`,
   `agentfrontier-capabilities` and `agentfrontier-synth`: owner `devfrontierai`, repository `AgentFrontier`,
   workflow `release.yml`, environment `pypi`. PyPI keeps only one pending publisher per workflow, so the first
   upload creates `agentfrontier` and stops at the extensions; add the next pending publisher and run it again (it
   skips files already on PyPI).
2. In the repository settings, set the Actions variable `PYPI_PUBLISH` = `true`. The environment `pypi` is
   created by the first run that uses it; a repository admin can add required reviewers to it.
3. To put a release that is already on GitHub onto PyPI, run *Actions > release > Run workflow* from `main` with its
   tag (say `v0.5.0`) in `pypi_tag`. Only the `pypi` job runs, and nothing is rebuilt. From then on every new tag
   goes to PyPI after its GitHub release.

The `pypi` job uploads the files of the GitHub release, after checking them against its `SHA256SUMS`, so PyPI and
GitHub carry the same bytes. A version can be uploaded to PyPI only once: if a release is wrong, withdraw it (see
above) and release the next patch version.
