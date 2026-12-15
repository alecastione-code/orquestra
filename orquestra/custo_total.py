"""Custo equivalente por tarefa aceita.

Aceita = tarefa feita (ou aguardando com entrega de revisão),
com executor delegado. Ajustes são incorporados à tarefa original. Sem ligação
de turno no cache, uma sessão-mãe exclusiva é atribuída inteira; sessões
compartilhadas são rateadas por dia e custo do executor.
"""
import re
from collections import defaultdict
from datetime import datetime, timedelta
from statistics import mean, median

from . import custo, custos, db


def _classe(t):
    tipo = "ajuste" if re.match(r"(?i)^ajuste\b", t["titulo"]) else "pr" if (t["tipo"] == "pr" or _pr(t)) else "leitura"
    return (t["projeto"] or "(sem projeto)", "pesado" if t["nivel"] <= 1 else "leve", tipo)


def _pr(t):
    m = re.search(r"(?i)\bPR\s*#(\d+)\b|/pull/(\d+)\b", " ".join(str(t.get(k) or "") for k in ("titulo", "brief", "resultado", "ref")))
    return int(m.group(1) or m.group(2)) if m else None


def _direta(t, modelo):
    return "opus" in (modelo or "").lower() or "fable" in (modelo or "").lower() or "orquestrador" in (t["executor"] or "").lower()


def _executor_api(t, rows, tab):
    valores = [r.get("tokens_brl_ref") if r["fonte"] == "codex" else r["brl"]
               for r in rows if r["fonte"] in ("claude", "codex")]
    if any(v is not None for v in valores):
        return sum(v or 0 for v in valores)
    if (t["modelo"] or "").startswith("gpt") or "codex" in (t["executor"] or "").lower():
        return custo.custo_brl(t["modelo"], t["tokens_in"], t["tokens_out"], t["tokens_cache"], tab) or 0.0
    return t["custo_brl"] or 0.0


def _qualidade(tarefas, min_gate, max_retrabalho):
    prs = [t for t in tarefas if t["pr"]]
    conhecidos = [t for t in prs if t.get("gate_conhecido", True)]
    gate = 100 * sum(not t["gate_falhou"] for t in conhecidos) / len(conhecidos) if conhecidos else None
    retr = 100 * sum(bool(t["ajustes"] or t["voltas"]) for t in tarefas) / len(tarefas) if tarefas else None
    motivos = []
    if len(conhecidos) < len(prs):
        motivos.append("gate sem resultado em %d de %d PRs" % (len(prs) - len(conhecidos), len(prs)))
    if gate is not None and gate < min_gate:
        motivos.append("gate na 1ª tentativa %.1f%% < %.1f%%" % (gate, min_gate))
    if retr is not None and retr > max_retrabalho:
        motivos.append("retrabalho %.1f%% > %.1f%%" % (retr, max_retrabalho))
    return {"gate_primeira_pct": gate, "retrabalho_pct": retr, "valida": not motivos, "motivos": motivos}


