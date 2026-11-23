#!/usr/bin/env python3
"""Migração pontual da auditoria de 22/11; rode --seco antes de --aplicar."""
import argparse
import os
import sqlite3
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from orquestra import config, db, efeito

LIGACOES = {117: "peso-medido-cacabugs", 1349: "502-deploy", 1922: "timeout-shopee",
            1350: "venda-sem-custo", 2201: "429-paginacao-ml",
            2137: "nf-ml-sem-vinculo", 2200: "laco-notas-ml", 2138: "anuncios-teste",
            1764: "499-sqlite"}
NOTA = "não mensurável — revisão humana pendente (auditoria 22/11)"
CORTE = datetime(2026, 11, 22).timestamp()


def executar(aplicar):
    caminho = os.environ.get("ORQUESTRA_DB") or config.caminho_db()
    if aplicar:
        con = db.conectar()
    else:
        con = sqlite3.connect("file:%s?mode=ro" % caminho, uri=True)
        con.row_factory = sqlite3.Row
    mudancas = {"aprovada": 0, "legado": 0, "nao_mensuravel": 0, "metrica": 0, "cartao_causa": 0}
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(melhorias)")}
        for m in con.execute("SELECT * FROM melhorias ORDER BY id").fetchall():
            mid = m["id"]
            tarefa = con.execute("SELECT id, estado, atualizado FROM tarefas WHERE id=?", (m["tarefa_id"],)).fetchone() if m["tarefa_id"] else None
            campos = {}
            tem_evidencia = "evidencia_aplicacao" in cols and bool(m["evidencia_aplicacao"])
            if m["estado"] == "aplicada" and not tem_evidencia:     # revisão 22/11: com evidência, nunca rebaixa
                if not tarefa or tarefa["estado"] != "feita":
                    campos["estado"] = "aprovada"
                    mudancas["aprovada"] += 1
                else:
                    dia = datetime.fromtimestamp(tarefa["atualizado"]).strftime("%Y-%m-%d")
                    campos["evidencia_aplicacao"] = "legado: tarefa #%d feita em %s (sem evidência de uso)" % (tarefa["id"], dia)
                    mudancas["legado"] += 1
            if campos.get("estado", m["estado"]) in ("aplicada", "feita") and (m["efeito"] or "sem_medida") == "sem_medida" and m["criado"] < CORTE:  # rebaixada a aprovada ainda será medida
                campos.update(efeito="nao_mensuravel", efeito_nota=NOTA)
                mudancas["nao_mensuravel"] += 1
            alvo = LIGACOES.get(mid) or LIGACOES.get(m["tarefa_id"])
            if alvo and m["metrica"] != "causa:" + alvo:
                metrica = "causa:" + alvo
                base = efeito.valor(metrica, efeito.dias_antes(CORTE))
                campos.update(metrica=metrica, linha_base=base, linha_base_em=CORTE if base is not None else None)
                if m["efeito"] != "nao_mensuravel" and "efeito" not in campos:
                    campos["efeito"] = "aguardando" if base is not None else "sem_medida"
                mudancas["metrica"] += 1
            if campos:
                print("#%d %s" % (mid, ", ".join("%s=%r" % x for x in campos.items())))
                if aplicar:
                    con.execute("UPDATE melhorias SET %s WHERE id=?" % ", ".join(k + "=?" for k in campos), tuple(campos.values()) + (mid,))
        for tid, slug in LIGACOES.items():
            if tid == 117:
                continue
            if con.execute("SELECT 1 FROM melhorias WHERE chave=? OR tarefa_id=?", ("causa:" + slug, tid)).fetchone():
                continue
            tarefa = con.execute("SELECT id,titulo,criado FROM tarefas WHERE id=?", (tid,)).fetchone()
            if not tarefa:
                continue
            metrica = "causa:" + slug
            base = efeito.valor(metrica, efeito.dias_antes(CORTE))
            print("tarefa #%d → cartão causa:%s (base %s)" % (tid, slug, base))
            mudancas["cartao_causa"] += 1
            if aplicar:
                con.execute("INSERT INTO melhorias(chave,problema,evidencia,proposta,ganho,custo,executor,risco,prioridade,estado,tarefa_id,origem,criado,atualizado,metrica,linha_base,linha_base_em,efeito) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            ("causa:" + slug, tarefa["titulo"], "tarefa #%d: %s" % (tid, tarefa["titulo"]),
                             "Conferir a mesma causa após deploy em produção.", "causa resolvida", "a medir", "orquestrador", "alto", 5,
                             "aprovada", tid, "auditoria-20261122", tarefa["criado"], CORTE, metrica, base, CORTE if base is not None else None,
                             "aguardando" if base is not None else "sem_medida"))
        if aplicar:
            con.commit()
    finally:
        con.close()
    print("contagens: " + ", ".join("%s=%d" % p for p in mudancas.items()))
    return mudancas


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    op = ap.add_mutually_exclusive_group(required=True)
    op.add_argument("--seco", action="store_true")
    op.add_argument("--aplicar", action="store_true")
    args = ap.parse_args()
    executar(args.aplicar)
