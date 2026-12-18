"""Efeito das melhorias: lê a métrica de um cartão (antes e depois) e julga se funcionou. Só leitura."""
import glob
import json
import os
import re
import time
from datetime import datetime, timedelta

from . import config, custos, db, projeto, trabalhos, transcritos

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
    "minutos_gate": ("Minutos de gate por PR (1º job → último job)", "min/PR (mediana)", "menor"),
    "minutos_gate_maquina": ("Minutos de CI rodando por PR (sem espera)", "min/PR (mediana)", "menor"),
    "minutos_build": ("Minutos de build no Railway (criação → no ar)", "min/deploy (mediana)", "menor"),
    "saida_grande_dia": ("Saídas de ferramenta acima de 20 mil caracteres", "tokens/dia", "menor"),
    "piso_primeiro_turno": ("Piso: tokens do 1º turno das sessões novas", "tokens/sessão", "menor"),
    "custo_rodada_dia": ("Custo/dia das rodadas do orquestrador", "R$/dia", "menor"),
    "custo_zelador_dia": ("Custo/dia do zelador (orquestra-arquivador)", "R$/dia", "menor"),
    "turnos_espera_dia": ("Turnos de espera (Monitor/sleep/until) nos orquestradores", "turnos/dia", "menor"),
    "leituras_executor": ("Leituras de arquivo por sessão de executor", "leituras/sessão", "menor"),
    "contexto_opus_turno": ("Contexto médio por turno do Opus", "tokens/turno", "menor"),
    "travadas_dia": ("Alertas TRAVADA por dia", "alertas/dia", "menor"),
    "status_fixadas_dia": ("Consultas de status de sessões fixadas", "comandos/dia", "menor"),
}
DIARIAS = ("custo_dia", "custo_dia_opus", "custo_dia_sonnet", "rodadas_igual_dia", "minutos_gate", "minutos_gate_maquina", "minutos_build", "saida_grande_dia", "piso_primeiro_turno",
           "custo_rodada_dia", "custo_zelador_dia", "turnos_espera_dia", "leituras_executor", "contexto_opus_turno")
# 01/12: um PR aberto a noite toda ou um deploy de 711 min (12/11) puxavam a média e congelaram o veredito do #73 (build já em 1,8 min).
# Por PR/deploy, a mediana é a medida justa.
MEDIANAS = ("minutos_gate", "minutos_gate_maquina", "minutos_build")


def tarefa_de():
    """Métrica → scheduledTaskId das tarefas agendadas (`tarefa_orquestrador` e `tarefa_rodada` do projeto)."""
    p = config.projeto()
    return {"custo_rodada_dia": p.get("tarefa_orquestrador") or "orquestrador", "custo_zelador_dia": p.get("tarefa_rodada") or "orquestra-arquivador"}
META_PADRAO = {"gate_1a": 80.0, "retrabalho": 15.0, "perguntas": 0.0}
MELHORIA_MINIMA = 0.10                       # melhora abaixo de 10% da linha de base é ruído

_cache = {"t": 0, "rows": []}
_memo = {}


def melhor_se(metrica):
    if metrica == "causa:peso-medido-cacabugs" or metrica.startswith("atalho:"):
        return "maior"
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


def inicio_depois(m):
    """PRs só contam depois do deploy em produção; sem confirmação, usa a aplicação."""
    ts = m.get("aplicado_em") or m["criado"]
    refs = re.findall(r"#(\d+)", " ".join(str(m.get(k) or "") for k in ("ref", "problema", "evidencia", "proposta")))
    if m.get("tarefa_id"):
        t = db.tarefa(m["tarefa_id"])
        refs += re.findall(r"#(\d+)", str(t.get("ref") or "")) if t else []
    if not refs or os.environ.get("ORQUESTRA_SEM_GH"):
        return ts
    try:
        if "deploy_nodes" not in _memo:
            q = 'query{deployments(first:200,input:{projectId:"%(projeto)s",serviceId:"%(servico)s",environmentId:"%(ambiente)s"}){edges{node{status updatedAt meta}}}}' % trabalhos.RAILWAY
            _memo["deploy_nodes"] = [x["node"] for x in trabalhos._railway(q)["data"]["deployments"]["edges"]]
        nos = _memo["deploy_nodes"]
        achados = [db.parse_instante(n["updatedAt"]) for n in nos if n.get("status") == "SUCCESS" and
                   any("#" + r in json.dumps(n.get("meta") or {}) for r in refs)]
        return max(achados) if achados else ts
    except (KeyError, TypeError, ValueError, OSError):
        return ts


