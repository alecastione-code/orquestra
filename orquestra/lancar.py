"""`orq lancar codex`: registra a tarefa e lança o `codex exec` com log, PID e a regra de cota."""
import os
import fnmatch
import glob
import shutil
import subprocess
import tempfile
import sys
import time
import fcntl
import hashlib
import signal
import shlex
import sqlite3
import json
import re
import unicodedata
import traceback
from . import custo
from . import projeto as projeto_mod
from contextlib import contextmanager
from urllib.parse import quote

from . import app_codex, coletores, commit, config, db, notificar, processos
from .modelos import SOL, SOL_LEGADO, atualizar_sol

MODELOS = {SOL: 2, SOL_LEGADO: 2, "gpt-6-luna": 1}
_SCRIPT_CODEX = '"$@"; rc=$?; echo "$ORQ_ID exit $rc" >> "$ORQ_LOG"; exec "$ORQ_PYTHON" -m orquestra.cli _finalizar-lancamento "$ORQ_ID" "$rc"'
PESOS = {"leve": 1, "pesado": 2}
VAGAS_PADRAO = {"fator_carga_5m": 0.7, "fator_carga_1m": 0.8, "memoria_livre_min_pct": 25, "provas_simultaneas": 1}

ESPERANDO_VAGA_PROVA = "esperando vaga de prova"
ESPERANDO_PASTA_PROVA = "esperando trava da pasta"
RODANDO_PROVA = "rodando prova oficial"
REPETINDO_PROVA = RODANDO_PROVA + " (2ª tentativa)"


