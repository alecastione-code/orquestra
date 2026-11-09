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


def retrato():
    """A regra + o que acontece agora em cada nível (agentes ativos do Ao vivo, concluídas hoje) + feed das últimas ações."""
    r = regra()
    itens = [i for i in aovivo.fotografia()["itens"] if i.get("vivo")]   # finalizados ficam retidos no Ao vivo, mas não são "agora"
    t = time.localtime()
    zero = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    todas = db.tarefas()
    feitas = [x for x in todas if x["estado"] in ("feita", "aguardando") and (x["concluido"] or 0) >= zero]
    for n in r["niveis"]:
        ativos = [i for i in itens if i["nivel"] == n["nivel"]]
        n["ativos"] = len(ativos)
        n["titulos"] = [i["titulo"] or i["nome"] for i in ativos][:5]
        n["agentes"] = [{"id": i["id"], "titulo": i["titulo"] or i["nome"], "etapa": i["etapa"] or i["etapa_agente"] or "",
                         "cpu": i["cpu"], "tempo_s": i["tempo_s"], "estado": i["estado"]} for i in ativos][:8]
        n["concluidas_hoje"] = sum(1 for x in feitas if x["nivel"] == n["nivel"])
    total = sum(n["concluidas_hoje"] for n in r["niveis"])
    barato = sum(n["concluidas_hoje"] for n in r["niveis"] if n["nivel"] < 3)
    r["resumo"] = {"ativos": sum(n["ativos"] for n in r["niveis"]), "hoje": total,
                   "pct_abaixo_n3": round(100 * barato / total) if total else None}
    nivel_de = {x["id"]: x["nivel"] for x in todas}
    r["feed"] = []
    for e in db.eventos(80):
        if e["tipo"] in FEED_TIPOS and len(r["feed"]) < 8:
            m = re.search(r"#(\d+)", e["texto"] or "")
            r["feed"].append({"id": e["id"], "quando": e["quando"], "tipo": e["tipo"], "texto": (e["texto"] or "")[:140],
                              "nivel": nivel_de.get(int(m[1])) if m else None})
    return r
