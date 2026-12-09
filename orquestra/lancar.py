"""`orq lancar codex`: registra a tarefa e lança o `codex exec` com log, PID e a regra de cota."""
import os
import subprocess
import sys
import time
import fcntl
import sqlite3
import json
import re
import traceback
from . import custo
from contextlib import contextmanager
from urllib.parse import quote

from . import coletores, config, db, processos

MODELOS = {"gpt-6-sol": 2, "gpt-6-luna": 1}
PESOS = {"leve": 1, "pesado": 2}
VAGAS_PADRAO = {"fator_carga_5m": 0.7, "fator_carga_1m": 0.8, "memoria_livre_min_pct": 25}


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


def _fila(con):
    return [dict(r) for r in con.execute("SELECT * FROM fila_codex WHERE estado='esperando' ORDER BY urgente DESC, CASE peso WHEN 'leve' THEN 0 ELSE 1 END, criado, tarefa_id")]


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
    return ativos < 3 and (item["urgente"] or item["peso"] == "leve" or ativos + fora < 2 or (pesado_liberado and fora == 0))


def vagas():
    carga = _carga()
    fora = processos.pesados_fora()
    ps_codex = coletores.codex_processos()
    if os.environ.get("ORQUESTRA_DB"):
        con = db.conectar()
    else:
        con = sqlite3.connect("file:%s?mode=ro" % quote(config.caminho_db()), uri=True)
        con.row_factory = sqlite3.Row
    with con:
        tarefas = {r["id"]: dict(r) for r in con.execute("SELECT id,titulo,pid,modelo,agente,sessao_mae FROM tarefas")}
        try:
            fila = _fila(con)
        except sqlite3.OperationalError:  # banco real ainda sem a tabela nova
            fila = []
    con.close()
    rodando = []
    for p in ps_codex:
        numero = p["tarefa"] or ""
        tid = int(numero[1:]) if numero.startswith("O") and numero[1:].isdigit() else None
        t = tarefas.get(tid)
        rodando.append({"pid": p["pid"], "modelo": p["modelo"], "peso": "leve" if "luna" in p["modelo"] else "pesado",
                        "tarefa": tid if t else None, "titulo": t["titulo"] if t else p.get("comeco_prompt") or p["titulo"],
                        "chat": (t["sessao_mae"] or (t["agente"] if not t["agente"].startswith("codex-O") else "orq")) if t else "fora do orq",
                        "ha_segundos": p["ha_segundos"]})
    agora = time.time()
    espera = [{"posicao": i, "prioridade": "urgente" if r["urgente"] else r["peso"],
               "tarefa": r["tarefa_id"], "titulo": tarefas[r["tarefa_id"]]["titulo"] if r["tarefa_id"] in tarefas else "",
               "ha_segundos": int(agora - r["criado"])} for i, r in enumerate(fila, 1)]
    n = carga["5m"]
    limite = carga["limite_5m"]
    numero = lambda valor: ("%.1f" % valor).replace(".", ",")
    if fora:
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
            "carga": carga, "fora_do_codex": fora, "rodando": rodando, "fila": espera}


def codex_bin():
    return os.path.expanduser(os.environ.get("ORQUESTRA_CODEX_BIN", "~/.local/bin/codex"))


def checar_cota(forcar=False):
    """Recusa se já há 1 Codex ativo e a cota dele está abaixo de 40% de sobra (regra da skill)."""
    if forcar:
        return
    ativos = len(coletores.codex_processos())
    cota = next((c for c in db.cotas() if c["agente"] == "codex"), None)
    if ativos >= 1 and cota and cota["restante"] < 40:
        raise ValueError("recusado: já há %d Codex ativo(s) e a cota está em %.0f%% de sobra (< 40%%). Use --forcar se for urgente." % (ativos, cota["restante"]))


def _git(pasta, *args):
    p = subprocess.run(["git", "-C", pasta, *args], capture_output=True, text=True)
    if p.returncode:
        raise ValueError((p.stderr or p.stdout).strip() or "git %s falhou" % args[0])
    return p.stdout.strip()


