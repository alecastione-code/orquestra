"""Banco SQLite do quadro comum."""
import os
import sqlite3
import time
from datetime import datetime, timezone

from . import config

ESTADOS = ("nova", "pega", "feita", "bloqueada")

SCHEMA = """
CREATE TABLE IF NOT EXISTS projetos (
  id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT UNIQUE NOT NULL, descricao TEXT DEFAULT '', criado REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tarefas (
  id INTEGER PRIMARY KEY AUTOINCREMENT, projeto TEXT DEFAULT '', titulo TEXT NOT NULL,
  nivel INTEGER NOT NULL DEFAULT 2 CHECK(nivel BETWEEN 0 AND 3), executor TEXT DEFAULT '', agente TEXT DEFAULT '',
  estado TEXT NOT NULL DEFAULT 'nova' CHECK(estado IN ('nova','pega','feita','bloqueada')),
  brief TEXT DEFAULT '', resultado TEXT DEFAULT '', criado REAL NOT NULL, atualizado REAL NOT NULL);
CREATE TABLE IF NOT EXISTS mensagens (
  id INTEGER PRIMARY KEY AUTOINCREMENT, de TEXT NOT NULL, para TEXT NOT NULL, texto TEXT NOT NULL,
  lida INTEGER NOT NULL DEFAULT 0, criado REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cotas (
  id INTEGER PRIMARY KEY AUTOINCREMENT, agente TEXT NOT NULL, usado_pct REAL NOT NULL, renova_em REAL,
  fonte TEXT DEFAULT 'manual', lido_em REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_cotas ON cotas(agente, lido_em);
CREATE TABLE IF NOT EXISTS pulsos (
  id INTEGER PRIMARY KEY AUTOINCREMENT, agente TEXT NOT NULL, quando REAL NOT NULL, nota TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS eventos (
  id INTEGER PRIMARY KEY AUTOINCREMENT, quando REAL NOT NULL, tipo TEXT NOT NULL, texto TEXT DEFAULT '');
"""


def agora():
    return time.time()


