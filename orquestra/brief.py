"""Template de brief da skill orquestrar + diário do projeto."""
import os
import re
from datetime import datetime

from . import config, db

SECOES = ["Objetivo", "Skills obrigatórias", "Arquivos e área", "Regras invioláveis", "Critério de pronto", "Testes a rodar", "Onde escrever o resultado"]


def esforco(nivel, mecanico=False):
    """Esforço de raciocínio sugerido pela hierarquia (esforço também é custo)."""
    return "low" if mecanico or nivel <= 1 else "padrão" if nivel == 2 else "alto"


def novo(titulo, nivel=2, projeto="", mecanico=False, tipo=""):
    incluir_casos = tipo in ("codigo", "conserto", "bug") and not mecanico
    mecanico = mecanico or nivel <= 1 or tipo in ("leitura", "script")
    incluir_opcoes = tipo == "decisao"
    ponytail = "ponytail (ultra — trabalho mecânico)" if mecanico else "ponytail (full)"
    rev = "O orquestrador revisa o diff antes de qualquer merge ou ação externa." if nivel >= 2 else "Entregue o relatório; o orquestrador confere."
    testes_de_casos = "- Cada caso e cada contraexemplo vira teste; rode os testes novos SEM o conserto e cole a prova de que ficam vermelhos.\n" if incluir_casos else ""
    secoes_codigo = """## Casos que têm de funcionar
[PREENCHER: entradas reais (ids, telas, comandos) e o resultado esperado de cada; procure os vizinhos do caso que disparou o pedido]
## Não pode quebrar
[PREENCHER: ≥ 3 contraexemplos — comportamentos parecidos que devem continuar iguais]
## Retornos anteriores da revisão
[PREENCHER: consulte `orq retrabalho --dias 7 --json`; cite motivos de retornos do mesmo tipo que este brief deve prevenir, ou registre "nenhum retorno relevante"]
## Regras do dono que valem aqui
[PREENCHER: copie o texto das regras (memória/PASSAGEM), não cite de memória]
""" if incluir_casos else ""
    secoes_decisao = "## Opções [PREENCHER: 2–3 opções com números, custo e risco; o que o dono já decidiu sobre isso]\n" if incluir_opcoes else ""
    return f"""# [ID] — {titulo}

Nível {nivel} · projeto: {projeto or '[PREENCHER]'} · criado em {datetime.now():%d/%m/%Y %H:%M}

## Objetivo
[PREENCHER: uma frase — o que muda no mundo quando isso estiver pronto]

## Skills obrigatórias
- Use: {ponytail}, karpathy-guidelines (mudança cirúrgica, suposições declaradas, critério verificável) e ponytail-review antes de entregar.
- Esforço sugerido: **{esforco(nivel, mecanico)}** (nível {nivel}: {'mecânico, esforço baixo' if mecanico else 'esforço padrão' if nivel == 2 else 'desenho/revisão de risco, esforço alto'}).

## Arquivos e área
[PREENCHER: referências arquivo:linha dos trechos relevantes e o que há em cada um; pastas/arquivos que pode mexer e os que NÃO pode; branch/worktree próprio]
No início da sessão, rode `orq sessao` para ver data, hora e paradas do zelador (`--marcar` grava a rodada do dia).
{secoes_codigo}{secoes_decisao}

## Regras invioláveis
- Produção só leitura; nunca imprimir tokens, senhas ou dados de comprador. Em lançamento pelo `orq`, não faça git add/commit/push/merge/rebase nem crie PR; o Orquestra cuida disso após conferir o diff. {rev}
- Para encerrar processos em segundo plano da sessão, use `orq encerrar-fundo self` (ou `orq encerrar-fundo <session_id>`), sem repetir o caminho do executável.
- Nunca dois executores escrevendo os mesmos arquivos.
- [PREENCHER: regras específicas do projeto]

## Critério de pronto
[PREENCHER: verificável — comando que passa, tela que mostra X, número que bate]

## Testes a rodar
- [PREENCHER: suíte do projeto]
{testes_de_casos}- Todo teste que cita o que for mexido: `git grep -l "<id/carimbo/rota mexida>" -- '*test*'` e rodar os que aparecerem.

## Onde escrever o resultado
- Resultado em 3 linhas: `orq tarefa feita <id> --resultado "…"` (nível 1–2 vai para revisão).
- Teste vermelho, diff incompleto ou erro seu NÃO é bloqueio: continue iterando até o critério de pronto. `orq tarefa bloqueada <id> --tipo acesso|dono|dependencia|cota|externo --motivo "…"` só quando algo fora do seu alcance impede seguir; nunca abandonar calado. A 1ª linha `BLOQUEADO:` do RESULTADO também exige `[tipo]` externo (`BLOQUEADO: [dono] …`); sem ele a Orquestra relança com "continue".
- Ao iniciar e mudar de fase: `orq tarefa etapa <id> "…"`; em trabalho demorado: `orq pulso "progresso"`.
- Se acompanhar outra tarefa longa: `orq esperar --feita <id> --timeout 6h` (ajuste à duração esperada). Se houver alerta TRAVADA, examine o log e a última etapa antes de relançar.
"""


def validar(texto):
    """Lista o que falta no brief: seções ausentes e campos [PREENCHER] sobrando."""
    faltam = [s for s in SECOES if not re.search(r"^##\s*" + re.escape(s), texto, re.M)]
    return {"secoes_ausentes": faltam, "por_preencher": len(re.findall(r"\[PREENCHER", texto)), "ok": not faltam and "[PREENCHER" not in texto}


def diario(linha, arquivo=None):
    if not linha.strip():
        raise ValueError("linha vazia")
    if arquivo:
        caminho = os.path.expanduser(arquivo)
    else:
        caminho = os.path.join(config.casa_orquestra(), "diario", datetime.now().strftime("%Y-%m-%d") + ".md")
    os.makedirs(os.path.dirname(caminho) or ".", exist_ok=True)
    novo_arq = not os.path.exists(caminho)
    with open(caminho, "a", encoding="utf-8") as f:
        if novo_arq and not arquivo:
            f.write("# Diário — %s\n\n" % datetime.now().strftime("%d/%m/%Y"))
        f.write("- %s %s\n" % (datetime.now().strftime("%H:%M"), " ".join(linha.split())))
    with db.conectar() as con:
        db.evento(con, "diario", linha[:200])
    return caminho
