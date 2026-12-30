<div align="center">

<img src="docs/assets/banner.svg" alt="FireProject" width="720" />

[![GitHub release](https://img.shields.io/github/v/release/relev-ai/fireproject?color=50F9D4&label=release&style=flat-square)](https://github.com/relev-ai/fireproject/releases)
[![Test](https://github.com/relev-ai/fireproject/actions/workflows/test.yml/badge.svg)](https://github.com/relev-ai/fireproject/actions/workflows/test.yml)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-3776AB?style=flat-square)](https://www.python.org/)
[![API image](https://img.shields.io/badge/ghcr.io-relev--ai%2Ffireproject--api-2496ED?style=flat-square&logo=docker&logoColor=white)](https://ghcr.io/relev-ai/fireproject-api)
[![Runner image](https://img.shields.io/badge/ghcr.io-relev--ai%2Ffireproject--runner-2496ED?style=flat-square&logo=docker&logoColor=white)](https://ghcr.io/relev-ai/fireproject-runner)
[![License](https://img.shields.io/badge/license-Apache%202.0-50F9D4?style=flat-square)](LICENSE)

</div>

---

## Table of contents

- [Introduction](#introduction)
- [See it in action](#see-it-in-action)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Using the workspace](#using-the-workspace)
- [Persistence and maintenance](#persistence-and-maintenance)
- [Development](#development)
- [License](#license)

## Introduction

FireProject gives every project its own Firecracker microVM. Files, terminal
sessions and declarative pipelines are driven through one token-authenticated
HTTP API, so you can operate a real Linux workspace from other systems without
handing out shell access. Each project keeps a persistent Debian disk with its
data, dependencies and history.

- **Files**: read, write (with optimistic version checks), copy, move, search,
  revision history and diffs, plus read-only protections.
- **Terminal**: interactive shell sessions inside the project microVM.
- **Pipelines**: declarative YAML definitions with parallel steps, typed inputs
  and outputs, bounded waits, and job inspection or cancellation.
- **Security**: per-project API keys, per-pipeline visibility, per-project
  network policy (offline or filtered egress), unprivileged API container.
- **Console**: a browser administration panel and a per-project studio under
  `/admin`, protected by an admin token.

## See it in action

| Dashboard | Create a project |
| --- | --- |
| ![Project dashboard](docs/imgs/dashboard-preview.png) | ![Create project](docs/imgs/create-preview.png) |

| Project overview | Terminal |
| --- | --- |
| ![Project overview](docs/imgs/project-preview.png) | ![Terminal session](docs/imgs/terminal-preview.png) |

## Architecture

FireProject runs as two containers. The API is unprivileged and owns the
registry, keys and console. The runner is privileged, owns KVM and TUN, and
launches one microVM per started project. They share only a private control
socket; no Docker socket and no host directory is shared with guests.

```mermaid
sequenceDiagram
    participant C as Browser / API client
    participant A as api container (unprivileged)
    participant R as runner container (privileged)
    participant V as microVM (Debian guest)

    C->>A: HTTPS request with Bearer token
    A->>R: operation over Unix socket (files, pipelines, terminal)
    R->>V: virtio-vsock
    V-->>R: result (disk-backed)
    R-->>A: step output and exit code
    A-->>C: JSON response
```

| Image | Purpose |
| --- | --- |
| `ghcr.io/relev-ai/fireproject-api` | FastAPI application, registry, admin console and studio |
| `ghcr.io/relev-ai/fireproject-runner` | Firecracker runner, guest rootfs, kernel and egress filtering |

The isolation boundary is the project: processes inside one VM share its disk.
Egress is filtered by address and port (public DNS plus configurable TCP ports,
private and metadata ranges blocked) when the project enables internet access.

## Quick start

You need an x86_64 Linux server with virtualization enabled, KVM and TUN/TAP
(`ls -l /dev/kvm /dev/net/tun`), cgroups v2, nftables, Docker Engine with BuildKit
and Compose v2. On cloud VMs the provider must expose nested virtualization.

```bash
git clone https://github.com/relev-ai/FireProject
cd FireProject
docker compose up -d --build --wait
docker compose exec api cat /app/data/state/admin.token
```

The first build downloads Firecracker, the jailer and the kernel and takes a few
minutes. Open the admin panel at `http://127.0.0.1:8202/admin` with the token
from the last command; on a remote server use `ssh -L 8202:127.0.0.1:8202 user@host`.
The panel is only published on the loopback interface.

Then create a project, open its terminal or run a pipeline. To manage the token
yourself, set `FIREPROJECT_ADMIN_TOKEN` in a private `.env` before starting.

## Configuration

Copy `.env.example` to `.env` and edit. Compose reads these variables:

| Variable | Default | Scope |
| --- | --- | --- |
| `FIREPROJECT_PORT` | `8202` | Local port for the panel and API |
| `FIREPROJECT_ADMIN_TOKEN` | generated | Admin token; generated on first boot if unset |
| `VM_ALLOW_INTERNET` | `true` | Force all VMs offline when `false`, keeping per-project preference |
| `VM_DNS` | `1.1.1.1` | Public IPv4 resolver for filtered egress |
| `VM_TCP_PORTS` | `80,443` | Allowed outbound TCP ports |
| `VM_DENY_CIDRS` | empty | Additional blocked IPv4 ranges, comma separated |
| `VM_CPUS` / `VM_MEMORY` | `2` / `2048` | vCPU and MiB per machine |
| `VM_DISK_GIB` | `10` | Reserved size per new disk (4 to 256 GiB) |
| `MAX_VMS` | `4` | Concurrent VMs, subject to available memory |

Build arguments pin the sandbox assets for reproducible deployments:
`FC_VERSION` (default `1.19.0`), `FC_SHA256`, `KERNEL_KEY` and `KERNEL_SHA256`.
By default the Firecracker digest comes from the GitHub release and the kernel
from the Firecracker CI bucket; inspect what was used with
`docker compose exec runner cat /opt/fireproject-assets/manifest.json`.

## Using the workspace

Project keys (`wkfs_` tokens) authenticate the project API with
`Authorization: Bearer <key>`; the admin token only unlocks the management API
and console. Interactive API docs live at `/docs`.

| Template | What it does |
| --- | --- |
| Bash | Runs a command in the project folder |
| Git | Initializes a repository on `main` if needed and shows its status |
| Micromamba | Creates an environment or adds conda-forge packages |
| FFmpeg | Installs FFmpeg in the guest system via APT |

Templates are internal by default. Letting someone run Bash is letting them
control that VM, so review definitions before exposing them to project keys.
Inside the guest the user `fireproject` has passwordless sudo, the work folder is
`~/project` and environments live under `/home/fireproject/mamba`. In pipelines
use `micromamba run -n <env> ...` because each step starts a fresh process.

## Persistence and maintenance

| Volume | Contents |
| --- | --- |
| `registry` | Registry, generated admin token, key hashes, import folders |
| `disks` | ext4 project disks with packages, files, environments and history |
| `control` | Private API-to-runner socket |

`docker compose down` stops everything and keeps volumes; avoid `down -v` if you
want to keep the data. For consistent backups, stop the VMs and the services and
back up `registry` and `disks` together; protect backups like credentials.
Deleting a registry entry revokes its keys but keeps the disk. Guest updates from
a newer image apply to new disks only; there is no automatic disk conversion.

## Development

FireProject is maintained by [RELEVAI SL](https://relev.ai). Issues and pull
requests are welcome. For security reports see [`SECURITY.md`](SECURITY.md) and
this project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).

```bash
git clone https://github.com/relev-ai/FireProject
cd FireProject
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
pytest tests/ -v
docker build --target api -t fireproject-api:dev .
docker run --rm fireproject-api:dev python -c "import fireproject; print(fireproject.__version__)"
```

End-to-end isolation checks against a live Compose deployment (KVM host
required) run through `scripts/smoke-isolation.py`.

## License

Apache License 2.0. See [LICENSE](LICENSE).