@contextmanager
def _lock():
    caminho = config.caminho_db() + ".vagas.lock"
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    with open(caminho, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _provas_simultaneas():
    vagas = custo.carregar_config("vagas.json", {})
    padrao = VAGAS_PADRAO["provas_simultaneas"]
    limite = vagas.get("provas_simultaneas", padrao) if isinstance(vagas, dict) else padrao
    return limite if type(limite) is int and limite >= 1 else padrao


@contextmanager
def _vaga_prova(dados, etapa):
    limite = _provas_simultaneas()
    esperando = False
    while True:
        for n in range(limite):
            with open(os.path.join(dados, "vaga-prova-%d.lock" % n), "a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                yield
                return
        if not esperando:
            etapa(ESPERANDO_VAGA_PROVA)
            esperando = True
        time.sleep(0.1)


def _rodar_prova(pasta, prova):
    p = subprocess.Popen(prova["rodar"], cwd=pasta, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         text=True, errors="replace", start_new_session=True)
    try:
        saida, _ = p.communicate(timeout=prova.get("timeout_s", 900))
        return p.returncode, saida, False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        saida, _ = p.communicate()
        return p.returncode, saida, True


class HeadMudouNaProva(ValueError):
    pass


def _rodar_prova_com_diff(pasta, prova, etapa=lambda texto: None):
    dados = os.path.dirname(os.path.abspath(config.caminho_db()))
    chave = hashlib.sha256(os.path.realpath(pasta).encode()).hexdigest()
    lock = os.path.join(dados, "prova-" + chave + ".lock")
    with _vaga_prova(dados, etapa), open(lock, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            etapa(ESPERANDO_PASTA_PROVA)
            fcntl.flock(f, fcntl.LOCK_EX)
        etapa(RODANDO_PROVA)
        return _provar_diff(pasta, prova, etapa)


def _head_prova(pasta):
    return commit.git(pasta, "rev-parse", "--verify", "HEAD", aceitar=(128,)).stdout.strip()


def _conferir_head_prova(pasta, esperado):
    if _head_prova(pasta) != esperado:
        raise HeadMudouNaProva("HEAD mudou durante a prova; commit e push barrados")


def _provar_diff(pasta, prova, etapa):
    def executar(head=None):
        resultado = _rodar_prova(pasta, prova)
        if resultado[2]:
            if head is not None:
                _conferir_head_prova(pasta, head)
            etapa(REPETINDO_PROVA)
            resultado = _rodar_prova(pasta, prova)
        return resultado

    try:
        status = commit.git(pasta, "status", "--porcelain", "--untracked-files=all").stdout
    except (ValueError, OSError):
        return executar(), True
    if not status:
        head = _head_prova(pasta)
        try:
            return executar(head), False
        finally:
            _conferir_head_prova(pasta, head)
    indice = commit.git(pasta, "rev-parse", "--git-path", "index").stdout.strip()
    if not os.path.isabs(indice):
        indice = os.path.join(pasta, indice)
    original = None
    if os.path.exists(indice):
        with open(indice, "rb") as f:
            original = f.read()
    merge_files = {}
    for nome in ("MERGE_HEAD", "MERGE_MSG", "MERGE_MODE"):
        caminho = commit.git(pasta, "rev-parse", "--git-path", nome).stdout.strip()
        if not os.path.isabs(caminho):
            caminho = os.path.join(pasta, caminho)
        if os.path.exists(caminho):
            with open(caminho, "rb") as f:
                merge_files[caminho] = f.read()
    head_inicial = commit.git(pasta, "rev-parse", "HEAD").stdout.strip()
    temporario = None
    try:
        try:
            commit.git(pasta, "add", "-A")
            commit.git(pasta, "-c", "user.name=Orquestra", "-c", "user.email=orquestra@localhost",
                       "commit", "--no-verify", "-m", "orq: prova temporária")
        except (ValueError, OSError):
            pass
        else:
            temporario = commit.git(pasta, "rev-parse", "HEAD").stdout.strip()
        return executar(temporario or head_inicial), not temporario
    finally:
        _conferir_head_prova(pasta, temporario or head_inicial)
        try:
            if temporario:
                commit.git(pasta, "reset", "--mixed", head_inicial)
        finally:
            try:
                if original is None:
                    if os.path.exists(indice):
                        os.unlink(indice)
                else:
                    with open(indice, "wb") as f:
                        f.write(original)
            finally:
                for caminho, conteudo in merge_files.items():
                    with open(caminho, "wb") as f:
                        f.write(conteudo)


def _fila(con):
    return [dict(r) for r in con.execute("SELECT f.*,t.modelo FROM fila_codex f JOIN tarefas t ON t.id=f.tarefa_id "
                                        "WHERE f.estado='esperando' AND t.estado IN ('nova','pega') "
                                        "ORDER BY f.urgente DESC, CASE f.peso WHEN 'leve' THEN 0 ELSE 1 END, f.criado, f.tarefa_id")]


def _carga():
    config_vagas = dict(VAGAS_PADRAO, **custo.carregar_config("vagas.json", {}))
    try:
        carga_1m, carga_5m, _ = os.getloadavg()
        nucleos = os.cpu_count() or 1
    except (AttributeError, OSError):
        carga_1m = carga_5m = nucleos = None
    memoria = None
    try:
        saida = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=2).stdout
        m = re.search(r"System-wide memory free percentage:\s*(\d+(?:\.\d+)?)%", saida)
        if m:
            memoria = float(m.group(1))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    cpu_ok = (carga_1m is not None and carga_5m < config_vagas["fator_carga_5m"] * nucleos
              and carga_1m < config_vagas["fator_carga_1m"] * nucleos)
    memoria_ok = memoria is None or memoria >= config_vagas["memoria_livre_min_pct"]
    return {"1m": carga_1m, "5m": carga_5m, "nucleos": nucleos, "memoria_livre_pct": memoria,
            "limite_1m": config_vagas["fator_carga_1m"] * nucleos if nucleos else None,
            "limite_5m": config_vagas["fator_carga_5m"] * nucleos if nucleos else None,
            "limite_memoria_pct": config_vagas["memoria_livre_min_pct"],
            "pesado_liberado": bool(cpu_ok and memoria_ok)}


def _cabe(item, ativos, pesado_liberado=False, fora=0):
    """`fora`: carga pesada fora do Codex (release-local, runners). Só bloqueia o pesado; leve/urgente e o máximo de 3 Codex ficam como estão."""
    return ativos < 3 and (item["urgente"] or item["peso"] == "leve" or ativos + fora < 2 or
                           (pesado_liberado and (fora == 0 or ativos < 2)))


def vagas():
    carga = _carga()
    fora = processos.pesados_fora() if config.projetos() else []
    ps_codex = coletores.codex_processos()
    if os.environ.get("ORQUESTRA_DB") or not os.path.exists(config.caminho_db()):
        con = db.conectar()
    else:
        con = sqlite3.connect("file:%s?mode=ro" % quote(config.caminho_db()), uri=True)
        con.row_factory = sqlite3.Row
    with con:
        tarefas = {r["id"]: dict(r, sandbox=None) for r in con.execute("SELECT id,titulo,pid,modelo,agente,sessao_mae FROM tarefas")}
        try:
            fila = _fila(con)
            for r in con.execute("SELECT tarefa_id,sandbox FROM fila_codex"):
                if r["tarefa_id"] in tarefas:
                    tarefas[r["tarefa_id"]]["sandbox"] = r["sandbox"]
        except sqlite3.OperationalError:  # banco real ainda sem a tabela nova
            fila = []
        ultima = con.execute("SELECT quando,texto FROM eventos WHERE tipo='ocioso' ORDER BY id DESC LIMIT 1").fetchone()
    con.close()
    rodando = []
    for p in ps_codex:
        numero = p["tarefa"] or ""
        tid = int(numero[1:]) if numero.startswith("O") and numero[1:].isdigit() else None
        t = tarefas.get(tid)
        rodando.append({"pid": p["pid"], "modelo": p["modelo"], "peso": "leve" if "luna" in p["modelo"] else "pesado",
                        "tarefa": tid if t else None, "titulo": t["titulo"] if t else p.get("comeco_prompt") or p["titulo"],
                        "chat": (t["sessao_mae"] or (t["agente"] if not t["agente"].startswith("codex-O") else "orq")) if t else "fora do orq",
                        "ha_segundos": p["ha_segundos"], "acesso_total": bool(t and t["sandbox"] == "danger-full-access")})
    agora = time.time()
    espera = [{"posicao": i, "prioridade": "urgente" if r["urgente"] else r["peso"],
               "tarefa": r["tarefa_id"], "titulo": tarefas[r["tarefa_id"]]["titulo"] if r["tarefa_id"] in tarefas else "",
               "ha_segundos": int(agora - r["criado"]), "acesso_total": r["sandbox"] == "danger-full-access"} for i, r in enumerate(fila, 1)]
    n = carga["5m"]
    limite = carga["limite_5m"]
    numero = lambda valor: ("%.1f" % valor).replace(".", ",")
    if fora and carga["pesado_liberado"] and len(ps_codex) < 2:
        status = "pesado liberado com %s rodando: carga %s < %s" % (", ".join(fora), numero(n), numero(limite))
    elif fora:
        status = "só leve/urgente: %s rodando" % ", ".join(fora)
    elif carga["pesado_liberado"]:
        status = "pesado liberado: carga %s < %s" % (numero(n), numero(limite))
    elif n is None:
        status = "só leve/urgente: carga indisponível"
    elif n >= limite:
        status = "só leve/urgente: carga %s ≥ %s" % (numero(n), numero(limite))
    elif carga["1m"] is not None and carga["1m"] >= carga["limite_1m"]:
        status = "só leve/urgente: carga 1m %s ≥ %s" % (numero(carga["1m"]), numero(carga["limite_1m"]))
    elif carga["memoria_livre_pct"] is not None:
        status = "só leve/urgente: memória livre %s%% < %s%%" % (numero(carga["memoria_livre_pct"]), carga["limite_memoria_pct"])
    else:
        status = "só leve/urgente: carga indisponível"
    return {"vagas": ["%d/3%s" % (i, " (%s)" % status if i == 3 else "") for i in range(1, 4)],
            "carga": carga, "freio": freio_ritmo(), "fora_do_codex": fora, "rodando": rodando, "fila": espera,
            "ocioso": "%s %s" % (time.strftime("%d/%m %H:%M", time.localtime(ultima["quando"])), ultima["texto"]) if ultima else "sem ação"}


def codex_bin():
    return os.path.expanduser(os.environ.get("ORQUESTRA_CODEX_BIN", "~/.local/bin/codex"))


def _limites_executor():
    from . import executor
    return dict(executor.PADRAO, **custo.carregar_config("executor.json", {}))


def _cota_codex():
    """Cota do Codex de agora (ao vivo, cache 60 s) como está no banco."""
    try:
        coletores.codex_cota_atualizar()
    except Exception:
        pass
    return next((c for c in db.cotas() if c["agente"] == "codex"), None)


def freio_ritmo():
    """Motivo (str) se a cota do Codex corre acima do ritmo do ciclo; None se está no ritmo ou sem leitura."""
    from . import executor
    folga = _limites_executor()["ritmo_folga"]
    # do banco, sem rede: roda dentro da trava do despacho
    cota = next((c for c in db.cotas() if c["agente"] == "codex"), None) if folga else None
    if not cota or not executor.ritmo_estourado(cota["usado_pct"], cota.get("horas_ate_renovar"), folga=folga):
        return None
    return "cota do Codex acima do ritmo (%.0f%% usado, renova em %.0f h): sol só urgente; luna segue" % (
        cota["usado_pct"], cota["horas_ate_renovar"])


def _segura_ritmo(item, freio):
    return bool(freio and not item["urgente"] and "luna" not in (item["modelo"] or ""))


def _checar_rodadas(titulo, texto):
    """Do 3º ajuste do mesmo caso em diante, exige que o orquestrador escreva o rumo no brief."""
    limite = _limites_executor()["max_ajustes"]
    m = re.search(r"\bajuste\s+(\d+)\b", titulo, re.I)
    if limite and m and int(m.group(1)) > limite and not re.search(r"^\W*Rumo decidido:\s*\S", texto, re.I | re.M):
        raise ValueError("recusado: %s passa de %d ajustes no mesmo caso. Decida o rumo (refazer, dividir, reduzir o escopo ou desistir) "
                         "e escreva no brief uma linha 'Rumo decidido: …'" % (titulo, limite))


class CotaRecusada(ValueError):
    def __init__(self, motivo, mensagem):
        super().__init__(mensagem)
        self.motivo = motivo


def checar_cota(forcar=False):
    """Recusa se já há 1 Codex ativo e a cota dele está abaixo de 40% de sobra (regra da skill)."""
    if forcar:
        return
    ativos = len(coletores.codex_processos())
    cota = _cota_codex()
    if cota and (cota["usado_pct"] >= _limites_executor()["codex_usado_teto"] or cota.get("bloqueado")):
        raise CotaRecusada("teto ou bloqueio", "recusado: Codex %.0f%% usado agora (teto %s)%s. Use --forcar se for urgente." % (
            cota["usado_pct"], _limites_executor()["codex_usado_teto"], ", uso bloqueado pela conta" if cota.get("bloqueado") else ""))
    if ativos >= 1 and cota and cota["restante"] < 40:
        raise CotaRecusada("sobra baixa", "recusado: já há %d Codex ativo(s) e a cota está em %.0f%% de sobra (< 40%%). Use --forcar se for urgente." % (ativos, cota["restante"]))


def _git(pasta, *args):
    p = subprocess.run(["git", "-C", pasta, *args], capture_output=True, text=True)
    if p.returncode:
        raise ValueError((p.stderr or p.stdout).strip() or "git %s falhou" % args[0])
    return p.stdout.strip()


def _linkar_node_modules(destino):
    """Worktree sem node_modules não roda a prova (O5705): liga ao do checkout principal e esconde do git."""
    comum = os.path.realpath(os.path.join(destino, _git(destino, "rev-parse", "--git-common-dir")))
    principal = os.path.dirname(comum) if os.path.basename(comum) == ".git" else ""
    modulos = os.path.join(principal, "node_modules")
    alvo = os.path.join(destino, "node_modules")
    if not principal or not os.path.isdir(modulos) or os.path.realpath(destino) == os.path.realpath(principal) or os.path.lexists(alvo):
        return
    os.symlink(modulos, alvo)
    exclude = os.path.join(comum, "info", "exclude")
    os.makedirs(os.path.dirname(exclude), exist_ok=True)
    try:
        with open(exclude, encoding="utf-8") as f:
            ja = "node_modules" in f.read().splitlines()
    except OSError:
        ja = False
    if not ja:
        with open(exclude, "a", encoding="utf-8") as f:
            f.write("node_modules\n")


def _pasta_trabalho(pasta, branch=None, pr=None, projeto="", atualizar=False):
    destino, ramo = _pasta_trabalho_git(pasta, branch, pr, projeto, atualizar)
    if not (pr and atualizar):
        try:
            _linkar_node_modules(destino)
        except (OSError, ValueError):
            pass
    return destino, ramo


def _falha_declarada(linhas):
    """Linha do RESULTADO em que o executor admite falha de teste/gate; vale a última contagem (0 falhas depois zera)."""
    ultima = None
    for l in linhas:
        if re.search(r"(?:#|ℹ)\s*fail\s+0\b", l, re.I) or re.search(r"(?<![\w.])0\s+(?:fail(?:ed|ures?)?|falhas?|falharam)\b", l, re.I):
            ultima = None
        elif re.search(r"(?:#|ℹ)\s*fail\s+[1-9]\d*\b", l, re.I) or \
                re.search(r"(?<![\w.])[1-9]\d*\s+(?:fail(?:ed|ures?)?|falhas?|falharam)\b", l, re.I):
            ultima = l.strip()
        elif re.search(r"\bfalhou\b", l, re.I) and re.search(r"ci-afetados|\bgate\b|\bprova\b|\bteste|\bsu[ií]te|\btests?\b", l, re.I) \
                and not re.search(r"\b(?:corrig\w*|resolv\w*|consert\w*)\b", l, re.I):
            ultima = l.strip()
    return ultima


TIPOS_BLOQUEIO = ("acesso", "dono", "dependencia", "cota", "externo")


def _tipo_bloqueio(linha):
    """Tipo externo da 1ª linha `BLOQUEADO: [tipo] …` (ou `BLOQUEADO [tipo]:`), ou None (sem tipo ou [incompleto])."""
    m = re.match(r"\s*BLOQUEADO\s*:?\s*\[\s*([^\]\s]+)\s*\]", linha or "", re.I)
    if not m:
        return None
    tipo = unicodedata.normalize("NFD", m.group(1).lower())
    tipo = "".join(c for c in tipo if not unicodedata.combining(c))
    return tipo if tipo in TIPOS_BLOQUEIO else None


def _relancar_incompleto(tid, t, r, linha):
    """Relança 1x a tarefa que parou sem motivo externo, na mesma pasta (a árvore suja é mantida). Devolve o novo id ou None."""
    brief = t.get("brief") or ""
    corpo = brief.split("\n")
    while corpo and re.match(r"(Pasta: |Grave o resultado em: |Acesso total: |Regras fixas do projeto |- )", corpo[0]):
        corpo.pop(0)
    cabecalho = ("CONTINUAÇÃO da O%d: a tentativa anterior parou com '%s'. O diff dela está na árvore de trabalho; não recomece do zero. "
                 "Trabalho incompleto ou teste vermelho no escopo NÃO é bloqueio: continue até o critério de pronto.\n\n" % (tid, linha))
    dados = os.path.dirname(os.path.abspath(config.caminho_db()))
    pasta_brief = os.path.join(dados, "resultados", "O%d" % tid)
    os.makedirs(pasta_brief, exist_ok=True)
    arquivo = os.path.join(pasta_brief, "continuacao.md")
    anterior = r["resultado_arquivo"]
    with open(arquivo, "w", encoding="utf-8") as f:
        f.write(cabecalho + "\n".join(corpo))
        if anterior and os.path.isfile(anterior):
            with open(anterior, encoding="utf-8", errors="replace") as previo:
                f.write("\n\n## RESULTADO anterior\n\n" + previo.read())
    with db.conectar() as con:
        fila = con.execute("SELECT peso,urgente FROM fila_codex WHERE tarefa_id=?", (tid,)).fetchone()
    resultado = r["resultado_arquivo"]
    if resultado and os.path.realpath(resultado).startswith(os.path.realpath(os.path.join(dados, "resultados")) + os.sep):
        resultado = None
    leitura = r["sandbox"] == "read-only"
    if not _cabe({"peso": fila["peso"] if fila else "leve", "urgente": bool(fila and fila["urgente"])},
                 len(coletores.codex_processos())):
        return None
    try:
        novo = lancar(arquivo, t["modelo"], r["pasta"], titulo=t["titulo"], projeto=t.get("projeto") or "",
                      peso=fila["peso"] if fila else None, urgente=bool(fila and fila["urgente"]),
                      pr_novo=bool(r["pr_novo"]), branch=r["branch"] or None, pr=r["pr"], leitura=leitura,
                      resultado=resultado, avisar=r["avisar"] or None,
                      sandbox=None if leitura else r["sandbox"], substitui=tid, reusar_pasta=True,
                      motivo_acesso="continuação da O%d" % tid if r["sandbox"] == "danger-full-access" else None)
    except (ValueError, OSError):
        return None
    return novo["tarefa"]


def _pasta_trabalho_git(pasta, branch=None, pr=None, projeto="", atualizar=False):
    projeto_config = config.projeto(projeto or None)
    remoto = commit.publicar_remoto(pasta, config.projeto(projeto) if projeto else {})
    base_local = "" if atualizar or (pr and remoto) else (projeto_config.get("base_git") or "")
    try:
        repo = _git(pasta, "rev-parse", "--show-toplevel")
    except ValueError as erro:
        if branch and not pr:
            raise ValueError("--dir precisa ser <clone do projeto> (git); use --branch com nome novo") from erro
        raise
    if atualizar and remoto and not pr:
        commit.git(repo, "fetch", "origin")
    if pr:
        if not remoto:
            raise ValueError("PR exige projeto com repo configurado e origin correspondente")
        visto = subprocess.run([projeto_mod.gh_exe(), "pr", "view", str(pr), "--json", "headRefName"],
                               cwd=repo, capture_output=True, text=True)
        if visto.returncode:
            raise ValueError((visto.stderr or visto.stdout).strip() or "PR #%s não encontrado" % pr)
        branch = json.loads(visto.stdout)["headRefName"]
        for line in _git(repo, "worktree", "list", "--porcelain").splitlines():
            if line.startswith("worktree "):
                existente = line[9:]
            if line == "branch refs/heads/" + branch:
                return existente, branch
    else:
        if _git(repo, "branch", "--list", branch) or _git(repo, "branch", "-r", "--list", "origin/" + branch):
            raise ValueError("branch já existe: %s; use --dir <clone do projeto> e --branch com nome novo" % branch)
    destino = os.path.join(os.path.dirname(repo), "wt-" + re.sub(r"[^a-zA-Z0-9._-]+", "-", branch).strip("-."))
    if os.path.exists(destino):
        raise ValueError("pasta já existe: %s; use --dir <clone do projeto> e --branch com nome novo" % destino)
    if pr:
        if remoto and not base_local:
            _git(repo, "fetch", "origin", branch)
        if _git(repo, "branch", "--list", branch):
            _git(repo, "worktree", "add", destino, branch)
        else:
            ramo_remoto = "origin/" + branch
            if not remoto:
                raise ValueError("PR exige projeto com repo configurado e origin correspondente")
            if base_local and not _git(repo, "branch", "-r", "--list", ramo_remoto):
                raise ValueError("branch %s não existe local nem em origin" % branch)
            _git(repo, "worktree", "add", "-b", branch, destino, ramo_remoto)
    else:
        if remoto and not base_local and not atualizar:
            _git(repo, "fetch", "origin")
        base = base_local or (commit.base_remota(repo) if remoto else "HEAD")
        _git(repo, "worktree", "add", "-b", branch, destino, base)
    return destino, branch


def lancar(brief, modelo, pasta, titulo=None, projeto="", forcar=False, peso=None, urgente=False,
           pr_novo=False, branch=None, pr=None, leitura=False, resultado=None, avisar=None,
           sandbox=None, lancador_pid=None, substitui=None, motivo_acesso=None, reusar_pasta=False,
           descartar_local=False, ajuste_ocioso=False):
    if descartar_local and (not pr or ajuste_ocioso):
        raise ValueError("--descartar-local exige --pr e lançamento manual")
    if (pr or pr_novo) and not projeto:
        projeto = config.projeto().get("nome", "")   # mesmo projeto que _pasta_trabalho usa; antes a tarefa ficava sem projeto e sem prova (O5704)
    projeto_config = config.projeto(projeto) if projeto else {}
    if not leitura and projeto_config.get("commit_pelo_orquestra", True) is False:
        sandbox = "danger-full-access"
        motivo_acesso = "commit_pelo_orquestra=false no projeto"
    sandbox = sandbox or ("read-only" if leitura else "workspace-write")
    if sandbox not in ("read-only", "workspace-write", "danger-full-access"):
        raise ValueError("--sandbox deve ser read-only, workspace-write ou danger-full-access")
    if sandbox == "danger-full-access" and not (motivo_acesso or "").strip():
        raise ValueError("--sandbox danger-full-access exige --motivo-acesso TEXTO")
    if modelo not in MODELOS:
        raise ValueError("modelo deve ser um de: %s" % ", ".join(MODELOS))
    if not os.path.isdir(os.path.expanduser(pasta)):
        dica = "; use --dir <clone do projeto> e --branch com nome novo" if pr_novo else ""
        raise ValueError("pasta não existe: %s%s" % (pasta, dica))
    if not os.path.isfile(brief):
        raise ValueError("brief não existe: %s" % brief)
    if not os.path.isfile(codex_bin()):
        raise ValueError("codex não encontrado em %s" % codex_bin())
    if substitui and db.tarefa(substitui)["estado"] not in ("nova", "bloqueada"):
        raise ValueError("--substitui: tarefa %s não está nova nem bloqueada" % substitui)
    if pr_novo and not branch:
        raise ValueError("--pr-novo exige --branch")
    if branch and not pr_novo:
        raise ValueError("--branch exige --pr-novo")
    limites = _limites_executor()
    modelo_pedido = modelo
    modelo, aviso = atualizar_sol(modelo)
    if modelo == "gpt-6-luna" and limites["luna_para_sol"]:
        modelo = SOL
        aviso = "luna desligado (luna_para_sol em config/executor.json): usando sol"
    if modelo == SOL and not (urgente or forcar):
        cota = _cota_codex()
        if cota and cota["usado_pct"] >= limites["codex_sol_teto"]:
            # nunca troca sol por luna sozinho: revisão de risco fica no sol (dono, 26/12)
            aviso = (aviso + "; " if aviso else "") + "Codex %.0f%% usado agora (teto do sol %s)" % (cota["usado_pct"], limites["codex_sol_teto"])
    peso = peso or ("leve" if leitura or modelo == "gpt-6-luna" or modelo_pedido == "gpt-6-luna" else "pesado")
    if peso not in PESOS:
        raise ValueError("peso deve ser leve ou pesado")
    with open(brief, encoding="utf-8", errors="replace") as f:
        texto = f.read()
    primeira = texto.strip().splitlines()[0] if texto.strip() else ""
    if not reusar_pasta:      # continuação da mesma rodada não conta como ajuste novo
        _checar_rodadas(titulo or primeira, texto)
    checar_cota(forcar)
    pasta = os.path.abspath(os.path.expanduser(pasta))
    if (pr_novo or pr) and not reusar_pasta:
        pasta, branch = _pasta_trabalho(pasta, branch, pr, projeto, atualizar=sandbox == "workspace-write")
    titulo = titulo or (primeira.lstrip("# ").strip() or os.path.basename(brief))[:120]
    if pr and not reusar_pasta:
        titulo = "Ajuste do PR #%s: %s" % (pr, titulo)
    slug = re.sub(r"[^a-z0-9]+", "-", os.path.splitext(os.path.basename(brief))[0].lower()).strip("-") or "tarefa"
    antigo = not (pr_novo or pr or leitura or resultado)
    resultado = os.path.abspath(os.path.expanduser(resultado)) if resultado else None
    if not leitura and not resultado:
        try:
            repo = _git(pasta, "rev-parse", "--show-toplevel")
            pasta_brief = os.path.dirname(os.path.realpath(brief))
            if os.path.commonpath([os.path.realpath(repo), pasta_brief]) == os.path.realpath(repo):
                resultado = os.path.join(os.path.dirname(os.path.abspath(config.caminho_db())),
                                         "resultados", "O{tid}", "RESULTADO.md")
            else:
                resultado = os.path.join(pasta_brief, slug + "-RESULTADO.md")
        except ValueError:
            if not antigo:
                resultado = os.path.join(pasta, slug + "-RESULTADO.md")
    if resultado:
        if os.path.isdir(resultado):
            resultado = os.path.join(resultado, "RESULTADO.md")
        elif not resultado.lower().endswith(".md") and not os.path.isfile(resultado):
            resultado += ".md"
    resultado_prompt = resultado
    if resultado and os.path.commonpath([os.path.realpath(pasta), os.path.realpath(resultado)]) != os.path.realpath(pasta):
        resultado_prompt = os.path.join(os.path.dirname(os.path.abspath(config.caminho_db())), "resultados",
                                        "O{tid}", "RESULTADO.md")
    contexto = "Pasta: %s; branch: %s; PR: %s\n" % (pasta, branch or "atual", pr or ("novo" if pr_novo else "nenhum"))
    if resultado_prompt:
        contexto += "Grave o resultado em: %s\n" % resultado_prompt
    if sandbox == "danger-full-access":
        contexto += "Acesso total: %s\n" % motivo_acesso.strip()
    # "" devolveria o 1º projeto
    dirs_extra = projeto_config.get("dirs_escrita", [])
    if not isinstance(dirs_extra, list) or any(not isinstance(d, str) or not d.strip() for d in dirs_extra):
        raise ValueError("dirs_escrita deve ser uma lista de pastas")
    regras_brief = projeto_config.get("regras_brief", [])
    if regras_brief:
        contexto += "Regras fixas do projeto %s:\n%s\n" % (projeto_config["nome"], "\n".join("- %s" % regra for regra in regras_brief))
    texto = contexto + texto
    tid = db.tarefa_nova(titulo, MODELOS[modelo], projeto, "Codex " + modelo, texto)
    if resultado and "{tid}" in resultado:
        resultado = resultado.replace("{tid}", str(tid))
    if resultado_prompt and resultado_prompt != resultado:
        texto = texto.replace("O{tid}", "O%d" % tid)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET brief=? WHERE id=?", (texto, tid))
    if substitui:
        db.tarefa_substituir(substitui, tid)
    with db.conectar() as con:
        con.execute("BEGIN IMMEDIATE")
        if con.execute("SELECT estado FROM tarefas WHERE id=?", (tid,)).fetchone()[0] != "nova":
            raise ValueError("tarefa #%d cancelada antes de entrar na fila" % tid)
        con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox,dirs_extra,branch,pr,pr_novo,descartar_local,ajuste_ocioso) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tid, peso, int(urgente), pasta, time.time(), resultado, avisar or "", sandbox,
                     json.dumps(dirs_extra), branch or "", pr, int(pr_novo), int(descartar_local), int(ajuste_ocioso)))
        if sandbox == "danger-full-access":
            db.evento(con, "acesso-total", "tarefa #%d: %s" % (tid, motivo_acesso.strip()))
        # dados do lançamento ficam fora da reserva de vaga: só `finalizar` (ou 7 dias) os apaga
        con.execute("INSERT OR REPLACE INTO lancamentos(tarefa_id,resultado_arquivo,avisar,criado,pasta,sandbox,branch,pr,pr_novo) VALUES (?,?,?,?,?,?,?,?,?)",
                    (tid, resultado, avisar or "", time.time(), pasta, sandbox, branch or "", pr, int(pr_novo)))
        if lancador_pid:
            con.execute("UPDATE fila_codex SET lancador_pid=? WHERE tarefa_id=?", (lancador_pid, tid))
        con.execute("UPDATE tarefas SET etapa='esperando vaga', modelo=?, sessao_mae=? WHERE id=?",
                    (modelo, os.environ.get("ORQ_SESSAO_MAE") or os.environ.get("ORQ_AGENTE", ""), tid))
    with _lock():
        iniciado = _despachar(tid)
    if iniciado:
        return dict(iniciado, resultado=resultado, aviso=aviso)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [os.path.dirname(os.path.dirname(__file__)), os.environ.get("PYTHONPATH", "")])))
    with db.conectar() as con:
        con.execute("BEGIN IMMEDIATE")
        if not _na_fila(tid, "esperando", con):
            raise ValueError("tarefa #%d saiu da fila antes do lançamento" % tid)
        p = subprocess.Popen([sys.executable, "-m", "orquestra.cli", "_esperar-vaga", str(tid)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True, env=env)
        con.execute("UPDATE fila_codex SET esperador_pid=? WHERE tarefa_id=?", (p.pid, tid))
    v = vagas()
    posicao = next((x["posicao"] for x in v["fila"] if x["tarefa"] == tid), None)
    if posicao is None:
        t = db.tarefa(tid)
        if t["estado"] == "cancelada" or not t["pid"]:
            raise ValueError(t["resultado"] or "tarefa #%d saiu da fila antes do lançamento" % tid)
        return {"tarefa": tid, "pid": t["pid"], "log": t["log"], "modelo": modelo, "resultado": resultado, "aviso": aviso}
    return {"tarefa": tid, "fila": True, "posicao": posicao,
            "peso": peso, "rodando": len(v["rodando"]), "resultado": resultado, "aviso": aviso}


def lancamento_em_curso(con, *, pr=None, pasta=None, ignorar=None):
    """Uma tarefa na fila ainda não tomou posse da pasta."""
    real = os.path.realpath(pasta) if pasta else None
    linhas = con.execute(
        "SELECT l.tarefa_id,l.pasta,t.estado,t.pid,f.estado AS fila_estado FROM lancamentos l "
        "JOIN tarefas t ON t.id=l.tarefa_id LEFT JOIN fila_codex f ON f.tarefa_id=l.tarefa_id "
        "WHERE l.finalizado_em IS NULL AND (? IS NULL OR l.pr=?) AND l.tarefa_id!=?",
        (pr, pr, ignorar or 0))
    for r in linhas:
        if real and (not r["pasta"] or os.path.realpath(r["pasta"]) != real):
            continue
        if r["estado"] == "pega" or (r["estado"] == "nova" and (not real or r["fila_estado"] != "esperando")):
            return True
        if _pid_do_lancamento(r["pid"], r["tarefa_id"]):
            return True
    return False


def _comando_finalizador(linha, tid):
    return bool(re.match(r"(?:[^\n]*/)?[Pp]ython[\d.]* -m orquestra\.cli _finalizar-lancamento O%d(?=\s|$)" % tid,
                         linha.lstrip()))


def _pid_do_lancamento(pid, tid):
    if not _pid_ativo(pid):
        return False
    try:
        p = subprocess.run(["ps", "-ww", "-p", str(pid), "-o", "command="],
                           capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if p.returncode:
        return False
    linha = p.stdout.lstrip()
    if _comando_finalizador(linha, tid):
        return True
    prefixo = "/bin/sh -c " + _SCRIPT_CODEX + " "
    if linha.startswith(prefixo + "O%d " % tid):
        return True
    # Lançamentos anteriores usavam "sh" como $0 e trazem o ID no prompt.
    return linha.startswith(prefixo + "sh ") and " # O%d — " % tid in linha


def _evento_pasta_ocupada(con, tid):
    texto = "#%d esperando lançamento em curso na worktree" % tid
    if not con.execute("SELECT 1 FROM eventos WHERE tipo='fila-worktree-ocupada' AND texto=?", (texto,)).fetchone():
        db.evento(con, "fila-worktree-ocupada", texto)


def _na_fila(tid, estado, con=None):
    if con is None:
        with db.conectar() as con:
            return _na_fila(tid, estado, con)
    return con.execute("SELECT 1 FROM fila_codex f JOIN tarefas t ON t.id=f.tarefa_id "
                       "WHERE f.tarefa_id=? AND f.estado=? AND t.estado='nova'",
                       (tid, estado)).fetchone() is not None


def _recusar_trabalho_alheio(tid, item, tarefa, erro):
    with db.conectar() as con:
        con.execute("BEGIN IMMEDIATE")
        if not _na_fila(tid, "iniciando", con):
            return
        db._mudar(tid, "cancelada", resultado=str(erro), conexao=con)
        con.execute("DELETE FROM lancamentos WHERE tarefa_id=?", (tid,))
        projeto = config.projeto(tarefa["projeto"]) if tarefa["projeto"] else {}
        destino = projeto.get("tarefa_orquestrador") or "orquestrador"
        if item["ajuste_ocioso"]:
            chave = json.dumps([projeto.get("repo"), item["pr"], erro.head, erro.motivo], ensure_ascii=False)
            if con.execute("SELECT 1 FROM eventos WHERE tipo='ocioso-trabalho-local' AND texto=?", (chave,)).fetchone():
                return
            db.evento(con, "ocioso-trabalho-local", chave)
        else:
            destino = item["avisar"] or tarefa["sessao_mae"] or destino
        texto = "PR #%s: %s" % (item["pr"], erro)
        con.execute("INSERT INTO mensagens(de,para,texto,criado) VALUES (?,?,?,?)",
                    ("orquestra", destino, texto, time.time()))


def _despachar(tid):
    ativos = len(coletores.codex_processos())
    freio = freio_ritmo()
    with db.conectar() as con:
        # shortcut: reserva dura 5 s até o novo processo aparecer no ps; aumentar se o arranque ficar mais lento.
        con.execute("DELETE FROM fila_codex WHERE estado='iniciando' AND criado<?", (time.time() - 5,))
        con.commit()
        fila = _fila(con)
        reservas = con.execute("SELECT COUNT(*) FROM fila_codex WHERE estado='iniciando'").fetchone()[0]
        fora = sum(int(m.group(1)) if (m := re.search(r"×(\d+)$", item)) else 1
                   for item in processos.pesados_fora())
        pesado_na_fila = any(r["peso"] == "pesado" and not r["urgente"] for r in fila)
        precisa_carga = (ativos + reservas == 2 and not fora) or (fora and ativos + reservas < 2)
        carga = _carga() if precisa_carga and pesado_na_fila else None
        primeiro = None
        for r in fila:
            if _segura_ritmo(r, freio):
                continue
            if not _cabe(r, ativos + reservas, bool(carga and carga["pesado_liberado"]), fora):
                continue
            if r["pr"] and lancamento_em_curso(con, pasta=r["pasta"], ignorar=r["tarefa_id"]):
                _evento_pasta_ocupada(con, r["tarefa_id"])
                continue
            primeiro = r
            break
        libera_pesado = bool(primeiro and primeiro["peso"] == "pesado" and not primeiro["urgente"] and carga and carga["pesado_liberado"])
        pesado_com_fora = libera_pesado and fora > 0
        if not primeiro or primeiro["tarefa_id"] != tid:
            return None
        con.commit()
        con.execute("BEGIN IMMEDIATE")
        if not _na_fila(tid, "esperando", con):
            return None
        t = dict(con.execute("SELECT * FROM tarefas WHERE id=?", (tid,)).fetchone())
        con.execute("UPDATE fila_codex SET estado='iniciando', criado=? WHERE tarefa_id=?", (time.time(), tid))
    texto, titulo = t["brief"], t["titulo"]
    # A fila já guarda o resultado da regra de cota aplicada na entrada.
    modelo, aviso_modelo = atualizar_sol(t["modelo"])
    prompt = "# O%d — %s\n\n%s" % (tid, titulo, texto)
    prompt += ("\n\nAo iniciar e ao mudar de fase, registre `orq tarefa etapa %d \"descrição\"`; "
               "em trabalho demorado, envie `orq pulso \"progresso\"`.\n" % tid)
    prompt += ("\nTestes: rode sempre por `orq teste -- <comando>` (ex.: `orq teste -- node --test tests/x.test.js`). Ele espera a vez sozinho e devolve a saída e o código do teste. "
               "Isto substitui qualquer instrução acima de contar testes com ps ou pgrep: o sandbox os bloqueia; não peça permissão para isso nem faça laço com sleep. "
               "Para acompanhar comando demorado, espere com o maior yield_time_ms permitido (até 300000), não de poucos em poucos segundos.\n")
    log_dir = config.pasta_logs_codex()
    os.makedirs(log_dir, exist_ok=True)
    log = os.path.join(log_dir, "O%d.log" % tid)
    env = dict(os.environ, PATH=os.pathsep.join([os.environ.get("PATH", ""), os.path.expanduser("~/.local/bin")]),
               ORQ_ID="O%d" % tid, ORQ_TAREFA=str(tid), ORQ_LOG=log, ORQ_PYTHON=sys.executable,
               PYTHONPATH=os.pathsep.join(filter(None, [os.path.dirname(os.path.dirname(__file__)), os.environ.get("PYTHONPATH", "")])))
    sandbox = primeiro["sandbox"]
    pasta = primeiro["pasta"]
    resultado = primeiro["resultado_arquivo"]
    dados = os.path.dirname(os.path.abspath(config.caminho_db()))
    if sandbox == "workspace-write":
        os.makedirs(os.path.join(dados, "commits"), exist_ok=True)
        os.makedirs(os.path.join(dados, "npm-cache"), exist_ok=True)
        mensagem = os.path.join(dados, "commits", "O%d.txt" % tid)
        with open(mensagem, "w", encoding="utf-8"):
            pass
        env["ORQ_COMMIT_MSG"] = mensagem
        env["npm_config_cache"] = os.path.join(dados, "npm-cache")
        prompt += ("\n\nNão rode git add/commit/push/merge/rebase nem gh pr create; o Orquestra commita ao final. "
                   "Para provar antes do commit, rode os testes dos arquivos afetados diretamente na árvore de trabalho; o Orquestra roda a prova oficial sobre o diff com um commit temporário. "
                   "Teste vermelho, diff incompleto ou erro seu NÃO é bloqueio: continue iterando até o critério de pronto. "
                   "Entregue o máximo que der; bloqueie só o passo que de fato depende do que falta, faça o resto e liste no RESULTADO o que ficou e por quê. "
                   "`orq tarefa bloqueada <id> --tipo acesso|dono|dependencia|cota|externo --motivo …` só quando algo fora do seu alcance impede seguir. "
                   "A 1ª linha `BLOQUEADO:` do RESULTADO também exige `[tipo]` externo (`BLOQUEADO: [dono] …`); sem ele a Orquestra relança com \"continue\". "
                   "Escreva a mensagem do commit (1ª linha = título, ≤ 72 car.; depois corpo) em $ORQ_COMMIT_MSG.\n")
        if os.path.isdir(os.path.join(pasta, ".git")) or os.path.isfile(os.path.join(pasta, ".git")):
            try:
                projeto = config.projeto(t["projeto"]) if t.get("projeto") else {}
                remoto = commit.publicar_remoto(pasta, projeto)
                limpos = []
                sem_push = {}
                # Fora de transação: preparar usa a rede e não pode segurar a escrita do banco.
                if not _na_fila(tid, "iniciando"):
                    return None
                head, base, conflitos = commit.preparar(
                    pasta, not primeiro["pr_novo"], remoto, limpos, limpar=bool(primeiro["pr"]),
                    ignorar=tid, sem_push=sem_push, descartar_local=bool(primeiro["descartar_local"]))
                if primeiro["pr"]:
                    try:
                        _linkar_node_modules(pasta)
                    except (OSError, ValueError):
                        pass
                for backup in limpos:
                    patch = os.path.join(backup, "mudancas.patch")
                    aviso = "#%d: worktree limpo antes de preparar; backup em %s; patch: %s; para reaplicar: git apply %s" % (tid, backup, patch, shlex.quote(patch))
                    anterior = None
                    if backup.startswith("refs/"):
                        titulos = "; ".join(sem_push[backup])
                        aviso = "#%d: PR #%s voltou ao publicado. Commits guardados em %s: %s" % (
                            tid, primeiro["pr"], backup, titulos)
                        prompt += "\nCommits locais guardados em %s: %s. Avalie se vale aproveitar algum deles.\n" % (backup, titulos)
                    else:
                        with db.conectar() as con:
                            ant = con.execute("SELECT tarefa_id FROM lancamentos WHERE pasta=? AND tarefa_id!=? ORDER BY criado DESC LIMIT 1",
                                              (primeiro["pasta"], tid)).fetchone()
                        anterior = ant["tarefa_id"] if ant else None
                        if anterior:
                            aviso += " (mudanças da tarefa anterior #%d)" % anterior
                        prompt += ("\nO worktree tinha mudanças não commitadas da tarefa %s, salvas em %s (status em %s). "
                                   "A árvore foi limpa. Não reaplique, a não ser que o brief peça; se o brief continua aquele trabalho, rode `git apply %s` primeiro.\n"
                                   % ("#%d" % anterior if anterior else "anterior", patch, os.path.join(backup, "status.txt"), shlex.quote(patch)))
                    with db.conectar() as con:
                        db.evento(con, "worktree-limpo", aviso)
                        if anterior:
                            con.execute("UPDATE tarefas SET resultado=COALESCE(resultado,'')||?, atualizado=? WHERE id=?",
                                        ("\n[worktree limpo pelo #%d: diff salvo em %s; reaplicar: git apply %s]" % (tid, patch, shlex.quote(patch)),
                                         time.time(), anterior))
                    projeto_aviso = config.projeto(t["projeto"]) if t.get("projeto") else {}
                    destino_projeto = projeto_aviso.get("tarefa_orquestrador")
                    if backup.startswith("refs/") and not destino_projeto:
                        destino_projeto = "orquestrador"
                    for destino in {destino_projeto, t.get("sessao_mae"), primeiro["avisar"]} - {None, ""}:
                        db.msg("orq", destino, aviso)
                if conflitos:
                    prompt += "\nHá conflito de merge com %s nestes arquivos: %s; resolva editando os arquivos; não rode git add/commit.\n" % (base, ", ".join(conflitos))
                extras = json.loads(primeiro["dirs_extra"] or "[]")
                retrato = commit.retrato(extras, os.path.realpath(pasta), resultado)
                with db.conectar() as con:
                    for tabela in ("fila_codex", "lancamentos"):
                        con.execute("UPDATE %s SET head_inicial=?, retrato_extra=? WHERE tarefa_id=?" % tabela,
                                    (head, json.dumps(retrato), tid))
            except commit.TrabalhoAlheio as erro:
                _recusar_trabalho_alheio(tid, primeiro, t, erro)
                raise
            except commit.WorktreeOcupada:
                with db.conectar() as con:
                    con.execute("UPDATE fila_codex SET estado='esperando', criado=? WHERE tarefa_id=?",
                                (primeiro["criado"], tid))
                    _evento_pasta_ocupada(con, tid)
                return None
            except Exception:
                with db.conectar() as con:
                    con.execute("UPDATE fila_codex SET estado='esperando' WHERE tarefa_id=?", (tid,))
                raise
    comando = [codex_bin(), "exec", "-m", modelo, "--sandbox", sandbox]
    resultado_externo = bool(resultado and os.path.commonpath([os.path.realpath(pasta), os.path.realpath(resultado)]) != os.path.realpath(pasta))
    pasta_resultado = os.path.join(dados, "resultados", "O%d" % tid)
    if sandbox == "workspace-write":
        comando += ["-c", "sandbox_workspace_write.network_access=true"]
        if os.path.isfile(os.path.join(pasta, ".git")):
            comum = _git(pasta, "rev-parse", "--git-common-dir")
            comando += ["--add-dir", os.path.abspath(os.path.join(pasta, comum))]
        if resultado_externo:
            os.makedirs(pasta_resultado, exist_ok=True)
            comando += ["--add-dir", pasta_resultado]
        for diretorio in json.loads(primeiro["dirs_extra"] or "[]"):
            comando += ["--add-dir", os.path.abspath(os.path.expanduser(diretorio))]
    elif sandbox == "read-only" and resultado:
        comando[comando.index("read-only")] = "workspace-write"
        comando += ["-c", "sandbox_workspace_write.network_access=true"]
        if resultado_externo:
            os.makedirs(pasta_resultado, exist_ok=True)
            comando += ["--add-dir", pasta_resultado]
            pasta = pasta_resultado
        else:
            pasta = os.path.dirname(resultado)
    if comando[comando.index("--sandbox") + 1] == "workspace-write":
        # o brief manda o executor rodar `orq tarefa etapa/feita`, que grava no banco do Orquestra
        if sandbox != "read-only":
            comando += ["--add-dir", dados]
    compactar = _limites_executor()["codex_compactar_tokens"]
    if compactar:
        comando += ["-c", "model_auto_compact_token_limit=%d" % compactar]
    comando += ["--skip-git-repo-check", "-C", pasta, prompt]
    if custo.carregar_config("vagas.json", {}).get("abrir_app_chatgpt", True):
        falha_app = app_codex.garantir_aberto()
        if falha_app:
            with db.conectar() as con:
                db.evento(con, "app-chatgpt", "#%d: %s" % (tid, falha_app))
    saida = open(log, "ab")
    try:
        if resultado:
            os.makedirs(os.path.dirname(resultado), exist_ok=True)
        with db.conectar() as con:
            con.execute("BEGIN IMMEDIATE")
            if not _na_fila(tid, "iniciando", con):
                return None
            p = subprocess.Popen(
                ["/bin/sh", "-c", _SCRIPT_CODEX, "O%d" % tid, *comando],
                stdout=saida, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, env=env)
            db._mudar(tid, "pega", agente="codex-O%d" % tid, conexao=con)
            con.execute("UPDATE tarefas SET pid=?, log=?, modelo=?, etapa='' WHERE id=?", (p.pid, log, modelo, tid))
            if primeiro["ajuste_ocioso"]:
                db.evento(con, "ocioso", "ajuste #%d lançado como #%d" % (primeiro["pr"], tid))
    except Exception:
        with db.conectar() as con:
            con.execute("UPDATE fila_codex SET estado='esperando' WHERE tarefa_id=?", (tid,))
        raise
    finally:
        saida.close()
    with db.conectar() as con:
        contexto_carga = "pesado com CI rodando" if pesado_com_fora else "3ª vaga pesada"
        detalhe_carga = ("; %s, carga 5m %.1f/%.1f, 1m %.1f/%.1f, memória %s%%" %
                         (contexto_carga, carga["5m"], carga["limite_5m"], carga["1m"], carga["limite_1m"],
                          "indisponível" if carga["memoria_livre_pct"] is None else "%.1f" % carga["memoria_livre_pct"])) if libera_pesado else ""
        if aviso_modelo:
            con.execute("UPDATE tarefas SET executor=? WHERE id=? AND executor=?",
                        ("Codex " + modelo, tid, "Codex " + SOL_LEGADO))
            db.evento(con, "lancar", "#%d: %s" % (tid, aviso_modelo))
        db.evento(con, "lancar", "Codex %s lançado para #%d (pid sh %d), log %s%s" % (modelo, tid, p.pid, log, detalhe_carga))
    return {"tarefa": tid, "pid": p.pid, "log": log, "modelo": modelo}


def recriar_esperadores(agora=None):
    """Recupera esperas antigas cujo processo desapareceu antes de lançar."""
    agora = time.time() if agora is None else agora
    with _lock():
        with db.conectar() as con:
            filas = con.execute("SELECT f.tarefa_id,f.esperador_pid FROM fila_codex f JOIN tarefas t ON t.id=f.tarefa_id "
                                "WHERE f.estado='esperando' AND t.estado='nova' AND f.criado<?",
                                (agora - 60,)).fetchall()
            for r in filas:
                pid = r["esperador_pid"]
                if pid:
                    try:
                        p = subprocess.run(["ps", "-p", str(pid), "-o", "stat=,command="],
                                           capture_output=True, text=True, timeout=2)
                    except (OSError, subprocess.TimeoutExpired):
                        continue
                    if "not permitted" in p.stderr.lower() or p.returncode not in (0, 1):
                        continue
                    if (p.returncode == 0 and p.stdout.strip() and not p.stdout.lstrip().startswith("Z")
                            and "orquestra.cli _esperar-vaga %s" % r["tarefa_id"] in p.stdout):
                        continue
                env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [os.path.dirname(os.path.dirname(__file__)), os.environ.get("PYTHONPATH", "")])))
                try:
                    p = subprocess.Popen([sys.executable, "-m", "orquestra.cli", "_esperar-vaga", str(r["tarefa_id"])],
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         start_new_session=True, env=env)
                except OSError as erro:
                    db.evento(con, "alerta", "fila: esperador #%d não pôde ser recriado: %s" % (r["tarefa_id"], erro))
                    continue
                con.execute("UPDATE fila_codex SET esperador_pid=? WHERE tarefa_id=? AND estado='esperando'", (p.pid, r["tarefa_id"]))
                db.evento(con, "fila-esperador-recriado", "#%d esperador pid %d" % (r["tarefa_id"], p.pid))


