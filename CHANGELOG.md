# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/) and this project adheres to
[Semantic Versioning](https://semver.org/).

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
