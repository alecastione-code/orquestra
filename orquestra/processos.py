"""Processos fora do Codex: carga pesada que bloqueia vaga (`processos_pesados`) e scripts soltos em segundo plano (`orq jobs`)."""
import glob
import os
import re
import signal
import subprocess
import sys
import time

from . import coletores, config, custo, db

PESADOS_PADRAO = ["release-local.sh", "Runner.Worker"]
JOBS_PADRAO = [r"cadeia-.*\.sh", r"vigia-rev-.*\.sh", r"release-local\.sh", r"fila\.sh"]
VENCIDO_PADRAO_S = 7200
ENCERRAR_PADRAO_S = 21600
VISTO_MIN_S = 1800
FILHO_PESADO_RE = r"(^|/|\s)(node|npm|npx)(\s|$)|playwright|Runner\.Worker"
FIXTURE_RE = r"node\s.*tests/ui/fixture-server\.js"
NUNCA_ENCERRAR_PADRAO = [r"fila\.sh", r"publica-sempre", r"vigia-merge", r"Runner\.", r"actions-runner"]


def _runner():
    """O runner da fila do projeto acompanhado conta como job e nunca é encerrado."""
    r = config.projeto().get("runner")
    return [re.escape(r)] if r else []


def _config():
    return custo.carregar_config("vagas.json", {})


def _ps():
    """[(pid, ppid, segundos, comando)] de `ps -axww -o pid=,ppid=,etime=,command=`; ORQUESTRA_PS_PP substitui nos testes."""
    if "ORQUESTRA_PS_PP" in os.environ:
        texto = os.environ["ORQUESTRA_PS_PP"]
    else:
        try:
            texto = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,etime=,command="], capture_output=True, text=True, timeout=10).stdout
        except Exception:
            texto = ""
    saida = []
    for linha in texto.splitlines():
        m = re.match(r"\s*(\d+)\s+(\d+)\s+(\S+)\s+(.*)$", linha)
        if m:
            saida.append((int(m.group(1)), int(m.group(2)), coletores._etime(m.group(3)), m.group(4)))
    return saida


def _mais_alto_nivel(procs, casa):
    """Só os que casam e não têm ancestral que também case (pai/filhos do mesmo script contam 1)."""
    por_pid = {p[0]: p for p in procs}
    casados = {p[0] for p in procs if casa(p[3])}
    topo = []
    for pid in sorted(casados):
        atual, visto = por_pid[pid][1], set()
        while atual in por_pid and atual not in casados and atual not in visto:
            visto.add(atual)
            atual = por_pid[atual][1]
        if atual not in casados:
            topo.append(por_pid[pid])
    return topo


def pesados_fora(procs=None):
    """Lista de rótulos ("release-local #723", "Runner.Worker ×2") da carga pesada fora do Codex."""
    procs = _ps() if procs is None else procs
    padroes = _config().get("processos_pesados", PESADOS_PADRAO)
    rotulos = []
    for padrao in padroes:
        achados = _mais_alto_nivel(procs, lambda c, p=padrao: re.search(p, c) is not None)
        nome = re.sub(r"\.sh$", "", padrao)
        if re.search(r"[^\w.-]", nome):
            nome = re.sub(r"[^\w.-]+", " ", nome).strip()
        if padrao == "release-local.sh":
            por_pid = {q[0]: q for q in procs}
            for p in achados:
                # 08/12 (brief 43): release-local que só espera a trava única não pesa; mede pela árvore (node/npm/playwright/Runner.Worker), não pelo nome
                if not any(re.search(FILHO_PESADO_RE, por_pid[d][3]) for d in _descendentes(p[0], procs)):
                    continue
                num = re.search(r"release-local\.sh\s+(\d+)", p[3])
                rotulos.append("release-local #%s" % num.group(1) if num else "release-local")
        elif achados:
            rotulos.append("%s ×%d" % (nome, len(achados)) if len(achados) > 1 else nome)
    return rotulos


def _cwd(pid):
    try:
        saida = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return None
    return next((l[1:] for l in saida.splitlines() if l.startswith("n")), None)