def esperar_vaga(tid, dormir=time.sleep):
    while True:
        with _lock():
            with db.conectar() as con:
                r = con.execute("SELECT f.estado fila_estado,t.estado tarefa_estado FROM fila_codex f "
                                "JOIN tarefas t ON t.id=f.tarefa_id WHERE f.tarefa_id=?", (tid,)).fetchone()
            if not r or r["fila_estado"] != "esperando" or r["tarefa_estado"] != "nova":
                return
            pendentes = [tid]
            while pendentes:
                atual = pendentes.pop(0)
                try:
                    if _despachar(atual):
                        return
                    continue
                except commit.TrabalhoAlheio:
                    with db.conectar() as con:
                        pendentes = [r["tarefa_id"] for r in _fila(con)]
                except Exception as erro:
                    with db.conectar() as con:
                        item = con.execute("SELECT f.pasta,f.avisar,t.projeto,t.sessao_mae FROM fila_codex f "
                                           "JOIN tarefas t ON t.id=f.tarefa_id WHERE f.tarefa_id=?", (atual,)).fetchone()
                    if not item:
                        continue
                    primeira = str(erro).splitlines()[0] if str(erro).splitlines() else type(erro).__name__
                    motivo = "preparar falhou: " + primeira
                    pasta = item["pasta"]
                    comando = ["git", "-C", pasta, "rev-parse", "--git-path", "MERGE_HEAD"]
                    caminho = subprocess.run(comando, capture_output=True, text=True)
                    merge = ("unresolved conflict" in str(erro).lower() or
                             caminho.returncode == 0 and os.path.exists(os.path.join(pasta, caminho.stdout.strip())))
                    conserto = ("git -C %s merge --abort" % shlex.quote(pasta) if merge else "conserte a pasta")
                    aviso = "#%d saiu da fila: preparar falhou (%s) em %s; %s e relance" % (atual, primeira, pasta, conserto)
                    with db.conectar() as con:
                        con.execute("BEGIN IMMEDIATE")
                        if not _na_fila(atual, "esperando", con):
                            continue
                        db._mudar(atual, "bloqueada", motivo=motivo, conexao=con)
                        db.evento(con, "fila-pulou", aviso)
                        proximos = _fila(con)
                    projeto = config.projeto(item["projeto"]) if item["projeto"] else {}
                    destinos = {projeto.get("tarefa_orquestrador"), item["sessao_mae"], item["avisar"]}
                    for destino in destinos - {None, ""}:
                        db.msg("orq", destino, aviso)
                    pendentes = [r["tarefa_id"] for r in proximos]
            if not _na_fila(tid, "esperando"):
                return
        dormir(20)


