"""Nada aberto fica esquecido (brief 77): PR mesclado fecha tarefa ligada, PR aberto parado vira aviso, e conferência dos pendentes da PASSAGEM.
`gh` só por `projeto._rodar` (só leitura). Aviso = evento + `orq msg` ao orquestrador do projeto, como as melhorias encaminhadas."""
import glob
import json
import os
import re
import time
from datetime import datetime

from . import config, db, projeto

CADA_MERGED_S = 600
CADA_PARADOS_S = 900
REAVISO_S = 6 * 3600
TAREFA_SEM_ATUALIZACAO_S = 2 * 3600


# ------------------------------------------------------------------ estado (arquivo ao lado do banco, como o zelador guarda seus avisos)
def _arq_estado():
    return os.path.join(os.path.dirname(config.caminho_db()), "esquecidos.json")


def _ler_estado():
    try:
        with open(_arq_estado(), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _gravar_estado(d):
    os.makedirs(os.path.dirname(_arq_estado()), exist_ok=True)
    with open(_arq_estado(), "w", encoding="utf-8") as f:
        json.dump(d, f)


def _gh_prs(estado, campos, limite=100):
    return projeto._rodar(["pr", "list", "--repo", config.repo_projeto(), "--state", estado, "--limit", str(limite), "--json", campos], timeout=40)


# ------------------------------------------------------------------ c) PR mesclado fecha tarefas ligadas
def liga_ao_pr(n, titulo, ref=""):
    """Padrões fortes só; número solto do meio do título é issue/contexto, não PR. Na dúvida, não liga."""
    n = str(int(n))
    t = titulo or ""
    if re.search(r"\bPR\s*#?%s(?!\d)" % n, t, re.I) or re.search(r"^\s*#?%s\s+rodada\b" % n, t, re.I):
        return True
    return bool(ref and re.search(r"\bPR\s*#?%s(?!\d)|(?<![\w/])pr:%s(?!\d)" % (n, n), ref, re.I))


def _depois_do_merge(t, pr):
    try:
        m = datetime.fromisoformat((pr.get("mergedAt") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return False
    return bool(t.get("criado")) and t["criado"] > m


def tarefas_de_pr_mesclado(mesclados):
    """Tarefas ligadas a PR mesclado, exceto as que ainda executam ou esperam a prova."""
    from .lancar import ESPERANDO_PASTA_PROVA, ESPERANDO_VAGA_PROVA, _pid_ativo, _pid_do_lancamento
    with db.conectar() as con:
        ts = [dict(r) for r in con.execute("SELECT id,titulo,brief,resultado,ref,estado,pid,criado,etapa FROM tarefas WHERE estado IN ('nova','pega','aguardando') "
                                           "AND id NOT IN (SELECT tarefa_id FROM fila_codex WHERE estado IN ('esperando','iniciando'))")]
    out = []
    for t in ts:
        if t["estado"] == "pega" and t["pid"] and _pid_ativo(t["pid"]):
            continue
        if (t["estado"] == "aguardando" and t["etapa"] in (ESPERANDO_VAGA_PROVA, ESPERANDO_PASTA_PROVA)
                and _pid_do_lancamento(t["pid"], t["id"])):
            continue
        for pr in sorted(mesclados, key=lambda p: p.get("mergedAt") or "", reverse=True):
            if _depois_do_merge(t, pr):      # reconserto criado depois do merge cita o PR velho, mas não foi feito por ele
                continue
            ligado = liga_ao_pr(pr["number"], t["titulo"], t["ref"] or "")
            if not ligado and re.search(r"ca[cç]a.bugs|consert|reconsert", t["titulo"], re.I):
                texto = (t["brief"] or "") + " " + (t["resultado"] or "")
                ligado = liga_ao_pr(pr["number"], "", texto) or bool(re.search(r"/pull/%d(?!\d)" % pr["number"], texto))
            if ligado:
                out.append((t, pr))
                break
    return out


def fechar_tarefas_de_prs_mesclados():
    from . import familia_pos_deploy
    achados = tarefas_de_pr_mesclado(_gh_prs("merged", "number,mergedAt,mergeCommit"))
    for t, pr in achados:
        sha = ((pr.get("mergeCommit") or {}).get("oid") or "")[:7]
        marca = "fechada auto: PR #%d MERGED %s" % (pr["number"], sha)
        with db.conectar() as con:
            r = con.execute("SELECT * FROM tarefas WHERE id=?", (t["id"],)).fetchone()
            if r["estado"] not in ("nova", "pega", "aguardando"):
                continue
            chave = familia_pos_deploy.familia(dict(r))
            if chave:
                if familia_pos_deploy.registrar(con, dict(r), pr, chave):
                    etapa = "conferir família %s no ar após deploy (PR #%d, sha %s)" % (chave, pr["number"], sha)
                    con.execute("UPDATE tarefas SET estado='aguardando',etapa=?,atualizado=?,concluido=NULL WHERE id=?", (etapa, db.agora(), t["id"]))
                    db.evento(con, "tarefa", "#%d %s" % (t["id"], etapa))
                continue
            novo = ((r["resultado"] or "").rstrip() + "\n" + marca).strip()
            agora = db.agora()
            con.execute("UPDATE tarefas SET estado='feita', resultado=?, concluido=?, atualizado=?, espera='' WHERE id=?", (novo, agora, agora, t["id"]))
            db.evento(con, "tarefa", "#%d %s" % (t["id"], marca))
    return [(t["id"], pr["number"]) for t, pr in achados]


# ------------------------------------------------------------------ a) PR aberto parado
def _mtime_pasta_L(n):
    L = config.pasta_logs_codex()
    arqs = [os.path.join(L, "vigia-rev-%d.log" % n)] + glob.glob(os.path.join(L, "revisao", str(n), "*"))
    ts = []
    for a in arqs:
        try:
            ts.append(os.path.getmtime(a))
        except OSError:
            pass
    return max(ts) if ts else None


def _linhas_fila():
    p = projeto.arquivo_fila()
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines(), os.path.getmtime(p)
    except OSError:
        return [], 0


def _hora_da_linha(linha, ref):
    """A fila só tem HH:MM: vale a ocorrência mais recente dessa hora até o mtime do arquivo (linhas antigas ficam imprecisas)."""
    m = re.match(r"(\d\d):(\d\d)\b", linha)
    if not m:
        return None
    d = datetime.fromtimestamp(ref).replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0).timestamp()
    return d - 86400 if d > ref + 60 else d


def _ultimo_result(n):
    try:
        with open(os.path.join(config.pasta_logs_codex(), "vigia-rev-%d.log" % n), encoding="utf-8", errors="replace") as f:
            rs = re.findall(r"^(RESULT\s+\S+|\d\d:\d\d (?:inicio|relançada) )", f.read(), re.M)
        # vigia relançada depois do último RESULT = em andamento, não "APROVADO fora da fila"
        return rs[-1].split()[1] if rs and rs[-1].startswith("RESULT") else ""
    except OSError:
        return ""


def _no_ok(n):
    try:
        with open(os.path.join(config.pasta_logs_codex(), "fila-unica.ok"), encoding="utf-8", errors="replace") as f:
            return str(n) in f.read().split()
    except OSError:
        return False


def motivo_parado(pr, linhas, mtime_fila, agora, limite_h):
    """None se o PR anda; senão (horas_parado, motivo)."""
    n = pr["number"]
    cita = [l for l in linhas if re.match(r"\d\d:\d\d\s+#?%d(?!\d)" % n, l)]
    tempos = [t for t in (_mtime_pasta_L(n), _hora_da_linha(cita[-1], mtime_fila) if cita else None) if t]
    horas = (agora - max(tempos)) / 3600 if tempos else None
    if horas is None:
        try:
            horas = (agora - datetime.fromisoformat(pr["updatedAt"].replace("Z", "+00:00")).timestamp()) / 3600
        except (KeyError, ValueError, AttributeError):
            horas = 0
    if _ultimo_result(n).startswith("APROVADO") and not _no_ok(n) and not (cita and re.search(r"revisado|MERGED", cita[-1])):
        return horas, "revisão APROVADO fora da fila"
    if horas > limite_h:
        return horas, "sem atividade"
    return None


def prs_parados(agora=None):
    agora = time.time() if agora is None else agora
    limite = float(config.projeto().get("pr_parado_h", 3))
    linhas, mt = _linhas_fila()
    out = []
    for pr in _gh_prs("open", "number,isDraft,updatedAt"):
        if pr.get("isDraft"):
            continue
        r = motivo_parado(pr, linhas, mt, agora, limite)
        if r:
            out.append({"pr": pr["number"], "horas": r[0], "motivo": r[1]})
    return out


def avisar_prs_parados(agora=None):
    agora = time.time() if agora is None else agora
    est = _ler_estado()
    avisos = est.setdefault("avisos", {})
    novos = []
    for x in prs_parados(agora):
        if agora - avisos.get(str(x["pr"]), 0) < REAVISO_S:
            continue
        avisos[str(x["pr"])] = agora
        txt = "PR #%d parado há %dh: %s; relançar vigia-rev-20261204.sh %d" % (x["pr"], int(x["horas"]), x["motivo"], x["pr"])
        with db.conectar() as con:
            db.evento(con, "alerta", txt)
        para = config.projeto().get("tarefa_orquestrador")
        if para:
            db.msg("orquestra", para, txt)
        novos.append(x["pr"])
    _gravar_estado(est)
    return novos


def avisar_tarefas_sem_atualizacao(agora=None):
    """Avisa o orquestrador uma vez por período sem atualização de uma tarefa em execução."""
    from .triagem import _destino
    agora = time.time() if agora is None else agora
    est = _ler_estado()
    vistos = est.get("tarefas_sem_atualizacao", {})
    with db.conectar() as con:
        tarefas = [dict(r) for r in con.execute(
            "SELECT id,projeto,atualizado,etapa FROM tarefas WHERE estado='pega' AND atualizado<? AND etapa!='esperando vaga'",
            (agora - TAREFA_SEM_ATUALIZACAO_S,))]
    novos = []
    for t in tarefas:
        chave = str(t["id"])
        if vistos.get(chave) == t["atualizado"]:
            continue
        destino = _destino(t["projeto"] or "")
        if not destino:
            continue
        txt = "Tarefa #%d em execução sem atualização há %dh%s; conferir estado e avisar o dono se houver espera." % (
            t["id"], int((agora - t["atualizado"]) / 3600),
            " (etapa: %s)" % t["etapa"][:100] if t["etapa"] else "")
        db.msg("orquestra", destino, txt)
        vistos[chave] = t["atualizado"]
        novos.append(t["id"])
    est["tarefas_sem_atualizacao"] = {str(t["id"]): vistos[str(t["id"])] for t in tarefas if str(t["id"]) in vistos}
    _gravar_estado(est)
    return novos


# ------------------------------------------------------------------ laço do servidor
def vigiar(agora=None):
    """Chamada a cada 30 s: cada medida respeita o seu intervalo."""
    agora = time.time() if agora is None else agora
    est = _ler_estado()
    if agora - est.get("merged_em", 0) >= CADA_MERGED_S:
        est["merged_em"] = agora
        _gravar_estado(est)
        fechar_tarefas_de_prs_mesclados()
    est = _ler_estado()
    if agora - est.get("parados_em", 0) >= CADA_PARADOS_S:
        est["parados_em"] = agora
        _gravar_estado(est)
        avisar_tarefas_sem_atualizacao(agora)
        avisar_prs_parados(agora)


# ------------------------------------------------------------------ d) pendentes da PASSAGEM
_ITEM = re.compile(r"^(\s*)(?:[-*]|\d+[.)])\s+")


def _itens_pendente(linhas):
    """(início, fim_exclusivo) de cada item da seção '## Pendente' (itens do primeiro nível de recuo; recuados/continuação pertencem ao anterior)."""
    ini = next((i for i, l in enumerate(linhas) if re.match(r"##\s+Pendente", l)), None)
    if ini is None:
        return []
    fim = next((i for i in range(ini + 1, len(linhas)) if linhas[i].startswith("## ")), len(linhas))
    nivel = None
    inicios = []
    for i in range(ini + 1, fim):
        m = _ITEM.match(linhas[i])
        if m and (nivel is None or len(m.group(1)) <= nivel):
            nivel = len(m.group(1)) if nivel is None else nivel
            inicios.append(i)
    return [(s, inicios[k + 1] if k + 1 < len(inicios) else fim) for k, s in enumerate(inicios)]


_FEITO = re.compile(r"\bFEITO\b.*?(?=\(\d+\)|;|$)", re.I)
_SUB = re.compile(r"\(\d+\)")


def _status_texto(texto, prs):
    """(status, provas) de um trecho: RESOLVIDO só se TODAS as referências estão fechadas."""
    cand = [int(x) for x in re.findall(r"\bPR\s*#?(\d+)", texto)] + [int(x) for x in re.findall(r"(?<![\w&])#(\d+)", texto) if int(x) >= 100]
    provas, abertos, n_ref = [], False, 0
    for n in dict.fromkeys(cand):
        if n in prs:
            p, n_ref = prs[n], n_ref + 1
            if p["state"] in ("MERGED", "CLOSED"):
                provas.append("PR #%d %s %s" % (n, p["state"], (p.get("mergedAt") or p.get("closedAt") or "")[:10]))
            else:
                abertos = True
                provas.append("PR #%d aberto" % n)
    for n in dict.fromkeys(int(x) for x in re.findall(r"\btarefa\s*#?(\d+)", texto, re.I) + [str(c) for c in cand if c >= 1000]):
        try:
            t = db.tarefa(n)
        except KeyError:
            continue
        n_ref += 1
        if t["estado"] in ("feita", "cancelada"):
            provas.append("tarefa %d %s" % (n, t["estado"]))
        else:
            abertos = True
            provas.append("tarefa %d %s" % (n, t["estado"]))
    return ("SEM-REF" if not n_ref else ("ABERTO" if abertos else "RESOLVIDO")), provas


def conferir_pendentes(arquivo):
    """[(status, texto, prova, (ini, fim))]. Refs dentro de "FEITO ..." não contam; item com (1)…(2)… só é
    RESOLVIDO se cada subitem for (subitem sem referência mantém o item ABERTO)."""
    with open(arquivo, encoding="utf-8") as f:
        linhas = f.read().split("\n")
    prs = {p["number"]: p for p in _gh_prs("all", "number,state,mergedAt,closedAt", 500)}
    out = []
    for s, e in _itens_pendente(linhas):
        texto = " ".join(l.strip() for l in linhas[s:e] if l.strip())
        limpo = _FEITO.sub(" ", texto)
        partes = _SUB.split(limpo)
        subs = [x for x in partes[1:] if x.strip()] if len(partes) > 2 else []
        if subs:
            res = [_status_texto(x, prs) for x in subs]
            pre = _status_texto(partes[0], prs)
            if pre[0] != "SEM-REF":
                res.append(pre)
            provas = [p for _, ps in res for p in ps]
            sts = [st for st, _ in res]
            status = "RESOLVIDO" if all(st == "RESOLVIDO" for st in sts) else ("ABERTO" if provas else "SEM-REF")
            if status == "ABERTO" and "SEM-REF" in sts:
                provas.append("subitem sem referência")
        else:
            status, provas = _status_texto(limpo, prs)
        out.append((status, texto, ", ".join(provas), (s, e)))
    return out


def aplicar_pendentes(arquivo, itens):
    """Reescreve sem os RESOLVIDO (cópia .bak-AAAAMMDD-HHMM ao lado). Devolve quantos saíram."""
    with open(arquivo, encoding="utf-8") as f:
        original = f.read()
    cortar = {i for st, _, _, (s, e) in itens if st == "RESOLVIDO" for i in range(s, e)}
    if not cortar:
        return 0
    with open(arquivo + ".bak-" + time.strftime("%Y%m%d-%H%M"), "w", encoding="utf-8") as f:
        f.write(original)
    novas = [l for i, l in enumerate(original.split("\n")) if i not in cortar]
    with open(arquivo, "w", encoding="utf-8") as f:
        f.write("\n".join(novas))
    return sum(1 for it in itens if it[0] == "RESOLVIDO")
