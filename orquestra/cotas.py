"""Cotas por IA e por janela: rótulos, alertas por previsão e entrada em lote (`orq cotas-informar`)."""
import json
import re
import unicodedata

from . import db

JANELA_5H = re.compile(r"5\s*-?\s*hour|5\s*h\b|5\s*horas?", re.I)
SEMANAL = re.compile(r"^weekly\s*(?:[·•|:\-–—]\s*(.+))?$", re.I)


def _slug(txt):
    t = unicodedata.normalize("NFD", txt.lower())
    return re.sub(r"[^a-z0-9]+", "-", "".join(c for c in t if unicodedata.category(c) != "Mn")).strip("-")


def agente_da_label(label):
    """'5-hour limit' → claude-5h · 'Weekly · all models' → claude-semanal · 'Weekly · Fable 5.1' → claude-semanal-fable."""
    l = " ".join((label or "").split())
    if JANELA_5H.search(l):
        return "claude-5h", 5.0
    m = SEMANAL.match(l)
    if m:
        modelo = (m.group(1) or "").strip()
        if not modelo or re.match(r"all\s+models?", modelo, re.I) or modelo.lower() in ("todos os modelos", "all"):
            return "claude-semanal", 168.0
        return "claude-semanal-" + (_slug(modelo).split("-")[0] or "modelo"), 168.0
    raise ValueError("label desconhecida: %r (esperava '5-hour limit', 'Weekly · all models' ou 'Weekly · <modelo>')" % label)


def janelas_do_json(dados):
    """Aceita {plan:{windows:[…]}}, {windows:[…]} ou a lista direta. Devolve [(agente, usado, resetsAt, janela_h)]."""
    if isinstance(dados, dict):
        dados = (dados.get("plan") or dados).get("windows", dados.get("windows"))
    if not isinstance(dados, list) or not dados:
        raise ValueError("formato esperado: {\"plan\":{\"windows\":[{\"label\":…,\"percentUsed\":…,\"resetsAt\":…}]}}")
    saida = []
    for w in dados:
        ag, jh = agente_da_label(w.get("label"))
        pct = w.get("percentUsed", w.get("percent_used"))
        if pct is None:
            raise ValueError("janela %r sem percentUsed" % w.get("label"))
        saida.append((ag, float(pct), w.get("resetsAt", w.get("resets_at")), jh))
    return saida


def informar(dados, fonte="claude:informado"):
    """Grava as janelas informadas pela IA (lote). Devolve a lista de agentes atualizados."""
    itens = janelas_do_json(dados)
    for ag, pct, renova, jh in itens:
        db.cota_registrar(ag, pct, renova, fonte, jh)
    return [i[0] for i in itens]


NOMES = {"claude-5h": "Claude · janela de 5 h", "claude-semanal": "Claude · semanal (todos os modelos)", "codex": "Codex · semanal"}


def nome(agente):
    if agente in NOMES:
        return NOMES[agente]
    if agente.startswith("claude-semanal-"):
        return "Claude · semanal · " + agente[len("claude-semanal-"):].capitalize()
    return agente


def alertas(cs=None):
    """Alertas só pela previsão contra a janela; leitura velha pede atualização à IA."""
    out = []
    for c in (cs if cs is not None else db.cotas()):
        if c["desatualizada"]:
            out.append("%s: cota desatualizada, peça à IA para informar." % nome(c["agente"]))
        if c["estoura"]:
            if c["janela_h"] <= 24:
                out.append("%s: no ritmo da última hora (%.1f pts/h) a janela chega a %d%% antes de renovar." % (nome(c["agente"]), c["ritmo_atual"], c["previsao_fim_pct"]))
            else:
                out.append("%s: no ritmo das últimas 24 h (%.1f pts/dia) a cota chega a %d%% antes de renovar." % (nome(c["agente"]), c["ritmo_atual"], c["previsao_fim_pct"]))
    return out