def conectar():
    caminho = config.caminho_db()
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    con = sqlite3.connect(caminho, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    con.executescript(SCHEMA)
    return con


def _linhas(cur):
    return [dict(r) for r in cur.fetchall()]


def parse_instante(txt):
    """Aceita epoch, ISO 8601 ou AAAA-MM-DD. Devolve epoch (UTC se sem fuso)."""
    if txt is None or txt == "":
        return None
    try:
        return float(txt)
    except (TypeError, ValueError):
        pass
    s = str(txt).strip().replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        raise ValueError("data inválida: %r (use ISO 8601 ou epoch)" % txt)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def evento(con, tipo, texto=""):
    con.execute("INSERT INTO eventos(quando,tipo,texto) VALUES (?,?,?)", (agora(), tipo, texto))


# ---------- projetos
def projeto_novo(nome, descricao=""):
    with conectar() as con:
        con.execute("INSERT OR IGNORE INTO projetos(nome,descricao,criado) VALUES (?,?,?)", (nome, descricao, agora()))
        evento(con, "projeto", "projeto %s" % nome)


def projetos():
    with conectar() as con:
        ps = _linhas(con.execute("SELECT * FROM projetos ORDER BY nome"))
        for p in ps:
            c = _linhas(con.execute(
                "SELECT estado, COUNT(*) n FROM tarefas WHERE projeto=? GROUP BY estado", (p["nome"],)))
            p["tarefas"] = {r["estado"]: r["n"] for r in c}
        return ps


# ---------- tarefas
def tarefa_nova(titulo, nivel=2, projeto="", executor="", brief=""):
    if not titulo.strip():
        raise ValueError("título vazio")
    nivel = int(nivel)
    if nivel not in (0, 1, 2, 3):
        raise ValueError("nível deve ser 0–3")
    t = agora()
    with conectar() as con:
        if projeto:
            con.execute("INSERT OR IGNORE INTO projetos(nome,criado) VALUES (?,?)", (projeto, t))
        cur = con.execute(
            "INSERT INTO tarefas(projeto,titulo,nivel,executor,brief,criado,atualizado) VALUES (?,?,?,?,?,?,?)",
            (projeto, titulo.strip(), nivel, executor, brief, t, t))
        evento(con, "tarefa", "nova #%d %s" % (cur.lastrowid, titulo.strip()))
        return cur.lastrowid


def _mudar(tid, estado, agente=None, resultado=None, motivo=None):
    t = agora()
    with conectar() as con:
        r = con.execute("SELECT * FROM tarefas WHERE id=?", (tid,)).fetchone()
        if not r:
            raise KeyError("tarefa %s não existe" % tid)
        if estado == "pega" and r["estado"] in ("pega", "feita") and r["agente"] and agente != r["agente"]:
            raise ValueError("tarefa %s já está %s com %s" % (tid, r["estado"], r["agente"]))
        campos = {"estado": estado, "atualizado": t}
        if agente:
            campos["agente"] = agente
        if resultado is not None:
            campos["resultado"] = resultado
        if motivo is not None:
            campos["resultado"] = "BLOQUEADA: " + motivo
        sql = "UPDATE tarefas SET " + ",".join("%s=?" % k for k in campos) + " WHERE id=?"
        con.execute(sql, list(campos.values()) + [tid])
        evento(con, "tarefa", "#%d → %s%s" % (tid, estado, " (%s)" % agente if agente else ""))


def tarefa_pegar(tid, agente):
    if not agente:
        raise ValueError("diga quem pegou (--agente)")
    _mudar(int(tid), "pega", agente=agente)


def tarefa_feita(tid, resultado="", agente=None):
    _mudar(int(tid), "feita", agente=agente, resultado=resultado)


def tarefa_bloqueada(tid, motivo, agente=None):
    _mudar(int(tid), "bloqueada", agente=agente, motivo=motivo)


def tarefa_atualizar(tid, **campos):
    ok = {k: v for k, v in campos.items() if k in ("titulo", "nivel", "executor", "brief", "projeto")}
    if not ok:
        return
    ok["atualizado"] = agora()
    with conectar() as con:
        con.execute("UPDATE tarefas SET " + ",".join("%s=?" % k for k in ok) + " WHERE id=?", list(ok.values()) + [int(tid)])


def tarefas(estado=None, projeto=None):
    q, a = "SELECT * FROM tarefas WHERE 1=1", []
    if estado:
        q += " AND estado=?"; a.append(estado)
    if projeto:
        q += " AND projeto=?"; a.append(projeto)
    with conectar() as con:
        return _linhas(con.execute(q + " ORDER BY atualizado DESC", a))


# ---------- mensagens
def msg(de, para, texto):
    if not texto.strip():
        raise ValueError("mensagem vazia")
    with conectar() as con:
        cur = con.execute("INSERT INTO mensagens(de,para,texto,criado) VALUES (?,?,?,?)", (de, para, texto, agora()))
        return cur.lastrowid


def msgs(agente=None, nao_lidas=False, marcar=False, limite=200):
    q, a = "SELECT * FROM mensagens WHERE 1=1", []
    if agente:
        q += " AND (para=? OR para='todos')"; a.append(agente)
    if nao_lidas:
        q += " AND lida=0"
    with conectar() as con:
        r = _linhas(con.execute(q + " ORDER BY id DESC LIMIT ?", a + [limite]))
        if marcar and r:
            con.execute("UPDATE mensagens SET lida=1 WHERE id IN (%s)" % ",".join(str(x["id"]) for x in r))
        return r


# ---------- cotas
def cota_registrar(agente, usado, renova=None, fonte="manual"):
    usado = float(usado)
    if not 0 <= usado <= 100:
        raise ValueError("usado deve estar entre 0 e 100")
    renova = parse_instante(renova)
    t = agora()
    with conectar() as con:
        ult = con.execute("SELECT * FROM cotas WHERE agente=? ORDER BY id DESC LIMIT 1", (agente,)).fetchone()
        # evita inchar o banco: grava se mudou ou passou 30 min
        if ult and ult["usado_pct"] == usado and ult["renova_em"] == renova and t - ult["lido_em"] < 1800:
            return
        con.execute("INSERT INTO cotas(agente,usado_pct,renova_em,fonte,lido_em) VALUES (?,?,?,?,?)",
                    (agente, usado, renova, fonte, t))


def cotas(agora_=None):
    """Última leitura de cada agente + ritmo diário e consumo de hoje."""
    t = agora_ or agora()
    saida = []
    with conectar() as con:
        for (ag,) in con.execute("SELECT DISTINCT agente FROM cotas ORDER BY agente").fetchall():
            u = con.execute("SELECT * FROM cotas WHERE agente=? ORDER BY id DESC LIMIT 1", (ag,)).fetchone()
            d = dict(u)
            ini_dia = datetime.fromtimestamp(t).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            base = con.execute("SELECT usado_pct FROM cotas WHERE agente=? AND lido_em<? ORDER BY id DESC LIMIT 1",
                               (ag, ini_dia)).fetchone()
            if not base:
                base = con.execute("SELECT usado_pct FROM cotas WHERE agente=? AND lido_em>=? ORDER BY id LIMIT 1",
                                   (ag, ini_dia)).fetchone()
            d["consumo_hoje"] = max(0.0, d["usado_pct"] - base["usado_pct"]) if base else 0.0
            d.update(ritmo(d["usado_pct"], d["renova_em"], t))
            d["acima_ritmo"] = bool(d["ritmo_dia"] is not None and d["consumo_hoje"] > d["ritmo_dia"] + 0.05)
            d["restante"] = round(100 - d["usado_pct"], 1)
            saida.append(d)
    return saida


def ritmo(usado, renova_em, t=None):
    """Ritmo diário = (100 − usado) ÷ dias até renovar."""
    t = t or agora()
    if not renova_em or renova_em <= t:
        return {"dias_ate_renovar": None, "ritmo_dia": None}
    dias = max((renova_em - t) / 86400.0, 0.25)
    return {"dias_ate_renovar": round(dias, 2), "ritmo_dia": round((100 - usado) / dias, 1)}


# ---------- pulso
def pulso(agente, nota=""):
    with conectar() as con:
        con.execute("INSERT INTO pulsos(agente,quando,nota) VALUES (?,?,?)", (agente, agora(), nota))


def pulsos_recentes(janela=900):
    with conectar() as con:
        return _linhas(con.execute(
            "SELECT agente, MAX(quando) quando, nota FROM pulsos WHERE quando>? GROUP BY agente",
            (agora() - janela,)))


def eventos(limite=50):
    with conectar() as con:
        return _linhas(con.execute("SELECT * FROM eventos ORDER BY id DESC LIMIT ?", (limite,)))
