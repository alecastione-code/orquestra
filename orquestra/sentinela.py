"""Confere recorrência das melhorias sem contador e suspeitas por lote diário."""
import glob
import os
import re
from datetime import datetime, timedelta

from . import config, db, efeito, melhorias, skills

DIA = 86400
METRICAS = ("gate_1a", "retrabalho", "custo_dia", "travadas_dia", "passos")


def _memorias():
    out = []
    for p in glob.glob(os.path.join(config.claude_home(), "projects", "*", "memory", "*.md")):
        if os.path.basename(p) == "MEMORY.md":
            continue
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                txt = f.read(10000)
            fm = skills.frontmatter(txt)
            if fm.get("type") == "feedback":
                out.append((fm.get("name") or os.path.basename(p), os.path.getmtime(p), txt))
        except OSError:
            continue
    return out


def _prova(m, todos, memorias, quando):
    limite = quando + DIA
    novo = next((x for x in todos if x["id"] != m["id"] and x["chave"] == m["chave"] and x["criado"] > limite), None)
    if novo:
        return "cartão #%d em %s" % (novo["id"], datetime.fromtimestamp(novo["criado"]).strftime("%Y-%m-%d"))
    for linha in (m["evidencia"] or "").splitlines():
        data = re.match(r"^(\d{4}-\d{2}-\d{2}):", linha)
        if data:
            try:
                if datetime.strptime(data[1], "%Y-%m-%d").timestamp() > limite:
                    return "evidência em " + data[1]
            except ValueError:
                continue
    nome_chave = m["chave"].partition(":")[2]
    for nome, mtime, txt in memorias:
        if mtime <= limite:
            continue
        if m["chave"].startswith("feedback:") and nome == nome_chave:
            return "memória %s em %s" % (nome, datetime.fromtimestamp(mtime).strftime("%Y-%m-%d"))
        if re.search(r"(?<!\d)#%d(?!\d)" % m["id"], txt) or (nome_chave and nome_chave in txt):
            return "dono corrigiu: " + nome
    return None


def rodar(agora=None, simular=False):
    agora = db.agora() if agora is None else agora
    resultado = dict(voltou=0, sem_recorrencia=0, aguardando=0, suspeitas=0, ids=[], mudancas=[])
    with db.conectar() as con:
        ultima = con.execute("SELECT MAX(quando) FROM eventos WHERE tipo='melhoria-sentinela'").fetchone()[0]
        if not simular and ultima and agora - ultima < 20 * 3600:
            return resultado
        todos = [dict(r) for r in con.execute("SELECT * FROM melhorias")]
        memorias = _memorias()
        alterados = {}
        for m in todos:
            if m["estado"] not in ("feita", "aplicada") or m["efeito"] not in ("sem_metrica", "sem_recorrencia"):
                continue
            quando = m["aplicado_em"] or m["atualizado"]
            prova = _prova(m, todos, memorias, quando)
            efeito_novo = "voltou" if prova else "sem_recorrencia" if agora - quando >= 14 * DIA else m["efeito"]
            nota = prova or ("sem recorrência em 14 d (provável ok)" if efeito_novo == "sem_recorrencia" and m["efeito"] != efeito_novo else m["efeito_nota"] or "")
            if efeito_novo != m["efeito"] or nota != (m["efeito_nota"] or ""):
                alterados[m["id"]] = (m, efeito_novo, nota)
            resultado[efeito_novo if efeito_novo in ("voltou", "sem_recorrencia") else "aguardando"] += 1
        lotes = {}
        for m in todos:
            quando = m["aplicado_em"] or m["atualizado"]
            if m["estado"] in ("feita", "aplicada", "desinstalada") and quando and 0 <= agora - quando <= 30 * DIA:
                dia = datetime.fromtimestamp(quando).date()
                lotes.setdefault(dia, []).append(m)
        eventos = []
        for dia, grupo in lotes.items():
            if datetime.fromtimestamp(agora).date() <= dia + timedelta(days=7):
                continue
            candidatos = [m for m in grupo if m["efeito"] in ("sem_metrica", "sem_recorrencia") and alterados.get(m["id"], (None, m["efeito"]))[1] != "voltou"]
            if not candidatos:
                continue
            antes = [(dia - timedelta(days=n)).isoformat() for n in range(7, 0, -1)]
            depois = [(dia + timedelta(days=n)).isoformat() for n in range(1, 8)]
            for metrica in METRICAS:
                a, b = melhorias._leitura(metrica, antes), melhorias._leitura(metrica, depois)
                if a is None or b is None or a <= 0:
                    continue
                piorou = b < a * .8 if efeito.melhor_se(metrica) == "maior" else b > a * 1.2
                if not piorou:
                    continue
                marca = "suspeita de piora: %s %g→%g (lote de %s)" % (metrica, a, b, dia)
                for m in candidatos:
                    _, e, nota = alterados.get(m["id"], (m, m["efeito"], m["efeito_nota"] or ""))
                    if marca not in nota:
                        alterados[m["id"]] = (m, e, (nota + "; " if nota else "") + marca)
                evento = "%s %s" % (dia, metrica)
                if not con.execute("SELECT 1 FROM eventos WHERE tipo='melhoria-suspeita' AND texto LIKE ? LIMIT 1", (evento + " %",)).fetchone():
                    eventos.append(evento + " " + marca)
                    resultado["suspeitas"] += 1
        for mid, (m, e, nota) in alterados.items():
            resultado["ids"].append(mid)
            resultado["mudancas"].append(dict(id=mid, chave=m["chave"], efeito=e, nota=nota))
            if not simular:
                con.execute("UPDATE melhorias SET efeito=?, efeito_nota=?, efeito_em=?, falha_desde=? WHERE id=?", (e, nota, agora if e != m["efeito"] else m["efeito_em"], agora if e == "voltou" else m["falha_desde"], mid))
                if e == "voltou":
                    melhorias._sugestao_unica(con, "rever:%d" % mid, "Rever melhoria #%d" % mid, "Avaliar causa do efeito e desinstalação segura.")
        if not simular:
            for evento in eventos:
                db.evento(con, "melhoria-suspeita", evento)
            db.evento(con, "melhoria-sentinela", "rodada")
    return resultado
