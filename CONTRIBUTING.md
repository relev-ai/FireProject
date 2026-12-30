# Contributing to FireProject

Thanks for helping. The workflow below mirrors how the project is maintained.

## Development setup

Requires Python 3.11 or newer.

```bash
git clone https://github.com/relev-ai/FireProject
cd FireProject
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
pytest tests/ -v
```

Optional UI smoke test:

```bash
pip install playwright
playwright install chromium
PYTHONPATH=. python tests/ui_smoke.py
```

End-to-end checks against a real Compose deployment (KVM host required) live in
`scripts/smoke-isolation.py`.

## Workflow

1. Open (or comment on) an issue describing the change.
2. Branch from `main` and keep each logical change as one clean commit.
3. Add or update tests. Unit and contract tests must run offline; mark checks that
   need KVM explicitly.
4. Open a pull request linked to the issue. CI must pass.
5. Maintainers squash-merge pull requests and delete the branch.

## Conventions

- Version numbers have a single source: `fireproject/version.py` mirrors
  `pyproject.toml` and the release tag `vx.y.z`.
- Documentation lives in the repository; screenshots and banners in `docs/`.
- This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md). Reports go
  to conduct@relev.ai.
