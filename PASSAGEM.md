# PASSAGEM — Orquestra (sessão de construção do app/painel)

Papel: construir e manter o Orquestra (Python 3.9 stdlib, painel web em 127.0.0.1:4747, app Mac via swiftc). Repo git local (sem remote).
Reporta ao chat-mãe Ferramentas (`local_6da0d1c8…`, arquivada — repassar via Ferramentas (continuação) `local_700be089…`) e ao Orquestrador do painel Seller Turbo (`local_c0d2098c…`).
Regras: só stdlib; commits com `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`; testes isolados (tests/base.py); instalar com `bash scripts/instalar.sh`; capturas por Chrome headless (tela do Mac apagada); nunca ler credencial/keychain/token do dono.

## Pronto (último commit 2d88068, 235 testes)
v1/v2, cotas estimadas, v3 (tarefa por executor, custo por papel, Esperando você, resumo do dia, WKUIDelegate alert/prompt), `orq ponte` (WhatsApp; token só no Keychain), contexto/passagem lidos do hook passar-vez e PASSAGEM.md, quadro de trabalhos (`orq status --json`, /api/status, status.json, Concluídos hoje).

## Pendente (em ordem)
1. PEDIDO DO DONO (08/11 03:20, via Orquestrador do painel Seller Turbo `local_c0d2098c-63e2-44ef-ab6b-064b21ddf1e2`): o dono não sabe "a hora de abrir o chat novo, aonde colar e qual chat arquivar". Ele não cola nem decide nada. Responder ao `local_c0d2098c…` com o commit.
   a) Aviso de passagem com 3 estados, SEM botão "Copiar passagem" (remover o botão e o /api/passagem da UI):
      - "<chat> passou de 300 mil; ele mesmo está criando a sessão nova" (o hook passar-vez já manda o chat criar; estado em `~/.claude/passar-vez/<session_id>.json`, só LER).
      - Existe sessão nova vinda dele (`startedBy`/campo equivalente nos `local_*.json` do app, ou prompt "Leia …PASSAGEM…" como 1º prompt): "<chat> passou a vez para <nova> às HH:MM" com link `claude://claude.ai/epitaxy/local_<id>` da nova; o velho entra em `arquivar` do `orq status` (motivo "passou a vez") MESMO protegido por papel; só `--fixadas` continua valendo. Hoje "Seller Turbo continuação" (434 mil) já passou a vez para `local_c0d2098c` ~02:35: deve aparecer neste estado.
      - >30 min no 1º estado sem sessão nova: "<chat> não passou a vez; abra o chat e clique no card" com link para o chat (único caso que pede o dono).
   b) "N gate(s) falhando" é alarme falso (runs de PR fora da vez #285/#286/#287: release-gate recusa com "exige a suíte completa: rotule o PR com fila:vez"). `sellerturbo.gates_falhos`: contar só quando Release tests 1/2 ou 2/2 falharam (conclusion failure) ou o run é de PR com rótulo fila:vez; ignorar cancelled e as recusas "exige a suíte completa".
   c) Testes dos 3 estados e do filtro de gates; instalar; commit; reportar.
2. PEDIDO DO DONO (08/11 03:30, via `local_c0d2098c…`): o arquivamento virou função do Orquestra. Tarefa agendada `orquestra-arquivador` (a cada 30 min; `~/.claude/scheduled-tasks/orquestra-arquivador/SKILL.md`) lê `arquivar` do `orq status --json`, chama archive_session, roda `orq arquivada` e arquiva a própria rodada. Para o Orquestra: (a) cartão "Arquivador" no painel: última rodada (hora), arquivadas, puladas com motivo, próxima rodada, alerta se >70 min sem rodada; subcomando `orq arquivador-erro "<linha>"` (a tarefa chama quando o status falha); (b) sessões das rodadas do arquivador (título da tarefa) não entram no quadro nem em "Esperando você"; (c) medir e mostrar no painel o tempo do `orq status --json` (meta < 1 s); toda rodada da skill auto-melhoria deve ler o log de arquivadas/puladas, o tempo do status e os falsos "esperando dono" e propor ajustes de regra. Testar, commitar e responder ao `local_c0d2098c…`.
3. Aguardar resposta do Orquestrador do painel sobre quem arquiva (o Orquestra só lista `arquivar` e registra com `orq arquivada`); o quadro de trabalhos (commit 2d88068) já corrigiu PR por ramo/`gh pr create`, etapas pela fonte, sem proteção por modelo e regra de terminado por repositório.
4. Conferir `orq ponte` contra o painel real quando o PR qa/orquestra-whatsapp estiver no ar e o token estiver no Keychain (serviço orquestra-ponte).
5. Markdown cru nas "últimas frases" (** e [](...)) na Visão: limpar na exibição.
6. Diálogos do app Swift e a Visão nunca foram vistos na tela real (Mac com tela apagada).

Diário/registro: git log do repo; relatórios nas mensagens para Ferramentas.
