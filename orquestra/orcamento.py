"""Fila por orçamento: tarefa `--quando-sobrar` espera enquanto a cota está acima do ritmo do dia."""
import time

from . import db

MOTIVO = "cota acima do ritmo do dia (%s); libera sozinha quando a cota renovar ou o ritmo voltar"


def acima_do_ritmo(cotas=None):
    return [c for c in (cotas if cotas is not None else db.cotas()) if c["acima_ritmo"]]


def em_espera(t, cotas=None):
    """Motivo (str) se a tarefa deve esperar; None se pode andar."""
    if t["estado"] != "nova" or not t.get("quando_sobrar"):
        return None
    ac = acima_do_ritmo(cotas)
    if not ac:
        return None
    return MOTIVO % ", ".join("%s: %s" % (c["agente"], c.get("texto_ritmo", "acima do ritmo")) for c in ac)


def fila(cotas=None):
    cotas = cotas if cotas is not None else db.cotas()
    return [dict(t, espera=em_espera(t, cotas)) for t in db.tarefas("nova") if em_espera(t, cotas)]


_ultimo = {"espera": None}


_vigia = {"quando": 0.0}


def verificar(min_intervalo=0):
    """Chamado em loop: avisa quando tarefas em espera são liberadas (ou entram em espera).
    `min_intervalo` (s): o vigia do servidor passa 300; antes disso não recalcula."""
    if min_intervalo and time.time() - _vigia["quando"] < min_intervalo:
        return
    _vigia["quando"] = time.time()
    esperando = {t["id"] for t in fila()}
    antes = _ultimo["espera"]
    _ultimo["espera"] = esperando
    if antes is None:
        return
    if antes == esperando:
        return
    avisos = []
    with db.conectar() as con:                  # uma conexão só para todos os eventos da volta
        for tid in sorted(antes - esperando):
            t = db.tarefa(tid)
            if t["estado"] == "nova":
                txt = "Tarefa #%d liberada da fila por orçamento: %s" % (tid, t["titulo"])
                db.evento(con, "fila", txt)
                avisos.append(txt)
        for tid in sorted(esperando - antes):
            db.evento(con, "fila", "Tarefa #%d em espera: cota acima do ritmo" % tid)
    for txt in avisos:                          # fora do `with`: db.msg abre a sua própria conexão
        db.msg("orquestra", "orquestrador", txt)
