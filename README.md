# Orquestra

Quadro comum e painel da orquestração (Claude + Codex). Local, sem internet, só stdlib.

- `scripts/instalar.sh` compila o app, instala o runtime, o `orq` (`~/.local/bin/orq`) e o LaunchAgent `com.orquestra.servidor`.
- Painel: http://127.0.0.1:4747 (ou `open ~/Applications/Orquestra.app`).
- Testes: `python3 -m unittest`.
- Regras: ver a skill `orquestrar`. Coletores nunca leem `auth.json`, `.env` ou tokens.
