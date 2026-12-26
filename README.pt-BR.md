[English](README.md)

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

## Como usar

Leia o [guia de uso](docs/COMO-USAR.md): como trabalhamos no dia a dia e o que você pode ligar ou desligar. Ou peça ao seu Claude ou Codex, na pasta clonada:

> Leia docs/COMO-USAR.md, me explique as opções e pergunte quais quero deixar ligadas.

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

Configuração avançada: [docs/ADVANCED.md](docs/ADVANCED.md).

## Outros

- Hook de pulso das sessões Claude (opcional): `docs/HOOKS.md`.
- Ponte com o painel (opcional): endereço em `ORQUESTRA_PONTE_URL` ou em `ponte_url.txt` na pasta do Orquestra; token só no Keychain.
- Coletores nunca leem `auth.json`, `.env` ou tokens.
- Mantenedores: `scripts/publicar-github.sh [--seco]` publica só o código, sem o histórico local.

## Criador

Criado por **Alexandre Castione** ([@alecastione-code](https://github.com/alecastione-code)), 2026.
Ideia, produto e direção: Alexandre Castione. Desenvolvido com Claude (Anthropic) e Codex (OpenAI) como executores.

## Licença e crédito

Licença Apache 2.0 (`LICENSE`). Pode usar, modificar e melhorar, inclusive comercialmente, **desde que mantenha o crédito ao criador**: toda cópia ou versão derivada precisa levar o arquivo `NOTICE` com "Criado por Alexandre Castione" e indicar o que foi modificado.

© 2026 Alexandre Castione.
