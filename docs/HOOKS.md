# Pulso automático das sessões Claude (hooks)

O `scripts/hook-pulso.sh` registra, a cada ferramenta usada e a cada fim de turno, um pulso no quadro
(`claude:<sessão>` · projeto · modelo · ferramenta · hora). É rápido (espera o banco no máximo 1 s),
silencioso e **sempre sai com código 0**: nunca bloqueia nem faz falhar a ferramenta.

O Orquestra **não edita** o seu `~/.claude/settings.json`. Para ligar, junte este trecho ao arquivo
(se já existir a chave `hooks`, acrescente os dois itens às listas `PostToolUse` e `Stop`):

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "*",
        "hooks": [
          { "type": "command", "command": "$HOME/Library/Application Support/Orquestra/runtime/scripts/hook-pulso.sh" }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          { "type": "command", "command": "$HOME/Library/Application Support/Orquestra/runtime/scripts/hook-pulso.sh" }
        ]
      }
    ]
  }
}
```

Se o seu Claude Code não expandir `$HOME` no comando, troque pelo caminho completo
(`/Users/<você>/Library/Application Support/Orquestra/runtime/scripts/hook-pulso.sh`).

Teste sem ligar nada:

```bash
echo '{"session_id":"abcdef123456","cwd":"/tmp/meu-projeto","tool_name":"Bash","hook_event_name":"PostToolUse"}' \
  | "$HOME/Library/Application Support/Orquestra/runtime/scripts/hook-pulso.sh"; echo "saiu com $?"
orq ao-vivo | head
```

O hook só lê o JSON do stdin e grava `agente`, `hora` e a nota (projeto · modelo · ferramenta).
Não grava o comando executado nem o conteúdo de arquivos.