def relatorio(periodo="semana", por="classe", agora=None):
    if por not in ("classe", "tarefa"):
        raise ValueError("--por deve ser classe ou tarefa")
    agora = agora or datetime.now()
    dias = custos._intervalo(periodo, agora)
    inicio = (agora.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=29)).timestamp()
    with db.conectar() as con:
        tarefas = [dict(x) for x in con.execute("SELECT * FROM tarefas WHERE estado IN ('feita','aguardando') AND atualizado>=?", (inicio,))]
    tab = custo.carregar()
    rows = custos.linhas(set(custos._intervalo("mes", agora)), tab)
    por_id = defaultdict(list)
    for r in rows:
        if r["tarefa_id"]:
            por_id[r["tarefa_id"]].append(r)
    # Reuse the same PR-to-original rule used by retrabalho/db._original_pr.
    prs_ajuste = {_pr(t) for t in tarefas if re.match(r"(?i)^ajuste\b", t["titulo"])}
    with db.conectar() as con:
        originais = {p: db._original_pr(con, p) for p in prs_ajuste if p}
    ajustes = defaultdict(list)
    for t in tarefas:
        if re.match(r"(?i)^ajuste\b", t["titulo"]):
            pai = originais.get(_pr(t))
            if pai and pai["id"] != t["id"]:
                ajustes[pai["id"]].append(t)
    orq = defaultdict(list)
    for r in rows:
        if r["orquestrador"] and r["fonte"] == "claude":
            orq[(r["dia"], r["sessao"])].append(r)
    diretas, delegadas = [], []
    ids_ajustes = {a["id"] for aa in ajustes.values() for a in aa}
    for t in tarefas:
        if t["estado"] == "aguardando" and not t["entrega"] or t["id"] in ids_ajustes:
            continue
        rr = por_id[t["id"]]
        modelo = t["modelo"] or (rr[0]["modelo"] if rr else "")
        direct = _direta(t, modelo)
        if not direct and not (t["executor"] or t["agente"] or rr):
            continue
        dia = datetime.fromtimestamp(t["atualizado"]).strftime("%Y-%m-%d")
        executor = _executor_api(t, rr, tab)
        item = {"id": t["id"], "titulo": t["titulo"], "dia": dia, "classe": _classe(t), "pr": _pr(t),
                "executor": executor,
                "orquestrador": 0.0, "retrabalho": 0.0, "ajustes": [a["id"] for a in ajustes[t["id"]]],
                "voltas": t["voltas"], "gate_falhou": t["gate_falhou"], "atribuicao": None,
                "gate_conhecido": bool(t["entrega"] or t["gate_falhou"]),
                "gate": None, "gate_motivo": "CI/release-local sem custo ligado ao PR", "cota_pts": 0.0,
                "claude_cota_pts": 0.0,
                "sessao_mae": t["sessao_mae"] or "", "direta": direct}
        for a in ajustes[t["id"]]:
            item["retrabalho"] += _executor_api(a, por_id[a["id"]], tab)
        for r in rr + [r for a in ajustes[t["id"]] for r in por_id[a["id"]]]:
            if r["fonte"] == "codex":
                item["cota_pts"] += r["cota_pct"]
        (diretas if direct else delegadas).append(item)
    # Session-wide attribution is safe only when one task names that session.
    owners = defaultdict(list)
    for t in delegadas:
        if t["sessao_mae"]:
            owners[t["sessao_mae"]].append(t)
    day_pool = defaultdict(float)
    direct_ids = {t["id"] for t in diretas}
    for (dia, sessao), rs in orq.items():
        rs = [r for r in rs if r["tarefa_id"] not in direct_ids]
        amount = sum(r["brl"] for r in rs)
        linked = owners.get(sessao, [])
        if len(linked) == 1 and linked[0]["dia"] == dia:
            linked[0]["orquestrador"] += amount
            linked[0]["atribuicao"] = "sessao_mae"
        else:
            day_pool[dia] += amount
    by_day = defaultdict(list)
    for t in delegadas:
        by_day[t["dia"]].append(t)
    for dia, group in by_day.items():
        total = sum(max(t["executor"], 0) for t in group)
        for t in group:
            if day_pool[dia]:
                t["orquestrador"] += day_pool[dia] * (t["executor"] / total if total else 1 / len(group))
                t["atribuicao"] = "rateio" if t["atribuicao"] is None else "sessao_mae+rateio"
    # Claude points are observed for the day; unlinked sessions keep their share.
    claude_api_dia = defaultdict(float)
    for r in rows:
        if r["fonte"] == "claude":
            claude_api_dia[r["dia"]] += r["brl"]
    for dia, group in by_day.items():
        start = datetime.strptime(dia, "%Y-%m-%d").timestamp()
        points = db.cota_consumo("claude-semanal", start, start + 86400)
        total = claude_api_dia[dia]
        if points is not None and total:
            for t in group:
                t["claude_cota_pts"] = points * t["orquestrador"] / total
                t["cota_pts"] += t["claude_cota_pts"]
    for t in diretas:
        start = datetime.strptime(t["dia"], "%Y-%m-%d").timestamp()
        points = db.cota_consumo("claude-semanal", start, start + 86400)
        total = claude_api_dia[t["dia"]]
        if points is not None and total:
            t["claude_cota_pts"] = points * t["executor"] / total
    samples = defaultdict(list)
    point_samples = defaultdict(list)
    for t in diretas:
        if t["executor"] > 0:
            samples[t["classe"]].append(t["executor"] + t["retrabalho"])
            if t["claude_cota_pts"] > 0:
                point_samples[t["classe"]].append(t["claude_cota_pts"])
    baseline = {k: {"n": len(v), "baseline": median(v) if len(v) >= 5 else None,
                    "motivo": None if len(v) >= 5 else "amostra < 5",
                    "cota_pts": median(point_samples[k]) if len(point_samples[k]) >= 5 else None} for k, v in samples.items()}
    chosen = [t for t in delegadas if t["dia"] in dias]
    for t in chosen:
        t["equivalente_api_brl"] = round(t["executor"] + t["orquestrador"] + t["retrabalho"], 2)
        t["cota_pts"] = round(t["cota_pts"], 2)
        t["baseline"] = baseline.get(t["classe"], {"n": 0, "baseline": None, "motivo": "amostra < 5"})["baseline"]
    cfg = custo.carregar_config("qualidade.json", {"gate_primeira_min_pct": 85, "retrabalho_max_pct": 15})
    semanas = defaultdict(list)
    for t in delegadas:
        d = datetime.strptime(t["dia"], "%Y-%m-%d").date()
        if (periodo == "mes" and t in chosen) or (periodo != "mes" and d >= agora.date() - timedelta(days=6)):
            semanas[d.isocalendar()[:2]].append(t)
    qualidades = {"%04d-W%02d" % k: _qualidade(v, cfg["gate_primeira_min_pct"], cfg["retrabalho_max_pct"])
                  for k, v in sorted(semanas.items())}
    q = _qualidade([t for group in semanas.values() for t in group], cfg["gate_primeira_min_pct"], cfg["retrabalho_max_pct"])
    if any(not v["valida"] for v in qualidades.values()):
        q["valida"] = False
        q["motivos"] = ["%s: %s" % (semana, motivo) for semana, v in qualidades.items() for motivo in v["motivos"]]
    eligible = [t for t in chosen if t["baseline"] is not None]
    saving = sum(t["baseline"] - t["equivalente_api_brl"] for t in eligible) if eligible else None
    values = [t["equivalente_api_brl"] for t in chosen]
    for t in chosen:
        baseline.setdefault(t["classe"], {"n": 0, "baseline": None, "motivo": "amostra < 5", "cota_pts": None})
    classes = {" / ".join(k): v for k, v in sorted(baseline.items())}
    grupos = defaultdict(lambda: {"tarefas": 0, "equivalente_api_brl": 0.0, "cota_pts": 0.0})
    for t in chosen:
        g = grupos[" / ".join(t["classe"])]
        g["tarefas"] += 1
        g["equivalente_api_brl"] += t["equivalente_api_brl"]
        g["cota_pts"] += t["cota_pts"]
    point_eligible = [t for t in chosen if baseline[t["classe"]]["cota_pts"] is not None]
    liberated = sum(baseline[t["classe"]]["cota_pts"] - t["claude_cota_pts"] for t in point_eligible) if point_eligible else None
    return {"periodo": periodo, "orquestrador_dia_brl": sum(r["brl"] for r in rows if r["dia"] == agora.strftime("%Y-%m-%d") and r["orquestrador"]),
            "tarefas_aceitas": len(chosen), "media_equivalente_api_brl": round(mean(values), 2) if values else None,
            "mediana_equivalente_api_brl": round(median(values), 2) if values else None,
            "parcela_orquestrador_pct": round(100 * sum(t["orquestrador"] for t in chosen) / sum(values), 1) if sum(values) else None,
            "equivalente_api_brl": round(sum(values), 2), "cota_pts": round(sum(t["cota_pts"] for t in chosen), 2),
            "cota_liberada_pts": round(liberated, 2) if liberated is not None else None,
            "cota_liberada_motivo": None if liberated is not None else "baseline em pontos de cota indisponível",
            "economia_equivalente_api_brl": round(saving, 2) if saving is not None else None,
            "economia_valida_brl": round(sum(t["baseline"] - t["equivalente_api_brl"] for t in eligible
                                               if qualidades.get("%04d-W%02d" % datetime.strptime(t["dia"], "%Y-%m-%d").date().isocalendar()[:2], {}).get("valida")), 2)
                                   if saving is not None else None,
            "economia_amostras": len(eligible), "qualidade": q, "qualidade_semanas": qualidades, "baseline_por_classe": classes,
            "por": por, "agrupado": dict(grupos) if por == "classe" else None, "itens": chosen if por == "tarefa" else None,
            "dinheiro_economizado_brl": None, "dinheiro_motivo": "sem previsão de estouro da cota sem delegação"}