def finalizar(tid, rc):
    with db.conectar() as con:
        # linhas antigas (sem registro em lancamentos) ainda na fila: copia os dados uma vez
        con.execute("INSERT OR IGNORE INTO lancamentos(tarefa_id,resultado_arquivo,avisar,criado,pasta,sandbox,head_inicial,retrato_extra,branch,pr,pr_novo) "
                    "SELECT tarefa_id,resultado_arquivo,avisar,criado,pasta,sandbox,head_inicial,retrato_extra,branch,pr,pr_novo FROM fila_codex WHERE tarefa_id=?", (tid,))
        r = con.execute("SELECT * FROM lancamentos WHERE tarefa_id=?", (tid,)).fetchone()
    if not r or r["finalizado_em"]:
        return
    # O Codex falso dos testes pode sair antes de o pai vincular o PID.
    limite = time.monotonic() + 30
    while db.tarefa(tid)["estado"] == "nova" and time.monotonic() < limite:
        time.sleep(0.05)
    if db.tarefa(tid)["estado"] == "cancelada":
        with db.conectar() as con:
            con.execute("UPDATE lancamentos SET finalizado_em=? WHERE tarefa_id=?", (time.time(), tid))
        return
    caminho = r["resultado_arquivo"]
    dados = os.path.dirname(os.path.abspath(config.caminho_db()))
    staging = os.path.join(dados, "resultados", "O%d" % tid, "RESULTADO.md")
    if (caminho and os.path.abspath(caminho) != os.path.abspath(staging)
            and os.path.isfile(staging) and os.path.getmtime(staging) >= r["criado"]):
        os.makedirs(os.path.dirname(caminho), exist_ok=True)
        fd, temporario = tempfile.mkstemp(dir=os.path.dirname(caminho), prefix=os.path.basename(caminho) + ".", suffix=".tmp")
        os.close(fd)
        try:
            shutil.copyfile(staging, temporario)
            os.replace(temporario, caminho)
        finally:
            if os.path.exists(temporario):
                os.unlink(temporario)
    t = db.tarefa(tid)
    detalhe = None
    marcada = t.get("estado") in ("aguardando", "feita", "bloqueada")      # o próprio Codex já marcou a tarefa
    achado = False
    prova_ok = False
    houve_commit = False
    head_mudou = False
    def avisar_sem_commit(motivo):
        if not (r["pr"] or r["pr_novo"]) or not r["pasta"]:
            return
        try:
            status = commit.git(r["pasta"], "status", "--porcelain").stdout.splitlines()
        except (ValueError, OSError):
            return
        nomes = [l[3:] for l in status
                 if not fnmatch.fnmatch(os.path.basename(l[3:].strip('"')), "*RESULTADO*")
                 and not fnmatch.fnmatch(os.path.basename(l[3:].strip('"')), "brief-*.md")]
        if not nomes:
            return
        prefixo = ("ATENÇÃO: #%d foi revisada, mas não tem commit" % tid if t["estado"] == "feita"
                   else "#%d sem commit" % tid)
        texto = "%s: %s; mudanças só na árvore %s (%d arquivos: %s); para aproveitar: commit à mão ou relançar com reusar_pasta" % (
            prefixo, motivo, r["pasta"], len(nomes), ", ".join(nomes[:3]) + ("…" if len(nomes) > 3 else ""))
        projeto_aviso = config.projeto(t.get("projeto") or None)
        db.msg("orq", projeto_aviso.get("tarefa_orquestrador") or t.get("sessao_mae") or r["avisar"] or "orq", texto)
        with db.conectar() as con:
            db.evento(con, "sem-commit", texto)
    valido = lambda p: os.path.isfile(p) and os.path.getmtime(p) >= r["criado"]
    if caminho and not valido(caminho):
        encontrado = None
        pastas_resultado = [caminho]
        if caminho.lower().endswith(".md"):
            pastas_resultado.append(caminho[:-3])
        for pasta_resultado in dict.fromkeys(pastas_resultado):
            if pasta_resultado and os.path.isdir(pasta_resultado):
                candidatos = [p for p in glob.glob(os.path.join(pasta_resultado, "*.md")) if valido(p)]
                if candidatos:
                    encontrado = max(candidatos, key=os.path.getmtime)
                    break
        log = t.get("log") or os.path.join(config.pasta_logs_codex(), "O%d.log" % tid)
        try:
            with open(log, encoding="utf-8", errors="replace") as f:
                log_texto = f.read()
        except OSError:
            log_texto = ""
        candidatos = []
        if not encontrado:
            # vizinho só se o próprio Codex citou o nome no log: em pasta compartilhada outro Codex grava *RESULTADO*.md ao mesmo tempo
            for pasta_resultado in {os.path.dirname(caminho), r["pasta"]}:
                if pasta_resultado:
                    candidatos.extend(p for p in glob.glob(os.path.join(pasta_resultado, "*RESULTADO*.md"))
                                      if valido(p) and os.path.basename(p) in log_texto)
        if encontrado or candidatos:
            caminho = encontrado or max(set(candidatos), key=os.path.getmtime)
            achado = True
        elif rc == 0:
            log_linhas = log_texto.splitlines()
            marcadores = [i for i, linha_log in enumerate(log_linhas) if re.search(r"tokens used", linha_log, re.I)]
            texto_log = log_linhas[marcadores[-1] + 1:] if marcadores else log_linhas[-40:]
            if os.path.isdir(caminho):
                caminho = os.path.join(caminho, "RESULTADO.md")
            elif not caminho.lower().endswith(".md") and not os.path.isfile(caminho):
                caminho += ".md"
            os.makedirs(os.path.dirname(caminho) or ".", exist_ok=True)
            with open(caminho, "w", encoding="utf-8") as f:
                f.write("RESULTADO DO LOG (arquivo não gravado pelo Codex)\n" + "\n".join(texto_log) + "\n")
    brief = t.get("brief", "")
    eh_pr = bool(re.search(r"^Pasta: .*; branch: .*; PR: (?:novo|\d+)\s*$", brief, re.M))
    if rc != 0:
        eh_pr = eh_pr or bool(r["pr"] or r["pr_novo"])
    projeto = t.get("projeto") or (config.projeto().get("nome") if eh_pr else "")
    prova = (config.projeto(projeto) if projeto else {}).get("prova_pr") or {}
    sem_prova = "Codex terminou com rc %d; prova oficial não rodou" % rc if rc != 0 and eh_pr and prova.get("rodar") else None
    if caminho and valido(caminho):
        with open(caminho, encoding="utf-8", errors="replace") as f:
            linhas = f.read().splitlines()
        executor_bloqueou = bool(linhas and _tipo_bloqueio(linhas[0]))   # só motivo externo vale
        resultado_prova = None if executor_bloqueou else sem_prova
        admissao = None
        if linhas and linhas[0] == "RESULTADO DO LOG (arquivo não gravado pelo Codex)":
            admissao = next((frase.strip() for frase in re.split(r"(?<=[.!?])\s+|\n", "\n".join(linhas[1:]))
                             if re.search(r"n[aã]o conclu|incomplet|n[aã]o implementei|n[aã]o fiz (a|o) |aguardarei|preciso (localizar|de instru)"
                                          r"|\bn[aã]o consegui\s+(concluir|terminar|gravar|implementar)\b", frase, re.I)), None)
        incompleto = bool(linhas and ((re.match(r"\s*BLOQUEADO", linhas[0], re.I) and not executor_bloqueou) or admissao))
        linha_incompleta = admissao or (linhas[0] if linhas else "")
        falha_executor = None if executor_bloqueou or incompleto else _falha_declarada(linhas)
        if rc == 0 and eh_pr and prova.get("rodar") and not executor_bloqueou and not incompleto:
            def etapa_prova(texto):
                db.tarefa_etapa(tid, texto)
                if texto == REPETINDO_PROVA:
                    with open(caminho, "a", encoding="utf-8") as f:
                        f.write("\nA primeira tentativa da prova estourou o tempo. A Orquestra iniciou a 2ª tentativa.\n")

            try:
                (codigo, saida, estourou), sem_diff = _rodar_prova_com_diff(r["pasta"], prova, etapa_prova)
            except HeadMudouNaProva as erro:
                head_mudou = True
                resultado_prova = "BLOQUEADO: " + str(erro)
                with db.conectar() as con:
                    db.evento(con, "commit-barrado", "tarefa #%d: %s" % (tid, erro))
            else:
                comando = shlex.join(prova["rodar"])
                with open(caminho, "a", encoding="utf-8") as f:
                    f.write("\n## Prova rodada pela Orquestra\n\nComando: %s\nExit code: %s\n%s\n%s\n" %
                            (comando, codigo, "Commit temporário indisponível; prova rodou sem o diff.\n" if sem_diff else "", "\n".join(saida.splitlines()[-60:])))
                if estourou:
                    resultado_prova = "BLOQUEADO: prova do projeto estourou %ss em cada uma das 2 tentativas" % prova.get("timeout_s", 900)
                elif codigo:
                    falhas = [l for l in saida.splitlines() if re.search(r"fail", l, re.I)]
                    ultima = (falhas or saida.splitlines() or ["sem saída"])[-1]
                    resultado_prova = "BLOQUEADO: prova do projeto falhou (exit %d): %s" % (codigo, ultima)
                else:
                    prova_ok = True
        if falha_executor and eh_pr and not prova.get("rodar") and not resultado_prova:   # sem prova executável: vale o que o executor declarou
            resultado_prova = "BLOQUEADO: executor declarou falha no RESULTADO: " + falha_executor
        if resultado_prova:
            db.tarefa_bloqueada(tid, resultado_prova, "codex-O%d" % tid)
            linha = resultado_prova
        elif executor_bloqueou:
            db.tarefa_bloqueada(tid, linhas[0], "codex-O%d" % tid)
            linha = linhas[0]
            if _tipo_bloqueio(linhas[0]) == "acesso" and not re.search(r"^CONTINUAÇÃO da O\d+", t.get("brief") or "", re.M):
                novo = _relancar_incompleto(tid, t, r, linha)
                if novo:
                    linha += " (relançada como O%d)" % novo
        elif incompleto:
            base = "[incompleto] executor parou sem motivo externo: %s" % linha_incompleta
            novo = None
            if not re.search(r"^CONTINUAÇÃO da O\d+", t.get("brief") or "", re.M):
                db.tarefa_bloqueada(tid, base, "codex-O%d" % tid)   # lancar(substitui=) só aceita tarefa nova/bloqueada
                novo = _relancar_incompleto(tid, t, r, linha_incompleta)
            if novo:
                linha = base
                db.msg("orq", t.get("sessao_mae") or r["avisar"] or "orq", "O%d parou sem motivo externo; relançada como O%d" % (tid, novo))
            else:
                linha = base + " (2ª vez, decide o orquestrador)" if re.search(r"^CONTINUAÇÃO da O\d+", t.get("brief") or "", re.M) else base + " (relançamento falhou, decide o orquestrador)"
                db.tarefa_bloqueada(tid, linha, "codex-O%d" % tid)
        else:
            exits = [re.match(r"^\s*exit(?: code)?\s*[:=]?\s*(-?\d+)\b", l, re.I) for l in linhas]
            codigos_exit = [int(m.group(1)) for m in exits if m]
            teste_verde = (prova_ok or not prova.get("comando")
                           or (any(re.search(prova["comando"], l) for l in linhas)
                               and any(re.search(prova.get("saida") or r"^", l) or
                                       re.search(r"\b\d+ pass(?:ed)?,\s*0 fail\b", l, re.I) for l in linhas)
                               and (not codigos_exit or codigos_exit[-1] == 0)))  # vale o último exit (refez após falhar)
            if eh_pr and not teste_verde:
                linha = "BLOQUEADO: RESULTADO sem saída verde da prova do projeto (%s; saída %s; exit 0)" % (prova["comando"], prova.get("saida") or "qualquer")
                db.tarefa_bloqueada(tid, linha, "codex-O%d" % tid)
            elif marcada:
                # não rebaixa nem troca o estado que o Codex marcou; só completa o resultado se faltar
                if not (t.get("resultado") or "").strip():
                    with db.conectar() as con:
                        con.execute("UPDATE tarefas SET resultado=? WHERE id=?", ("\n".join(linhas[:3]), tid))
                linha = linhas[0] if linhas else "resultado vazio"
            else:
                resumo = "\n".join(linhas[:3])
                db.tarefa_feita(tid, resumo, "codex-O%d" % tid)
                linha = linhas[0] if linhas else "resultado vazio"
    elif sem_prova:
        linha = sem_prova
        db.tarefa_bloqueada(tid, linha, "codex-O%d" % tid)
    elif caminho is None:
        linha = "terminou (rc %d)" % rc
        db.tarefa_etapa(tid, linha)
    else:
        linha = "sem resultado (rc %d)" % rc
        db.tarefa_bloqueada(tid, linha, "codex-O%d" % tid)
    if rc == 0 and db.tarefa(tid)["estado"] not in ("bloqueada", "cancelada") and r["sandbox"] == "workspace-write" and r["head_inicial"]:
        try:
            exige = (config.projeto(t.get("projeto") or config.projeto().get("nome") or None).get("prova_pr") or {}).get("rodar")
            if (r["pr"] or r["pr_novo"]) and exige and not prova_ok:
                raise ValueError("sem prova da Orquestra rodada e verde; commit/push barrado")
            mudados = commit.alterados(json.loads(r["retrato_extra"] or "{}"), os.path.realpath(r["pasta"]), caminho)
            if mudados:
                raise ValueError("alteração fora da pasta: %s" % ", ".join(mudados))
            mensagem = os.path.join(os.path.dirname(os.path.abspath(config.caminho_db())), "commits", "O%d.txt" % tid)
            projeto = config.projeto(t["projeto"]) if t.get("projeto") else {}
            remoto = commit.publicar_remoto(r["pasta"], projeto)
            detalhe = commit.finalizar(tid, r["pasta"], r["head_inicial"], r["branch"], r["pr"],
                                      r["pr_novo"], mensagem, caminho, t["titulo"], remoto)
            houve_commit = detalhe.startswith("commit ")
            db.tarefa_etapa(tid, detalhe)
            with db.conectar() as con:
                db.evento(con, "commit", "tarefa #%d: %s" % (tid, detalhe))
            if t.get("log"):
                with open(t["log"], "a", encoding="utf-8") as f:
                    f.write("\nOrquestra: %s\n" % detalhe)
        except (ValueError, OSError, json.JSONDecodeError) as e:
            motivo = str(e)
            db.tarefa_bloqueada(tid, motivo, "orq")
            with db.conectar() as con:
                db.evento(con, "commit-barrado", "tarefa #%d: %s" % (tid, motivo))
                con.execute("UPDATE lancamentos SET finalizado_em=? WHERE tarefa_id=?", (time.time(), tid))
            notificar.enviar("Commit barrado O%d" % tid, motivo)
            db.msg("orq", config.projeto(t.get("projeto") or None).get("tarefa_orquestrador") or t.get("sessao_mae") or r["avisar"] or "orquestrador", "tarefa #%d: commit barrado: %s" % (tid, motivo))
            avisar_sem_commit(motivo)
            return "BLOQUEADO: " + motivo
    if not houve_commit and not head_mudou:
        avisar_sem_commit(linha if not detalhe else detalhe)
    if achado and not detalhe:
        db.tarefa_etapa(tid, "resultado achado em %s" % caminho)
    with db.conectar() as con:
        # aviso uma vez só por tarefa, mesmo com finalizar chamado pelo sh e pela limpeza
        if not con.execute("SELECT avisado FROM lancamentos WHERE tarefa_id=?", (tid,)).fetchone()[0]:
            con.execute("UPDATE lancamentos SET avisado=1 WHERE tarefa_id=?", (tid,))
            enviar = True
        else:
            enviar = False
        con.execute("UPDATE lancamentos SET finalizado_em=? WHERE tarefa_id=?", (time.time(), tid))
    if enviar:
        destino = config.projeto(t.get("projeto") or None).get("tarefa_orquestrador") or t.get("sessao_mae") or r["avisar"] or "orquestrador"
        db.msg("orq", destino, "tarefa #%d terminou (%s): %s" % (tid, db.tarefa(tid)["estado"], linha))
    return linha


