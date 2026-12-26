"""Prepara tarefas do quadro e ocupa vagas livres de Codex."""
import json
import os
import subprocess
import tempfile
import time

from . import config, db, executor, lancar, processos, coletores
from .modelos import SOL, atualizar_sol

_ultimo = 0


def _codex(t):
    nome = (t["executor"] or "").lower()
    return "codex" in nome and not any(x in nome for x in ("sonnet", "haiku", "opus"))


def _pronta(t):
    return (t["estado"] == "nova" and t["brief"].strip() and t["tipo"] != "decisao"
            and not t["espera"] and not t["substituida_por"] and _codex(t) and t["despacho"])


def contagem():
    with db.conectar() as con:
        esperando = con.execute("SELECT COUNT(*) FROM fila_codex WHERE estado='esperando'").fetchone()[0]
        novas = [dict(r) for r in con.execute("SELECT * FROM tarefas WHERE estado='nova'")]
    prontas = sum(bool(_pronta(t)) for t in novas)
    return {"fila": esperando + prontas, "esperando": esperando, "prontas": prontas,
            "quadro": sum(bool(not t["despacho"] and not t["substituida_por"] and t["brief"].strip() and _codex(t)) for t in novas),
            "sem_brief": sum(not t["brief"].strip() and not t["substituida_por"] for t in novas)}


def preparar(tid, pasta, peso, modelo=SOL, projeto="", pr=None, pr_novo=False,
             branch=None, resultado=None, urgente=False, brief=None):
    if brief is not None:
        if not brief.strip():
            raise ValueError("--brief vazio")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET brief=?, atualizado=? WHERE id=?", (brief, time.time(), tid))
    t = db.tarefa(tid)
    if not t or t["estado"] != "nova" or not t["brief"].strip() or t["tipo"] == "decisao" or t["espera"] or t["substituida_por"] or not _codex(t):
        raise ValueError("tarefa não é nova despachável de Codex")
    pasta = os.path.abspath(os.path.expanduser(pasta))
    if not os.path.isdir(pasta) or subprocess.run(["git", "-C", pasta, "rev-parse", "--show-toplevel"], capture_output=True).returncode:
        raise ValueError("--dir precisa ser um diretório git")
    if peso not in lancar.PESOS or modelo not in lancar.MODELOS:
        raise ValueError("peso ou modelo inválido")
    if pr and pr_novo or pr_novo and not branch or branch and not pr_novo:
        raise ValueError("--branch exige --pr-novo; --pr e --pr-novo são exclusivos")
    if pr is not None and pr <= 0:
        raise ValueError("--pr precisa ser positivo")
    modelo, aviso = atualizar_sol(modelo)
    dados = dict(pasta=pasta, peso=peso, modelo=modelo, projeto=projeto or t["projeto"], pr=pr,
                 pr_novo=pr_novo, branch=branch, resultado=resultado, urgente=urgente)
    with db.conectar() as con:
        con.execute("UPDATE tarefas SET despacho=?, atualizado=? WHERE id=?", (json.dumps(dados), time.time(), tid))
        db.evento(con, "despacho", "#%d pronta para Codex" % tid)
    return dict(dados, aviso=aviso) if aviso else dados


def _avisar(tarefas, agora):
    for t in tarefas:
        if not _codex(t) or t["despacho"] or not t["brief"].strip() or t["tipo"] == "decisao" or t["espera"]:
            continue
        marcador = "vaga de Codex livre; #%d sem despacho" % t["id"]
        with db.conectar() as con:
            ultimo = con.execute("SELECT MAX(criado) FROM mensagens WHERE de='orquestra' AND texto LIKE ?", (marcador + "%",)).fetchone()[0]
        if ultimo and agora - ultimo < 6 * 3600:
            continue
        db.msg("orquestra", t["sessao_mae"] or "orquestrador",
               marcador + ": `orq tarefa pronta %d --dir … --peso …` ou `orq lancar`" % t["id"])