def causas():
    """{slug: (chave do bug no baseline, regex da evidência)} — `causas` do projeto em projetos.json."""
    return {k: (v[0], v[1]) for k, v in (config.projeto().get("causas") or {}).items() if isinstance(v, (list, tuple)) and len(v) == 2}


def _causa_por_dia(slug, dias):
    raiz = os.environ.get("ORQUESTRA_QA_DIR") or os.path.join(config.pasta_logs_codex(), config.projeto().get("qa") or "qa")
    out = {}
    for p in glob.glob(os.path.join(raiz, "*", "baseline.json")):
        try:
            with open(p, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError):
            continue
        dia = doc.get("data")
        if dia not in dias:
            continue
        if slug == "peso-medido-cacabugs":
            n = doc.get("peso_medido_pct")
        else:
            chave, padrao = causas()[slug]
            bug = next((b for b in doc.get("bugs", []) if b.get("chave") == chave), None)
            match = re.search(padrao, str((bug or {}).get("evidencia") or ""), re.I)
            n = int(match.group(1)) if match else None
        if isinstance(n, (int, float)):
            out[dia] = (float(n), 1)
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
        if d.get("scheduledTaskId") != (config.projeto().get("tarefa_orquestrador") or "orquestrador"):
            continue
        dia = time.strftime("%Y-%m-%d", time.localtime(trabalhos._criado(d)))
        out.setdefault(dia, 0)
        if not glob.glob(os.path.join(config.claude_home(), "projects", "*", d.get("cliSessionId") or "-", "subagents", "*.jsonl")):
            out[dia] += 1
    return out


def _sessoes():
    """Análises dos transcripts do Claude com sinais (cache de 5 min)."""
    if time.time() - _cache.get("s_t", 0) > 300:
        _cache.update(s_t=time.time(), s=[d for d in transcritos.carregar("claude") if d.get("sinais")])
    return _cache["s"]


