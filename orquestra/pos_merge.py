"""Defeitos observáveis nos sete dias após o merge, via GitHub só leitura."""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

from . import config, db, esquecidos, projeto

CADA_S = 6 * 3600
RETOMAR_S = 15 * 60  # lista no meio (cursor > 0): próxima rodada logo
MAX_GH = 60
CONSERTO = re.compile(r"\b(fix|hotfix|conserta|corrige|regress[aã]o|quebrou|urgente)\b", re.I)
REVERT = re.compile(r"This reverts commit ([0-9a-f]{7,40})", re.I)
BUG = re.compile(r"^\s*(?:\[bug\]|bug\b)", re.I)


def _data(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _estado():
    return os.path.join(os.path.dirname(config.caminho_db()), "pos_merge.json")


def _ler():
    try:
        with open(_estado(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _arquivos(repo, n, gh):
    return {x["filename"] for x in gh(["api", "repos/%s/pulls/%s/files?per_page=100" % (repo, n), "--paginate"])}


def _codigo(arquivo):
    return bool(re.search(r"\.(?:py|js|jsx|ts|tsx|c|cc|cpp|h|java|go|rs|rb|php|sh|sql|vue|svelte)$", arquivo, re.I)) and not re.search(
        r"(^|/)(tests?|__tests__|fixtures?)/|(?:^|[._-])(?:test|spec)\.[^/]+$", arquivo, re.I)


def _referencia(texto, n):
    return bool(re.search(r"(?<!\w)#%d(?!\d)" % n, texto or ""))


def reconstruir():
    """Apaga os resultados dos repos configurados e reinicia os cursores, preservando o cache de arquivos."""
    repos = {p["repo"] for p in config.projetos() if p.get("repo")}
    with db.conectar() as con:
        con.executemany("DELETE FROM pos_merge WHERE repo=?", ((repo,) for repo in repos))
    estado = _ler()
    for repo in repos:
        estado.pop(repo, None)
    estado.pop("conferido_em", None)
    os.makedirs(os.path.dirname(_estado()), exist_ok=True)
    with open(_estado(), "w", encoding="utf-8") as f:
        json.dump(estado, f)
    return len(repos)


def coletar(agora=None):
    """Até 60 invocações gh; grava só um lote completo, e retoma os PRs restantes na próxima rodada."""
    agora = agora or datetime.now(timezone.utc)
    inicio = agora - timedelta(days=30)
    chamadas = 0

    def gh(args):
        nonlocal chamadas
        if chamadas >= MAX_GH:
            raise StopIteration
        chamadas += 1
        return projeto._rodar(args, timeout=60)

    estado = _ler()
    repos = [p["repo"] for p in config.projetos() if p.get("repo")]
    with db.conectar() as con:
        tarefas = [dict(t) for t in con.execute("SELECT id,projeto,titulo,ref FROM tarefas")]
        fechados = {(r["repo"], r["pr"]) for r in con.execute("SELECT repo,pr FROM pos_merge WHERE janela_fechada=1")}
    linhas = []
    progresso = {}
    resumo = {"prs": 0, "revert": 0, "hotfix": 0, "bug": 0, "exemplos": []}
    try:
        for repo in repos:
            prs = [p for p in gh(["pr", "list", "--repo", repo, "--state", "merged", "--limit", "2000", "--json",
                                   "number,title,body,mergedAt,mergeCommit,url"]) if p.get("mergedAt") and inicio <= _data(p["mergedAt"]) <= agora]
            prs.sort(key=lambda p: p["number"])
            resumo["prs"] += len(prs)
            if not prs:
                continue
            issues = gh(["api", "repos/%s/issues?state=all&since=%s&per_page=100" % (repo, inicio.date()), "--paginate"])
            commits = gh(["api", "repos/%s/commits?since=%s&per_page=100" % (repo, inicio.isoformat()), "--paginate"])
            arquivos = estado.setdefault("arquivos", {}).setdefault(repo, {})

            def files(p):
                n = p["number"]
                if str(n) not in arquivos:
                    arquivos[str(n)] = sorted(_arquivos(repo, n, gh))
                return set(arquivos[str(n)])

            pendentes = [p for p in prs if p["number"] > estado.get(repo, 0) and (repo, p["number"]) not in fechados]
            for p in pendentes:
                if chamadas >= MAX_GH - 1:
                    break
                try:
                    merge = _data(p["mergedAt"])
                    fim = merge + timedelta(days=7)
                    depois = [q for q in prs if merge < _data(q["mergedAt"]) <= fim]
                    shas = {p["mergeCommit"]["oid"]} if p.get("mergeCommit") else set()
                    # Só consulta commits do PR se houver um revert na janela.
                    revs = [c for c in commits if merge < _data(c["commit"]["committer"]["date"]) <= fim
                            and REVERT.search(c["commit"]["message"])]
                    if revs:
                        shas.update(c["sha"] for c in gh(["api", "repos/%s/pulls/%d/commits?per_page=100" % (repo, p["number"]), "--paginate"]))
                    revert = next((c["html_url"] for c in revs if any(s.startswith(REVERT.search(c["commit"]["message"]).group(1)) for s in shas)), None)
                    revert = revert or next((q["url"] for q in depois if re.match(r'^Revert\s+"', q["title"], re.I)
                                             and _referencia(q["title"] + " " + (q.get("body") or ""), p["number"])), None)
                    hotfix = None
                    for q in depois:
                        texto = q["title"] + " " + (q.get("body") or "")
                        if CONSERTO.search(q["title"]) and _referencia(texto, p["number"]):
                            hotfix = ("explicito", q["url"])
                            break
                    if not hotfix:
                        for q in depois:
                            if CONSERTO.search(q["title"]) and any(_codigo(f) for f in files(p) & files(q)):
                                hotfix = ("provavel", q["url"])
                                break
                    bug = next((i["html_url"] for i in issues if "pull_request" not in i and merge < _data(i["created_at"]) <= fim
                                and (BUG.search(i["title"]) or any(x["name"].lower() == "bug" for x in i.get("labels", [])))
                                and (_referencia(i["title"] + " " + (i.get("body") or ""), p["number"])
                                     or any(f in (i["title"] + " " + (i.get("body") or "")) for f in files(p)))), None)
                    projeto_nome = next((x["nome"] for x in config.projetos() if x.get("repo") == repo), "")
                    tarefa = next((t["id"] for t in tarefas if t["projeto"] in ("", projeto_nome)
                                   and esquecidos.liga_ao_pr(p["number"], t["titulo"], t["ref"])), None)
                    detalhe = json.dumps({"revert": revert, "hotfix": hotfix[1] if hotfix else None, "bug": bug}, ensure_ascii=False)
                    linhas.append((repo, p["number"], tarefa, p["mergedAt"], int(bool(revert)), int(bool(hotfix)),
                                   hotfix[0] if hotfix else "", int(bool(bug)), detalhe, int(agora >= fim), agora.timestamp()))
                    progresso[repo] = p["number"]
                    for chave, valor in (("revert", revert), ("hotfix", hotfix), ("bug", bug)):
                        if valor:
                            resumo[chave] += 1
                            if len(resumo["exemplos"]) < 3:
                                resumo["exemplos"].append((p["number"], chave, valor[1] if chave == "hotfix" else valor))
                except StopIteration:
                    break
            if not pendentes or progresso.get(repo) == pendentes[-1]["number"]:
                progresso[repo] = 0
                abertos = {str(p["number"]) for p in prs if agora < _data(p["mergedAt"]) + timedelta(days=7)}
                estado["arquivos"][repo] = {n: fs for n, fs in arquivos.items() if n in abertos}
    except StopIteration:
        pass
    # Qualquer erro gh interrompe antes desta transação: nenhuma linha da rodada é alterada.
    with db.conectar() as con:
        con.executemany("INSERT INTO pos_merge VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(repo,pr) DO UPDATE SET "
                        "tarefa_id=excluded.tarefa_id, mesclado_em=excluded.mesclado_em, revert=excluded.revert, "
                        "hotfix=excluded.hotfix, hotfix_forca=excluded.hotfix_forca, bug=excluded.bug, detalhe=excluded.detalhe, "
                        "janela_fechada=excluded.janela_fechada, conferido_em=excluded.conferido_em", linhas)
    estado.update(progresso)
    # Recomeça ao completar a lista: PRs ainda em observação precisam ser conferidos novamente.
    os.makedirs(os.path.dirname(_estado()), exist_ok=True)
    with open(_estado(), "w", encoding="utf-8") as f:
        json.dump(estado, f)
    return resumo


def vigiar(agora=None):
    agora = time.time() if agora is None else agora
    estado = _ler()
    meio = any(isinstance(v, int) and v > 0 for k, v in estado.items() if k != "conferido_em")
    if agora - estado.get("conferido_em", 0) < (RETOMAR_S if meio else CADA_S):
        return
    coletar(datetime.fromtimestamp(agora, timezone.utc))
    estado = _ler()
    estado["conferido_em"] = agora
    with open(_estado(), "w", encoding="utf-8") as f:
        json.dump(estado, f)
