# PASSAGEM — Orquestra (sessão de construção do app/painel)

Papel: construir e manter o Orquestra (Python 3.9 stdlib, painel web em 127.0.0.1:4747, app Mac via swiftc). Repo git local (sem remote).
Reporta ao chat-mãe Ferramentas (`local_6da0d1c8…`, arquivada — repassar via Ferramentas (continuação) `local_700be089…`) e ao Orquestrador do painel Seller Turbo (`local_c0d2098c…`).
Regras: só stdlib; commits com `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`; testes isolados (tests/base.py); instalar com `bash scripts/instalar.sh`; capturas por Chrome headless (tela do Mac apagada); nunca ler credencial/keychain/token do dono.

## Pronto (último commit 82eb653, 232 testes)
v1/v2, cotas estimadas, v3 (tarefa por executor, custo por papel, Esperando você, resumo do dia, WKUIDelegate alert/prompt), `orq ponte` (WhatsApp; token só no Keychain), contexto/passagem lidos do hook passar-vez e PASSAGEM.md, quadro de trabalhos (`orq status --json`, /api/status, status.json, Concluídos hoje).

## Pendente (em ordem)
1. Aguardar resposta do Orquestrador do painel sobre a regra de "terminado" sem conferência no diário (hoje no_ar/mesclado nunca terminam) e sobre quem arquiva (o Orquestra só lista `arquivar` e registra com `orq arquivada`).
2. Conferir `orq ponte` contra o painel real quando o PR qa/orquestra-whatsapp estiver no ar e o token estiver no Keychain (serviço orquestra-ponte).
3. Markdown cru nas "últimas frases" (** e [](...)) na Visão: limpar na exibição.
4. Diálogos do app Swift (alert/prompt/confirm) e o botão Copiar passagem nunca foram vistos na tela real (Mac com tela apagada).
5. Fixadas: o app não expõe "fixada" nos arquivos lidos; hoje só via `orq status --fixadas`.

Diário/registro: git log do repo; relatórios nas mensagens para Ferramentas.