def lancamento_pendente(tid):
    with db.conectar() as con:
        lancamento = con.execute("SELECT sandbox,head_inicial,finalizado_em FROM lancamentos WHERE tarefa_id=?", (tid,)).fetchone()
    return bool(lancamento and lancamento["sandbox"] == "workspace-write" and lancamento["head_inicial"] and not lancamento["finalizado_em"])


def esperar_resultado(tid, dormir=time.sleep, timeout=None, relogio=time.monotonic):
    if timeout is None:
        timeout = float(custo.carregar_config("espera.json", {}).get("timeout_horas", 6)) * 3600
    timeout = max(0, timeout)
    limite = relogio() + timeout
    while True:
        t = db.tarefa(tid)
        pendente = lancamento_pendente(tid)
        if t["estado"] in ("aguardando", "bloqueada", "feita", "cancelada") and not pendente:
            return "%s #%d: %s" % (t["estado"].upper(), tid, (t["resultado"] or "").splitlines()[0] if t["resultado"] else "")
        if (t["etapa"] or "").startswith("terminou (rc ") and not pendente:
            return "TERMINOU #%d: %s" % (tid, t["etapa"])
        rc = None
        if t.get("log") and os.path.isfile(t["log"]):
            try:
                with open(t["log"], encoding="utf-8", errors="replace") as f:
                    f.seek(0, os.SEEK_END)
                    f.seek(max(0, f.tell() - 4096))
                    marcadores = re.findall(r"O%d exit (-?\d+)\s*$" % tid, f.read(), re.M)
                if marcadores:
                    rc = int(marcadores[-1])
            except OSError:
                pass
        if (rc is not None or t.get("pid") is not None) and t.get("pid") is not None and not _pid_ativo(t["pid"]):
            try:
                finalizar(tid, rc if rc is not None else 1)
            except Exception:
                caminho = t.get("log") or os.path.join(config.pasta_logs_codex(), "O%d.log" % tid)
                try:
                    with open(caminho, "a", encoding="utf-8") as f:
                        f.write("\n[orq] erro em finalizar #%d:\n%s\n" % (tid, traceback.format_exc()))
                except OSError:
                    pass
                return "TERMINOU #%d: finalização falhou; erro registrado no log" % tid
            t = db.tarefa(tid)
            if t["estado"] in ("aguardando", "bloqueada", "feita"):
                return "%s #%d: %s" % (t["estado"].upper(), tid, (t["resultado"] or "").splitlines()[0] if t["resultado"] else "")
            return "TERMINOU #%d: %s" % (tid, t.get("etapa") or "finalização tentada")
        if relogio() >= limite:
            mensagem = "TIMEOUT: espera da tarefa #%d excedeu %.1f h; espera encerrada" % (tid, timeout / 3600)
            caminho = t.get("log") or os.path.join(config.pasta_logs_codex(), "O%d.log" % tid)
            try:
                with open(caminho, "a", encoding="utf-8") as f:
                    f.write("\n[orq] %s\n" % mensagem)
            except OSError:
                pass
            from . import brief
            brief.diario(mensagem)
            raise ValueError(mensagem)
        dormir(min(2, max(0, limite - relogio())))


