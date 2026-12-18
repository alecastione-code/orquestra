"""Triagem diária (brief 107): nada fica parado sem dono. Tarefa `aguardando` há > 12 h fecha só com prova (PR mesclado, revisão de PR já
fechado, ramo/commit já no main); o que sobra vira lista para quem decide. Melhoria sugerida de família recusada ou velha é recusada.
`gh` só por `projeto._rodar` (leitura). Sem gh, as regras de PR são puradas."""
import json
import os
import re
import subprocess
import time

from . import config, db, melhorias, projeto

LIMITE_H = 12
EXPIRA_SUGERIDA_D = 7
FAMILIA_D = 30
CADA_S = 6 * 3600
MAX_LISTA = 10
DESTINO_ORQUESTRA = "orquestra-melhorias"
PR_RE = re.compile(r"\bPR\s*#?(\d+)", re.I)
REV_RE = re.compile(r"Revis[aã]o cruzada.*?\bPR\s*#?(\d+)", re.I)
AJUSTE_RE = re.compile(r"Ajuste do PR\s*#?(\d+)", re.I)


# ------------------------------------------------------------------ estado (ao lado do banco)
def _arq():
    return os.path.join(os.path.dirname(config.caminho_db()), "triagem.json")


def _ler():
    try:
        with open(_arq(), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _gravar(d):
    os.makedirs(os.path.dirname(_arq()), exist_ok=True)
    with open(_arq(), "w", encoding="utf-8") as f:
        json.dump(d, f)


# ------------------------------------------------------------------ provas
def _repo_gh(proj):
    if proj == "orquestra":
        return config.projeto("orquestra").get("repo", "")
    return config.repo_projeto(proj) or config.repo_projeto()


def _dir_git(proj):
    p = config.projeto(proj) if proj else {}
    if not p or not (p.get("pasta") or p.get("fonte")):
        p = config.projeto() if proj != "orquestra" else {}
    d = p.get("fonte") or p.get("pasta") or ""
    return os.path.expanduser(d)


def _estado_pr(repo, n):
    """MERGED | CLOSED | OPEN | None (sem gh ou erro)."""
    if not repo:
        return None
    try:
        return (projeto._rodar(["pr", "view", str(n), "--repo", repo, "--json", "state"], timeout=30) or {}).get("state")
    except Exception:
        return None


def _no_main(pasta, ref):
    """True se `ref` (ramo ou hash) já está no main do repo local."""
    if not pasta or not os.path.isdir(pasta):
        return False
    for main in ("origin/main", "main"):
        try:
            if subprocess.run(["git", "-C", pasta, "rev-parse", "--verify", "-q", main], capture_output=True, timeout=15).returncode != 0:
                continue
            alvo = ref
            if subprocess.run(["git", "-C", pasta, "rev-parse", "--verify", "-q", alvo + "^{commit}"], capture_output=True, timeout=15).returncode != 0:
                return False
            return subprocess.run(["git", "-C", pasta, "merge-base", "--is-ancestor", alvo, main], capture_output=True, timeout=15).returncode == 0
        except Exception:
            return False
    return False


def _refs_git(texto):
    ramos = re.findall(r"\bexecutor/[\w./-]*\w", texto)
    hashes = [h for h in re.findall(r"\b(?:commit|hash|sha)\s*(?:local\s*)?[:#]?\s*([0-9a-f]{7,40})\b", texto, re.I) if re.search(r"\d", h)]
    return list(dict.fromkeys(ramos + hashes))


def _pr_da_rev(o):
    m = REV_RE.search(o["titulo"] or "")
    return int(m.group(1)) if m else None


def _julgar(t, todas_rev, cache):
    """-> (acao, motivo): acao 'revisada' | 'cancelada' | None (sem prova)."""
    proj = t["projeto"] or ""
    repo = _repo_gh(proj)
    estado = lambda n: cache.setdefault((repo, n), _estado_pr(repo, n))
    titulo, res = t["titulo"] or "", t["resultado"] or ""
    m = REV_RE.search(titulo)
    if m:
        n = int(m.group(1))
        e = estado(n)
        if e in ("MERGED", "CLOSED"):
            return "revisada", "revisão cruzada do PR %d: PR %s" % (n, e)
        if any(o["id"] > t["id"] and _pr_da_rev(o) == n for o in todas_rev):
            return "revisada", "revisão cruzada do PR %d: existe revisão mais nova" % n
    m = AJUSTE_RE.search(titulo)
    if m:
        n = int(m.group(1))
        e = estado(n)
        if e == "MERGED":
            return "revisada", "ajuste do PR %d: PR MERGED" % n
        if e == "CLOSED":
            return "cancelada", "ajuste do PR %d: PR CLOSED sem merge" % n
    prs = list(dict.fromkeys(int(x) for x in PR_RE.findall(res)))
    if prs:
        es = [estado(n) for n in prs]
        if all(e == "MERGED" for e in es):
            return "revisada", "PR %s MERGED" % ", ".join("#%d" % n for n in prs)
        if all(e == "CLOSED" for e in es):
            return "cancelada", "PR %s CLOSED sem merge" % ", ".join("#%d" % n for n in prs)
    refs = _refs_git(res)
    if refs:
        pasta = _dir_git(proj)
        if all(_no_main(pasta, r) for r in refs):
            return "revisada", "%s já está no main" % ", ".join(refs)
    return None, ""


def _linha(t):
    r = " ".join((t["resultado"] or "").split())[:110]
    prs = PR_RE.findall((t["resultado"] or "") + " " + (t["titulo"] or ""))
    acao = "revisar PR #%s" % prs[-1] if prs else "revisar e fechar (orq tarefa revisada %d)" % t["id"]
    return "T%d · %s · %s" % (t["id"], (t["titulo"] or "")[:70], (r + " → " if r else "→ ") + acao)


def _destino(proj):
    if proj == "orquestra":
        return DESTINO_ORQUESTRA
    return config.projeto().get("tarefa_orquestrador") or "orquestrador"


# ------------------------------------------------------------------ passos
def tarefas_paradas(agora=None):
    agora = agora or time.time()
    with db.conectar() as con:
        return [dict(r) for r in con.execute("SELECT * FROM tarefas WHERE estado='aguardando' AND atualizado<? ORDER BY atualizado", (agora - LIMITE_H * 3600,))]


def contagem(agora=None):
    agora = agora or time.time()
    with db.conectar() as con:
        return con.execute("SELECT COUNT(*) FROM tarefas WHERE estado='aguardando' AND atualizado<?", (agora - LIMITE_H * 3600,)).fetchone()[0]


def triar_tarefas(simular=False, agora=None):
    """-> (fechadas [(id, acao, motivo)], restam [tarefa])."""
    paradas = tarefas_paradas(agora)
    with db.conectar() as con:
        todas_rev = [dict(r) for r in con.execute("SELECT id, titulo FROM tarefas WHERE titulo LIKE 'Revis_o cruzada%'")]
    cache, feitas, restam = {}, [], []
    for t in paradas:
        acao, motivo = _julgar(t, todas_rev, cache)
        if not acao:
            restam.append(t)
            continue
        feitas.append((t["id"], acao, motivo))
        if simular:
            continue
        if acao == "revisada":
            db.tarefa_revisada(t["id"], "triagem")
        else:
            with db.conectar() as con:
                con.execute("UPDATE tarefas SET estado='cancelada', resultado=?, atualizado=? WHERE id=?",
                            ((t["resultado"] or "").rstrip() + "\ncancelada pela triagem: " + motivo, db.agora(), t["id"]))
                con.execute("DELETE FROM fila_codex WHERE tarefa_id=?", (t["id"],))
        with db.conectar() as con:
            db.evento(con, "triagem", "#%d %s pela triagem: %s" % (t["id"], acao, motivo))
    return feitas, restam


def triar_melhorias(simular=False, agora=None):
    """-> [(id, motivo)] das sugeridas recusadas."""
    agora = agora or time.time()
    out = []
    with db.conectar() as con:
        sug = [dict(r) for r in con.execute("SELECT * FROM melhorias WHERE estado='sugerida' ORDER BY criado")]
        rec = [dict(r) for r in con.execute("SELECT * FROM melhorias WHERE estado='recusada' AND atualizado>=?", (agora - FAMILIA_D * 86400,))]
    for m in sug:
        fam = next((r for r in rec if r["chave"] == m["chave"] or melhorias._norm(r["problema"]) == melhorias._norm(m["problema"])), None)
        if fam:
            out.append((m["id"], "família recusada #%d" % fam["id"]))
        elif agora - m["criado"] > EXPIRA_SUGERIDA_D * 86400:
            out.append((m["id"], "expirou sem decisão (reabrir com orq melhoria aprovar)"))
    if not simular:
        for mid, motivo in out:
            melhorias.recusar(mid, "triagem: " + motivo)
            with db.conectar() as con:
                con.execute("UPDATE melhorias SET efeito_nota=? WHERE id=?", (motivo, mid))
                db.evento(con, "triagem", "melhoria #%d recusada pela triagem: %s" % (mid, motivo))
    return out


def itens_do_dono(restam, agora=None):
    """{destino: [(idade_h, chave, linha)]} de tarefas paradas e melhorias que esperam o dono."""
    agora = agora or time.time()
    g = {}
    for t in restam:
        g.setdefault(_destino(t["projeto"] or ""), []).append(((agora - t["atualizado"]) / 3600, "T%d" % t["id"], _linha(t)))
    with db.conectar() as con:
        ms = [dict(r) for r in con.execute("SELECT * FROM melhorias WHERE estado='sugerida' OR (estado='aprovada' AND decisao_dono!='') ORDER BY criado")]
    for m in ms:
        acao = "aprovar ou recusar" if m["estado"] == "sugerida" else "decidir: " + m["decisao_dono"][:50]
        g.setdefault(DESTINO_ORQUESTRA, []).append(((agora - m["criado"]) / 3600, "M%d" % m["id"], "M%d · %s → %s" % (m["id"], m["problema"][:90], acao)))
    return g


def enviar_listas(grupos, agora=None):
    """Uma mensagem por destino (máx. 10, mais antigos primeiro); item não repete no mesmo dia. -> {destino: [chaves]}"""
    agora = agora or time.time()
    dia = time.strftime("%Y-%m-%d", time.localtime(agora))
    est = _ler()
    vistos = {k: v for k, v in (est.get("listados") or {}).items() if v == dia}
    enviados = {}
    for destino, itens in grupos.items():
        novos = [i for i in sorted(itens, key=lambda i: -i[0]) if i[1] not in vistos][:MAX_LISTA]
        if not novos:
            continue
        txt = "Fila parada: %d item(ns) esperando decisão (mais antigos primeiro):\n" % len(itens) + "\n".join(
            "- %dh %s" % (i[0], i[2]) for i in novos)
        db.msg("orquestra", destino, txt)
        for i in novos:
            vistos[i[1]] = dia
        enviados[destino] = [i[1] for i in novos]
    if enviados:
        est["listados"] = vistos
        _gravar(est)
        try:
            from . import notificar
            notificar.enviar("Orquestra · fila parada", "%d item(ns) parado(s) enviado(s) aos orquestradores." % sum(len(v) for v in enviados.values()))
        except Exception:
            pass
    return enviados


def triar(simular=False, avisar=True, agora=None):
    feitas, restam = triar_tarefas(simular, agora)
    recusadas = triar_melhorias(simular, agora)
    if not simular:
        try:
            melhorias.sincronizar()
        except Exception as e:
            with db.conectar() as con:
                db.evento(con, "alerta", "triagem: sincronizar falhou: %s" % e)
    grupos = itens_do_dono(restam, agora)
    enviados = enviar_listas(grupos, agora) if (avisar and not simular) else {}
    if not simular:
        with db.conectar() as con:
            db.evento(con, "triagem", "triagem: %d tarefa(s) fechada(s), %d melhoria(s) recusada(s), %d parada(s) para o dono" % (len(feitas), len(recusadas), len(restam)))
    return {"fechadas": feitas, "restam": restam, "melhorias": recusadas,
            "grupos": {d: [i[1] for i in sorted(v, key=lambda i: -i[0])] for d, v in grupos.items()}, "enviados": enviados}


def vigiar(agora=None):
    """Fecha tarefas a cada 30 min; listas e melhorias continuam a cada 6 h."""
    agora = time.time() if agora is None else agora
    est = _ler()
    if agora - est.get("tarefas_em", 0) >= 1800:
        est["tarefas_em"] = agora
        _gravar(est)
        triar_tarefas(agora=agora)
    if agora - est.get("triagem_em", 0) < CADA_S:
        return None
    est["triagem_em"] = agora
    _gravar(est)
    return triar(agora=agora)
