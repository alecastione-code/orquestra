[Português](README.pt-BR.md)

# Orquestra

Claude orchestrates: it decides, writes briefs, and reviews. Codex executes: it writes code, tests, and gathers evidence. Orquestra gives them a shared task board and a local dashboard. It uses only the Python standard library and works offline.

## Quickstart (zero config)

Requires macOS 12+, Python 3.9+, Git, and Xcode Command Line Tools for the desktop app. Codex, Claude, GitHub CLI, and a CI runner are optional.

```sh
git clone https://github.com/alecastione-code/orquestra.git
cd orquestra
scripts/instalar.sh
export PATH="$HOME/.local/bin:$PATH"
orq tarefa nova "My first task"
orq tarefa lista
orq vagas
orq status
open http://127.0.0.1:4747
```

The command names are in Portuguese:

| Command | Meaning |
| --- | --- |
| `tarefa` | task |
| `msg` / `msgs` | send / read messages |
| `lancar` | launch Codex work |
| `executor` | choose an executor |
| `vagas` | available slots |
| `cotas` | quotas |
| `custos` / `precos` | costs / prices |
| `projeto` | project |

Run `orq --help` for everyday commands or `orq --help-all` for the full CLI.

## How to use it

Read the [usage guide](docs/USAGE.md): how we work day to day, and what you can turn on or off. Or ask your own Claude or Codex, from the cloned folder:

> Read docs/USAGE.md, explain the options to me, and ask which ones I want to keep on.

## Concepts

A **task** is a card on the board. An **executor** works on it. A **slot** is capacity to run another job. A **quota** tracks available AI usage. A **brief** gives the executor its instructions and expected result.

## Optional integrations

Orquestra reads session metadata and logs from `~/.codex` and `~/.claude` when available. A [pulse hook](docs/HOOKS.md) can update session activity. Costs are estimates using `config/precos.json`; quota ceilings and project settings are described in [advanced configuration](docs/ADVANCED.md).

Personal data lives in `~/Library/Application Support/Orquestra`. `ORQUESTRA_HOME` changes that location. Run tests with `python3 -m unittest discover -s tests`.

## License and credit

Apache 2.0 (`LICENSE`). You may use and modify this project, including commercially, while retaining `NOTICE` and its creator credit. Created by Alexandre Castione. © 2026 Alexandre Castione.