def _pasta_trabalho(pasta, branch=None, pr=None):
    repo = _git(pasta, "rev-parse", "--show-toplevel")
    if pr:
        visto = subprocess.run(["gh", "pr", "view", str(pr), "--json", "headRefName"],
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
            raise ValueError("branch já existe: %s" % branch)
    destino = os.path.join(os.path.dirname(repo), "wt-" + re.sub(r"[^a-zA-Z0-9._-]+", "-", branch).strip("-."))
    if os.path.exists(destino):
        raise ValueError("pasta já existe: %s" % destino)
    _git(repo, "fetch", "origin", "main" if not pr else branch)
    if pr:
        if _git(repo, "branch", "--list", branch):
            _git(repo, "worktree", "add", destino, branch)
        else:
            _git(repo, "worktree", "add", "-b", branch, destino, "origin/" + branch)
    else:
        _git(repo, "worktree", "add", "-b", branch, destino, "origin/main")
    return destino, branch


def lancar(brief, modelo, pasta, titulo=None, projeto="", forcar=False, peso=None, urgente=False,
           pr_novo=False, branch=None, pr=None, leitura=False, resultado=None, avisar=None,
           sandbox="danger-full-access", lancador_pid=None, substitui=None):
    if modelo not in MODELOS:
        raise ValueError("modelo deve ser um de: %s" % ", ".join(MODELOS))
    if not os.path.isdir(os.path.expanduser(pasta)):
        raise ValueError("pasta não existe: %s" % pasta)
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
    if pr_novo or pr:
        pasta, branch = _pasta_trabalho(os.path.abspath(os.path.expanduser(pasta)), branch, pr)
    else:
        pasta = os.path.abspath(os.path.expanduser(pasta))
    aviso = None
    if modelo == "gpt-6-sol" and not (urgente or forcar):
        cota = next((c for c in db.cotas() if c["agente"] == "codex"), None)
        if cota and cota["estoura"]:
            aviso = "cota do Codex acima do ritmo (prev. %s%%): sol trocado por luna até renovar; use --urgente ou --forcar para manter sol" % cota["previsao_fim_pct"]
            modelo = "gpt-6-luna"
    peso = peso or ("leve" if leitura or modelo == "gpt-6-luna" else "pesado")
    if peso not in PESOS:
        raise ValueError("peso deve ser leve ou pesado")
    checar_cota(forcar)
    with open(brief, encoding="utf-8", errors="replace") as f:
        texto = f.read()
    primeira = texto.strip().splitlines()[0] if texto.strip() else ""
    titulo = titulo or (primeira.lstrip("# ").strip() or os.path.basename(brief))[:120]
    if pr:
        titulo = "Ajuste do PR #%s: %s" % (pr, titulo)
    slug = re.sub(r"[^a-z0-9]+", "-", os.path.splitext(os.path.basename(brief))[0].lower()).strip("-") or "tarefa"
    antigo = not (pr_novo or pr or leitura or resultado)
    resultado = (os.path.abspath(os.path.expanduser(resultado)) if resultado else
                 None if antigo else os.path.join(pasta, slug + "-RESULTADO.md"))
    contexto = "Pasta: %s; branch: %s; PR: %s\n" % (pasta, branch or "atual", pr or ("novo" if pr_novo else "nenhum"))
    if resultado:
        contexto += "Grave o resultado em: %s\n" % resultado
    texto = contexto + texto
    tid = db.tarefa_nova(titulo, MODELOS[modelo], projeto, "Codex " + modelo, texto)
    if substitui:
        db.tarefa_substituir(substitui, tid)
    with db.conectar() as con:
        con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)",
                    (tid, peso, int(urgente), pasta, time.time(), resultado, avisar or "", sandbox))
        if lancador_pid:
            con.execute("UPDATE fila_codex SET lancador_pid=? WHERE tarefa_id=?", (lancador_pid, tid))
        con.execute("UPDATE tarefas SET etapa='esperando vaga', modelo=?, sessao_mae=? WHERE id=?",
                    (modelo, os.environ.get("ORQ_SESSAO_MAE") or os.environ.get("ORQ_AGENTE", ""), tid))
    with _lock():
        iniciado = _despachar(tid)
    if iniciado:
        return dict(iniciado, resultado=resultado, aviso=aviso)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [os.path.dirname(os.path.dirname(__file__)), os.environ.get("PYTHONPATH", "")])))
    p = subprocess.Popen([sys.executable, "-m", "orquestra.cli", "_esperar-vaga", str(tid)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, env=env)
    with db.conectar() as con:
        con.execute("UPDATE fila_codex SET esperador_pid=? WHERE tarefa_id=? AND estado='esperando'", (p.pid, tid))
    v = vagas()
    posicao = next((x["posicao"] for x in v["fila"] if x["tarefa"] == tid), None)
    if posicao is None:
        t = db.tarefa(tid)
        return {"tarefa": tid, "pid": t["pid"], "log": t["log"], "modelo": modelo, "resultado": resultado, "aviso": aviso}
    return {"tarefa": tid, "fila": True, "posicao": posicao,
            "peso": peso, "rodando": len(v["rodando"]), "resultado": resultado, "aviso": aviso}


def _despachar(tid):
    ativos = len(coletores.codex_processos())
    with db.conectar() as con:
        # shortcut: reserva dura 5 s até o novo processo aparecer no ps; aumentar se o arranque ficar mais lento.
        con.execute("DELETE FROM fila_codex WHERE estado='iniciando' AND criado<?", (time.time() - 5,))
        fila = _fila(con)
        reservas = con.execute("SELECT COUNT(*) FROM fila_codex WHERE estado='iniciando'").fetchone()[0]
        fora = len(processos.pesados_fora())
        carga = _carga() if ativos + reservas == 2 and not fora and any(r["peso"] == "pesado" and not r["urgente"] for r in fila) else None
        primeiro = next((r for r in fila if _cabe(r, ativos + reservas, bool(carga and carga["pesado_liberado"]), fora)), None)
        terceira_pesada = bool(primeiro and primeiro["peso"] == "pesado" and not primeiro["urgente"] and ativos + reservas == 2)
        if not primeiro or primeiro["tarefa_id"] != tid:
            return None
        t = dict(con.execute("SELECT * FROM tarefas WHERE id=?", (tid,)).fetchone())
        if t["estado"] != "nova":
            return None
        con.execute("UPDATE fila_codex SET estado='iniciando', criado=? WHERE tarefa_id=?", (time.time(), tid))
    texto, modelo, titulo = t["brief"], t["modelo"], t["titulo"]
    prompt = "# O%d — %s\n\n%s" % (tid, titulo, texto)
    log_dir = config.pasta_logs_codex()
    os.makedirs(log_dir, exist_ok=True)
    log = os.path.join(log_dir, "O%d.log" % tid)
    env = dict(os.environ, PATH=os.pathsep.join([os.path.expanduser("~/.local/bin"), os.environ.get("PATH", "")]),
               ORQ_ID="O%d" % tid, ORQ_LOG=log, ORQ_PYTHON=sys.executable,
               PYTHONPATH=os.pathsep.join(filter(None, [os.path.dirname(os.path.dirname(__file__)), os.environ.get("PYTHONPATH", "")])))
    saida = open(log, "ab")
    try:
        p = subprocess.Popen(
            ["/bin/sh", "-c", '"$@"; rc=$?; echo "$ORQ_ID exit $rc" >> "$ORQ_LOG"; exec "$ORQ_PYTHON" -m orquestra.cli _finalizar-lancamento "$ORQ_ID" "$rc"', "sh", codex_bin(), "exec", "-m", modelo,
             "--sandbox", primeiro["sandbox"], "--skip-git-repo-check", "-C", primeiro["pasta"], prompt],
            stdout=saida, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, env=env)
    except Exception:
        with db.conectar() as con:
            con.execute("UPDATE fila_codex SET estado='esperando' WHERE tarefa_id=?", (tid,))
        raise
    finally:
        saida.close()
    db.tarefa_pegar(tid, "codex-O%d" % tid, forcar=True)
    db.tarefa_vincular(tid, pid=p.pid, log=log, modelo=modelo)
    with db.conectar() as con:
        con.execute("UPDATE tarefas SET etapa='' WHERE id=?", (tid,))
    with db.conectar() as con:
        detalhe_carga = ("; 3ª vaga pesada, carga 5m %.1f/%.1f, 1m %.1f/%.1f, memória %s%%" %
                         (carga["5m"], carga["limite_5m"], carga["1m"], carga["limite_1m"],
                          "indisponível" if carga["memoria_livre_pct"] is None else "%.1f" % carga["memoria_livre_pct"])) if terceira_pesada else ""
        db.evento(con, "lancar", "Codex %s lançado para #%d (pid sh %d), log %s%s" % (modelo, tid, p.pid, log, detalhe_carga))
    return {"tarefa": tid, "pid": p.pid, "log": log, "modelo": modelo}


def esperar_vaga(tid, dormir=time.sleep):
    while True:
        with _lock():
            with db.conectar() as con:
                r = con.execute("SELECT f.estado fila_estado,t.estado tarefa_estado FROM fila_codex f "
                                "JOIN tarefas t ON t.id=f.tarefa_id WHERE f.tarefa_id=?", (tid,)).fetchone()
            if not r or r["fila_estado"] != "esperando" or r["tarefa_estado"] != "nova":
                return
            if _despachar(tid):
                return
        dormir(20)


def finalizar(tid, rc):
    with db.conectar() as con:
        r = con.execute("SELECT resultado_arquivo, avisar, criado FROM fila_codex WHERE tarefa_id=?", (tid,)).fetchone()
    if not r:
        return
    # O Codex falso dos testes pode sair antes de o pai vincular o PID.
    limite = time.monotonic() + 30
    while db.tarefa(tid)["estado"] == "nova" and time.monotonic() < limite:
        time.sleep(0.05)
    caminho = r["resultado_arquivo"]
    if caminho and os.path.isfile(caminho) and os.path.getmtime(caminho) >= r["criado"]:
        with open(caminho, encoding="utf-8", errors="replace") as f:
            linhas = f.read().splitlines()
        if linhas and linhas[0].startswith("BLOQUEADO"):
            db.tarefa_bloqueada(tid, linhas[0], "codex-O%d" % tid)
            linha = linhas[0]
        else:
            brief = db.tarefa(tid).get("brief", "")
            eh_pr = bool(re.search(r"^Pasta: .*; branch: .*; PR: (?:novo|\d+)\s*$", brief, re.M))
            prova = config.projeto().get("prova_pr") or {}     # {"comando": regex, "saida": regex}: sem isso, nenhuma prova é exigida
            teste_verde = (not prova.get("comando")
                           or (any(re.search(prova["comando"], l) for l in linhas)
                               and any(re.search(prova.get("saida") or r"^", l) for l in linhas)
                               and any(re.search(r"exit(?: code)?\s*[:=]\s*0\b", l, re.I) for l in linhas)))
            if eh_pr and not teste_verde:
                linha = "BLOQUEADO: RESULTADO sem saída verde da prova do projeto (%s; saída %s; exit 0)" % (prova["comando"], prova.get("saida") or "qualquer")
                db.tarefa_bloqueada(tid, linha, "codex-O%d" % tid)
            else:
                resumo = "\n".join(linhas[:3])
                db.tarefa_feita(tid, resumo, "codex-O%d" % tid)
                linha = linhas[0] if linhas else "resultado vazio"
    elif caminho is None:
        linha = "terminou (rc %d)" % rc
        db.tarefa_etapa(tid, linha)
    else:
        linha = "sem resultado (rc %d)" % rc
        db.tarefa_bloqueada(tid, linha, "codex-O%d" % tid)
    if r["avisar"]:
        db.msg("orq", r["avisar"], "tarefa #%d terminou: %s" % (tid, linha))
    return linha


def esperar_resultado(tid, dormir=time.sleep, timeout=None, relogio=time.monotonic):
    if timeout is None:
        timeout = float(custo.carregar_config("espera.json", {}).get("timeout_horas", 6)) * 3600
    timeout = max(0, timeout)
    limite = relogio() + timeout
    while True:
        t = db.tarefa(tid)
        if t["estado"] in ("aguardando", "bloqueada", "feita", "cancelada"):
            return "%s #%d: %s" % (t["estado"].upper(), tid, (t["resultado"] or "").splitlines()[0] if t["resultado"] else "")
        if (t["etapa"] or "").startswith("terminou (rc "):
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
        if rc is not None or (t.get("pid") is not None and not _pid_ativo(t["pid"])):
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
        if r["espera_limpa_em"]:
            continue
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
                con.execute("UPDATE fila_codex SET espera_limpa_em=? WHERE tarefa_id=?", (agora, r["tarefa_id"]))
            continue
        for pid in alvo:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        with db.conectar() as con:
            db.evento(con, "alerta", "espera órfã da tarefa #%d encerrada (estado %s)" % (r["tarefa_id"], r["estado"]))
            con.execute("UPDATE fila_codex SET espera_limpa_em=? WHERE tarefa_id=?", (agora, r["tarefa_id"]))
        encerrados += 1
    return encerrados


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
    with _lock():
        with db.conectar() as con:
            r = con.execute("SELECT esperador_pid FROM fila_codex WHERE tarefa_id=? AND estado='esperando'", (tid,)).fetchone()
            if not r:
                raise ValueError("tarefa %s não está na fila" % tid)
            con.execute("DELETE FROM fila_codex WHERE tarefa_id=?", (tid,))
            con.execute("UPDATE tarefas SET etapa='fila cancelada' WHERE id=?", (tid,))
        if r[0]:
            cmd = subprocess.run(["ps", "-p", str(r[0]), "-o", "command="], capture_output=True, text=True).stdout
            if "orquestra.cli _esperar-vaga %s" % tid in cmd:
                os.kill(r[0], 15)
