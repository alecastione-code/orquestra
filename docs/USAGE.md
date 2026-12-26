# How to use Orquestra

[Português](COMO-USAR.md) · [README](../README.md) · [Launching Codex (Portuguese)](LANCAR.md) · [Advanced configuration](ADVANCED.md)

This is how we use it day to day. Treat it as a starting point and change whatever does not suit you.

## For the agent helping with setup

If you are the Claude or Codex of someone who just installed Orquestra, follow these steps:

1. Read this whole guide and explain in a few sentences what Orquestra does.
2. Find out what the person has: only Claude, only Codex, or both, and whether they want to track a repository.
3. Go through [What you can turn on or off](#what-you-can-turn-on-or-off) one option at a time: what it does, what it costs, and the default. **Ask whether they want to keep it on.** Do not decide for them.
4. Show what you are about to write and, once they agree, save only the choices that differ from the defaults, in the personal folder described below. If the file already exists, keep what is in it.
5. Ask whether they want the working rules (roles, models, review) saved in their `CLAUDE.md` or `AGENTS.md`. Write there only after a yes.
6. Check with `orq executor` and `orq vagas`, then summarize what is on.

Do not launch tasks, configure a repository, or change hooks unless the person asks.

## The idea

| Role | Who | What they do |
| --- | --- | --- |
| Orchestrator | Claude | Decides, writes the brief, reviews the diff, integrates, and reports |
| Executor | Codex | Writes code, tests, fixes, and gathers data |
| Owner | You | Say what you want and approve anything risky or irreversible |

The most expensive model spends little because it only decides and reviews. Long work goes to the executor. The `orq` board records what is in progress, so no chat depends on another chat's memory.

Only have one of the two? The board, messages, and dashboard are still useful. Automatic launching (`orq lancar` and `orq tarefa pronta`) works only with Codex.

## The life of a task

```bash
# 1. Create the task with a brief (the command prints its number)
orq tarefa nova "Fix the cart total" --executor codex --brief brief.md

# 2. See who should execute and whether a slot is free
orq executor
orq vagas

# 3. Mark it ready: Orquestra launches it when a slot opens
orq tarefa pronta 12 --dir ~/projects/shop --peso pesado --pr-novo --branch fix/cart

# 4. Wait for it to finish
orq esperar --feita 12 --timeout 6h

# 5. Read the diff and the result, then approve it or send it back
orq tarefa revisada 12
orq tarefa voltou 12 --motivo "the empty cart was not tested"
```

`--peso` is the weight: `leve` (light) or `pesado` (heavy).

To launch right away without creating the task first, use `orq lancar codex --brief brief.md --dir ~/projects/shop --leitura --esperar`. The modes are `--leitura` (read only), `--pr-novo` (new PR), and `--pr N` (change an existing PR). See [LANCAR.md](LANCAR.md).

"Finished" does not mean "correct". The orchestrator reads the diff and the proof before marking a task as reviewed.

## What goes in the brief

The executor has not seen your conversation. A good brief fits on one page:

```markdown
# Fix the cart total

Goal: the total must apply the discount only once.
Context: the error appears with two coupons; see src/cart.py.
Scope: the calculation only. Do not touch the page or the database.
Done when: there is a test with two coupons and the suite passes.
Proof: paste the test command and its output in the result.
```

One task per brief. If you find two goals, create two tasks.

## Which model to use

| Work | Model |
| --- | --- |
| Deciding, writing briefs, reviewing, integrating | Claude's strong model, in the orchestrator chat |
| Complex code, hard fixes, risky changes | `gpt-6.2-sol` (the default) |
| Reading, checking, small and well-defined tasks | `gpt-6-luna` (`--modelo gpt-6-luna`) |

Choose by the cost of a mistake, not only by size. Anything involving money, security, health, or data you cannot recover stays on the strong model and gets a review, even if it is one line.

## Slots

At most three Codex jobs run at once, counting every chat. Usually two can be heavy; the third slot is for light or urgent work, or for a heavy job when the machine has room to spare. Everything else waits in the queue: urgent first, then light, then order of arrival.

The maximum of three is fixed in the code. The load and memory limits that define "room to spare" are in `vagas.json`.

Use `--urgente` only for what cannot wait. If everything is urgent, the queue means nothing.

## Handing over to a new chat

Long conversations cost more with every reply because the history goes along. When a chat grows a lot (we use about 120,000 tokens above where it started), we do this:

1. Finish only the current step.
2. Write a short `PASSAGEM.md` (a handover note): the chat's role, what is done, and what is left, in order.
3. Open a new chat with "Read PASSAGEM.md and continue from the first pending item".

This is a habit, not an installed feature: this repository does not include an automatic size warning. If you like it, ask your agent to add the rule to your `CLAUDE.md` or `AGENTS.md`.

## What you can turn on or off

Your choices live in `~/Library/Application Support/Orquestra/config/` (or `$ORQUESTRA_HOME/config/`). They take priority over the repository's `config/` folder and survive a reinstall.

### Saving quota: `executor.json`

Write only the keys you want to change; the rest keep their defaults.

| Question | Key | Default | To change it |
| --- | --- | --- | --- |
| Hold the strong model back when Codex quota is being used too fast? | `ritmo_folga` | `1.5`: holds when usage passes 1.5 times what is expected at that point of the week (and has reached 20%). Urgent work and `luna` continue | `0` turns it off; a lower number holds sooner |
| Stop after many rounds on the same case? | `max_ajustes` | `2`: from "Ajuste 3" (adjustment 3) in the title onward, the brief needs a line starting with `Rumo decidido:` (chosen direction) | `0` turns it off |
| Summarize Codex history in long sessions? | `codex_compactar_tokens` | `150000`: asks Codex to compact at that size. The setting is sent, but we have not yet seen it act in a real session | `0` turns it off |
| Use the light Codex model? | `luna_para_sol` | `false`: `luna` works normally | `true` sends everything to `sol`, which uses more quota |
| How much of each weekly quota to use? | `claude_usado_teto`, `codex_usado_teto` | `90` and `95` (% used) | Lower them to keep a reserve |
| When to split the queue between Claude and Codex? | `fila_muita` | `4` tasks | Raise it to split less often |

Example for someone who wants a larger Codex reserve and no limit on rounds:

```json
{
  "codex_usado_teto": 80,
  "max_ajustes": 0
}
```

`orq executor` answers `codex`, `codex+` (Codex has quota to spare and can also review), `claude`, or `os-dois` (both). The command does not open Claude sessions; the orchestrator acts on the answer. While the answer is `claude`, tasks marked with `orq tarefa pronta` wait, except urgent ones.

### Other files

`ocioso.json` and `teto_orquestrador.json` also accept only the keys you change; create the file if it does not exist. For `vagas.json` and the others, copy the **whole** file from `config/` before editing: your copy replaces the original and missing keys are not filled in.

| Question | Where | Default |
| --- | --- | --- |
| Track a repository's PRs and releases? | `projetos.json`, starting from `projetos.exemplo.json` | Off |
| With a repository configured, use free slots to launch PR fixes automatically? **This spends quota without you asking** and relies on records and a review script from our own workflow, which are not in this repository. We suggest turning it off to begin with | `ocioso.json`: `{"ligado": false}` turns it off; `max_ajustes_dia_pr` sets the limit per PR | On, up to 2 fixes per PR per day |
| Let Orquestra commit, push, and open PRs for what Codex produces? | `publicar_remoto` and `commit_pelo_orquestra` in the project; see [LANCAR.md](LANCAR.md) | Pushes only when `repo` is configured and matches `origin` |
| Open the ChatGPT app when launching Codex? | `abrir_app_chatgpt` in `vagas.json` | On |
| Require a less busy machine for the third slot? | `fator_carga_5m`, `fator_carga_1m`, `memoria_livre_min_pct` in `vagas.json` | `0.7`, `0.8`, `25` |
| Get a warning when a task uses too much? | `teto_orquestrador.json`: `{"ligado": false}` turns it off; limits are in [ADVANCED.md](ADVANCED.md) | On |
| Show Claude session activity on the dashboard? | Optional hook, in [HOOKS.md](HOOKS.md) | Off |

## Rules that save us work

- One task, one brief, one result.
- Two executors never touch the same files at the same time.
- Ask for proof (command and output), not just "done".
- The second time the same case comes back, stop and rethink the brief.
- Publishing, deleting, and spending money need your approval.
