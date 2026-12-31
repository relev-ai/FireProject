# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/) and this project adheres to
[Semantic Versioning](https://semver.org/).

## [0.18.0] - 2026-12-31

### Changed

- The whole product surface is now English: admin panel UI, terminal, pipeline
  studio, workspace, command palette and user-facing API/template messages.
  The app previously shipped Spanish UI strings despite English docs.
- `admin.html` now declares `<html lang="en">`.

## [0.17.0] - 2026-12-31

### Changed

- Environment variables now carry the `FP_` application prefix (`FP_PORT`,
  `FP_ADMIN_TOKEN`, `FP_ENABLE_TERMINAL`, `FP_MAX_VMS`, `FP_VM_*`, ...). The
  previous `FIREPROJECT_*`, `VM_*` and `MAX_VMS` names are no longer read.
- `compose.yaml` now deploys the images CI publishes to
  `ghcr.io/relev-ai/fireproject-{api,runner}` (selectable via `FP_VERSION`)
  instead of building from source, so `docker compose up -d` needs no build.

## [0.16.0] - 2026-12-30

First public release.

### Added

- Per-project workspaces on persistent ext4 disks inside Firecracker microVMs
  (Debian guest with bash, git and micromamba templates).
- HTTP API for files (optimistic version checks, history and diffs), interactive
  terminal sessions and declarative YAML pipelines with parallel steps, typed
  inputs and outputs, bounded waits, job inspection and cancellation.
- Scoped project API keys (`wkfs_` Bearer tokens) with per-pipeline visibility and
  file protections; separate admin token for the `/admin` console and management API.
- Per-project network policy: fully offline, or filtered egress (public DNS, named
  TCP ports, private/metadata ranges blocked).
- Docker Compose deployment splitting an unprivileged `api` container and a
  privileged `runner` container; images published to `ghcr.io`.
- Optional `--unsafe-local` development mode that executes commands on the host.
