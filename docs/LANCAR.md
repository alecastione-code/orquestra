# Lançar Codex pelo Orquestra

`orq lancar codex` registra a tarefa, respeita as vagas, guarda PID e log e lê o arquivo de resultado ao fim. Use `--esperar` para receber a linha final no chat que lançou; `--avisar NOME` também manda `orq msg`.

| Antes (`lanca-*.sh`) | Agora |
| --- | --- |
| Leitura com luna, sem worktree | `orq lancar codex --brief brief.md --modelo gpt-6-luna --dir /repo --leitura --esperar` |
| PR novo em branch nova | `orq lancar codex --brief brief.md --modelo gpt-6-sol --dir /repo --pr-novo --branch fix/exemplo --esperar` |
| Ajuste de PR existente | `orq lancar codex --brief brief.md --modelo gpt-6-sol --dir /repo --pr 123 --esperar` |
| Urgente, terceira vaga | `orq lancar codex --brief brief.md --modelo gpt-6-sol --dir /repo --leitura --urgente --esperar` |

`--resultado ARQ` define o arquivo de entrega; o padrão é `<pasta de execução>/<nome do brief>-RESULTADO.md`. `--sandbox` aceita o modo do Codex e usa `danger-full-access` por padrão. `--projeto` associa a tarefa ao projeto do quadro. O uso antigo com `--brief --modelo --dir` continua válido.

O Codex lançado recebe `~/.local/bin` no início do `PATH` (Node local). Para worktrees irmãos, compartilhe dependências com `ln -s ../meu-app/node_modules ../wt-NOME/node_modules` (se ainda não existir); rode os comandos a partir do worktree. Se o projeto define `prova_pr` em `projetos.json` (`comando` e `saida`, regex), em PR novo ou ajuste o resultado só vai para revisão se incluir esse comando, a saída pedida e `Exit code: 0`; sem essa evidência, a tarefa fica BLOQUEADA automaticamente.

Vagas: até dois Codex pesados podem rodar ao mesmo tempo. A terceira vaga aceita tarefas leves ou urgentes; a fila prioriza urgente, depois leve, depois ordem de chegada. Carga pesada fora do Codex (`release-local.sh` e `Runner.Worker`, chaves `processos_pesados` em `config/vagas.json`; pai e filhos do mesmo script contam 1) não ocupa vaga nem muda o máximo de 3, mas bloqueia o pesado: ele só entra se Codex ativos + pesados de fora < 2, e a terceira vaga pesada exige zero pesados de fora; `orq vagas` mostra a linha "fora do Codex" e o motivo. `orq jobs` (só leitura, `--json`) lista scripts `cadeia-*`, `vigia-rev-*`, `release-local` e o runner da fila do projeto em segundo plano, marca "solto" (ppid 1) e "vencido" (solto e log parado há `job_vencido_s`, 2 h); e mostra "encerra em ~Xh" nos vencidos elegíveis. `orq jobs --encerrar-vencidos [--seco]` encerra (SIGTERM no grupo ou no pid e descendentes, SIGKILL após 10 s) só job solto, com log, parado há `job_encerrar_s` (6 h), fora de `jobs_nunca_encerrar` e visto como vencido numa rodada anterior há 30 min (tabela `jobs_vistos`); `--seco` só lista. O servidor roda isso a cada 15 min; o arquivo `~/Library/Application Support/Orquestra/jobs-encerrar.off` desliga. O arquivamento automático de chat sem PR só ocorre com 12 h de ociosidade. Leitura tem peso leve por padrão. Um resultado iniciado com `BLOQUEADO` bloqueia a tarefa; com modo ou `--resultado`, arquivo ausente também bloqueia (no uso antigo só marca a etapa "terminou (rc X)"); os demais resultados ficam aguardando revisão.
