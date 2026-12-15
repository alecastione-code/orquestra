"""Tetos do custo equivalente do orquestrador e alertas por tarefa."""
import json
import math
import os
from datetime import datetime

from . import config, custo, custo_total, db, desperdicio, notificar

PADRAO = {"teto_dia_brl": 1000, "teto_tarefa_brl": 100, "pct_max": 2000,
          "minimo_executor_brl": 1, "ligado": True}
_cache = {"chave": None, "quando": 0, "dados": None}


def carregar():
    dados = custo.carregar_config("teto_orquestrador.json", PADRAO)
    if not isinstance(dados, dict) or not isinstance(dados.get("ligado"), bool):
        return PADRAO.copy()
    for k in ("teto_dia_brl", "teto_tarefa_brl", "pct_max", "minimo_executor_brl"):
        v = dados.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            return PADRAO.copy()
    return {k: dados[k] for k in PADRAO}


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
        rel = custo_total.relatorio("dia", "tarefa", agora)
        _cache.update(chave=chave, quando=agora.timestamp(), dados=rel)
    return _cache["dados"]


def resumo(agora=None):
    agora = agora or datetime.now()
    rel, cfg = _dados(agora), carregar()
    tarefas = [{"id": t["id"], "titulo": t["titulo"], "executor": t["executor"],
                "orquestrador": t["orquestrador"],
                "pct": round(100 * t["orquestrador"] / t["executor"], 1) if t["executor"] else None}
               for t in rel["itens"]]
    tarefas.sort(key=lambda t: (t["pct"] is not None, t["pct"] or 0, t["orquestrador"]), reverse=True)
    return {"dia": agora.strftime("%Y-%m-%d"), "orquestrador_dia_brl": rel["orquestrador_dia_brl"],
            "config": cfg, "tarefas": tarefas[:5],
            "alertados": sorted(k for k in _alertados() if k.startswith(agora.strftime("%Y-%m-%d") + ":"))}


def verificar(agora=None):
    cfg = carregar()
    if not cfg["ligado"] or os.environ.get("ORQUESTRA_TETO") == "0":
        return []
    agora = agora or datetime.now()
    rel = _dados(agora)
    dia = agora.strftime("%Y-%m-%d")
    alertados, emitidos = _alertados(), []

    def avisar(tipo, tarefa, texto):
        chave = "%s:%s:%s" % (dia, tipo, tarefa or "dia")
        if chave in alertados:
            return
        alertados[chave] = agora.isoformat()
        _guardar(alertados)
        with db.conectar() as con:
            db.evento(con, "teto", texto)
        db.msg("orquestra", "orquestrador", texto)
        notificar.enviar("Orquestra · teto", texto)
        emitidos.append(chave)

    if rel["orquestrador_dia_brl"] > cfg["teto_dia_brl"]:
        avisar("dia", None, "TETO orquestrador %s: R$ %.2f > R$ %.2f no dia." %
              (dia, rel["orquestrador_dia_brl"], cfg["teto_dia_brl"]))
    recentes = [a for a in desperdicio._recentes if 0 <= agora.timestamp() - a["hora"] < 86400]
    for t in rel["itens"]:
        # Por tarefa só com atribuição direta (sessão-mãe): no rateio a % é a do dia inteiro, igual em todas as tarefas.
        if not str(t.get("atribuicao") or "").startswith("sessao_mae"):
            continue
        valor, executor = t["orquestrador"], t["executor"]
        pct = 100 * valor / executor if executor >= cfg["minimo_executor_brl"] and executor > 0 else None
        achados = [a["sugestao"] for a in recentes if a.get("tarefa_id") == t["id"] or
                   t["sessao_mae"] and t["sessao_mae"] in (a.get("sessao"), a.get("sessao_mae"))]
        sufixo = " Desperdício: " + " ".join(dict.fromkeys(achados)) if achados else ""
        base = "#%d %s: orquestrador R$ %.2f / executor R$ %.2f" % (t["id"], t["titulo"][:60], valor, executor)
        if valor > cfg["teto_tarefa_brl"]:
            avisar("tarefa", t["id"], "TETO por tarefa " + base + "." + sufixo)
        if pct is not None and pct > cfg["pct_max"]:
            avisar("pct", t["id"], "TETO percentual " + base + " (%.1f%% > %.1f%%)." % (pct, cfg["pct_max"]) + sufixo)
        elif pct is not None and achados and pct > cfg["pct_max"] / 2:
            avisar("caminhando", t["id"], "Caminhando para o teto " + base + " (%.1f%%)." % pct + sufixo)
    return emitidos
