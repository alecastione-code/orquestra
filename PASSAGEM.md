# PASSAGEM — Orquestra (sessão de construção do app/painel)

Papel: construir e manter o Orquestra (Python 3.9 stdlib, painel web em 127.0.0.1:4747, app Mac via swiftc). Repo git local (sem remote).
Reporta ao chat-mãe Ferramentas (`local_6da0d1c8…`, arquivada — repassar via Ferramentas (continuação) `local_700be089…`) e ao Orquestrador do painel Seller Turbo (`local_c0d2098c…`).
Regras: só stdlib; commits com `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`; testes isolados (tests/base.py); instalar com `bash scripts/instalar.sh`; capturas por Chrome headless (tela do Mac apagada); nunca ler credencial/keychain/token do dono.

## Pronto (último commit: ver git log, 250 testes)
v1/v2, cotas estimadas, v3 (tarefa por executor, custo por papel, Esperando você, resumo do dia, WKUIDelegate alert/prompt), `orq ponte` (WhatsApp; token só no Keychain), quadro de trabalhos (`orq status --json`, /api/status, status.json, Concluídos hoje).
08/11: aviso de passagem em 3 estados (criando / passou / não passou; `trabalhos.passagens`, sem botão de copiar nem /api/passagem); quem passou a vez entra em `arquivar` (motivo "passou a vez para <nova>", só depois do 1º turno da nova; detecção por spawnedFrom ou 1º prompt "Leia …PASSAGEM…" de pasta onde a velha trabalhou — cwd/originCwd/writtenRepositories; só fixada, turno rodando ou filha viva seguram) e sai de "Esperando você"; gate "fora da vez" (falha só do release-gate sem rótulo fila:vez não conta); cartão Arquivador (última/próxima rodada, arquivadas, puladas, atraso > 70 min, `orq arquivador-erro`, tempo do `orq status --json`); rodadas do arquivador fora do quadro; deploys numa consulta GraphQL (status 11,7 s → 0,6–0,8 s); skill auto-melhoria lê o cartão (item 7); `ocultar` tira markdown cru (**, `, [texto](url)) das frases exibidas.

## Pendente (em ordem)
1. Trava de filha viva: nenhuma sessão entra em `arquivar` enquanto tiver filha não arquivada e sem `lineageDetached` (o detach_session marca `lineageDetached: true`; `spawnedFrom` fica). Quem arquiva: a tarefa `orquestra-arquivador`. "Seller Turbo continuação" está com estrela no app (isStarred) — o Orquestra não trata estrela como fixada; se o app recusar, decidir se estrela = fixada.
2. `orq ponte` aprovado pelo Ferramentas (id da fila ≤ 40, renovaEm "" e usadoPct numérico). Conferir contra o painel real quando o PR #287 qa/orquestra-whatsapp estiver no ar (08/11 03:50: ainda OPEN) e o token estiver no Keychain (serviço orquestra-ponte).
3. `tests.test_painel_dom.test_faixas_novas_com_dados_nao_tocam_no_dom` falha ~1 em 5 na suíte inteira (já falhava em 93e7b8e; sozinho passa): achar o que muda entre as duas coletas.
4. Diálogos do app Swift e a Visão nunca foram vistos na tela real (Mac com tela apagada).

Diário/registro: git log do repo; relatórios nas mensagens para Ferramentas.

- 08/11 (5aa6b21): quadro ao vivo pula sessões arquivadas e rodadas do `orquestra-arquivador` (eram 4 "Travada" falsas e 18 "esperando dono" falsas). O servidor roda a cópia em `~/Library/Application Support/Orquestra/runtime`: depois de mexer no código, `rsync` do arquivo para lá (ou `scripts/instalar.sh`) e `launchctl kickstart -k gui/$(id -u)/com.orquestra.servidor`.