def limpar_esperas(agora=None, processos=None):
    """Encerra esperas de tarefas terminais ou com Codex morto há mais de 10 min."""
    agora = time.time() if agora is None else agora
    if processos is None:
        p = subprocess.run(["ps", "-axww", "-o", "pid=,etime=,command="], capture_output=True, text=True, timeout=10)
        processos = p.stdout
    from .coletores import _etime
    vivos = {}
    for linha in processos.splitlines():
        m = re.match(r"\s*(\d+)\s+(\S+)\s+(.*)$", linha)
        if m:
            vivos[int(m.group(1))] = (m.group(3), _etime(m.group(2)))
    with db.conectar() as con:
        linhas = con.execute("SELECT f.tarefa_id,f.esperador_pid,f.lancador_pid,f.pid_morto_desde,f.espera_limpa_em,t.estado,t.pid,t.log "
                             "FROM fila_codex f JOIN tarefas t ON t.id=f.tarefa_id").fetchall()
    encerrados = 0
    for r in linhas:
        term = r["estado"] in ("feita", "aguardando", "bloqueada", "cancelada")
        finalizou = False
        pid_morto = not term and r["pid"] is not None and not _pid_ativo(r["pid"])
        if pid_morto and not term:
            with db.conectar() as con:
                if r["pid_morto_desde"] is None:
                    con.execute("UPDATE fila_codex SET pid_morto_desde=? WHERE tarefa_id=?", (agora, r["tarefa_id"]))
                    continue
            if agora - r["pid_morto_desde"] >= 600:
                try:
                    finalizar(r["tarefa_id"], 1)
                except Exception as e:
                    with db.conectar() as con:
                        db.evento(con, "alerta", "espera órfã #%d: finalizar falhou: %s" % (r["tarefa_id"], e))
                term = True
                finalizou = True
        elif not pid_morto:
            with db.conectar() as con:
                con.execute("UPDATE fila_codex SET pid_morto_desde=NULL WHERE tarefa_id=?", (r["tarefa_id"],))
        if not term:
            continue
        alvo = [pid for pid in (r["esperador_pid"], r["lancador_pid"])
                if pid in vivos and "orquestra.cli" in vivos[pid][0]
                and ("--esperar" in vivos[pid][0] or "_esperar-vaga" in vivos[pid][0])]
        if not alvo and not finalizou:
            with db.conectar() as con:
                db.evento(con, "alerta", "fila: #%d saiu da fila (tarefa %s, sem esperador)" % (r["tarefa_id"], r["estado"]))
                con.execute("DELETE FROM fila_codex WHERE tarefa_id=?", (r["tarefa_id"],))
            continue
        for pid in alvo:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        with db.conectar() as con:
            db.evento(con, "alerta", "espera órfã da tarefa #%d encerrada (estado %s)" % (r["tarefa_id"], r["estado"]))
            con.execute("DELETE FROM fila_codex WHERE tarefa_id=?", (r["tarefa_id"],))
        encerrados += 1
    encerrados += _finalizar_orfaos(agora)
    return encerrados


