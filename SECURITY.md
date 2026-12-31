# Security Policy

FireProject runs commands inside per-project Firecracker microVMs and exposes an
HTTP API guarded by tokens. This page explains how to report vulnerabilities and
what the project considers a supported, secure deployment.

## Reporting a vulnerability

Please report security vulnerabilities privately through a
[GitHub security advisory](https://github.com/relev-ai/FireProject/security/advisories/new)
or by email to security@relev.ai. Do not open a public issue.
We aim to acknowledge reports within five business days and to ship a fix or
mitigation before disclosing the issue publicly.

## Supported deployment

Only the Docker Compose deployment described in the README is supported:

- The `api` container is unprivileged: read-only root filesystem, all capabilities
  dropped, no-new-privileges, bound to localhost by default.
- The `runner` container is privileged and owns KVM and TUN devices. It is part of
  the host's trusted computing base; deploy on a dedicated server and keep the
  panel private.
- Guests talk to the host only over virtio-vsock. No Docker socket and no host
  directories are shared with the microVMs.

## Trust model

- The isolation boundary is the project. Anyone able to run Bash pipelines in a
  project controls that VM. This is by design: grant project keys accordingly.
- Pipeline visibility controls which definitions project keys can execute. Review
  definitions before exposing them.
- File protections and API permissions apply to API-mediated operations only.
- Do not store secrets in pipeline inputs, commands or job history.
- The `--unsafe-local` development mode executes commands directly on the server
  and is out of scope for security reports.

## Known non-findings

- A user with a Bash-capable project key running commands in their own project.
- Attacks that require the Docker host itself to be compromised.
- Egress reachable through explicitly allowed ports when `FP_VM_DENY_CIDRS` was not
  configured, unless the default policy itself is bypassed.