def _abertos(pids):
    """[(fd, caminho)] de arquivos abertos para escrita (modo w/u) pelos pids, via `lsof -Fafn`."""
    try:
        saida = subprocess.run(["lsof", "-p", ",".join(str(p) for p in pids), "-Fafn"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return []
    achados, fd, modo = [], None, None
    for l in saida.splitlines():
        if l.startswith("p"):
            fd = modo = None
        elif l.startswith("f"):
            fd, modo = l[1:], None
        elif l.startswith("a"):
            modo = l[1:]
        elif l.startswith("n") and modo in ("w", "u") and os.path.isfile(l[1:]):
            achados.append((fd, l[1:]))
    return achados


def _log(pid, procs):
    """Log do job = arquivo regular que o processo (ou descendente) tem aberto para escrita; só fd 1/2. Sem achar: None."""
    achados = _abertos([pid] + _descendentes(pid, procs))
    for preferidos in (("1", "2"),):   # 08/12: só stdout/stderr; outro arquivo aberto (banco, lock) não diz se o job anda
        for fd, caminho in achados:
            if preferidos is None or fd in preferidos:
                return caminho
    return None


def jobs(agora=None):
    agora = agora or time.time()
    cfg = _config()
    padroes = (cfg.get("jobs_padroes", JOBS_PADRAO) + _runner())
    limite = cfg.get("job_vencido_s", VENCIDO_PADRAO_S)
    encerrar = cfg.get("job_encerrar_s", ENCERRAR_PADRAO_S)
    procs = _ps()
    saida = []
    for pid, ppid, idade, cmd in procs:
        if not any(re.search(p, cmd) for p in padroes):
            continue
        cwd = _cwd(pid)
        log = _log(pid, procs)
        parado = int(agora - os.path.getmtime(log)) if log else None
        solto = ppid == 1
        vencido = bool(solto and parado is not None and parado >= limite)
        saida.append({"pid": pid, "ppid": ppid, "idade_s": idade, "comando": cmd[:200], "cwd": cwd, "log": log,
                      "log_parado_s": parado, "solto": solto, "vencido": vencido,
                      "encerra_em_s": max(0, encerrar - parado) if vencido and not _nunca(cmd, cfg) else None})
        filho = _filho_vivo(pid, procs, cfg, encerrar) if vencido else None
        if filho:
            saida[-1]["espera_filho"] = "%d %s" % (filho[0], filho[3][:80])
            saida[-1]["encerra_em_s"] = None
    return saida


def _filho_vivo(pid, procs, cfg, encerrar_s):
    """Descendente vivo e recente (< job_encerrar_s) que casa jobs_padroes ou jobs_nunca_encerrar: a cadeia anda, só espera a trava."""
    padroes = (cfg.get("jobs_padroes", JOBS_PADRAO) + _runner()) + (cfg.get("jobs_nunca_encerrar", NUNCA_ENCERRAR_PADRAO) + _runner())
    por_pid = {q[0]: q for q in procs}
    for d in _descendentes(pid, procs):
        q = por_pid[d]
        if q[2] < encerrar_s and any(re.search(x, q[3]) for x in padroes):
            return q
    return None


def _nunca(cmd, cfg):
    return any(re.search(p, cmd) for p in (cfg.get("jobs_nunca_encerrar", NUNCA_ENCERRAR_PADRAO) + _runner()))


def _sinalizar(pid, sig):
    if "unittest" in sys.modules:
        raise RuntimeError("testes não podem mandar sinal a processo real: injete sinalizar=")
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        pass


def _grupo(pid, sig):
    if "unittest" in sys.modules:
        raise RuntimeError("testes não podem mandar sinal a processo real: injete sinalizar_grupo=")
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass


def _pgid(pid):
    try:
        return os.getpgid(pid)
    except OSError:
        return None


def _vivo(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _descendentes(pid, procs):
    filhos, achados, pilha = {}, [], [pid]
    for p, pp, _, _ in procs:
        filhos.setdefault(pp, []).append(p)
    while pilha:
        for f in filhos.get(pilha.pop(), []):
            if f not in achados and f != pid:
                achados.append(f)
                pilha.append(f)
    return achados


def encerrar_vencidos(agora=None, seco=False, sinalizar=None, sinalizar_grupo=None, pgid=None, vivo=None, dormir=time.sleep):
    """Encerra jobs soltos, com log, parados há `job_encerrar_s` e vistos como vencidos há 30 min. seco=True só relata, sem tocar em nada.
    Devolve [{pid, comando, log, parado_s, encerrar (bool), motivo}] dos vencidos."""
    agora = agora or time.time()
    cfg = _config()
    encerrar_s = cfg.get("job_encerrar_s", ENCERRAR_PADRAO_S)
    sinalizar, sinalizar_grupo, pgid, vivo = sinalizar or _sinalizar, sinalizar_grupo or _grupo, pgid or _pgid, vivo or _vivo
    vencidos = [j for j in jobs(agora) if j["vencido"]]
    with db.conectar() as con:
        vistos = {r["pid"]: (r["comando"], r["primeira_vez"]) for r in con.execute("SELECT pid, comando, primeira_vez FROM jobs_vistos")}
        if not seco:
            vivos = {j["pid"] for j in vencidos}
            for pid in [p for p in vistos if p not in vivos]:
                con.execute("DELETE FROM jobs_vistos WHERE pid=?", (pid,))
                del vistos[pid]
    resultado, procs = [], None
    for j in vencidos:
        pid, cmd = j["pid"], j["comando"]
        antes = vistos.get(pid)
        if antes is None or antes[0] != cmd:
            primeira = agora
            if not seco:
                with db.conectar() as con:
                    con.execute("INSERT OR REPLACE INTO jobs_vistos(pid,comando,primeira_vez) VALUES (?,?,?)", (pid, cmd, agora))
        else:
            primeira = antes[1]
        if _nunca(cmd, cfg):
            motivo = "protegido (jobs_nunca_encerrar)"
        elif j.get("espera_filho"):
            motivo = "espera filho %s" % j["espera_filho"]
        elif j["log_parado_s"] < encerrar_s:
            motivo = "log parado há %s s, falta para %s s" % (j["log_parado_s"], encerrar_s)
        elif agora - primeira < VISTO_MIN_S:
            motivo = "visto como vencido há menos de 30 min"
        else:
            motivo = "elegível"
        r = {"pid": pid, "comando": cmd, "log": j["log"], "parado_s": j["log_parado_s"], "encerrar": motivo == "elegível", "motivo": motivo}
        resultado.append(r)
        if r["encerrar"] and not seco:
            procs = procs if procs is not None else _ps()
            _matar(pid, procs, sinalizar, sinalizar_grupo, pgid, vivo, dormir)
            horas = "%.1fh" % (j["log_parado_s"] / 3600)
            with db.conectar() as con:
                con.execute("INSERT INTO jobs_encerrados(quando,pid,comando,log,parado_s) VALUES (?,?,?,?,?)", (agora, pid, cmd, j["log"], j["log_parado_s"]))
                con.execute("DELETE FROM jobs_vistos WHERE pid=?", (pid,))
                db.evento(con, "job_encerrado", "pid %d: %s (log parado há %s)" % (pid, cmd, horas))
            db.msg("orquestra", "orquestrador", "encerrei job vencido: %s (log parado há %s)" % (cmd, horas))
    resultado += _encerrar_fixtures(agora, seco, sinalizar, sinalizar_grupo, pgid, vivo, dormir, procs)
    return resultado


def _encerrar_fixtures(agora, seco, sinalizar, sinalizar_grupo, pgid, vivo, dormir, procs=None):
    """fixture-server.js dos testes de UI órfão (ppid 1) há mais de 30 min: mesma sequência SIGTERM, 10 s, SIGKILL e mesmo registro."""
    procs = procs if procs is not None else _ps()
    saida = []
    for pid, ppid, idade, cmd in procs:
        if ppid != 1 or idade < VISTO_MIN_S or not re.search(FIXTURE_RE, cmd):
            continue
        saida.append({"pid": pid, "comando": cmd[:200], "log": None, "parado_s": idade, "encerrar": True, "motivo": "fixture-server órfão há %d min" % (idade // 60)})
        if seco:
            continue
        _matar(pid, procs, sinalizar, sinalizar_grupo, pgid, vivo, dormir)
        with db.conectar() as con:
            con.execute("INSERT INTO jobs_encerrados(quando,pid,comando,log,parado_s) VALUES (?,?,?,?,?)", (agora, pid, cmd[:200], None, idade))
            db.evento(con, "job_encerrado", "pid %d: %s (fixture órfão há %d min)" % (pid, cmd[:200], idade // 60))
        db.msg("orquestra", "orquestrador", "encerrei fixture-server órfão: %s (há %d min)" % (cmd[:200], idade // 60))
    return saida


def _matar(pid, procs, sinalizar, sinalizar_grupo, pgid, vivo, dormir):
    """SIGTERM no grupo (se o job lidera o próprio grupo) ou no pid e descendentes; 10 s depois SIGKILL no que ainda viver."""
    grupo = pgid(pid) == pid
    alvos = [pid] if grupo else [pid] + _descendentes(pid, procs)
    for a in alvos:
        (sinalizar_grupo if grupo else sinalizar)(a, signal.SIGTERM)
    dormir(10)
    for a in alvos:
        if vivo(a):
            (sinalizar_grupo if grupo else sinalizar)(a, signal.SIGKILL)


def encerrar_em_loop(intervalo=900):
    """Thread do servidor: a cada 15 min; o arquivo jobs-encerrar.off na casa do Orquestra desliga; exceção nunca derruba."""
    while True:
        try:
            db.varrer_bloqueadas()
        except Exception as e:
            print("varrer bloqueadas falhou:", e, file=sys.stderr)
        try:
            if not os.path.exists(os.path.join(config.casa_orquestra(), "jobs-encerrar.off")):
                encerrar_vencidos()
        except Exception as e:
            print("encerrar jobs vencidos falhou:", e, file=sys.stderr)
        time.sleep(intervalo)
