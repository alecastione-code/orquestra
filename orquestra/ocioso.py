"""Ocupa uma vaga livre com ajuste ou revisão pendente de PR do projeto acompanhado."""
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime, timedelta

from . import coletores, commit as commit_mod, config, db, lancar, processos, projeto
from .modelos import SOL

_ultimo = 0
_cache = (0, [])
_zero_desde = None


def _evento(texto):
    with db.conectar() as con:
        db.evento(con, "ocioso", texto)


def _avisar(chave, texto, intervalo=86400):
    agora = time.time()
    with db.conectar() as con:
        visto = con.execute("SELECT MAX(quando) FROM eventos WHERE tipo='ocioso' AND texto LIKE ?", (chave + "%",)).fetchone()[0]
    if visto and agora - visto < intervalo:
        return False
    db.msg("orquestra", config.projeto().get("tarefa_orquestrador") or "orquestrador", texto)
    _evento(chave + " avisado: " + texto[:180])
    return True


def _prs(agora, repo):
    global _cache
    if agora - _cache[0] >= 300:
        _cache = (agora, projeto._rodar(["pr", "list", "--repo", repo, "--json", "number,headRefName,updatedAt,isDraft,commits"], timeout=40))
    return _cache[1]


def _commit(pr, repo):
    """Data do último commit; vem do cache da lista (1 chamada ao gh a cada 5 min, não 1 por PR por minuto)."""
    commits = pr.get("commits") or [] if isinstance(pr, dict) else projeto._rodar(
        ["pr", "view", str(pr), "--repo", repo, "--json", "commits"], timeout=40).get("commits") or []
    if not commits:
        return 0
    return datetime.fromisoformat(commits[-1]["committedDate"].replace("Z", "+00:00")).timestamp()


def _veredito(log):
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            linhas = f.read().splitlines()
        mtime = os.path.getmtime(log)
        for i in range(len(linhas) - 1, -1, -1):
            cruzada = re.search(r"\b(\d\d:\d\d) cruzada rc=[01] (APROVAR|BLOQUEAR)\b", linhas[i])
            resultado = re.search(r"\bRESULT (APROVAR|BLOQUEAR)\b", linhas[i])
            if not cruzada and not resultado:
                continue
            veredito = cruzada.group(2) if cruzada else resultado.group(1)
            horario = cruzada.group(1) if cruzada else next(
                (m.group(1) for l in reversed(linhas[:i])
                 if (m := re.search(r"\b(\d\d:\d\d) (?:cruzada|inicio)\b", l))), None)
            instante = mtime
            if horario:
                hora, minuto = map(int, horario.split(":"))
                instante = datetime.fromtimestamp(mtime).replace(hour=hora, minute=minuto, second=0, microsecond=0)
                if instante.timestamp() > mtime:
                    instante -= timedelta(days=1)
                instante = instante.timestamp()
            achado = next((l for l in reversed(linhas[:i + 1]) if "cruzada rc=1 BLOQUEAR" in l), "") if veredito == "BLOQUEAR" else ""
            return veredito, achado, mtime, instante
        return None, "", mtime, mtime
    except OSError:
        return None, "", 0, 0


def _revisado_em(pasta, pr):
    """Instante da última linha '#N revisado' em fila-unica.out, ou None."""
    arquivo = os.path.join(pasta, "fila-unica.out")
    try:
        with open(arquivo, encoding="utf-8", errors="replace") as f:
            linhas = f.read().splitlines()
        mtime = os.path.getmtime(arquivo)
    except OSError:
        return None
    fim = datetime.fromtimestamp(mtime)
    dia = fim.date()
    ultimo = None
    for linha in reversed(linhas):
        horario = re.match(r"(\d\d):(\d\d) ", linha)
        if not horario:
            continue
        minuto = int(horario[1]) * 60 + int(horario[2])
        if ultimo is None and minuto > fim.hour * 60 + fim.minute:
            dia -= timedelta(days=1)
        elif ultimo is not None and minuto > ultimo:
            dia -= timedelta(days=1)
        ultimo = minuto
        if re.match(r"\d\d:\d\d #%d revisado\b" % pr, linha):
            carimbo = re.search(r"@([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2})\b", linha)
            revisado = (datetime.fromisoformat(carimbo[1]) if carimbo else
                        datetime.combine(dia, datetime.min.time()).replace(hour=int(horario[1]), minute=int(horario[2])))
            return revisado.timestamp()
    return None


