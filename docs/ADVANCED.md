# Advanced configuration

[English README](../README.md) · [Português](../README.pt-BR.md)

## Projects

Copy `config/projetos.exemplo.json` to `config/projetos.json` inside your Orquestra home. The file is personal and must not be committed. Each project can define:

| Field | Purpose |
| --- | --- |
| `nome`, `repo`, `pasta` | Name, GitHub owner/repository, local working directory |
| `fila`, `runner`, `diario` | Merge queue log, queue runner, handoff journal |
| `chat_orquestrador`, `tarefa_rodada` | Orchestrator chat title pattern and archive schedule |
| `prefixos_ramo`, `rotulo_vez`, `gate_suite` | Branch and merge gate rules |
| `chat_fale_aqui`, `tarefa_orquestrador` | Main chat title prefix and orchestrator schedule |
| `runner_ci` | Local Actions runner directory prefix |
| `qa`, `causas` | Effect measurement directory and known causes |
| `prova_pr` | Required test proof, with `comando` and `saida` patterns |
| `regras_brief` | Fixed rules appended to launched task briefs |
| `dirs_escrita` | Extra absolute directories writable by Codex |

The dashboard exposes the project at `/api/projeto/<nome>`. Pricing and plan examples are in `config/`; place customized copies in your Orquestra home.

## Quota ceilings

`orq teto [--json]` reports usage, pace, and projections for each quota window, the five tasks consuming most points, and the orchestrator share. The `teto-orquestrador` watcher checks every 15 minutes and records one alert per type and key in `teto.json`. Limits in `config/teto_orquestrador.json` cover per-task use of Claude's five-hour and weekly windows, daily use of each AI's weekly quota, the orchestrator's share, and projected exhaustion.

Claude points come from changes between readings in `db.cota_consumo` and are distributed across same-day tasks according to their API-equivalent costs. Direct executor usage is attributed to its task. For the five-hour window, weighted transcript tokens use the calibrated `estimativa` factor. API-equivalent currency is for comparison and never triggers alerts. Set `ORQUESTRA_TETO=0` to disable alerts.