def _dia_de(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else None


def _por_sinais(metrica, dias):
    """Métricas lidas dos transcripts. Totais por dia (n=1) ou médias por sessão/turno (n = sessões/turnos)."""
    tot, out = {}, {}
    for d in _sessoes():
        sin, ini = d["sinais"], _dia_de(d.get("inicio"))
        orq = not d["subagente"] and "opus" in (d.get("modelo") or "").lower()
        if metrica == "saida_grande_dia":
            for dia in d["dias"]:
                tot[dia] = tot.get(dia, 0) + sin["saida"].get(dia, 0)
        elif metrica == "turnos_espera_dia" and orq:
            for dia in d["dias"]:
                tot[dia] = tot.get(dia, 0) + sin["espera"].get(dia, 0)
        elif metrica == "piso_primeiro_turno" and not d["subagente"] and sin.get("primeiro") and ini in dias:
            a = out.get(ini, (0.0, 0)); out[ini] = (a[0] + sin["primeiro"], a[1] + 1)
        elif metrica == "leituras_executor" and d["subagente"] and ini in dias:
            a = out.get(ini, (0.0, 0)); out[ini] = (a[0] + sin["leituras"], a[1] + 1)
        elif metrica == "contexto_opus_turno" and not d["subagente"]:
            for dia, (t, n) in sin.get("ctx", {}).items():
                if dia in dias:
                    a = out.get(dia, (0.0, 0)); out[dia] = (a[0] + t, a[1] + n)
    out.update({k: (v, 1) for k, v in tot.items() if k in dias})
    return out


def por_dia(metrica, dias):
    """{dia: (soma, n)} das métricas diárias; a média é soma/n somados nos dias pedidos (ver `agregar`)."""
    dias, out = set(dias), {}
    if metrica in ("custo_dia", "custo_dia_opus", "custo_dia_sonnet"):
        rows = [r for r in _linhas() if r["dia"] in dias]
        filtro = {"custo_dia": "", "custo_dia_opus": "opus", "custo_dia_sonnet": "sonnet"}[metrica]
        for d in {r["dia"] for r in rows}:
            out[d] = (sum(r["brl"] for r in rows if r["dia"] == d and filtro in (r["modelo"] or "").lower()), 1)
    elif metrica in tarefa_de():
        ids = {d.get("cliSessionId") for d in trabalhos.sessoes_app(todas=True) if d.get("scheduledTaskId") == tarefa_de()[metrica]}
        rows = [r for r in _linhas() if r["dia"] in dias and r["sessao"] in ids]
        out = {d: (sum(r["brl"] for r in rows if r["dia"] == d), 1) for d in {r["dia"] for r in rows}}
    elif metrica in ("saida_grande_dia", "piso_primeiro_turno", "turnos_espera_dia", "leituras_executor", "contexto_opus_turno"):
        out = _por_sinais(metrica, dias)
    elif metrica == "rodadas_igual_dia":
        out = {d: (n, 1) for d, n in _rodadas_igual().items() if d in dias}
    else:
        runs = {"minutos_gate": projeto.gate_por_pr, "minutos_gate_maquina": projeto.gate_maquina_por_pr}.get(metrica, trabalhos.deploys_minutos)()
        for d, m in runs:
            if d in dias:
                a = out.get(d, (0.0, 0, []))
                out[d] = (a[0] + m, a[1] + 1, a[2] + [m])
    return out


def agregar(pd, dias):
    """Média (soma/n) nos dias pedidos; métricas por item (MEDIANAS: 3º campo com os valores) usam a mediana."""
    if any(len(pd[d]) > 2 for d in dias if d in pd):
        vals = sorted(v for d in dias if d in pd for v in pd[d][2])
        k = len(vals) // 2
        return (vals[k] if len(vals) % 2 else (vals[k - 1] + vals[k]) / 2) if vals else None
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
    if metrica == "status_fixadas_dia":
        from . import melhorias
        chave = (metrica, tuple(dias))
        if chave in _memo:
            return _memo[chave]
        vistos, total = set(), 0
        for arq in glob.glob(os.path.join(config.claude_home(), "projects", "*", "*.jsonl")):
            for cmd, dia in melhorias._bash_do_transcript(arq, com_dia=True):
                if dia in dias:
                    vistos.add(dia)
                    total += bool(re.search(r"\borq\s+status\b.*--fixadas\b", cmd))
        _memo[chave] = total / len(dias) if vistos else None
        return _memo[chave]
    if metrica == "travadas_dia":
        with db.conectar() as con:
            n = con.execute("SELECT COUNT(*) FROM eventos WHERE tipo='alerta' AND texto LIKE '%%TRAVADA%%' AND date(quando, 'unixepoch', 'localtime') IN (%s)" % ",".join("?" * len(dias)), dias).fetchone()[0]
        return n / len(dias)
    if metrica in DIARIAS:
        return agregar(por_dia(metrica, dias), dias)
    if metrica in METRICAS:
        return _semanal(metrica, dias)
    if metrica.startswith("causa:"):
        slug = metrica[6:]
        return agregar(_causa_por_dia(slug, dias), dias) if slug in causas() or slug == "peso-medido-cacabugs" else None
    if metrica.startswith("atalho:"):
        from . import melhorias
        nome = metrica[7:]
        horas = max(24.0, (time.time() - datetime.strptime(min(dias), "%Y-%m-%d").timestamp()) / 3600)
        with db.conectar() as con:
            originais = [r[0][13:] for r in con.execute("SELECT chave FROM melhorias WHERE metrica=? AND chave LIKE 'repetido-cmd:%'", (metrica,))]
        comandos = {nome, *originais}
        return sum(melhorias.contar_cmd(c, horas) for c in comandos) / (horas / 24)
    from . import melhorias
    if metrica.startswith("tarefa:"):
        return melhorias.contar_tarefa(metrica[7:], dias) / len(dias)
    if metrica.startswith("tarefa_qualquer:"):
        return melhorias.contar_tarefa_qualquer(metrica[16:], dias) / len(dias)
    if metrica.startswith("pr_retornos:"):
        with db.conectar() as con:
            n = con.execute("SELECT COUNT(*) FROM pr_retornos r JOIN tarefas t ON t.id=r.tarefa_id WHERE t.projeto=? AND r.historico=0 AND r.dia IN (%s)" % ",".join("?" * len(dias)), [metrica[12:], *dias]).fetchone()[0]
        return n * 7 / len(dias)
    if metrica.startswith("cmd:"):
        n = melhorias.contar_cmd_dias(metrica[4:], dias)
        return n / len(dias) if n is not None else None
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