def texto(r):
    x = lambda v: "—" if v is None else "%.2f" % v
    lines = ["Custo total (%s): %d tarefas aceitas; média R$ %s; mediana R$ %s; orquestrador %s%%" %
             (r["periodo"], r["tarefas_aceitas"], x(r["media_equivalente_api_brl"]), x(r["mediana_equivalente_api_brl"]), x(r["parcela_orquestrador_pct"])),
             "Equivalente API: R$ %s | cota consumida: %s pts | cota liberada: %s" %
             (x(r["equivalente_api_brl"]), x(r["cota_pts"]), x(r["cota_liberada_pts"]) + " pts" if r["cota_liberada_pts"] is not None else r["cota_liberada_motivo"]),
             "Economia equivalente API: R$ %s (%s; %d tarefas com baseline)" %
             (x(r["economia_equivalente_api_brl"]), "sem baseline medido" if r["economia_equivalente_api_brl"] is None else
              "válida" if r["qualidade"]["valida"] else "INVÁLIDA: " + "; ".join(r["qualidade"]["motivos"]), r["economia_amostras"])]
    if not r["qualidade"]["valida"]:
        lines.append("Qualidade semanal: INVÁLIDA — " + "; ".join(r["qualidade"]["motivos"]))
    lines += ["  %s: n=%d, baseline %s" % (k, v["n"], "R$ " + x(v["baseline"]) if v["baseline"] is not None else v["motivo"])
              for k, v in r["baseline_por_classe"].items() if v["n"]]
    lines.append("  %d classes sem amostras diretas" % sum(not v["n"] for v in r["baseline_por_classe"].values()))
    if r["por"] == "tarefa":
        lines += ["  #%d %s: R$ %s; %s pts" % (t["id"], t["titulo"][:45], x(t["equivalente_api_brl"]), x(t["cota_pts"]))
                  for t in r["itens"][:10]]
    else:
        lines += ["  %s: %d tarefas, R$ %s, %s pts" % (k, g["tarefas"], x(g["equivalente_api_brl"]), x(g["cota_pts"]))
                  for k, g in sorted(r["agrupado"].items(), key=lambda kv: -kv[1]["equivalente_api_brl"])[:10]]
    return "\n".join(lines)
