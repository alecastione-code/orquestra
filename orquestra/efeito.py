"""Efeito das melhorias: lê a métrica de um cartão (antes e depois) e julga se funcionou. Só leitura."""
import glob
import os
import re
import time
from datetime import datetime, timedelta

from . import config, custos, db, sellerturbo, trabalhos

# id → (título, unidade, melhor_se). As 7 primeiras já existem no `orq metricas` (série semanal); as outras são médias por dia.
METRICAS = {
    "tokens_pr": ("Tokens do orquestrador por PR publicado", "tokens/PR", "menor"),
    "gate_1a": ("Gate verde na 1ª tentativa", "%", "maior"),
    "retrabalho": ("Retrabalho (voltou da revisão)", "%", "menor"),
    "perguntas": ("Intervenções do dono perguntando estado", "por semana", "menor"),
    "tempo_ar": ("Tempo até o ar (abrir → conferido)", "min (mediana)", "menor"),
    "correcoes": ("Correções do dono viraram regra/memória", "memórias/semana", "maior"),
    "passos": ("Passos por tarefa (executores)", "passos/tarefa", "menor"),
    "custo_dia": ("Custo Claude por dia", "R$/dia", "menor"),
    "custo_dia_opus": ("Custo Claude por dia · Opus", "R$/dia", "menor"),
    "custo_dia_sonnet": ("Custo Claude por dia · Sonnet", "R$/dia", "menor"),
    "rodadas_igual_dia": ("Rodadas do orquestrador sem trabalho (igual)", "rodadas/dia", "menor"),
    "minutos_gate": ("Duração do CI/gate", "min/execução", "menor"),
    "minutos_build": ("Duração do build até o ar", "min/deploy", "menor"),
}
DIARIAS = ("custo_dia", "custo_dia_opus", "custo_dia_sonnet", "rodadas_igual_dia", "minutos_gate", "minutos_build")
META_PADRAO = {"gate_1a": 80.0, "retrabalho": 15.0, "perguntas": 0.0}
RODADA = "orquestrador-seller-turbo"        # scheduledTaskId da rodada automática
MELHORIA_MINIMA = 0.10                       # melhora abaixo de 10% da linha de base é ruído

_cache = {"t": 0, "rows": []}
_memo = {}


def melhor_se(metrica):
    return METRICAS.get(metrica, ("", "", "menor"))[2]       # cmd:/tarefa: (contagens) e desconhecidas: menor é melhor


def _dia(d):
    return d.strftime("%Y-%m-%d")


def dias_antes(ts, n=3):
    """Os n dias inteiros antes do dia de `ts` (mais antigo → mais novo)."""
    d0 = datetime.fromtimestamp(ts).replace(hour=0, minute=0, second=0, microsecond=0)
    return [_dia(d0 - timedelta(days=k)) for k in range(n, 0, -1)]


def dias_depois(ts, agora=None):
    """Os dias inteiros depois do dia de `ts` até ontem (vazio se ainda não passou um dia inteiro)."""
    hoje = datetime.fromtimestamp(agora or time.time()).replace(hour=0, minute=0, second=0, microsecond=0)
    d = datetime.fromtimestamp(ts).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    out = []
    while d < hoje:
        out.append(_dia(d)); d += timedelta(days=1)
    return out


def julgar(base, valor, meta, melhor):
    """funcionou: bateu a meta ou melhorou mais de 10% da linha de base; nao_funcionou: não; sem_medida: sem linha de base; aguardando: sem leitura nova."""
    if base is None:
        return "sem_medida"
    if valor is None:
        return "aguardando"
    atingiu = meta is not None and (valor <= meta if melhor == "menor" else valor >= meta)
    ganho = (base - valor) if melhor == "menor" else (valor - base)
    return "funcionou" if atingiu or ganho > MELHORIA_MINIMA * abs(base) else "nao_funcionou"


# ------------------------------------------------------------------ leitura
def _linhas():
    """Linhas de custo Claude dos últimos 40 dias (uma leitura só, cache de 5 min)."""
    if time.time() - _cache["t"] > 300:
        hoje = datetime.now()
        dias = {_dia(hoje - timedelta(days=k)) for k in range(40)}
        _cache.update(t=time.time(), rows=[r for r in custos.linhas(dias) if r["fonte"] == "claude"])
    return _cache["rows"]


