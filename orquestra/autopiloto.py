"""Religa a fila parada, com freio persistente quando não há progresso."""
import json
import hashlib
import os
import re
import subprocess
import time
from datetime import date, datetime

from . import config, db, projeto

ESPERA = 600
AVISO = 3600


def runner():
    return config.projeto().get("runner") or "fila.sh"


def fila_viva():
    return subprocess.run(["pgrep", "-f", runner()], capture_output=True).returncode == 0


def religar(pasta):
    subprocess.Popen(["/bin/zsh", runner()], cwd=pasta, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def _arquivo():
    return os.path.join(os.path.dirname(config.caminho_db()), "autopiloto.json")


def estado():
    try:
        with open(_arquivo(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"ultima": 0, "aviso": 0, "seguidas": 0, "linhas": 0, "freio": False}


def _salvar(d):
    p = _arquivo()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(tmp, p)


def destravar():
    d = estado()
    d.update(ultima=0, seguidas=0, freio=False)
    _salvar(d)
    return d


def _registrar(texto):
    with db.conectar() as con:
        db.evento(con, "autopiloto", texto)


def rodada(agora=None, viva=fila_viva, iniciar=religar):
    if os.environ.get("ORQUESTRA_AUTOPILOTO") == "0":
        return "desligado"
    agora = agora if agora is not None else time.time()
    d = estado()
    try:
        with open(projeto.arquivo_fila(), "rb") as f:
            total = sum(1 for _ in f)
    except OSError:
        total = 0
    progrediu = total > d["linhas"]
    if viva():
        if progrediu or (d["ultima"] and agora - d["ultima"] >= ESPERA):
            d.update(seguidas=0, freio=False, linhas=total)
            _salvar(d)
        return "fila viva"
    if progrediu:
        d.update(seguidas=0, freio=False, linhas=total)
        _salvar(d)
    if d["freio"] and os.environ.get("ORQUESTRA_FREIO") != "0":
        return "freio"
    pasta = config.pasta_logs_codex()
    try:
        with open(os.path.join(pasta, runner()), "rb") as f:
            f.read(1)
    except OSError as e:
        if agora - d["aviso"] >= AVISO:
            d["aviso"] = agora
            _salvar(d)
            _registrar("fila parada e sem acesso a %s (%s): no macOS, libere a pasta para o python3 do serviço" % (pasta, e.strerror or e))
        return "sem acesso"
    if agora - d["ultima"] < ESPERA:
        return "esperando"
    if d["seguidas"] >= 3 and os.environ.get("ORQUESTRA_FREIO") != "0":
        d["freio"] = True
        _salvar(d)
        erro = "\n".join(projeto.fila_unica(5))
        _registrar("freio: 3 religadas sem progresso\n" + erro)
        from . import notificar
        notificar.enviar("Orquestra · autopiloto", "freio: 3 religadas sem progresso\n" + erro)
        return "freio"
    d.update(ultima=agora, linhas=total, seguidas=d["seguidas"] + 1)
    _salvar(d)
    iniciar(pasta)
    _registrar("%s estava parada: religada" % runner())
    return "religada"


def _assinatura(texto):
    texto = re.sub(r"\b\d{1,2}:\d\d(?::\d\d)?\b", "<hora>", texto)
    texto = re.sub(r"\b(?:re)?run\s*#?\d+\b", "", texto, flags=re.I)
    texto = re.sub(r"^casou\s+", "", texto)
    if "," in texto and "tests/" in texto:
        inicio, _, resto = texto.partition(": ")
        if "tests/" not in inicio:
            texto = inicio + ": " + ",".join(sorted(x.strip() for x in resto.split(",")))
        else:
            texto = ",".join(sorted(x.strip() for x in texto.split(",")))
    return " ".join(texto.split()).lower()


def _curta(assinatura):
    if len(assinatura) <= 100:
        return assinatura
    return assinatura[:87] + "…" + hashlib.sha256(assinatura.encode()).hexdigest()[:10]


def falhas_repetidas(linhas):
    """Retorna [(PR, assinatura)] com três falhas desde a última refila manual."""
    contagens, freados, achados = {}, set(), []
    for linha in linhas:
        m = re.search(r"#(\d+)\s+(.*)", linha)
        if not m:
            continue
        pr, texto = m.groups()
        if texto.startswith("refila (pedido manual)"):
            contagens = {k: v for k, v in contagens.items() if k[0] != pr}
            freados = {k for k in freados if k[0] != pr}
            achados = [k for k in achados if k[0] != pr]
            continue
        if texto.startswith("FALHOU 2x (freio: mesma falha 3x:"):
            freados.add((pr, texto.split("3x: ", 1)[1][:-1]))  # tira só o ")" do fim: a assinatura pode terminar em ")"
            continue
        if texto.startswith("gate falhou, rerun: "):
            motivo = texto.split("rerun: ", 1)[1]
        elif texto.startswith("FALHOU 2x (") and texto.endswith(")"):
            motivo = texto[len("FALHOU 2x ("):-1]
        else:
            continue
        assinatura = _assinatura(motivo)
        chave = (pr, assinatura)
        contagens[chave] = contagens.get(chave, 0) + 1
        if contagens[chave] == 3 and (pr, _curta(assinatura)) not in freados:
            achados.append(chave)
    return [k for k in achados if (k[0], _curta(k[1])) not in freados]


def vigiar_gate():
    if os.environ.get("ORQUESTRA_FREIO") == "0":
        return []
    p = projeto.arquivo_fila()
    try:
        if date.fromtimestamp(os.path.getmtime(p)) != date.today():
            return []
        with open(p, encoding="utf-8", errors="replace") as f:
            linhas = f.read().splitlines()
    except OSError:
        return []
    # O log não traz data por linha: a última virada de 23:xx para 00:xx delimita o dia.
    horarios = [m.group(1) if (m := re.match(r"(\d\d:\d\d) ", l)) else None for l in linhas]
    for i in range(len(linhas) - 1, 0, -1):
        if horarios[i] and horarios[i-1] and horarios[i-1] > horarios[i]:
            linhas = linhas[i:]
            break
    novos = falhas_repetidas(linhas)
    for pr, assinatura in novos:
        curta = _curta(assinatura)
        texto = "#%s FALHOU 2x (freio: mesma falha 3x: %s)" % (pr, curta)
        with open(p, "a", encoding="utf-8") as f:
            f.write(datetime.now().strftime("%H:%M ") + texto + "\n")
        with db.conectar() as con:
            db.evento(con, "gate", texto)
        from . import notificar
        notificar.enviar("Orquestra · gate", texto)
    return novos
