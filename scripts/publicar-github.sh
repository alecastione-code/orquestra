#!/bin/bash
# Publica SÓ o código no GitHub, sem o histórico local (diário, PASSAGEM, briefs e dados do projeto acompanhado ficam no git local).
#   scripts/publicar-github.sh --seco   monta a árvore limpa num diretório temporário, confere, testa numa máquina "nova"
#                                       (HOME temporário) e mostra o que entraria. Não toca em clone nem em rede.
#   scripts/publicar-github.sh          o mesmo + commit "Sincroniza com <sha>" num clone separado por cima do origin/main.
#                                       NÃO dá push: imprime o comando.
set -euo pipefail
SECO=0; [ "${1:-}" = "--seco" ] && SECO=1
RAIZ="$(cd "$(dirname "$0")/.." && pwd)"
cd "$RAIZ"
SHA="$(git rev-parse --short HEAD)"
CLONE="${ORQUESTRA_PUBLICAR_DIR:-$HOME/Library/Caches/orquestra-publicar}"
ORIGEM="$(git remote get-url origin)"

# LISTA PERMITIDA (regex sobre o caminho relativo). Só arquivos versionados entram.
PERMITIDOS='^(orquestra/.*\.py|web/[^/]+|tests/.*\.(py|html)|bin/orq|app/Orquestra\.swift|scripts/(instalar|hook-pulso|publicar-github)\.sh|config/[a-z]+\.exemplo\.json|config/(energia|espera|pesos|precos|vagas|melhorias_ignorar)\.json|logo/.*|docs/(HOOKS|LANCAR|ADVANCED|COMO-USAR|USAGE)\.md|README(\.pt-BR)?\.md|LICENSE|NOTICE|\.gitignore|\.github/workflows/[a-z0-9-]+\.yml)$'
# Nunca, em hipótese alguma (dados, config local e teste do freio-mac, que é script só desta máquina).
PROIBIDOS='auditoria[-_]20261122|(^|/)(projetos\.json|planos\.json|PASSAGEM[^/]*|diario[^/]*|briefs[^/]*|RESULTADO[^/]*|.*\.db|\.env|auth\.json|test_freio_mac\.py)$'
# Dados do dono/projeto no conteúdo (LICENSE, NOTICE e README podem citar o autor).
VAZAMENTO='seller.?turbo|shopee|mercado ?livre|iglobal|claude-lote|/Users/|alecastione'

STAGE="$(mktemp -d)/orquestra"; mkdir -p "$STAGE"
FAKEHOME="$(mktemp -d)"
trap 'rm -rf "$(dirname "$STAGE")" "$FAKEHOME"; [ -n "${SRV:-}" ] && kill "$SRV" 2>/dev/null || true' EXIT

echo "→ montando a árvore limpa ($SHA)"
git ls-files -z | while IFS= read -r -d '' f; do
  if [[ "$f" =~ $PERMITIDOS ]] && ! [[ "$f" =~ $PROIBIDOS ]]; then
    mkdir -p "$STAGE/$(dirname "$f")"; cp -p "$f" "$STAGE/$f"
  fi
done
( cd "$STAGE" && find . -type f | sed 's#^\./##' | sort ) > "$FAKEHOME/lista.txt"

echo "→ conferindo a lista permitida"
while IFS= read -r f; do
  if ! [[ "$f" =~ $PERMITIDOS ]] || [[ "$f" =~ $PROIBIDOS ]]; then echo "RECUSADO: arquivo fora da lista: $f" >&2; exit 1; fi
done < "$FAKEHOME/lista.txt"

echo "→ procurando dados do dono/projeto no conteúdo"
if ( cd "$STAGE" && grep -rIinE "$VAZAMENTO" --exclude=LICENSE --exclude=NOTICE --exclude=README.md --exclude=README.pt-BR.md --exclude=publicar-github.sh . ) > "$FAKEHOME/achados.txt"; then
  echo "RECUSADO: dados do dono/projeto na árvore a publicar:" >&2; head -20 "$FAKEHOME/achados.txt" >&2; exit 1
fi

echo "→ testando numa máquina nova (HOME temporário, sem config do dono)"
( cd "$STAGE" && HOME="$FAKEHOME" ORQUESTRA_HOME="$FAKEHOME/orq" ORQUESTRA_SEM_GH=1 ORQ_TAREFA= ORQ_AGENTE= CI=1 python3 -m unittest discover -s tests ) > "$FAKEHOME/testes.txt" 2>&1 \
  || { tail -20 "$FAKEHOME/testes.txt" >&2; echo "RECUSADO: testes falharam na árvore limpa" >&2; exit 1; }
tail -3 "$FAKEHOME/testes.txt"
HOME="$FAKEHOME" ORQUESTRA_HOME="$FAKEHOME/orq" "$STAGE/bin/orq" --help >/dev/null || { echo "RECUSADO: orq --help falhou" >&2; exit 1; }
echo "   orq --help ok"
PORTA=$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')
( cd "$STAGE" && HOME="$FAKEHOME" ORQUESTRA_HOME="$FAKEHOME/orq" ORQUESTRA_SEM_GH=1 PYTHONPATH="$STAGE" exec python3 -c "
from orquestra import servidor
servidor.criar($PORTA).serve_forever()" ) >/dev/null 2>&1 &
SRV=$!; disown
OK=0; for i in 1 2 3 4 5 6 7 8 9 10; do curl -fs "http://127.0.0.1:$PORTA/api/visao" >/dev/null && { OK=1; break; }; sleep 1; done
kill "$SRV" 2>/dev/null || true; SRV=""
[ "$OK" = 1 ] || { echo "RECUSADO: servidor não subiu na árvore limpa" >&2; exit 1; }
echo "   servidor de pé em 127.0.0.1:$PORTA (sem projetos.json) ok"

echo "→ arquivos que entrariam ($(wc -l < "$FAKEHOME/lista.txt" | tr -d ' ')):"
cat "$FAKEHOME/lista.txt"
if [ "$SECO" = 1 ]; then echo "(--seco: nada foi enviado nem clonado)"; exit 0; fi

echo "→ clone de publicação: $CLONE"
if [ -d "$CLONE/.git" ]; then git -C "$CLONE" fetch -q origin && git -C "$CLONE" checkout -q -B main origin/main
else mkdir -p "$(dirname "$CLONE")"; git clone -q "$ORIGEM" "$CLONE"; fi
find "$CLONE" -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} +
cp -Rp "$STAGE/." "$CLONE/"
git -C "$CLONE" add -A
if git -C "$CLONE" diff --cached --quiet; then echo "nada novo para publicar"; exit 0; fi
git -C "$CLONE" commit -q -m "Sincroniza com $SHA"
echo "✓ commit pronto em $CLONE. Para publicar:"
echo "   git -C \"$CLONE\" push origin main"
