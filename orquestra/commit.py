"""Preparação e conferência do commit feito pelo Orquestra após o Codex."""
import fnmatch
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from urllib.parse import urlsplit

from . import config
from . import projeto as projeto_mod

NOMES = [".env*", "*.pem", "*.key", "*.p12", "id_rsa*", "id_ed25519*",
         "*credentials*.json", "*secret*", ".npmrc", ".netrc", "settings.local.json"]
CONTEUDOS = [r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"ghp_[A-Za-z0-9]{30,}",
             r"github_pat_", r"sk-[A-Za-z0-9]{20,}", r"sk-ant-", r"AKIA[0-9A-Z]{16}", r"xox[baprs]-"]


def comando(args, pasta, timeout=60, aceitar=()):
    try:
        p = subprocess.run(args, cwd=pasta, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise ValueError("timeout em %s" % args[0]) from e
    if p.returncode and p.returncode not in aceitar:
        raise ValueError((p.stderr or p.stdout).strip() or "%s falhou" % args[0])
    return p


def git(pasta, *args, aceitar=()):
    return comando(["git", *args], pasta, aceitar=aceitar)


def base_remota(pasta):
    p = git(pasta, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", aceitar=(1,))
    if p.returncode == 0:
        return p.stdout.strip()
    remoto = git(pasta, "ls-remote", "--symref", "origin", "HEAD").stdout
    m = re.search(r"^ref: refs/heads/([^\s]+)\s+HEAD$", remoto, re.M)
    return "origin/" + m.group(1) if m else "origin/main"


def _repo_normalizado(repo):
    repo = (repo or "").strip().rstrip("/")
    if not repo:
        return ""
    if os.path.isabs(repo):
        return "file://" + os.path.realpath(repo)
    if re.match(r"^[^/@:]+@[^:]+:.+$", repo):
        host, caminho = repo.split(":", 1)
        repo = "ssh://%s/%s" % (host, caminho)
    elif "://" not in repo:
        repo = "https://github.com/" + repo
    partes = urlsplit(repo)
    caminho = partes.path.strip("/")
    if caminho.endswith(".git"):
        caminho = caminho[:-4]
    return (partes.hostname or "").lower() + "/" + caminho.lower()


def publicar_remoto(pasta, projeto):
    """Fetch/merge/push/PR só se o origin da pasta é o repo do projeto (sem projeto: o que bater com o origin)."""
    origin = git(pasta, "config", "--get", "remote.origin.url", aceitar=(1,)).stdout.strip()
    if not origin:
        return False
    candidatos = [projeto] if isinstance(projeto, dict) and projeto else config.projetos()
    for p in candidatos:
        if p.get("repo") and _repo_normalizado(origin) == _repo_normalizado(p["repo"]):
            return p.get("publicar_remoto") is not False
    return False


class WorktreeOcupada(ValueError):
    pass


class TrabalhoAlheio(WorktreeOcupada):
    def __init__(self, pasta, head, commits, arquivos):
        self.head = head
        self.motivo = (tuple(commits), tuple(arquivos))
        detalhes = []
        if commits:
            detalhes.append("commits: " + ", ".join(commits))
        if arquivos:
            detalhes.append("arquivos: " + ", ".join(arquivos[:5]))
        super().__init__("trabalho local em %s (%s). Para descartar, use --descartar-local" %
                         (pasta, "; ".join(detalhes)))


def _status_relevante(status):
    entradas = iter(status.rstrip("\0").split("\0")) if status else iter(())
    for item in entradas:
        estado, caminho = item[:2], item[3:]
        caminhos = [caminho]
        if "R" in estado or "C" in estado:
            caminhos.append(next(entradas))
        for nome in caminhos:
            if not any(fnmatch.fnmatch(os.path.basename(nome), p) for p in ("*RESULTADO*", "brief-*.md")):
                yield estado, nome


def _arquivos_alheios(pasta, relevantes, finalizado):
    for estado, nome in relevantes:
        if finalizado is None or "D" in estado or estado[1] == " ":
            yield nome
            continue
        try:
            mtime = os.lstat(os.path.join(pasta, nome)).st_mtime
        except OSError:
            yield nome
            continue
        if mtime > finalizado:
            yield nome


def preparar(pasta, branch_existente=False, remoto=True, limpo=None, limpar=False, *,
             ignorar=None, sem_push=None, descartar_local=False):
    alvos = None
    head_conferido = None
    # limpeza só em worktree de ajuste de PR (--pr); nunca em checkout comum
    if branch_existente and limpar:
        from . import db, lancar
        real = os.path.realpath(pasta)
        with db.conectar() as con:
            if lancar.lancamento_em_curso(con, pasta=pasta, ignorar=ignorar):
                raise WorktreeOcupada("worktree em uso por lançamento em curso: " + pasta)
            anteriores = [r for r in con.execute(
                "SELECT pasta,finalizado_em,commit_final FROM lancamentos WHERE tarefa_id!=?",
                (ignorar or 0,)) if r["pasta"] and os.path.realpath(r["pasta"]) == real]
        if remoto and not descartar_local:
            base = base_remota(pasta)
            atual = git(pasta, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
            ramos = ["refs/heads/" + nome for nome in dict.fromkeys([atual, base[len("origin/"):]])]
            # Baixa os objetos sem escrever refs (nem FETCH_HEAD) antes de decidir.
            publicados = {ref: sha for sha, ref in
                          (linha.split() for linha in git(pasta, "ls-remote", "--refs", "origin", *ramos).stdout.splitlines())}
            if ramos[-1] not in publicados:
                raise ValueError("base remota não encontrada: " + base)
            alvos = [publicados[ref] for ref in ramos if ref in publicados]
            git(pasta, "fetch", "--no-tags", "--no-prune", "--no-write-fetch-head", "--no-recurse-submodules",
                "--no-auto-maintenance", "--refmap=", "origin", *dict.fromkeys(alvos))
        merge = git(pasta, "rev-parse", "-q", "--verify", "MERGE_HEAD", aceitar=(1, 128)).returncode == 0
        status = git(pasta, "--no-optional-locks", "status", "--porcelain", "-z", "--untracked-files=all").stdout
        relevantes = list(_status_relevante(status))
        if not descartar_local:
            finalizado = max((r["finalizado_em"] for r in anteriores if r["finalizado_em"] is not None),
                             default=None)
            da_orquestra = {sha for r in anteriores for sha in (r["commit_final"] or "").split()}
            head = git(pasta, "rev-parse", "HEAD").stdout.strip()
            exclusoes = alvos or ["--remotes=origin"]
            commits = []
            for linha in git(pasta, "log", "--format=%H %ct %s", head, "--not", *exclusoes).stdout.splitlines():
                sha, data, titulo = linha.split(" ", 2)
                # O Git só dá precisão de segundos para a data do commit.
                if sha not in da_orquestra and (finalizado is None or int(data) >= int(finalizado)):
                    commits.append(sha + " " + titulo)
            arquivos = list(_arquivos_alheios(pasta, relevantes, finalizado))
            if merge:
                caminho = git(pasta, "rev-parse", "--git-path", "MERGE_HEAD").stdout.strip()
                if finalizado is None or os.stat(os.path.join(pasta, caminho)).st_mtime > finalizado:
                    arquivos.append("MERGE_HEAD")
            if arquivos or commits:
                raise TrabalhoAlheio(pasta, head, commits, arquivos)
            head_conferido = head
        if merge or relevantes:
            if any(any(fnmatch.fnmatch(os.path.basename(nome).lower(), p.lower()) for p in NOMES)
                   for _, nome in relevantes):
                raise ValueError("worktree contém arquivo sensível alterado")
            if "ORQUESTRA_PS" in os.environ:
                processos = os.environ["ORQUESTRA_PS"]
            else:
                try:
                    ps = subprocess.run(["ps", "-axww", "-o", "command="], capture_output=True, text=True, timeout=5)
                except (OSError, subprocess.TimeoutExpired) as e:
                    raise ValueError("não foi possível verificar Codex vivo na pasta") from e
                if ps.returncode:
                    raise ValueError("não foi possível verificar Codex vivo na pasta")
                processos = ps.stdout
            if any("codex exec" in line and any((" -C " + c + " ") in line for c in {real, pasta}) for line in processos.splitlines()):
                raise ValueError("worktree em uso por Codex")
            dados = os.path.dirname(os.path.abspath(config.caminho_db()))
            backup = os.path.join(dados, "backups-worktree", os.path.basename(real) + "-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
            if os.path.exists(backup):
                raise ValueError("backup já existe: " + backup)
            os.makedirs(backup)
            with open(os.path.join(backup, "status.txt"), "w", encoding="utf-8") as f:
                f.write(status.replace("\0", "\n"))
                f.write("HEAD " + git(pasta, "rev-parse", "HEAD").stdout.strip() + "\n")
                if merge:
                    f.write("MERGE_HEAD " + git(pasta, "rev-parse", "MERGE_HEAD").stdout.strip() + "\n")
            with open(os.path.join(backup, "mudancas.patch"), "w", encoding="utf-8") as f:
                f.write(git(pasta, "diff", "HEAD", "--no-ext-diff").stdout)
            with open(os.path.join(backup, "indice.patch"), "w", encoding="utf-8") as f:
                f.write(git(pasta, "diff", "--cached", "--no-ext-diff").stdout)
            if merge:
                for caminho in git(pasta, "diff", "--name-only", "-z").stdout.split("\0"):
                    origem = os.path.join(pasta, caminho)
                    if caminho and os.path.isfile(origem):
                        destino = os.path.join(backup, "rastreados", caminho)
                        os.makedirs(os.path.dirname(destino), exist_ok=True)
                        shutil.copy2(origem, destino)
            for caminho in git(pasta, "ls-files", "--others", "--exclude-standard", "-z").stdout.split("\0"):
                if caminho and ("??", caminho) in relevantes:
                    destino = os.path.join(backup, "nao-rastreados", caminho)
                    os.makedirs(os.path.dirname(destino), exist_ok=True)
                    shutil.copy2(os.path.join(pasta, caminho), destino)
            if head_conferido:
                novos = git(pasta, "--no-optional-locks", "status", "--porcelain", "-z", "--untracked-files=all").stdout
                arquivos = list(_arquivos_alheios(pasta, list(_status_relevante(novos)), finalizado))
                head_agora = git(pasta, "rev-parse", "HEAD").stdout.strip()
                if arquivos or head_agora != head_conferido:
                    commits = [] if head_agora == head_conferido else git(pasta, "log", "-1", "--format=%H %s", head_agora).stdout.splitlines()
                    raise TrabalhoAlheio(pasta, head_agora, commits, arquivos)
            if merge:
                git(pasta, "merge", "--abort", aceitar=(1, 128))
            git(pasta, "reset", "--hard", "HEAD")
            if git(pasta, "rev-parse", "-q", "--verify", "MERGE_HEAD", aceitar=(1, 128)).returncode == 0:
                raise ValueError("MERGE_HEAD persiste após reset --hard HEAD")
            git(pasta, "clean", "-fd", "-e", "*RESULTADO*", "-e", "brief-*.md")
            if limpo is not None:
                limpo.append(backup)
    if not remoto:
        return git(pasta, "rev-parse", "HEAD").stdout.strip(), "", []
    if alvos is None:
        git(pasta, "fetch", "origin")
        base = base_remota(pasta)
    conflito = []
    if branch_existente:
        atual = git(pasta, "rev-parse", "--abbrev-ref", "HEAD", aceitar=(128,)).stdout.strip()
        if alvos is None:
            alvos = []
            if atual and atual != "HEAD" and git(pasta, "rev-parse", "-q", "--verify", "refs/remotes/origin/" + atual, aceitar=(1, 128)).returncode == 0:
                alvos.append("origin/" + atual)
            alvos.append(base)
        if limpar and alvos:
            # ajuste de PR parte do PR publicado: commit local sem push (ajuste bloqueado) não vai junto
            head_agora = git(pasta, "rev-parse", "HEAD").stdout.strip()
            if head_conferido and head_agora != head_conferido:
                commits = git(pasta, "log", "-1", "--format=%H %s", head_agora).stdout.splitlines()
                raise TrabalhoAlheio(pasta, head_agora, commits, [])
            locais = git(pasta, "log", "--format=%s", alvos[0] + ".." + head_agora).stdout.splitlines()
            if locais:
                if head_conferido:
                    novos = git(pasta, "--no-optional-locks", "status", "--porcelain", "-z", "--untracked-files=all").stdout
                    arquivos = [nome for _, nome in _status_relevante(novos)]
                    if arquivos:
                        raise TrabalhoAlheio(pasta, head_agora, [], arquivos)
                ref = "refs/orquestra/sem-push/%s-%s" % (atual.replace("/", "-"), datetime.now().strftime("%Y%m%d-%H%M%S"))
                git(pasta, "update-ref", ref, head_agora)
                git(pasta, "reset", "--hard", alvos[0])
                if limpo is not None:
                    limpo.append(ref)
                if sem_push is not None:
                    sem_push[ref] = locais
        for alvo in alvos:
            p = git(pasta, "merge", "--no-edit", alvo, aceitar=(1,))
            if p.returncode:
                conflito = sorted(set(git(pasta, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()))
                if not conflito:
                    raise ValueError((p.stderr or p.stdout).strip() or "merge falhou")
                break
    if head_conferido:
        git(pasta, "fetch", "origin")
    return git(pasta, "rev-parse", "HEAD").stdout.strip(), base, conflito


def _ignorar(caminho):
    caminho = os.path.realpath(caminho)
    logs = os.path.realpath(config.pasta_logs_codex())
    return caminho == logs or caminho.startswith(logs + os.sep)


def retrato(pastas, pasta_tarefa, resultado):
    dados = os.path.realpath(os.path.dirname(os.path.abspath(config.caminho_db())))
    resultado = os.path.realpath(resultado) if resultado else None
    arquivos = {}
    for raiz in dict.fromkeys(os.path.realpath(os.path.expanduser(p)) for p in pastas):
        if os.path.commonpath([dados, raiz]) == dados:
            continue
        if not os.path.isdir(raiz):
            continue
        vistos = []
        for atual, dirs, nomes in os.walk(raiz):
            dirs[:] = [d for d in dirs if not _ignorar(os.path.join(atual, d))]
            for nome in nomes:
                caminho = os.path.join(atual, nome)
                if (_ignorar(caminho) or caminho == resultado
                        or os.path.commonpath([pasta_tarefa, caminho]) == pasta_tarefa):
                    continue
                try:
                    s = os.stat(caminho)
                except OSError:
                    continue
                vistos.append((caminho, s.st_mtime_ns, s.st_size))
        if len(vistos) > 20000:
            # shortcut: pastas enormes são comparadas por maior mtime por filho imediato.
            grupos = {}
            for caminho, mtime, _ in vistos:
                filho = os.path.relpath(caminho, raiz).split(os.sep)[0]
                grupos[filho] = max(grupos.get(filho, 0), mtime)
            arquivos[raiz] = {"maximos": grupos}
        else:
            arquivos[raiz] = {"arquivos": {p: [m, s] for p, m, s in vistos}}
    return arquivos


def alterados(retrato_antes, pasta_tarefa, resultado):
    depois = retrato(retrato_antes, pasta_tarefa, resultado)
    mudados = []
    for raiz, antes in retrato_antes.items():
        atual = depois.get(raiz, {})
        chave = "arquivos" if "arquivos" in antes else "maximos"
        velho, novo = antes[chave], atual.get(chave, {})
        mudados.extend(p for p, valor in novo.items() if velho.get(p) != valor)
    return mudados[:5]


def _padroes():
    for caminho in (os.path.join(config.casa_orquestra(), "config", "sensiveis.json"),
                    os.path.join(os.path.dirname(os.path.dirname(__file__)), "config", "sensiveis.json")):
        if os.path.isfile(caminho):
            with open(caminho, encoding="utf-8") as f:
                dados = json.load(f)
            return dados["nomes"], dados["conteudos"]
    return NOMES, CONTEUDOS


def mudancas(pasta):
    p = git(pasta, "status", "--porcelain", "-z", "--untracked-files=all")
    partes = p.stdout.split("\0")
    caminhos = []
    i = 0
    while i < len(partes) and partes[i]:
        item = partes[i]
        caminhos.append(item[3:])
        i += 2 if item[:2].strip()[:1] in ("R", "C") else 1
    return caminhos


def conferir(pasta, head_inicial):
    if git(pasta, "rev-parse", "HEAD").stdout.strip() != head_inicial:
        raise ValueError("HEAD mudou durante a execução")
    caminhos = mudancas(pasta)
    nomes, conteudos = _padroes()
    for caminho in caminhos:
        nome = os.path.basename(caminho).lower()
        if nome not in (".env.example", ".env.sample") and any(fnmatch.fnmatch(nome, p.lower()) for p in nomes):
            raise ValueError("arquivo sensível no diff: %s" % caminho)
    padrao = re.compile("|".join("(?:%s)" % p for p in conteudos))
    diff = git(pasta, "diff", "HEAD", "--no-ext-diff", "--unified=0").stdout
    if any(padrao.search(linha[1:]) for linha in diff.splitlines() if linha.startswith("+") and not linha.startswith("+++")):
        raise ValueError("segredo no conteúdo adicionado")
    merge = git(pasta, "rev-parse", "-q", "--verify", "MERGE_HEAD", aceitar=(1, 128)).returncode == 0
    untracked = set(git(pasta, "ls-files", "--others", "--exclude-standard").stdout.splitlines())
    for caminho in caminhos:
        arquivo = os.path.join(pasta, caminho)
        if not os.path.isfile(arquivo):
            continue
        if merge or caminho in untracked:
            with open(arquivo, "rb") as f:
                conteudo = f.read()
            if merge and b"<<<<<<<" in conteudo:
                raise ValueError("conflito não resolvido: %s" % caminho)
            if caminho in untracked and padrao.search(conteudo.decode("utf-8", "replace")):
                raise ValueError("segredo no conteúdo adicionado: %s" % caminho)
    return caminhos


def finalizar(tid, pasta, head_inicial, branch, pr, pr_novo, mensagem, resultado, titulo_tarefa, remoto=True):
    caminhos = conferir(pasta, head_inicial)
    merge = git(pasta, "rev-parse", "-q", "--verify", "MERGE_HEAD", aceitar=(1, 128)).returncode == 0
    if not caminhos and not merge:
        return "sem alterações"
    git(pasta, "add", "-A")
    fora_commit = []
    adicionados = git(pasta, "diff", "--cached", "--name-only", "-z", "--diff-filter=A", head_inicial).stdout.split("\0")
    for caminho in adicionados:
        nome = os.path.basename(caminho)
        if fnmatch.fnmatch(nome, "*RESULTADO*") or fnmatch.fnmatch(nome, "brief-*.md"):
            fora_commit.append(caminho)
    if fora_commit:
        git(pasta, "reset", "-q", "--", *fora_commit)
    if git(pasta, "diff", "--cached", "--quiet", aceitar=(1,)).returncode == 0 and not merge:
        return "sem alterações%s" % ("; fora do commit: %s" % ", ".join(fora_commit) if fora_commit else "")
    if os.path.isfile(mensagem):
        with open(mensagem, encoding="utf-8") as f:
            texto = f.read()
    else:
        texto = ""
    if not texto.strip():
        texto = ("O%d: %s" % (tid, titulo_tarefa))[:72]
        with open(mensagem, "w", encoding="utf-8") as f:
            f.write(texto + "\n")
    titulo = texto.splitlines()[0]
    if len(titulo) > 72:
        raise ValueError("título do commit excede 72 caracteres")
    git(pasta, "commit", "-F", mensagem)
    sha = git(pasta, "rev-parse", "HEAD").stdout.strip()
    from . import db
    with db.conectar() as con:
        con.execute("UPDATE lancamentos SET commit_final=? WHERE tarefa_id=?", (sha, tid))
    if merge and git(pasta, "rev-parse", "-q", "--verify", "HEAD^2", aceitar=(1, 128)).returncode:
        raise ValueError("merge perdeu o 2º pai")
    sufixo = "; fora do commit: %s" % ", ".join(fora_commit) if fora_commit else ""
    if not remoto:
        return "commit %s; commit local; push desligado (sem repo configurado)%s" % (sha, sufixo)
    if pr_novo:
        git(pasta, "push", "-u", "origin", branch)
        corpo = ""
        if resultado and os.path.isfile(resultado):
            with open(resultado, encoding="utf-8", errors="replace") as f:
                corpo = f.read().split("\n\n", 1)[0]
        p = comando([projeto_mod.gh_exe(), "pr", "create", "--fill", "--body", corpo], pasta)
        pr = p.stdout.strip()
    elif pr:
        try:
            git(pasta, "push", "origin", "HEAD:" + branch)
        except ValueError as e:
            if not re.search(r"rejected|non-fast-forward|fetch first", str(e)):
                raise
            git(pasta, "fetch", "origin", branch)
            if git(pasta, "merge", "--no-edit", "origin/" + branch, aceitar=(1,)).returncode:
                git(pasta, "merge", "--abort", aceitar=(1, 128))
                raise
            sha = git(pasta, "rev-parse", "HEAD").stdout.strip()
            with db.conectar() as con:
                con.execute("UPDATE lancamentos SET commit_final=commit_final||' '||? WHERE tarefa_id=?", (sha, tid))
            git(pasta, "push", "origin", "HEAD:" + branch)
        for tentativa in range(3):
            try:
                estado = json.loads(comando([projeto_mod.gh_exe(), "pr", "view", str(pr),
                                             "--json", "mergeable"], pasta).stdout)["mergeable"]
            except (ValueError, KeyError, json.JSONDecodeError):
                break
            if estado != "UNKNOWN":
                if estado == "CONFLICTING":
                    sufixo += "; PR ainda CONFLICTING"
                break
            if tentativa < 2:
                time.sleep(1)
    else:
        git(pasta, "push", "origin", "HEAD")
    return "commit %s; push concluído%s%s" % (sha, "; PR %s" % pr if pr else "", sufixo)
