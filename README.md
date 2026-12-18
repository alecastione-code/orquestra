<p align="center"><img src="logo/orquestra-256.png" width="128" alt="Logo do Orquestra"></p>

# Orquestra

Orquestrador universal para trabalhar com agentes de IA em qualquer projeto: **o Claude orquestra** (decide, escreve o brief, revisa, integra) e **o Codex executa** (programa, testa, levanta dados). O Orquestra é o quadro comum dos dois: tarefas, quem pegou cada uma, mensagens entre agentes, cotas e custos, mais um painel local. Só stdlib, sem internet obrigatória.

- **Quadro `orq`** (linha de comando): tarefas, pulsos, cotas, `orq lancar codex --brief … --dir …`, `orq tarefa pronta N --dir D --peso leve|pesado` (despacho automático de tarefa nova com brief e executor Codex), `orq executor`, `orq vagas`, `orq esperar`, `orq status`.
- **Painel** em http://127.0.0.1:4747: visão geral, ao vivo, tarefas, conversa, custos, métricas, melhorias e a aba do projeto acompanhado.
- **Projeto acompanhado** (opcional): PRs abertos e gates, últimos deploys e fila de merges de um repositório GitHub, lidos por `gh` em modo leitura.

## Instalação (macOS)

Requisitos:

- macOS 12+ com `python3` (3.9+) e as Command Line Tools (`xcode-select --install`, para compilar o app com `swiftc`).
- `git`.
- `gh` (GitHub CLI), logado com `gh auth login`, para a aba do projeto acompanhado (opcional).
- `claude` e/ou `codex` (opcionais): o Orquestra lê as sessões e os logs que eles gravam em `~/.claude` e `~/.codex`.

Passo a passo:

```bash
git clone https://github.com/alecastione-code/orquestra.git
cd orquestra
scripts/instalar.sh          # runtime em ~/Library/Application Support/Orquestra, `orq` em ~/.local/bin, LaunchAgent do servidor
export PATH="$HOME/.local/bin:$PATH"   # se ainda não estiver no PATH
orq --help
open http://127.0.0.1:4747
```

Testes: `python3 -m unittest discover -s tests`.

## Custos e CI

Os custos são estimativas baseadas em `config/precos.json`. Mantenha `vigencia` atualizada e, se necessário, defina `validade_dias` (padrão: 60); o Orquestra avisa uma vez quando a tabela envelhece (`ORQUESTRA_PRECOS_AVISO=0` desliga o aviso). `orq precos` mostra a vigência, idade, fonte e modelos sem preço vistos nos últimos 7 dias. A suíte roda no GitHub Actions em cada push e pull request para `main`.

Tudo o que é seu fica fora do repositório, em `~/Library/Application Support/Orquestra` (banco `orquestra.db`, `config/`, logs). Variáveis de ambiente trocam os caminhos (`ORQUESTRA_HOME`, `ORQUESTRA_DB`, `ORQUESTRA_LOGS_CODEX`, `ORQUESTRA_PROJETOS`, `ORQUESTRA_REPO`…).

## Acompanhar um projeto

Sem configuração o Orquestra roda normalmente, só sem a aba do projeto. Para acompanhar um repositório:

```bash
mkdir -p "$HOME/Library/Application Support/Orquestra/config"
cp config/projetos.exemplo.json "$HOME/Library/Application Support/Orquestra/config/projetos.json"
$EDITOR "$HOME/Library/Application Support/Orquestra/config/projetos.json"
orq projeto ver            # PRs, gates e deploys do primeiro projeto (ou: orq projeto ver <nome>)
```

Campos de cada projeto em `projetos.json`: `nome`; `repo` (`dono/repositorio`); `pasta` (onde ficam os logs, a fila e o diário); `fila` (arquivo de log da fila de merges); `runner` (script que roda a fila; o autopiloto religa se morrer); `diario` (arquivo de passagem/diário); `chat_orquestrador` (regex de títulos de chats orquestradores, que nunca são arquivados); `tarefa_rodada` (tarefa agendada que arquiva chats); `prefixos_ramo` (regex dos ramos que contam como trabalho); `rotulo_vez` e `gate_suite` (regras do gate da fila); `chat_fale_aqui` (prefixo do título do chat que fala com você); `tarefa_orquestrador` (tarefa agendada da rodada do orquestrador); `runner_ci` (prefixo da pasta do actions-runner local); `qa` e `causas` (pasta e causas conhecidas das medições de efeito); `prova_pr` (`comando` e `saida`, regex da prova de teste verde exigida no resultado de um PR; sem o campo, nenhuma prova é exigida); `regras_brief` (lista opcional de regras fixas acrescentadas ao brief ao lançar uma tarefa). O painel serve o projeto em `/api/projeto/<nome>`. O `projetos.json` nunca é versionado.

`dirs_escrita` é uma lista opcional de pastas adicionais (caminhos absolutos) que o Codex pode gravar com `workspace-write`.

Configs de preço e plano: copie `config/planos.exemplo.json` e `config/notificacao.exemplo.json` para `…/Orquestra/config/` sem o `.exemplo` e ajuste.

## Outros

- Hook de pulso das sessões Claude (opcional): `docs/HOOKS.md`.
- Ponte com o painel (opcional): endereço em `ORQUESTRA_PONTE_URL` ou em `ponte_url.txt` na pasta do Orquestra; token só no Keychain.
- Coletores nunca leem `auth.json`, `.env` ou tokens.
- Mantenedores: `scripts/publicar-github.sh [--seco]` publica só o código, sem o histórico local.

## Teto por cota

`orq teto [--json]` mostra uso, ritmo e previsão de cada janela de cota, as
cinco tarefas que mais consumiram pontos e a parcela do orquestrador. O vigia
`teto-orquestrador` confere a cada 15 minutos e registra no `teto.json` um
aviso por tipo e chave. Os limites ficam em `config/teto_orquestrador.json`:
percentual por tarefa na janela Claude de 5 h e na semanal, percentual diário
da cota semanal de cada IA, parcela do orquestrador e antecedência do estouro.
Pontos Claude rateados aparecem no relatório, mas só a fatia diretamente
atribuída à tarefa dispara aviso; pontos Codex vinculados à sessão são diretos. Valores em
R$ são equivalentes API apenas para comparação e não acionam avisos.

Os pontos Claude vêm das leituras de cota em `db.cota_consumo`: a diferença
entre leituras é distribuída às tarefas no mesmo dia conforme o equivalente
API de cada lado, como em `custo_total.relatorio`; as linhas Claude de
executor vinculadas à tarefa também recebem sua fatia direta. Na janela de 5 h, a
tarefa direta usa os tokens ponderados do transcript multiplicados pelo fator
calibrado de `estimativa`, o mesmo usado por `db.cotas`. A parcela diária é
pontos do orquestrador divididos pelos pontos Claude consumidos no dia; o
restante corresponde aos executores e uso não atribuído. O estado
`ORQUESTRA_TETO=0` desliga os avisos.

## Criador

Criado por **Alexandre Castione** ([@alecastione-code](https://github.com/alecastione-code)), 2026.
Ideia, produto e direção: Alexandre Castione. Desenvolvido com Claude (Anthropic) e Codex (OpenAI) como executores.

## Licença e crédito

Licença Apache 2.0 (`LICENSE`). Pode usar, modificar e melhorar, inclusive comercialmente, **desde que mantenha o crédito ao criador**: toda cópia ou versão derivada precisa levar o arquivo `NOTICE` com "Criado por Alexandre Castione" e indicar o que foi modificado.

© 2026 Alexandre Castione.
