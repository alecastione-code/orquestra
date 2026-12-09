"""Reconstitui retornos de revisão a partir dos registros do lote (somente leitura)."""
import glob
import os
import re
import time
from datetime import datetime

from . import config, db, projeto


def reconstruir(dias=7, aplicar=False, pasta=None):
    pasta = pasta or config.pasta_logs_codex()
    limite = time.time() - dias * 86400
    registros = []
    nota = "fila: nenhuma linha com data comprovada"
    arquivo = projeto.arquivo_fila() if pasta == config.pasta_logs_codex() else os.path.join(pasta, config.projeto().get("fila") or "fila.out")
    if os.path.isfile(arquivo):
        with open(arquivo, encoding="utf-8", errors="replace") as f:
            linhas = f.readlines()
        # O mtime data apenas o último segmento contínuo de horários; não inventamos datas anteriores.
        dia = datetime.fromtimestamp(os.path.getmtime(arquivo)).date()
        ultimo = None
        trecho = []
        for linha in reversed(linhas):
            hora = re.match(r"^(\d\d):(\d\d)\b", linha)
            if not hora:
                continue
            minuto = int(hora[1]) * 60 + int(hora[2])
            if ultimo is not None and minuto > ultimo:
                break
            ultimo = minuto
            m = re.match(r"^\d\d:\d\d #?(\d+) BLOQUEADO por (\S+) \((.*)\)\s*$", linha)
            if m and datetime.combine(dia, datetime.min.time()).timestamp() >= limite - 86400:
                trecho.append((int(m[1]), m[3], "bloquear", m[2], datetime.combine(dia, datetime.min.time()).replace(hour=int(hora[1]), minute=int(hora[2])).timestamp()))
        registros.extend(reversed(trecho))
        nota = "fila: somente último segmento sem virada de dia, datado pelo mtime (%s); dias anteriores incertos" % dia
    for arquivo in glob.glob(os.path.join(pasta, "lanca-*-ajuste*.sh")):
        if os.path.getmtime(arquivo) < limite:
            continue
        with open(arquivo, encoding="utf-8", errors="replace") as f:
            cabecalho = f.read(1500)
        m = re.search(r"(?i)(?:\bPR\s*#|(?<!\w)#)(\d+)\b", cabecalho)
        if m:
            registros.append((int(m[1]), "script de ajuste: " + os.path.basename(arquivo), "ajuste", "script", os.path.getmtime(arquivo)))
    vistos = set()
    por_executor = {}
    tarefas_por_executor = {}
    orfaos = 0
    with db.conectar() as con:
        for pr, motivo, origem, _, quando in registros:
            chave = (pr, origem, motivo)
            if chave in vistos:
                continue
            vistos.add(chave)
            original = db._original_pr(con, pr)
            if original:
                nome = original["modelo"] or original["executor"] or "?"
                por_executor[nome] = por_executor.get(nome, 0) + 1
                tarefas_por_executor.setdefault(nome, set()).add(original["id"])
            else:
                orfaos += 1
    if aplicar:
        for pr, motivo, origem, _, quando in registros:
            db.pr_voltou(pr, motivo, origem, quando=quando, historico=True)
    percentuais = {}
    with db.conectar() as con:
        for nome, ids in tarefas_por_executor.items():
            base = con.execute("SELECT COUNT(*) FROM tarefas WHERE criado>=? AND titulo NOT LIKE 'Ajuste%' "
                               "AND COALESCE(NULLIF(modelo,''),NULLIF(executor,''),'?')=?", (limite, nome)).fetchone()[0]
            antigos = con.execute("SELECT COUNT(*) FROM tarefas WHERE id IN (%s) AND criado<?" %
                                  ",".join("?" for _ in ids), (list(ids) + [limite])).fetchone()[0]
            percentuais[nome] = round(100 * len(ids) / (base + antigos), 1)
    return {"total": len(vistos), "por_executor": por_executor, "percentual_projetado": percentuais,
            "orfaos": orfaos, "nota": nota}
