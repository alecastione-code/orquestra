"""Teto em pontos de cota. R$ equivalente API é apenas comparação.

Claude: leituras de cota calibradas pelos transcripts (estimativa.fator) e
rateadas entre tarefas em custo_total; Codex: pontos por sessão de custos.linhas.
"""
import json
import math
import os
import time
from datetime import datetime, timedelta

from . import config, custo, custo_total, custos, db, desperdicio, estimativa, notificar, transcritos

PADRAO = {"pct_janela5h_tarefa": 3, "pct_semanal_tarefa": 0.7,
          "pct_semanal_dia": {"claude": 16, "codex": 15},
          "parcela_orquestrador_max_pct": 85, "margem_estouro_h": 8, "ligado": True}
_cache = {"chave": None, "quando": 0, "dados": None}


def carregar():
    dados = custo.carregar_config("teto_orquestrador.json", PADRAO)
    if not isinstance(dados, dict) or not isinstance(dados.get("ligado", True), bool):
        return PADRAO.copy()
    cfg = {k: dados.get(k, v) for k, v in PADRAO.items()}
    for k in ("pct_janela5h_tarefa", "pct_semanal_tarefa", "parcela_orquestrador_max_pct", "margem_estouro_h"):
        v = cfg[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 <= v <= (168 if k == "margem_estouro_h" else 100):
            return PADRAO.copy()
    dia = cfg["pct_semanal_dia"]
    if not isinstance(dia, dict) or any(isinstance(dia.get(ia), bool) or not isinstance(dia.get(ia), (int, float))
            or not math.isfinite(dia[ia]) or not 0 <= dia[ia] <= 100 for ia in ("claude", "codex")):
        return PADRAO.copy()
    cfg["pct_semanal_dia"] = {ia: dia[ia] for ia in ("claude", "codex")}
    return cfg


def _estado_path():
    return os.path.join(os.path.dirname(config.caminho_db()), "teto.json")


def _alertados():
    try:
        with open(_estado_path(), encoding="utf-8") as f:
            dados = json.load(f)
        return dados if isinstance(dados, dict) else {}
    except (OSError, ValueError):
        return {}


def _guardar(dados):
    caminho = _estado_path()
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    tmp = caminho + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False)
    os.replace(tmp, caminho)


def _dados(agora):
    chave = (config.caminho_db(), agora.strftime("%Y-%m-%d"))
    if _cache["chave"] != chave or _cache["dados"] is None or agora.timestamp() - _cache["quando"] >= 900:
        _cache.update(chave=chave, quando=agora.timestamp(),
                      dados=custo_total.relatorio("dia", "tarefa", agora))
    return _cache["dados"]


