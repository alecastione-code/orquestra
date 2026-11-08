<p align="center"><img src="logo/orquestra-256.png" width="128" alt="Logo do Orquestra"></p>

# Orquestra

Quadro comum e painel da orquestração (Claude + Codex). Local, sem internet, só stdlib.

- `scripts/instalar.sh` compila o app, instala o runtime, o `orq` (`~/.local/bin/orq`) e o LaunchAgent `com.orquestra.servidor`.
- Painel: http://127.0.0.1:4747 (ou `open ~/Applications/Orquestra.app`).
- Testes: `python3 -m unittest`.
- Regras: ver a skill `orquestrar`. Coletores nunca leem `auth.json`, `.env` ou tokens.

## Criador

Criado por **Alexandre Castione** ([@alecastione-code](https://github.com/alecastione-code)), 2026.
Ideia, produto e direção: Alexandre Castione. Desenvolvido com Claude (Anthropic) e Codex (OpenAI) como executores.

© 2026 Alexandre Castione. Todos os direitos reservados.
