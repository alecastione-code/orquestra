"""Faixas do topo da Visão geral: contexto das sessões, "Esperando você" e resumo do dia em 5 linhas."""
import json
import os
import time
from datetime import datetime

from . import custos, db, executores
from .segredos import SEGREDO

CTX_AMARELO = 300_000
CTX_VERMELHO = 600_000
VIVA_S = 7200            # sessão Claude "viva" para o alerta de contexto: mexeu nas últimas 2 h
LINK_APP = "claude://claude.ai/epitaxy/"
_cache = {"t": 0.0, "v": None}


def _mil(n):
    return "%d mil" % round(n / 1000.0)


def _sessoes_claude(itens):
    return [i for i in itens if i.get("tipo") in ("claude", "orquestrador") and i.get("id", "").startswith("claude:") and i.get("vivo", True)]


def _estado_passar_vez():
    """{id da sessão: tokens} lido de ~/.claude/passar-vez/<session_id>.json (gravado pelo hook global passar-vez-hook).
    O Orquestra só LÊ: o detector é o hook; aqui não existe um segundo."""
    pasta = os.environ.get("ORQUESTRA_PASSAR_VEZ") or os.path.expanduser("~/.claude/passar-vez")
    out = {}
    try:
        nomes = os.listdir(pasta)
    except OSError:
        return out
    for n in nomes:
        if n.endswith(".json"):
            try:
                with open(os.path.join(pasta, n), encoding="utf-8") as f:
                    out[n[:-5]] = int(json.load(f).get("tokens") or 0)
            except (OSError, ValueError, TypeError, AttributeError):
                pass
    return out


def alertas_contexto(itens):
    """Faixa amarela a partir de 300 mil tokens, vermelha a partir de 600 mil, para sessões Claude vivas (mexeram nas últimas 2 h).
    O tamanho vem do arquivo de estado do hook passar-vez; o hook avisa a partir de 300k, então abaixo disso não há arquivo."""
    est, out = _estado_passar_vez(), []
    for i in _sessoes_claude(itens):
        ctx = est.get(i.get("id_completo") or "", 0)
        if ctx < CTX_AMARELO or (i.get("ultimo_movimento_s") or 0) > VIVA_S:
            continue
        out.append({"nivel": "vermelho" if ctx >= CTX_VERMELHO else "amarelo", "sessao": i["id"], "titulo": i["nome"], "contexto": ctx,
                    "texto": "%s: contexto %s — passar a vez para sessão nova com resumo" % (i["nome"], _mil(ctx))})
    return sorted(out, key=lambda a: -a["contexto"])


def passagem(itens, sessao):
    """Texto da PASSAGEM para colar num chat novo: o PASSAGEM.md da raiz do projeto da sessão (regra "Passar a vez").
    Sem o arquivo, devolve um resumo mínimo avisando que falta."""
    i = next((x for x in itens if x.get("id") == sessao), None)
    if not i:
        raise KeyError("sessão %s não encontrada" % sessao)
    arq = os.path.join(i.get("pasta") or "", "PASSAGEM.md")
    try:
        with open(arq, encoding="utf-8", errors="replace") as f:
            return {"texto": SEGREDO.sub("[oculto]", f.read(20000)), "arquivo": arq, "existe": True}
    except OSError:
        pass
    abertas = [t for t in db.tarefas() if t["estado"] in ("pega", "nova", "aguardando", "bloqueada") and not t.get("auto")][:8]
    L = ["(sem PASSAGEM.md em %s — peça ao chat para criá-la; resumo mínimo abaixo)" % (i.get("pasta") or "?"), "",
         "Sessão anterior: %s (%s)" % (i["nome"], i.get("modelo", "?")), "Última ação: %s" % (i.get("ultima_frase") or i.get("etapa") or "—")]
    L += ["- #%d [%s] %s" % (t["id"], t["estado"], t["titulo"]) for t in abertas]
    return {"texto": "\n".join(L), "arquivo": arq, "existe": False}


