# Contributing

## Setup

```console
uv sync
uv run u2pctl --help
```

## Checks

Everything CI runs can be run locally:

```console
uv run ruff check .
uv run ruff format --check .
uv run black --check .
uv run pylint src
uv run mypy src
uv run pytest -n auto --dist=worksteal --cov=u2pctl --cov-branch
uv run pysayme check --behaviour
uv build
```

Tests need no hardware, network access or privileges. They talk to the simulator over
loopback sockets on ports chosen at run time.

## Layout

| Path | Contents |
| --- | --- |
| `src/u2pctl/transports` | REST, FTP and command socket clients |
| `src/u2pctl/*.py` | client, discovery, settings, backup, fleet, firmware |
| `src/u2pctl/cli` | command line |
| `src/u2pctl/simulator` | the simulated device |
| `tests/unit`, `tests/contract`, `tests/integration` | default test suites |
| `tests/hardware` | opt-in tests for a real device |
| `tools` | maintenance scripts |

## Rules for protocol work

- State the source of every protocol fact in
  [docs/protocol-research.md](docs/protocol-research.md): firmware source file and
  revision, upstream documentation, or a hardware capture. Do not present a guess as
  confirmed.
- The firmware is GPL-3.0 and this project is Apache-2.0. Read upstream to learn facts; do
  not copy its code, documentation text or the OpenAPI file into this repository.
  `tools/openapi_inventory.py` derives the endpoint list used by the contract tests.
- The simulator must stay independent of the client: it does not import from
  `u2pctl.transports` or `u2pctl.client`, and the contract tests pin both sides to fixtures
  in `tests/fixtures/contract`.
- Never commit firmware files, captures with real identifiers, or passwords.
- Do not add code that installs firmware over the network, answers updater prompts or
  power-cycles hardware.

## Hardware results

Validation on real devices is the most useful contribution. Follow
[docs/hardware-validation.md](docs/hardware-validation.md) and report model, firmware
version and the checklist items you ran.

## Releases

Maintainers: see [docs/releasing.md](docs/releasing.md).