def _rodadas_igual():
    """{dia: nº de rodadas sem subagente} das rodadas agendadas do orquestrador (rodada sem subagente = 'igual': saiu sem fazer nada)."""
    out = {}
    for d in trabalhos.sessoes_app(todas=True):
        if d.get("scheduledTaskId") != RODADA:
            continue
        dia = time.strftime("%Y-%m-%d", time.localtime(trabalhos._criado(d)))
        out.setdefault(dia, 0)
        if not glob.glob(os.path.join(config.claude_home(), "projects", "*", d.get("cliSessionId") or "-", "subagents", "*.jsonl")):
            out[dia] += 1
    return out


def por_dia(metrica, dias):
    """{dia: (soma, n)} das métricas diárias; a média é soma/n somados nos dias pedidos (ver `agregar`)."""
    dias, out = set(dias), {}
    if metrica in ("custo_dia", "custo_dia_opus", "custo_dia_sonnet"):
        rows = [r for r in _linhas() if r["dia"] in dias]
        filtro = {"custo_dia": "", "custo_dia_opus": "opus", "custo_dia_sonnet": "sonnet"}[metrica]
        for d in {r["dia"] for r in rows}:
            out[d] = (sum(r["brl"] for r in rows if r["dia"] == d and filtro in (r["modelo"] or "").lower()), 1)
    elif metrica == "rodadas_igual_dia":
        out = {d: (n, 1) for d, n in _rodadas_igual().items() if d in dias}
    else:
        runs = sellerturbo.runs_ci() if metrica == "minutos_gate" else trabalhos.deploys_minutos()
        for d, m in runs:
            if d in dias:
                a = out.get(d, (0.0, 0))
                out[d] = (a[0] + m, a[1] + 1)
    return out


def agregar(pd, dias):
    n = sum(pd[d][1] for d in dias if d in pd)
    return sum(pd[d][0] for d in dias if d in pd) / n if n else None


def _semanal(metrica, dias):
    """Valor da semana (7 dias) que termina no último dia da janela, pelo `orq metricas`."""
    from . import metricas
    fim = max(dias)
    if _memo.get(fim, (0,))[0] < time.time() - 300:
        _memo[fim] = (time.time(), {c["id"]: c["atual"] for c in metricas.cartoes(datetime.strptime(fim, "%Y-%m-%d"))[0]})
    return _memo[fim][1].get(metrica)


def valor(metrica, dias, agora=None):
    """Valor da métrica na janela `dias` (lista AAAA-MM-DD): média por dia nas diárias; o da semana que termina na janela nas de `orq metricas`;
    contagem por dia de `cmd:<prefixo>` (comandos nas sessões) e `tarefa:<título normalizado>` (tarefas criadas à mão). None se não houver dado."""
    dias = list(dias)
    if not dias:
        return None
    if metrica in DIARIAS:
        return agregar(por_dia(metrica, dias), dias)
    if metrica in METRICAS:
        return _semanal(metrica, dias)
    from . import melhorias
    if metrica.startswith("tarefa:"):
        return melhorias.contar_tarefa(metrica[7:], dias) / len(dias)
    if metrica.startswith("cmd:"):
        horas = max(24.0, (time.time() - datetime.strptime(min(dias), "%Y-%m-%d").timestamp()) / 3600)
        return melhorias.contar_cmd(metrica[4:], horas) / (horas / 24)
    return None


# ------------------------------------------------------------------ cartões antigos
def inferir(chave, problema, evidencia, criado):
    """Mapeia a métrica pela origem e pelo problema. Devolve {metrica, meta, linha_base}; metrica '' = não dá para medir.
    linha_base só vem preenchida quando o próprio cartão registrou a contagem (comando/tarefa repetidos); nunca é inventada."""
    r = {"metrica": "", "meta": None, "linha_base": None}
    if chave.startswith("metrica:") and chave[8:] in METRICAS:
        r.update(metrica=chave[8:], meta=META_PADRAO.get(chave[8:]))
    elif chave.startswith("gate:"):
        r.update(metrica="gate_1a", meta=META_PADRAO["gate_1a"])
    elif chave.startswith(("repetido-cmd:", "repetido-tarefa:")):
        n = re.search(r"(\d+)\s*×", problema)
        tipo, resto = chave.split(":", 1)
        if n and resto:
            r.update(metrica=("cmd:" if tipo == "repetido-cmd" else "tarefa:") + resto, linha_base=float(n.group(1)) / _janela_dias(criado))
    return r


def _janela_dias(criado):
    """Dias da análise que gerou o cartão (a contagem do problema é por período): 7 se foi a análise da semana, senão 1."""
    with db.conectar() as con:
        r = con.execute("SELECT texto FROM eventos WHERE tipo='melhorias-analise' AND quando>=? ORDER BY quando LIMIT 1", (criado - 60,)).fetchone()
    return 7 if r and r["texto"].startswith("semana") else 1
