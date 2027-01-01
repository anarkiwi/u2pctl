# Releasing

Publishing uses PyPI trusted publishing (OIDC). There is no API token.

## What must match on PyPI

The trusted publisher configured on PyPI for the project `u2pctl` must name exactly:

| Field | Value in this repository |
| --- | --- |
| Owner / repository | `anarkiwi/u2pctl` |
| Workflow file | `publish.yml` |
| Environment | `pypi` |

The values registered on PyPI cannot be read from this repository. If the publisher was
registered with another workflow file name or environment, either edit it on PyPI or
rename `.github/workflows/publish.yml` and its `environment:` to match; otherwise the
upload is rejected with an `invalid-publisher` error. The GitHub environment `pypi` is
created on first use; adding required reviewers to it gives a manual approval step.

## Steps

1. Update `version` in `pyproject.toml`, run `uv lock`, and move the
   "Unreleased" entries in `CHANGELOG.md` under the new version.
2. Merge to `main` with green CI.
3. Create a GitHub release with tag `v<version>` (for example `v0.1.0a1`; mark alphas as
   pre-release).
4. The `publish` workflow builds the distributions, checks that the tag matches the
   package version, and uploads to PyPI.
5. Verify: `pipx install u2pctl==<version>` and `u2pctl --version`.

The workflow can also be started by hand (`workflow_dispatch`); it then builds and checks
but publishes only when run for a release.
