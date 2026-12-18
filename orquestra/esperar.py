"""`orq esperar`: bloqueia até um evento e devolve uma linha (para o orquestrador rodar em segundo plano)."""
import os
import re
import time

from . import config, db, lancar, projeto


def _ultimo_evento():
    with db.conectar() as con:
        r = con.execute("SELECT COALESCE(MAX(id),0) FROM eventos").fetchone()
        return r[0]


def _novos(desde):
    with db.conectar() as con:
        return [dict(r) for r in con.execute("SELECT * FROM eventos WHERE id>? ORDER BY id", (desde,))]


def _tamanho_fila():
    try:
        return os.path.getsize(projeto.arquivo_fila())
    except OSError:
        return 0


def _linhas_novas_fila(offset):
    p = projeto.arquivo_fila()
    try:
        with open(p, "rb") as f:
            f.seek(offset)
            return f.read().decode("utf-8", "replace").splitlines(), f.tell()
    except OSError:
        return [], offset


def esperar(falha=False, merge=False, feita=None, travada=False, timeout=3300, intervalo=2.0, dormir=time.sleep, agora=time.time, prs=None, arquivos=None):
    """Devolve (codigo, linha). 0 = evento; 2 = timeout. Eventos 'alerta' vêm do servidor (ao vivo, gates, desperdício)."""
    feitas = sorted({int(i) for v in (feita if isinstance(feita, (list, tuple)) else [feita] if feita else []) for i in str(v).split(",")})
    prs = [str(p).lstrip("#") for p in (prs or [])]
    arquivos = arquivos or []
    if not (falha or merge or feitas or travada or prs or arquivos):
        raise ValueError("diga o que esperar: --falha, --merge, --feita, --travada, --pr ou --arquivo/--padrao")
    visto, offset, fim = _ultimo_evento(), _tamanho_fila(), agora() + timeout
    offsets = []
    for caminho, padrao in arquivos:
        try: pos = os.path.getsize(caminho)
        except OSError: pos = 0
        offsets.append((caminho, re.compile(padrao), pos))
    while True:
        for tid in feitas:
            t = db.tarefa(tid)
            if t["estado"] in ("feita", "aguardando") and not lancar.lancamento_pendente(tid):
                return 0, "FEITA #%d (%s): %s" % (t["id"], t["estado"], " ".join((t["resultado"] or t["titulo"]).split())[:160])
            if t["estado"] == "bloqueada":
                return 0, "BLOQUEADA #%d: %s" % (t["id"], " ".join((t["resultado"] or t["titulo"]).split())[:160])
        for e in _novos(visto):
            visto = e["id"]
            tx = e["texto"]
            if e["tipo"] in ("alerta", "gate") and ((falha and ("FALHOU" in tx or "FALHA" in tx)) or (travada and "TRAVADA" in tx)):
                return 0, tx
        if merge or prs:
            linhas, offset = _linhas_novas_fila(offset)
            for l in linhas:
                l = l.strip()
                if prs and not l.startswith(("From ", "HEAD is now", "* branch")) and "failed to get runs" not in l.lower() and "gate falhou, rerun" not in l.lower() and "refila" not in l.lower():
                    for pr in prs:
                        if re.search(r"#" + re.escape(pr) + r"\b", l) and any(x in l for x in ("FALHOU", "MERGED", "BLOQUEADO", "REVISAR", "revisado por", "fim rc=")):
                            return 0, "PR #%s: %s" % (pr, l[:160])
                if merge and "MERGED" in l:
                    return 0, "MERGE: " + l.strip()[:160]
        for n, (caminho, regex, pos) in enumerate(offsets):
            try:
                with open(caminho, "rb") as f:
                    f.seek(pos); novos = f.read(); pos = f.tell()
            except OSError:
                novos = b""
            for linha in novos.decode("utf-8", "replace").splitlines():
                if not any(x in linha for x in ("SEM-VAGA", "rc=3", "VAGA LIVRE")) and regex.search(linha):
                    return 0, "LOG %s: %s" % (os.path.basename(caminho), linha.strip()[:160])
            offsets[n] = (caminho, regex, pos)
        if agora() >= fim:
            for tid in feitas:
                t = db.tarefa(tid)
                if t["estado"] in ("feita", "aguardando") and lancar.lancamento_pendente(tid):
                    return 2, "FEITA mas Codex ainda rodando (pid %s); não mexa no worktree" % (t.get("pid") or "?")
            return 2, "TIMEOUT: nada aconteceu em %d min" % (timeout // 60)
        dormir(intervalo)


def parse_timeout(txt):
    txt = str(txt).strip().lower()
    mult = {"s": 1, "m": 60, "h": 3600}
    if txt[-1] in mult:
        return int(float(txt[:-1]) * mult[txt[-1]])
    return int(float(txt)) * 60  # número puro = minutos