def _revisado_depois(pasta, pr, instante):
    revisado = _revisado_em(pasta, pr)
    return revisado is not None and int(revisado // 60) >= int(instante // 60)


_MERGE_MAIN = re.compile(r"^Merge (branch '(main|master)'|remote-tracking branch 'origin/(main|master)')|^Merge pull request #\d+ from .*/trem/")


def _so_main_desde_revisao(pasta, pr):
    commits = pr.get("commits") or []
    revisado = _revisado_em(pasta, pr["number"])
    if revisado is not None:
        commits = [c for c in commits if datetime.fromisoformat(c["committedDate"].replace("Z", "+00:00")).timestamp() > revisado]
    else:
        commits = commits[-1:]
    return bool(commits) and all(_MERGE_MAIN.match(c.get("messageHeadline") or "") for c in commits)


def _aprovado_vale(pasta, pr, commit):
    """Revisão aprovada vale até entrar commit próprio do PR (merge da main/trem depois dela não pede cruzada nova)."""
    if _revisado_em(pasta, pr["number"]) is None:
        return False
    return _revisado_depois(pasta, pr["number"], commit) or _so_main_desde_revisao(pasta, pr)


def _reservado(pasta, pr, branch, agora):
    for nome, validade in ((str(pr), 3600), ("branch-" + branch.replace("/", "_"), 86400)):
        quem = os.path.join(pasta, "revisao", nome, "quem")
        try:
            with open(quem, encoding="utf-8") as f:
                dono = f.read().strip()
            if dono != "fixo" and agora - os.path.getmtime(quem) < validade:
                return True
        except OSError:
            pass
    return False


def _env_shell():
    """O servidor roda pelo launchd sem /opt/homebrew/bin: o vigia-rev precisa do gh, git e node."""
    extra = [os.path.expanduser("~/.local/bin"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    atual = os.environ.get("PATH", "").split(":")
    return dict(os.environ, PATH=":".join(extra + [x for x in atual if x and x not in extra]))


def _rodando(pr):
    r = subprocess.run(["pgrep", "-fl", "vigia-rev-20261204.sh"], capture_output=True, text=True)
    return any(re.search(r"vigia-rev-20261204\.sh %d(?: |$)" % pr, l) for l in r.stdout.splitlines()
               if not l.startswith(str(os.getpid()) + " "))


def _tarefa_viva(pr):
    with db.conectar() as con:
        if con.execute("SELECT 1 FROM fila_codex WHERE pr=? AND estado IN ('esperando','iniciando') LIMIT 1", (pr,)).fetchone():
            return True
        if lancar.lancamento_em_curso(con, pr=pr):
            return True
        # O cache do gh ainda pode não mostrar o commit de um lançamento recém-acabado.
        # (lançamento órfão sem finalizado_em e tarefa parada há mais de 10 min não segura o PR para sempre)
        limite = time.time() - 600
        if con.execute("SELECT 1 FROM lancamentos l JOIN tarefas t ON t.id=l.tarefa_id WHERE l.pr=? AND "
                       "((l.finalizado_em IS NULL AND t.atualizado>?) OR l.finalizado_em>?) LIMIT 1",
                       (pr, limite, limite)).fetchone():
            return True
        linhas = con.execute("SELECT titulo, brief FROM tarefas WHERE estado IN ('nova','pega') AND (titulo LIKE ? OR brief LIKE ?)",
                             ("%%PR #%d%%" % pr, "%%--pr %d%%" % pr)).fetchall()
    exato = re.compile(r"(?:PR #|--pr )%d(?!\d)" % pr)
    return any(exato.search((t or "") + "\n" + (b or "")) for t, b in linhas)

def _ajustes_hoje(pr, agora):
    inicio = datetime.fromtimestamp(agora).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    with db.conectar() as con:
        return con.execute("SELECT COUNT(*) FROM eventos WHERE tipo='ocioso' AND quando>=? AND texto LIKE ?",
                           (inicio, "ajuste #%d lançado%%" % pr)).fetchone()[0]


def _arquivo_do_achado(achado):
    return re.search(r"(?:^|\s)([\w./-]+\.[\w]+)(?::\d+)?(?=\s|:|$)", achado)


def _fora_diff(pr, achado, repo):
    arquivo = _arquivo_do_achado(achado)
    if not arquivo:
        return False
    nomes = projeto._rodar(["pr", "diff", str(pr), "--repo", repo, "--name-only"], texto=True)
    return arquivo.group(1) not in nomes.splitlines()


def _na_fila_ok(pasta, pr):
    try:
        with open(os.path.join(pasta, "fila-unica.ok"), encoding="utf-8") as f:
            return str(pr) in f.read().splitlines()
    except OSError:
        return False


def vigiar(agora=None):
    global _ultimo, _zero_desde
    agora = time.time() if agora is None else agora
    if agora - _ultimo < 60:
        return None
    _ultimo = agora
    try:
        with open(os.path.join(config.casa_orquestra(), "config", "ocioso.json"), encoding="utf-8") as f:
            opcoes = json.load(f)
    except (OSError, ValueError):
        opcoes = {}
    if not opcoes.get("ligado", True):
        return None
    cfg = config.projeto()
    if not cfg.get("repo") or not cfg.get("pasta"):
        return None
    ativos = len(coletores.codex_processos())
    _zero_desde = agora if ativos == 0 and _zero_desde is None else (None if ativos else _zero_desde)
    fora = len(processos.pesados_fora())
    if not lancar._cabe({"peso": "pesado", "urgente": False}, ativos,
                        lancar._carga()["pesado_liberado"] if ativos + fora >= 2 else False, fora):
        return None
    if _zero_desde is not None and agora - _zero_desde >= 900:
        with db.conectar() as con:
            fila = con.execute("SELECT COUNT(*) FROM fila_codex WHERE estado='esperando'").fetchone()[0]
        if fila and _avisar("vaga ociosa", "0 Codex há 15 min; trabalho: fila %d" % fila, 3600):
            return "aviso de ociosidade"
    pasta = os.path.expanduser(cfg["pasta"])
    repo = cfg["repo"]
    try:
        pendentes = []
        for pr in _prs(agora, repo):
            if pr["isDraft"] or pr["number"] in opcoes.get("pular_prs", []) or pr["headRefName"].startswith("trem/"):
                continue
            n = pr["number"]
            veredito, achado, mtime, instante = _veredito(os.path.join(pasta, "vigia-rev-%d.log" % n))
            commit = _commit(pr, repo)
            if veredito == "BLOQUEAR" and commit <= instante and not _rodando(n) and not _tarefa_viva(n):
                if _revisado_depois(pasta, n, commit):
                    continue
                sem_arquivo_main = not _arquivo_do_achado(achado) and _so_main_desde_revisao(pasta, pr)
                if sem_arquivo_main or _fora_diff(n, achado, repo):
                    motivo = achado[:180] + (" (achado sem arquivo; desde a revisão só entrou merge da main)" if sem_arquivo_main else "")
                    if _avisar("fora #%d @%d" % (n, mtime), "#%d bloqueado por achado fora do diff: %s; release-local + aprovar?" % (n, motivo)):
                        return "aviso fora do diff"
                    continue
                if _na_fila_ok(pasta, n):
                    if _avisar("aprovado #%d @%d" % (n, mtime), "#%d aprovado na fila mas a cruzada nova deu BLOQUEAR: %s; conferir se é do PR" % (n, achado[:180])):
                        return "aviso aprovado"
                    continue
                if _ajustes_hoje(n, agora) >= opcoes.get("max_ajustes_dia_pr", 2):
                    if _avisar("limite #%d %s" % (n, datetime.fromtimestamp(agora).date()), "PR #%d atingiu limite diário de ajustes automáticos" % n):
                        return "limite"
                    continue
                pendentes.append("ajuste #%d" % n)
                if _zero_desde is not None and agora - _zero_desde >= 900 and _avisar("vaga ociosa", "0 Codex há 15 min; trabalho: " + ", ".join(pendentes), 3600):
                    return "aviso de ociosidade"
                brief = "# Ajuste do PR #%d\n\n%s\n\nCorrija só isso no PR #%d, rode a prova do projeto.\n" % (n, achado, n)
                with tempfile.NamedTemporaryFile(mode="w", suffix=".md", encoding="utf-8", delete=False) as f:
                    f.write(brief)
                    caminho = f.name
                try:
                    clone = os.path.expanduser(cfg.get("clone_pr") or os.path.join(os.path.dirname(pasta), cfg["nome"] + "-github"))
                    resultado = os.path.join(os.path.dirname(config.caminho_db()), "resultados", "O{tid}", "RESULTADO.md")
                    r = lancar.lancar(caminho, SOL, clone, projeto=cfg["nome"], pr=n,
                                      peso="pesado", resultado=resultado, ajuste_ocioso=True)
                except commit_mod.TrabalhoAlheio:
                    continue
                finally:
                    os.unlink(caminho)
                return r
            atualizado = datetime.fromisoformat(pr["updatedAt"].replace("Z", "+00:00")).timestamp() if pr.get("updatedAt") else agora
            sem_vigia = veredito is None and agora - max(mtime, atualizado) > 3600
            if ((commit > mtime and agora - commit > 600) or sem_vigia) and not _reservado(pasta, n, pr["headRefName"], agora) and not _rodando(n) and not _tarefa_viva(n) \
                    and not _aprovado_vale(pasta, pr, commit):
                pendentes.append("revisão #%d" % n)
                if _zero_desde is not None and agora - _zero_desde >= 900 and _avisar("vaga ociosa", "0 Codex há 15 min; trabalho: " + ", ".join(pendentes), 3600):
                    return "aviso de ociosidade"
                subprocess.Popen(["zsh", os.path.join(pasta, "vigia-rev-20261204.sh"), str(n), "--sol"], cwd=pasta,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True, env=_env_shell())
                _evento("revisão #%d lançada" % n)
                return "revisão #%d" % n
        if _zero_desde is not None and agora - _zero_desde >= 900:
            with db.conectar() as con:
                fila = con.execute("SELECT COUNT(*) FROM fila_codex WHERE estado='esperando'").fetchone()[0]
            if fila or pendentes:
                _avisar("vaga ociosa", "0 Codex há 15 min; trabalho: %s" % (", ".join(pendentes) or "fila %d" % fila), 3600)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as erro:
        _evento("falhou: %s" % str(erro)[:180])
    return None