def esperando(itens, status=None):
    """Sessões em ESPERANDO_DONO, da mais velha (parada há mais tempo) para a mais nova. Some sozinha quando a sessão volta a rodar."""
    ws = [i for i in _sessoes_claude(itens) if i.get("estado") == "esperando_dono"]
    if status is not None:       # só pergunta real (resumo do turno com ask/blocked); relatório de fim de turno não conta
        reais = {t["cli"] for t in status["trabalhos"] if t["estado"] == "esperando_dono"}
        ws = [i for i in ws if i.get("id_completo") in reais]
    ws.sort(key=lambda i: -(i.get("ultimo_movimento_s") or 0))
    return [{"id": i["id"], "titulo": i["nome"], "parada_s": i.get("ultimo_movimento_s") or 0, "frase": i.get("ultima_frase") or i.get("etapa") or "",
             "link": (LINK_APP + i["app_id"]) if i.get("app_id") else None, "projeto": i.get("detalhe", "")} for i in ws]


def _dur(s):
    return "%d min" % (s // 60) if s < 3600 else "%d h %02d min" % (s // 3600, s % 3600 // 60) if s < 86400 else "%d d" % (s // 86400)


def resumo_dia(itens=None, cotas=None, agora=None, max_idade=45, status=None):
    """5 linhas: gasto por papel, tarefas feitas, gate de 1ª, o que espera o dono e as cotas."""
    if not itens and _cache["v"] and time.time() - _cache["t"] < max_idade and agora is None:
        return _cache["v"]
    agora_dt = datetime.fromtimestamp(agora) if agora else datetime.now()
    dia = agora_dt.strftime("%Y-%m-%d")
    rows = custos.linhas({dia})
    papel = executores.resumo_papel(rows)
    ts = db.tarefas()
    d = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d") if t else None
    feitas = [t for t in ts if t["estado"] in ("feita", "aguardando") and d(t["concluido"]) == dia]
    auto = [t for t in feitas if t.get("auto")]
    rev = [t for t in feitas if t["entrega"]]
    gate = "%d%% (%d de %d revisadas)" % (round(100 * sum(1 for t in rev if t["entrega"] == "primeira") / len(rev)), sum(1 for t in rev if t["entrega"] == "primeira"), len(rev)) if rev else "sem tarefa revisada hoje"
    espera = esperando(itens or [], status)
    cs = cotas if cotas is not None else db.cotas()
    pedaco = lambda c: "%s %s%%%s" % ({"claude-5h": "5 h", "claude-semanal": "semanal", "codex": "Codex"}.get(c["agente"], c["agente"].replace("claude-semanal-", "semanal ")),
                                       round(c["usado_pct"]), " ⚠" if c["estoura"] else "")
    linhas = [
        "Gasto equivalente hoje: R$ %.2f — orquestrador R$ %.2f (%d sessão(ões)) · executores R$ %.2f (%d)" % (
            papel["orquestrador"]["brl"] + papel["executores"]["brl"], papel["orquestrador"]["brl"], papel["orquestrador"]["sessoes"],
            papel["executores"]["brl"], papel["executores"]["sessoes"]),
        "Tarefas feitas hoje: %d (%d automáticas dos executores, %d do quadro)" % (len(feitas), len(auto), len(feitas) - len(auto)),
        "Gate verde de 1ª: " + gate,
        ("Esperando você: %d sessão(ões), a mais antiga há %s" % (len(espera), _dur(espera[0]["parada_s"]))) if espera else "Esperando você: ninguém",
        "Cotas: " + (" · ".join(pedaco(c) for c in cs) if cs else "sem leitura")]
    r = {"linhas": linhas, "papel": papel, "feitas": len(feitas), "automaticas": len(auto), "dia": dia}
    if agora is None:
        _cache.update(t=time.time(), v=r)
    return r
