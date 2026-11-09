"""Hierarquia de executores (pirâmide). A regra vive na skill orquestrar; aqui só se lê e interpreta a cada pedido."""
import os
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


def retrato():
    """A regra + o que acontece agora em cada nível (ativos do Ao vivo e concluídas hoje)."""
    r = regra()
    itens = aovivo.fotografia()["itens"]
    t = time.localtime()
    zero = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    feitas = [x for x in db.tarefas() if x["estado"] in ("feita", "aguardando") and (x["concluido"] or 0) >= zero]
    for n in r["niveis"]:
        ativos = [i for i in itens if i["nivel"] == n["nivel"]]
        n["ativos"] = len(ativos)
        n["titulos"] = [i["titulo"] or i["nome"] for i in ativos][:5]
        n["concluidas_hoje"] = sum(1 for x in feitas if x["nivel"] == n["nivel"])
    return r