def _finalizar_orfaos(agora):
    """Codex morto (tarefa `pega` com pid) que só tem registro em `lancamentos`, sem linha na fila."""
    n = 0
    with db.conectar() as con:
        con.execute("DELETE FROM lancamentos WHERE criado<?", (agora - 7 * 86400,))
        orfaos = con.execute("SELECT l.tarefa_id,l.pid_morto_desde,l.pasta,t.pid FROM lancamentos l JOIN tarefas t ON t.id=l.tarefa_id "
                             "WHERE l.finalizado_em IS NULL AND t.estado IN ('pega','aguardando') AND t.pid IS NOT NULL "
                             "AND NOT EXISTS (SELECT 1 FROM fila_codex f WHERE f.tarefa_id=l.tarefa_id)").fetchall()
    for r in orfaos:
        if _pid_ativo(r["pid"]):
            with db.conectar() as con:
                con.execute("UPDATE lancamentos SET pid_morto_desde=NULL WHERE tarefa_id=?", (r["tarefa_id"],))
            continue
        if r["pid_morto_desde"] is None:
            with db.conectar() as con:
                con.execute("UPDATE lancamentos SET pid_morto_desde=? WHERE tarefa_id=?", (agora, r["tarefa_id"]))
            continue
        if agora - r["pid_morto_desde"] < 600:
            continue
        tid = r["tarefa_id"]
        try:
            if r["pasta"] and not os.path.isdir(r["pasta"]):
                raise FileNotFoundError("pasta de trabalho indisponível: %s" % r["pasta"])
            finalizar(tid, 1)
            n += 1
        except Exception as e:
            with db.conectar() as con:
                atualizou = con.execute("UPDATE lancamentos SET falhas_orfao=falhas_orfao+1 "
                                        "WHERE tarefa_id=? AND finalizado_em IS NULL", (tid,))
                if not atualizou.rowcount:
                    continue
                falhas = con.execute("SELECT falhas_orfao FROM lancamentos WHERE tarefa_id=?", (tid,)).fetchone()[0]
                if falhas == 3:
                    motivo = "Codex morto #%d: finalizar falhou: %s" % (tid, e)
                    con.execute("UPDATE lancamentos SET finalizado_em=? WHERE tarefa_id=?", (agora, tid))
                    con.execute("UPDATE tarefas SET estado='bloqueada', resultado=?, espera='', atualizado=?, concluido=? "
                                "WHERE id=? AND estado IN ('pega','aguardando')",
                                ("BLOQUEADA: " + motivo, agora, agora, tid))
                    db.evento(con, "alerta", motivo)
                    n += 1
    return n


