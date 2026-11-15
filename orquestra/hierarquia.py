"""Hierarquia de executores (pirâmide). A regra vive na skill orquestrar; aqui só se lê e interpreta a cada pedido."""
import os
import re
import time

from . import aovivo, config, db

_cache = {"quando": 0, "texto": None, "caminho": None}


class RegraNaoEncontrada(Exception):
    pass


def caminho():
    return os.path.join(config.claude_home(), "skills", "orquestrar", "SKILL.md")


def _limpa(t):
    return t.replace("**", "").replace("`", "").strip()


def interpretar(texto, fonte=""):
    linhas, dentro = [], False
    for ln in texto.splitlines():
        if ln.startswith("## "):
            if dentro:
                break
            dentro = ln[3:].strip().lower().startswith("hierarquia")
            continue
        if dentro:
            linhas.append(ln)
    if not linhas:
        raise RegraNaoEncontrada("regra não encontrada em %s" % (fonte or "SKILL.md"))
    niveis, lateral, subir = [], None, []
    for i, ln in enumerate(linhas):
        s = ln.strip()
        if s.startswith("|"):
            cel = [_limpa(c) for c in s.strip("|").split("|")]
            if len(cel) < 4 or set(cel[0]) <= set("-: ") or cel[0].lower().startswith("n"):
                continue
            d = {"executor": cel[1], "para_que": cel[2], "nunca_para": cel[3]}
            if cel[0].isdigit():
                niveis.append(dict(nivel=int(cel[0]), **d))
            else:
                lateral = d
        elif s.startswith("**Subir de nível"):
            for resto in linhas[i:]:
                if not resto.strip():
                    break
                subir.append(_limpa(resto))
            break
    if not niveis:
        raise RegraNaoEncontrada("regra não encontrada em %s" % (fonte or "SKILL.md"))
    return {"niveis": niveis, "lateral": lateral, "subir_descer": " ".join(subir), "fonte": fonte}


def regra(ttl=5):
    cam = caminho()
    if _cache["caminho"] != cam or time.time() - _cache["quando"] > ttl:
        try:
            with open(cam, encoding="utf-8") as f:
                _cache.update(quando=time.time(), caminho=cam, texto=f.read())
        except OSError:
            _cache.update(quando=0, caminho=None, texto=None)
            raise RegraNaoEncontrada("regra não encontrada em %s" % cam)
    return interpretar(_cache["texto"], cam)


FEED_TIPOS = ("tarefa", "gate", "pausa", "lancar", "acao", "alerta", "desperdicio", "fila", "vigia")


def ativos(ag=None, itens_av=None):
    """Quem está ativo agora, numa lista só: os agentes do cabeçalho (servidor.agentes: sessões, subagentes, Codex, pulsos)
    mais o que só o Ao vivo enxerga (scripts, gates, tarefas pegas). Cabeçalho e pirâmide usam esta mesma conta."""
    # finalizados ficam retidos no Ao vivo, mas não são "agora"
    av = {i["id"]: i for i in (aovivo.fotografia()["itens"] if itens_av is None else itens_av) if i.get("vivo")}
    out = []
    for a in ag or []:
        if a["vivo"]:
            i = av.pop(a["id"], {})
            out.append({"id": a["id"], "nivel": a["nivel"], "titulo": a.get("tarefa") or a["nome"], "etapa": i.get("etapa") or i.get("etapa_agente") or "",
                        "cpu": i.get("cpu"), "tempo_s": i.get("tempo_s"), "estado": i.get("estado") or "ativa"})
    out += [{"id": i["id"], "nivel": i["nivel"], "titulo": i["titulo"] or i["nome"], "etapa": i["etapa"] or i["etapa_agente"] or "",
             "cpu": i["cpu"], "tempo_s": i["tempo_s"], "estado": i["estado"]} for i in av.values()]
    return out


def retrato(ag=None):
    """A regra + o que acontece agora em cada nível (agentes ativos do Ao vivo, concluídas hoje) + feed das últimas ações."""
    r = regra()
    itens = ativos(ag)
    t = time.localtime()
    zero = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    todas = db.tarefas()
    feitas = [x for x in todas if x["estado"] in ("feita", "aguardando") and (x["concluido"] or 0) >= zero]
    for n in r["niveis"]:
        daqui = [i for i in itens if i["nivel"] == n["nivel"]]
        n["ativos"] = len(daqui)
        n["titulos"] = [i["titulo"] for i in daqui][:5]
        n["agentes"] = daqui[:8]
        n["concluidas_hoje"] = sum(1 for x in feitas if x["nivel"] == n["nivel"])
    total = sum(n["concluidas_hoje"] for n in r["niveis"])
    barato = sum(n["concluidas_hoje"] for n in r["niveis"] if n["nivel"] < 3)
    r["resumo"] = {"ativos": sum(n["ativos"] for n in r["niveis"]), "hoje": total,
                   "pct_abaixo_n3": round(100 * barato / total) if total else None}
    por_id = {x["id"]: x for x in todas}
    r["feed"], vistas = [], set()
    for e in db.eventos(150):
        if e["tipo"] not in FEED_TIPOS or len(r["feed"]) >= 8:
            continue
        m = re.search(r"#(\d+)", e["texto"] or "")
        t = por_id.get(int(m[1])) if m else None
        f = frase(e, t)
        if f and f not in vistas:
            vistas.add(f)
            r["feed"].append({"id": e["id"], "quando": e["quando"], "tipo": e["tipo"], "texto": f[:140], "nivel": t["nivel"] if t else None})
    return r


_VERBO = {"pega": "Começou", "feita": "Terminou", "aguardando": "Entregou para revisão"}


def frase(e, t):
    """Evento cru do quadro -> frase com verbo e título da tarefa. None = não diz nada ao dono."""
    tx, tipo = e["texto"] or "", e["tipo"]
    tit = t["titulo"] if t else ""
    m = re.match(r"#\d+ → (\w+)", tx)
    if tipo == "tarefa" and m:
        est = m[1]
        if est == "bloqueada":
            return "Travou: %s — %s" % ((t["resultado"] or "").replace("BLOQUEADA: ", "").strip()[:80] or "sem motivo", tit)
        return "%s: %s" % (_VERBO[est], tit) if est in _VERBO and tit else None
    if tipo == "tarefa" and " revisada por " in tx:
        return "Revisada pelo orquestrador: %s" % tit if tit else None
    if tipo == "tarefa" and "voltou da revisão" in tx:
        return "Voltou para corrigir: %s — %s" % (tit, tx.split(": ", 1)[-1])
    if tipo == "tarefa":
        return "Nova tarefa: %s" % (tx.split(" ", 2)[-1]) if tx.startswith("nova #") else None
    if tipo == "gate" and tit:
        return "Gate %s: %s" % ("FALHOU" if "FALHOU" in tx else "passou", tit)
    if tipo == "vigia":
        v = re.match(r"rodada #\d+: (.+?) em \d+s", tx)
        return "Rodada do vigia terminou — %s" % v[1] if v else None
    if tipo == "pausa" and tit:
        return ("Retomou: %s" % tit) if "retomada" in tx else "Pausou: %s — %s" % (tit, tx.split(": ", 1)[-1])
    return tx or None