def _pontos_5h(sessao, cota, agora):
    """Mesma conversão de db.cotas: fator calibrado × tokens ponderados da janela."""
    if not sessao or not cota or not cota.get("fator") or not cota.get("renova_em"):
        return 0.0
    chave_cache = (config.caminho_db(), int(agora.timestamp() // 900), cota["fator"], cota["renova_em"])
    if _cache.get("pontos_chave") == chave_cache:
        return _cache["pontos"].get(sessao, 0.0)
    inicio = cota["renova_em"] - 5 * 3600
    pesos = estimativa.pesos()
    tw = pesos["tokens"]
    pontos = {}
    for d in transcritos.carregar("claude"):
        for chave, (i, o, cr, cw) in (d.get("baldes") or {}).items():
            ts, modelo = chave.split("|", 1)
            if inicio <= int(ts) + 30 < agora.timestamp():
                pontos[d["sessao"]] = pontos.get(d["sessao"], 0.0) + estimativa.peso_modelo(modelo, pesos) * (
                    i * tw["entrada"] + o * tw["saida"] + cw * tw["cache_escrita"] + cr * tw["cache_leitura"])
    _cache.update(pontos_chave=chave_cache, pontos={s: p * cota["fator"] for s, p in pontos.items()})
    return _cache["pontos"].get(sessao, 0.0)


def _tarefas(rel, cinco, agora):
    dia = agora.strftime("%Y-%m-%d")
    rows = [r for r in custos.linhas({dia}) if r["fonte"] == "claude"]
    total_api = sum(r["brl"] for r in rows)
    pontos_dia = db.cota_consumo("claude-semanal", agora.replace(hour=0, minute=0, second=0, microsecond=0).timestamp(), agora.timestamp()) or 0
    exec_api = {}
    exec_sessoes = {}
    for r in rows:
        if r["tarefa_id"] and not r["orquestrador"]:
            exec_api[r["tarefa_id"]] = exec_api.get(r["tarefa_id"], 0) + r["brl"]
            exec_sessoes.setdefault(r["tarefa_id"], set()).add(r["sessao"])
    out = []
    for t in rel["itens"]:
        direta = t.get("atribuicao") == "sessao_mae"
        orq = t.get("claude_cota_pts", 0.0)
        executor = pontos_dia * exec_api.get(t["id"], 0) / total_api if total_api else 0
        claude = orq + executor
        codex = max(0.0, t.get("cota_pts", 0.0) - orq)
        sessoes = exec_sessoes.get(t["id"], set()).copy()
        if direta and t.get("sessao_mae"):
            sessoes.add(t["sessao_mae"])
        out.append({"id": t["id"], "titulo": t["titulo"],
                    "atribuicao": "direta+rateio" if executor and orq and not direta else "direta" if direta or executor else "rateio",
                    "atribuicao_codex": "direta" if codex > 0 else None,
                    "claude_semanal_pct": round(claude, 2),
                    "claude_semanal_direta_pct": round(executor + (orq if direta else 0), 2),
                    "claude_5h_pct": round(sum(_pontos_5h(s, cinco, agora) for s in sessoes), 2),
                    "codex_semanal_pct": round(codex, 2),
                    "equivalente_api_brl": round(t.get("executor", 0) + t.get("orquestrador", 0), 2),
                    "sessao_mae": t.get("sessao_mae", "")})
    return sorted(out, key=lambda t: max(t["claude_semanal_pct"], t["claude_5h_pct"], t["codex_semanal_pct"]), reverse=True)


def _parcela(rel, cotas):
    claude = next((c for c in cotas if c["agente"] == "claude-semanal"), None)
    total = claude["consumo_hoje"] if claude else 0.0
    orq = sum(t.get("claude_cota_pts", 0.0) for t in rel["itens"])
    return round(100 * orq / total, 1) if total > 0 else None


def resumo(agora=None):
    agora = agora or datetime.now()
    rel, cotas = _dados(agora), db.cotas(agora.timestamp())
    cinco = next((c for c in cotas if c["agente"] == "claude-5h"), None)
    campos = ("agente", "usado_pct", "ritmo_atual", "ritmo_permitido", "ritmo_unidade",
              "previsao_fim_pct", "renova_em", "consumo_hoje")
    return {"dia": agora.strftime("%Y-%m-%d"), "janelas": [{k: c.get(k) for k in campos} for c in cotas],
            "config": carregar(), "tarefas": _tarefas(rel, cinco, agora)[:5],
            "parcela_orquestrador_pct": _parcela(rel, cotas),
            "orquestrador_dia_brl": rel["orquestrador_dia_brl"],
            "alertados": sorted(k for k in _alertados() if k.startswith(agora.strftime("%Y-%m-%d") + ":"))}


_vigia = {"quando": 0.0}


def verificar(agora=None, min_intervalo=0):
    """`min_intervalo` (s): o vigia do servidor passa 300; dentro dele, nova chamada antes disso não recalcula (custos.linhas relê os transcritos)."""
    cfg = carregar()
    if not cfg["ligado"] or os.environ.get("ORQUESTRA_TETO") == "0":
        return []
    if min_intervalo and time.time() - _vigia["quando"] < min_intervalo:
        return []
    _vigia["quando"] = time.time()
    agora = agora or datetime.now()
    rel, cotas = _dados(agora), db.cotas(agora.timestamp())
    cinco = next((c for c in cotas if c["agente"] == "claude-5h"), None)
    dia = agora.strftime("%Y-%m-%d")
    alertados, emitidos = _alertados(), []

    def avisar(tipo, chave, texto, brl=0):
        key = "%s:%s:%s" % (dia, tipo, chave)
        if key in alertados:
            return
        texto += " (≈ R$ %.2f equivalente API, só comparação)" % brl
        alertados[key] = agora.isoformat()
        _guardar(alertados)
        with db.conectar() as con:
            db.evento(con, "teto", texto)
        db.msg("orquestra", "orquestrador", texto)
        notificar.enviar("Orquestra · teto", texto)
        emitidos.append(key)

    recentes = [a for a in desperdicio._recentes if 0 <= agora.timestamp() - a["hora"] < 86400]
    for t in _tarefas(rel, cinco, agora):
        achados = [a["sugestao"] for a in recentes if a.get("tarefa_id") == t["id"] or
                   t["sessao_mae"] and t["sessao_mae"] in (a.get("sessao"), a.get("sessao_mae"))]
        sufixo = " Desperdício: " + " ".join(dict.fromkeys(achados)) if achados else ""
        for tipo, nome, pontos, limite in (
                ("tarefa-5h", "5 h Claude", t["claude_5h_pct"], cfg["pct_janela5h_tarefa"]),
                ("tarefa-semanal", "semanal Claude", t["claude_semanal_direta_pct"], cfg["pct_semanal_tarefa"])):
            if pontos > limite:
                avisar(tipo, "claude-%s" % t["id"], "TETO tarefa #%d %s: %.1f%% da cota %s > %.1f%% (direta).%s" %
                      (t["id"], t["titulo"][:60], pontos, nome, limite, sufixo), t["equivalente_api_brl"])
        if t["codex_semanal_pct"] > cfg["pct_semanal_tarefa"]:
            avisar("tarefa-semanal", "codex-%s" % t["id"], "TETO tarefa #%d %s: %.1f%% da cota semanal Codex > %.1f%% (direta).%s" %
                  (t["id"], t["titulo"][:60], t["codex_semanal_pct"], cfg["pct_semanal_tarefa"], sufixo),
                  t["equivalente_api_brl"])
    for c in cotas:
        ag = c["agente"]
        ia = "claude" if ag.startswith("claude-") else "codex" if ag == "codex" else None
        if not ia:
            continue
        if (c["janela_h"] > 24 and ag != "claude-semanal-fable" and
                c["consumo_hoje"] > cfg["pct_semanal_dia"][ia] and
                (c.get("previsao_fim_pct") or 0) > 100):
            avisar("dia", ia, "TETO %s: %.1f%% da cota semanal consumida hoje > %.1f%%; ritmo %.1f %s (permitido %.1f)." %
                  (ia, c["consumo_hoje"], cfg["pct_semanal_dia"][ia], c["ritmo_atual"], c["ritmo_unidade"], c["ritmo_permitido"] or 0),
                  rel["orquestrador_dia_brl"])
        ritmo_h = c["ritmo_atual"] / (1 if c["janela_h"] <= 24 else 24)
        if (c.get("previsao_fim_pct") or 0) > 100 and ritmo_h > 0 and c.get("renova_em"):
            horas = (100 - c["usado_pct"]) / ritmo_h
            if 0 < horas <= cfg["margem_estouro_h"] and agora.timestamp() + horas * 3600 < c["renova_em"]:
                quando = agora + timedelta(hours=horas)
                avisar("estouro", ag, "TETO %s: %.1f%% usado, previsão %.0f%% ao reset; estoura %s, renova %s." %
                      (ag, c["usado_pct"], c["previsao_fim_pct"], quando.strftime("%d/%m %H:%M"),
                       datetime.fromtimestamp(c["renova_em"]).strftime("%d/%m %H:%M")), rel["orquestrador_dia_brl"])
    parcela = _parcela(rel, cotas)
    if parcela is not None and parcela > cfg["parcela_orquestrador_max_pct"]:
        avisar("parcela", "claude", "TETO orquestrador: %.1f%% dos pontos Claude hoje > %.1f%% (orquestrador ÷ total)." %
              (parcela, cfg["parcela_orquestrador_max_pct"]), rel["orquestrador_dia_brl"])
    return emitidos
