"""Decisões observadas e dados locais para calibrar o roteamento."""
import json
import re
from collections import Counter, defaultdict

from . import cerebro, db
from .modelos import SOL, SOL_LEGADO

_ultimo = {"quando": 0}
_PR = re.compile(r"(?i)(?:\bPR\s*#|\bdo\s*#)(\d+)\b|/pull/(\d+)\b")  # "do #N" como db.tarefa_nova


def reconstruir(agora=None):
    """Preenche apenas tarefas aceitas nos últimos 60 dias sem decisão."""
    agora = db.agora() if agora is None else agora
    feitos = 0
    with db.conectar() as con:
        for t in con.execute("SELECT t.* FROM tarefas t LEFT JOIN decisoes_nivel d ON d.tarefa_id=t.id "
                             "WHERE d.tarefa_id IS NULL AND t.estado='feita' AND COALESCE(t.concluido,t.atualizado)>=?",
                             (agora - 60 * 86400,)).fetchall():
            rec = cerebro.recomendar(t["titulo"] + " " + (t["brief"] or ""))
            con.execute("INSERT INTO decisoes_nivel(tarefa_id,criado,tipo,nivel_sugerido,nivel_usado,confianca,sinais,conflitos) "
                        "VALUES (?,?,?,?,?,?,?,?)", (t["id"], t["criado"], t["tipo"], rec["nivel"], t["nivel"],
                         rec["confianca"], json.dumps(rec["sinais"], ensure_ascii=False),
                         json.dumps(rec["conflitos"], ensure_ascii=False)))
            feitos += 1
    return feitos


def rotular(agora=None):
    agora = db.agora() if agora is None else agora
    total = 0
    with db.conectar() as con:
        tarefas = con.execute("SELECT t.*, d.nivel_sugerido FROM tarefas t JOIN decisoes_nivel d ON d.tarefa_id=t.id "
                             "WHERE t.estado='feita' AND d.rotulo IS NULL AND COALESCE(t.concluido,t.atualizado)>=?",
                             (agora - 60 * 86400,)).fetchall()      # mesma janela de reconstruir(): as sem rótulo possível não voltam para sempre
        prs_ajuste = set()
        for a in con.execute("SELECT titulo FROM tarefas WHERE titulo LIKE 'Ajuste%' OR titulo LIKE 'ajuste%'"):
            m = _PR.search(a["titulo"])
            if m:
                prs_ajuste.add(m.group(1) or m.group(2))
        ajustes = {t["id"] for t in db._originais_prs(con, prs_ajuste).values()}
        for t in tarefas:
            prs = con.execute("SELECT * FROM pos_merge WHERE tarefa_id=?", (t["id"],)).fetchall()
            ref_pr = _PR.search(" ".join(str(t[k] or "") for k in ("titulo", "brief", "resultado", "ref")))
            if prs:
                if any(not p["janela_fechada"] or db.parse_instante(p["mesclado_em"]) + 7 * 86400 > agora for p in prs):
                    continue
            elif ref_pr or (t["concluido"] or t["atualizado"]) > agora - 86400:
                continue
            defeito = any(p["revert"] or p["bug"] or p["hotfix_forca"] == "explicito" for p in prs)
            if t["id"] in ajustes:
                rotulo, motivo = "baixo", "tarefa de ajuste ligada ao PR original"
            elif t["gate_falhou"]:
                rotulo, motivo = "baixo", "gate falhou"
            elif t["voltas"] > 1:
                rotulo, motivo = "baixo", "mais de uma volta"
            elif defeito:
                rotulo, motivo = "baixo", "defeito_7d"
            elif t["entrega"] != "primeira" or t["voltas"]:
                rotulo, motivo = "indefinido", "sem aprovação de primeira"
            elif t["tipo"] in ("leitura", "script") and (t["nivel"] == 3 or any(x in (t["modelo"] or "").lower() for x in ("opus", "fable", SOL, SOL_LEGADO))):
                rotulo, motivo = "talvez_alto", "modelo de nível 3 em leitura/script"
            elif t["nivel"] > t["nivel_sugerido"]:
                rotulo, motivo = "talvez_alto", "nível usado acima do sugerido"
            else:
                rotulo, motivo = "certo", "primeira sem defeito; nível usado até o sugerido"
            con.execute("UPDATE decisoes_nivel SET nivel_usado=?, rotulo=?, rotulado_em=?, motivo=? WHERE tarefa_id=?",
                        (t["nivel"], rotulo, agora, motivo, t["id"]))
            total += 1
    return total


def vigiar():
    agora = db.agora()
    if agora - _ultimo["quando"] >= 3600:
        rotular(agora)
        _ultimo["quando"] = agora


def dataset():
    with db.conectar() as con:
        linhas = [dict(r) for r in con.execute("SELECT d.*, t.titulo FROM decisoes_nivel d "
                                               "JOIN tarefas t ON t.id=d.tarefa_id WHERE d.rotulo IS NOT NULL ORDER BY d.tarefa_id")]
    por_tipo, por_palavra = defaultdict(Counter), defaultdict(Counter)
    for r in linhas:
        r["sinais"] = json.loads(r["sinais"])
        r["conflitos"] = json.loads(r["conflitos"])
        por_tipo[r["tipo"]][r["rotulo"]] += 1
        for grupo, palavras in r["sinais"].items():
            for palavra in set(palavras):
                por_palavra[grupo + ":" + palavra][r["rotulo"]] += 1

    def resumo(contagens):
        return {k: {"n": sum(v.values()), **{x + "_pct": round(100 * v[x] / sum(v.values()), 1)
                                                 for x in ("certo", "baixo", "talvez_alto")}}
                for k, v in sorted(contagens.items())}

    palavras = resumo(por_palavra)
    elegiveis = {k: v for k, v in palavras.items() if v["n"] >= 5}
    return {"linhas": linhas, "por_tipo": resumo(por_tipo), "por_palavra": palavras,
            "candidatas_subir": sorted((k for k in elegiveis if por_palavra[k]["baixo"]),
                                        key=lambda k: (-por_palavra[k]["baixo"], k))[:5],
            "candidatas_descer": sorted((k for k in elegiveis if por_palavra[k]["talvez_alto"]),
                                         key=lambda k: (-por_palavra[k]["talvez_alto"], k))[:5]}