def vigiar(agora=None):
    global _ultimo
    agora = time.time() if agora is None else agora
    if agora - _ultimo < 60:
        return None
    _ultimo = agora
    lancar.recriar_esperadores(agora)
    freio = lancar.freio_ritmo()
    with db.conectar() as con:
        # o que o freio segura não conta como fila: senão travaria o urgente do quadro
        if any(not lancar._segura_ritmo(r, freio) for r in lancar._fila(con)):
            return None
        tarefas = [dict(r) for r in con.execute("SELECT * FROM tarefas WHERE estado='nova' ORDER BY criado,id")]
        reservas = con.execute("SELECT COUNT(*) FROM fila_codex WHERE estado='iniciando' AND criado>?", (agora - 5,)).fetchone()[0]
    ativos = len(coletores.codex_processos()) + reservas
    fora = len(processos.pesados_fora())
    prontas = sorted((t for t in tarefas if _pronta(t)), key=lambda t: (-json.loads(t["despacho"])["urgente"], t["criado"], t["id"]))
    if ativos < 3 and not prontas:
        _avisar(tarefas, agora)
    if not prontas:
        return None
    decisao = executor.decidir()[0]
    for t in prontas:
        d = json.loads(t["despacho"])
        if lancar._segura_ritmo(d, freio):
            continue
        if decisao["decisao"] not in ("codex", "codex+", "os-dois") and not d["urgente"]:
            continue
        if "só urgente" in decisao["motivo"] and not d["urgente"]:
            continue
        carga = lancar._carga() if d["peso"] == "pesado" and (ativos == 2 or fora) else None
        if not lancar._cabe(d, ativos, bool(carga and carga["pesado_liberado"]), fora):
            continue
        with tempfile.NamedTemporaryFile(mode="w", suffix=".md", encoding="utf-8", delete=False) as f:
            f.write(t["brief"])
            caminho = f.name
        try:
            resultado = d["resultado"] or os.path.join(os.path.dirname(config.caminho_db()), "resultados", "O{tid}", "RESULTADO.md")
            r = lancar.lancar(caminho, d["modelo"], d["pasta"], titulo=t["titulo"], projeto=d["projeto"],
                             peso=d["peso"], urgente=d["urgente"], pr_novo=d["pr_novo"], branch=d["branch"],
                             pr=d["pr"], resultado=resultado, substitui=t["id"])
        except lancar.CotaRecusada as erro:
            prefixo = "#%d " % t["id"]
            marcador = prefixo + "aguardando cota (%s): " % erro.motivo
            with db.conectar() as con:
                con.execute("BEGIN IMMEDIATE")
                ultimo = con.execute(
                    "SELECT texto FROM eventos WHERE tipo='despacho' AND texto LIKE ? ORDER BY id DESC LIMIT 1",
                    (prefixo + "%",)).fetchone()
                if not ultimo or not ultimo["texto"].startswith(marcador):
                    db.evento(con, "despacho", marcador + str(erro))
            return None
        except Exception as erro:     # não repete o mesmo erro a cada minuto: tira o despacho e avisa quem marcou
            with db.conectar() as con:
                con.execute("UPDATE tarefas SET despacho='' WHERE id=?", (t["id"],))
                db.evento(con, "despacho", "#%d falhou ao lançar: %s" % (t["id"], str(erro)[:200]))
            db.msg("orquestra", t["sessao_mae"] or "orquestrador",
                   "Despacho automático da #%d falhou (%s); despacho removido. Corrija e rode `orq tarefa pronta` de novo." % (t["id"], str(erro)[:150]))
            return None
        finally:
            os.unlink(caminho)
        with db.conectar() as con:
            if r.get("aviso"):
                db.evento(con, "despacho", "#%d: %s" % (t["id"], r["aviso"]))
            db.evento(con, "despacho", "#%d lançada como #%d" % (t["id"], r["tarefa"]))
        return r
    return None