def _pid_ativo(pid):
    if not pid:
        return False
    try:
        p = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True, timeout=2)
        estado = p.stdout.strip()
        return bool(p.returncode == 0 and estado and not estado.startswith("Z"))
    except (OSError, subprocess.TimeoutExpired):
        return True


def cancelar_fila(tid):
    with db.conectar() as con:
        con.execute("BEGIN IMMEDIATE")
        r = con.execute("SELECT f.esperador_pid,f.estado FROM fila_codex f JOIN tarefas t ON t.id=f.tarefa_id "
                        "WHERE f.tarefa_id=? AND t.estado='nova'", (tid,)).fetchone()
        if not r:
            raise ValueError("tarefa %s não está na fila" % tid)
        con.execute("DELETE FROM fila_codex WHERE tarefa_id=?", (tid,))
        con.execute("DELETE FROM lancamentos WHERE tarefa_id=?", (tid,))
        con.execute("UPDATE tarefas SET etapa='fila cancelada' WHERE id=?", (tid,))
    if r["esperador_pid"] and r["estado"] == "esperando":
        cmd = subprocess.run(["ps", "-p", str(r["esperador_pid"]), "-o", "command="], capture_output=True, text=True).stdout
        if "orquestra.cli _esperar-vaga %s" % tid in cmd:
            try:
                os.kill(r["esperador_pid"], 15)
            except ProcessLookupError:
                pass
