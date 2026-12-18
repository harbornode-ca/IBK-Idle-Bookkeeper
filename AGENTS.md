# Agent notes

## Docker / releases

- Docker images are built and published by GitHub Actions, not locally.
- Workflow: `.github/workflows/release.yml` (trigger: push a tag matching `v*`).
- The workflow builds a multi-arch image (`linux/amd64`, `linux/arm64`) and pushes it to `ghcr.io/harbornode-ca/ibk-idle-bookkeeper` with semver tags and `latest`.
- To publish a new image: bump `version` in `pyproject.toml`, update the image tag in `docker-compose.yml`, commit the changes, create a `vX.Y.Z` tag on that commit, then push the commit and tag. GitHub Actions handles the image build and push.
