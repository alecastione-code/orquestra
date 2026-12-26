"""Banco SQLite do quadro comum."""
import os
import json
import re
import signal
import sqlite3
import sys
import time
from contextlib import nullcontext
from datetime import datetime, timezone

from . import config

ESTADOS = ("nova", "pega", "aguardando", "feita", "bloqueada", "cancelada")

SCHEMA = """
CREATE TABLE IF NOT EXISTS projetos (
  id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT UNIQUE NOT NULL, descricao TEXT DEFAULT '', criado REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tarefas (
  id INTEGER PRIMARY KEY AUTOINCREMENT, projeto TEXT DEFAULT '', titulo TEXT NOT NULL,
  nivel INTEGER NOT NULL DEFAULT 2 CHECK(nivel BETWEEN 0 AND 3), executor TEXT DEFAULT '', agente TEXT DEFAULT '',
  estado TEXT NOT NULL DEFAULT 'nova' CHECK(estado IN ('nova','pega','aguardando','feita','bloqueada','cancelada')),
  brief TEXT DEFAULT '', resultado TEXT DEFAULT '', criado REAL NOT NULL, atualizado REAL NOT NULL,
  etapa TEXT DEFAULT '', pausa TEXT DEFAULT '', iniciado REAL, concluido REAL, pid INTEGER, log TEXT DEFAULT '',
  modelo TEXT DEFAULT '', tipo TEXT DEFAULT '', quando_sobrar INTEGER NOT NULL DEFAULT 0,
  voltas INTEGER NOT NULL DEFAULT 0, entrega TEXT DEFAULT '', gate_falhou INTEGER NOT NULL DEFAULT 0,
  tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0, cota_pts REAL NOT NULL DEFAULT 0,
  ref TEXT DEFAULT '', sessao_mae TEXT DEFAULT '', auto INTEGER NOT NULL DEFAULT 0, custo_brl REAL, tokens_cache INTEGER NOT NULL DEFAULT 0,
  passos INTEGER NOT NULL DEFAULT 0, passos_explorar INTEGER NOT NULL DEFAULT 0, passos_agir INTEGER NOT NULL DEFAULT 0,
  espera TEXT DEFAULT '', substituida_por INTEGER, despacho TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS fila_codex (
  tarefa_id INTEGER PRIMARY KEY, peso TEXT NOT NULL, urgente INTEGER NOT NULL DEFAULT 0,
  pasta TEXT NOT NULL, criado REAL NOT NULL,
  esperador_pid INTEGER, estado TEXT NOT NULL DEFAULT 'esperando',
  resultado_arquivo TEXT DEFAULT '', avisar TEXT DEFAULT '', sandbox TEXT DEFAULT 'workspace-write', dirs_extra TEXT DEFAULT '[]',
  lancador_pid INTEGER, pid_morto_desde REAL, espera_limpa_em REAL,
  head_inicial TEXT DEFAULT '', retrato_extra TEXT DEFAULT '', branch TEXT DEFAULT '', pr INTEGER, pr_novo INTEGER DEFAULT 0,
  descartar_local INTEGER DEFAULT 0, ajuste_ocioso INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS lancamentos (
  tarefa_id INTEGER PRIMARY KEY, resultado_arquivo TEXT DEFAULT '', avisar TEXT DEFAULT '', criado REAL NOT NULL,
  pasta TEXT DEFAULT '', avisado INTEGER NOT NULL DEFAULT 0, finalizado_em REAL, pid_morto_desde REAL,
  falhas_orfao INTEGER NOT NULL DEFAULT 0,
  sandbox TEXT DEFAULT '', head_inicial TEXT DEFAULT '', retrato_extra TEXT DEFAULT '', branch TEXT DEFAULT '', pr INTEGER, pr_novo INTEGER DEFAULT 0,
  commit_final TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS mensagens (
  id INTEGER PRIMARY KEY AUTOINCREMENT, de TEXT NOT NULL, para TEXT NOT NULL, texto TEXT NOT NULL,
  lida INTEGER NOT NULL DEFAULT 0, criado REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cotas (
  id INTEGER PRIMARY KEY AUTOINCREMENT, agente TEXT NOT NULL, usado_pct REAL NOT NULL, renova_em REAL,
  fonte TEXT DEFAULT 'manual', lido_em REAL NOT NULL, janela_h REAL, confirmado_em REAL);
CREATE INDEX IF NOT EXISTS ix_cotas ON cotas(agente, lido_em);
CREATE TABLE IF NOT EXISTS melhorias (
  id INTEGER PRIMARY KEY AUTOINCREMENT, chave TEXT NOT NULL, problema TEXT NOT NULL, evidencia TEXT DEFAULT '',
  proposta TEXT DEFAULT '', ganho TEXT DEFAULT '', custo TEXT DEFAULT '', executor TEXT DEFAULT '', risco TEXT DEFAULT '',
  prioridade REAL NOT NULL DEFAULT 0, estado TEXT NOT NULL DEFAULT 'sugerida' CHECK(estado IN ('sugerida','aplicada','aprovada','recusada','feita','desinstalada')),
  tarefa_id INTEGER, origem TEXT DEFAULT 'analise', aprovada_por TEXT DEFAULT '', projeto TEXT DEFAULT '', criado REAL NOT NULL, atualizado REAL NOT NULL,
  metrica TEXT DEFAULT '', linha_base REAL, linha_base_em REAL, meta REAL, efeito TEXT DEFAULT '', efeito_valor REAL, efeito_em REAL, aplicado_em REAL,
  evidencia_aplicacao TEXT DEFAULT '', efeito_nota TEXT DEFAULT '', instalado TEXT DEFAULT '', decisao_dono TEXT DEFAULT '',
  desinstalar_tarefa_id INTEGER, falha_desde REAL);
CREATE INDEX IF NOT EXISTS ix_melhorias_chave ON melhorias(chave);
CREATE TABLE IF NOT EXISTS analise_transcript (
  arquivo TEXT PRIMARY KEY, fonte TEXT NOT NULL, mtime REAL NOT NULL, tam INTEGER NOT NULL, dados TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS custos_maquina (
  dia TEXT NOT NULL, chave TEXT NOT NULL, tarefa_id INTEGER, cpu_s REAL NOT NULL DEFAULT 0, PRIMARY KEY(dia, chave));
CREATE TABLE IF NOT EXISTS pulsos (
  id INTEGER PRIMARY KEY AUTOINCREMENT, agente TEXT NOT NULL, quando REAL NOT NULL, nota TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS eventos (
  id INTEGER PRIMARY KEY AUTOINCREMENT, quando REAL NOT NULL, tipo TEXT NOT NULL, texto TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS pr_retornos (
  pr INTEGER NOT NULL, origem TEXT NOT NULL, motivo TEXT NOT NULL, dia TEXT NOT NULL,
  tarefa_id INTEGER, quando REAL NOT NULL, historico INTEGER NOT NULL DEFAULT 0, UNIQUE(pr, origem, motivo, dia));
CREATE TABLE IF NOT EXISTS jobs_vistos (
  pid INTEGER PRIMARY KEY, comando TEXT NOT NULL, primeira_vez REAL NOT NULL);
CREATE TABLE IF NOT EXISTS jobs_encerrados (
  quando REAL NOT NULL, pid INTEGER NOT NULL, comando TEXT NOT NULL, log TEXT, parado_s INTEGER);
CREATE TABLE IF NOT EXISTS pos_merge (
  repo TEXT NOT NULL, pr INTEGER NOT NULL, tarefa_id INTEGER, mesclado_em TEXT NOT NULL,
  revert INTEGER NOT NULL DEFAULT 0, hotfix INTEGER NOT NULL DEFAULT 0, hotfix_forca TEXT DEFAULT '',
  bug INTEGER NOT NULL DEFAULT 0, detalhe TEXT DEFAULT '', janela_fechada INTEGER NOT NULL DEFAULT 0,
  conferido_em REAL NOT NULL, PRIMARY KEY(repo, pr));
CREATE TABLE IF NOT EXISTS familias_pos_deploy (
  tarefa_id INTEGER PRIMARY KEY, pr INTEGER NOT NULL, familia TEXT NOT NULL, sha TEXT NOT NULL,
  mesclado_em REAL NOT NULL, deploy_visto_em REAL, base_n INTEGER, base_amostra TEXT DEFAULT '[]',
  tentativas INTEGER NOT NULL DEFAULT 0, falhas INTEGER NOT NULL DEFAULT 0,
  avisou_falha INTEGER NOT NULL DEFAULT 0, estado TEXT NOT NULL DEFAULT 'aguardando_deploy',
  ultimo_n INTEGER, atualizado REAL NOT NULL);
CREATE TABLE IF NOT EXISTS decisoes_nivel (
  tarefa_id INTEGER PRIMARY KEY, criado REAL NOT NULL, tipo TEXT NOT NULL, nivel_sugerido INTEGER NOT NULL,
  nivel_usado INTEGER NOT NULL, confianca REAL NOT NULL, sinais TEXT NOT NULL, conflitos TEXT NOT NULL,
  rotulo TEXT, rotulado_em REAL, motivo TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS assistente_chaves (
  id INTEGER PRIMARY KEY, prefixo TEXT UNIQUE NOT NULL, hash TEXT NOT NULL, nome TEXT NOT NULL,
  escopos TEXT NOT NULL, expira_em REAL, revogada INTEGER NOT NULL DEFAULT 0, criado REAL NOT NULL);
CREATE TABLE IF NOT EXISTS assistente_auditoria (
  id INTEGER PRIMARY KEY, chave_id INTEGER, quando REAL NOT NULL, rota TEXT NOT NULL,
  metodo TEXT NOT NULL, status INTEGER NOT NULL, pedido_por TEXT DEFAULT '', corpo TEXT DEFAULT '', resultado TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS assistente_pedidos (
  id INTEGER PRIMARY KEY, chave_id INTEGER NOT NULL, acao TEXT NOT NULL, alvo TEXT NOT NULL,
  pedido_por TEXT NOT NULL, motivo TEXT NOT NULL, criado REAL NOT NULL, estado TEXT NOT NULL DEFAULT 'pendente');
CREATE TABLE IF NOT EXISTS assistente_comentarios (
  id INTEGER PRIMARY KEY, chave_id INTEGER NOT NULL, tipo TEXT NOT NULL, alvo INTEGER NOT NULL,
  texto TEXT NOT NULL, pedido_por TEXT NOT NULL, criado REAL NOT NULL);
CREATE TABLE IF NOT EXISTS assistente_retestes (
  id INTEGER PRIMARY KEY, chave_id INTEGER NOT NULL, tarefa_id INTEGER NOT NULL,
  pedido_por TEXT NOT NULL, criado REAL NOT NULL, estado TEXT NOT NULL DEFAULT 'pendente');
"""


def agora():
    return time.time()


def conectar():
    caminho = config.caminho_db()
    if "unittest" in sys.modules and os.path.abspath(caminho) == os.path.abspath(config.banco_de_producao()):
        raise RuntimeError("testes não podem abrir o banco de produção (%s): defina ORQUESTRA_DB para uma pasta temporária" % caminho)
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    espera = float(os.environ.get("ORQUESTRA_DB_TIMEOUT", "30"))
    con = sqlite3.connect(caminho, timeout=espera, factory=_Conexao)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=%d" % int(espera * 1000))
    if _chave_esquema(con, caminho) not in _prontos:      # 14/11: esquema e migrações só quando o banco é novo ou o esquema mudou
        con.execute("PRAGMA journal_mode=WAL")              # (antes: ~40 comandos a cada conexão)
        con.executescript(SCHEMA)
        _migrar(con)
        con.commit()
        _prontos.add(_chave_esquema(con, caminho))
    return con


def _chave_esquema(con, caminho):
    try:
        ino = os.stat(caminho).st_ino
    except OSError:
        ino = None
    return (os.path.abspath(caminho), ino, con.execute("PRAGMA schema_version").fetchone()[0])


_prontos = set()


class _Conexao(sqlite3.Connection):
    """`with conectar() as con:` grava e FECHA a conexão (o sqlite3 só grava; as abertas se acumulavam até "Too many open files")."""
    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self.close()


def _ddl(nome):
    m = re.search(r"CREATE TABLE IF NOT EXISTS %s \(.*?\);\n" % nome, SCHEMA, re.S)
    return m.group(0).replace("IF NOT EXISTS ", "")


def _reconstruir(con, nome):
    """Recria a tabela com o DDL atual preservando as linhas (para ampliar CHECKs)."""
    cols = [r[1] for r in con.execute("PRAGMA table_info(%s)" % nome)]
    con.execute("ALTER TABLE %s RENAME TO %s_velha" % (nome, nome))
    con.execute(_ddl(nome))
    con.execute("INSERT INTO %s(%s) SELECT %s FROM %s_velha" % (nome, ",".join(cols), ",".join(cols), nome))
    con.execute("DROP TABLE %s_velha" % nome)
    con.commit()


def _migrar(con):
    colf = [r[1] for r in con.execute("PRAGMA table_info(fila_codex)")]
    for nome, tipo in (("resultado_arquivo", "TEXT DEFAULT ''"), ("avisar", "TEXT DEFAULT ''"),
                       ("sandbox", "TEXT DEFAULT 'workspace-write'"), ("dirs_extra", "TEXT DEFAULT '[]'"), ("lancador_pid", "INTEGER"),
                       ("pid_morto_desde", "REAL"), ("espera_limpa_em", "REAL"),
                       ("head_inicial", "TEXT DEFAULT ''"), ("retrato_extra", "TEXT DEFAULT ''"),
                       ("branch", "TEXT DEFAULT ''"), ("pr", "INTEGER"), ("pr_novo", "INTEGER DEFAULT 0"),
                       ("descartar_local", "INTEGER DEFAULT 0"), ("ajuste_ocioso", "INTEGER DEFAULT 0")):
        if nome not in colf:
            con.execute("ALTER TABLE fila_codex ADD COLUMN %s %s" % (nome, tipo))
    coll = [r[1] for r in con.execute("PRAGMA table_info(lancamentos)")]
    for nome, tipo in (("sandbox", "TEXT DEFAULT ''"), ("head_inicial", "TEXT DEFAULT ''"),
                       ("retrato_extra", "TEXT DEFAULT ''"), ("branch", "TEXT DEFAULT ''"),
                       ("pr", "INTEGER"), ("pr_novo", "INTEGER DEFAULT 0"),
                       ("falhas_orfao", "INTEGER NOT NULL DEFAULT 0"), ("commit_final", "TEXT DEFAULT ''")):
        if nome not in coll:
            con.execute("ALTER TABLE lancamentos ADD COLUMN %s %s" % (nome, tipo))
    cols = [r[1] for r in con.execute("PRAGMA table_info(cotas)")]
    for nome, tipo in (("janela_h", "REAL"), ("confirmado_em", "REAL")):
        if nome not in cols:
            con.execute("ALTER TABLE cotas ADD COLUMN %s %s" % (nome, tipo))
    colt = [r[1] for r in con.execute("PRAGMA table_info(tarefas)")]
    for nome, tipo in (("ref", "TEXT DEFAULT ''"), ("sessao_mae", "TEXT DEFAULT ''"), ("auto", "INTEGER NOT NULL DEFAULT 0"),
                       ("custo_brl", "REAL"), ("tokens_cache", "INTEGER NOT NULL DEFAULT 0"),
                       ("passos", "INTEGER NOT NULL DEFAULT 0"), ("passos_explorar", "INTEGER NOT NULL DEFAULT 0"),
                       ("passos_agir", "INTEGER NOT NULL DEFAULT 0"),
                       ("espera", "TEXT DEFAULT ''"), ("substituida_por", "INTEGER"), ("despacho", "TEXT DEFAULT ''")):
        if nome not in colt:
            con.execute("ALTER TABLE tarefas ADD COLUMN %s %s" % (nome, tipo))
    colm = [r[1] for r in con.execute("PRAGMA table_info(melhorias)")]
    sem_projeto = "projeto" not in colm
    sql_m = con.execute("SELECT sql FROM sqlite_master WHERE name='melhorias'").fetchone()
    if sql_m and ("aplicada" not in sql_m[0] or "desinstalada" not in sql_m[0]):
        _reconstruir(con, "melhorias")
    colm = [r[1] for r in con.execute("PRAGMA table_info(melhorias)")]
    for nome, tipo in (("metrica", "TEXT DEFAULT ''"), ("linha_base", "REAL"), ("linha_base_em", "REAL"), ("meta", "REAL"),
                       ("efeito", "TEXT DEFAULT ''"), ("efeito_valor", "REAL"), ("efeito_em", "REAL"), ("aplicado_em", "REAL"),
                       ("evidencia_aplicacao", "TEXT DEFAULT ''"), ("efeito_nota", "TEXT DEFAULT ''"), ("projeto", "TEXT DEFAULT ''"),
                       ("aprovada_por", "TEXT DEFAULT ''"), ("instalado", "TEXT DEFAULT ''"),
                       ("decisao_dono", "TEXT DEFAULT ''"), ("desinstalar_tarefa_id", "INTEGER"), ("falha_desde", "REAL")):
        if nome not in colm:
            con.execute("ALTER TABLE melhorias ADD COLUMN %s %s" % (nome, tipo))
    if sem_projeto:
        from . import melhorias
        for m in con.execute("SELECT id, chave, evidencia FROM melhorias WHERE estado IN ('sugerida','aprovada','aplicada')").fetchall():
            con.execute("UPDATE melhorias SET projeto=? WHERE id=?", (melhorias.projeto_da_melhoria(m["chave"], m["evidencia"], con), m["id"]))
    for m in con.execute("SELECT id,evidencia_aplicacao FROM melhorias WHERE estado IN ('aplicada','feita') AND COALESCE(instalado,'')='' ").fetchall():
        evidencia = m["evidencia_aplicacao"] or ""
        eventos = "\n".join(r[0] for r in con.execute("SELECT texto FROM eventos WHERE tipo='melhoria-aplicada' AND texto LIKE ?", ("melhoria #%d %%" % m["id"],)))
        artefato = re.search(r"artefato:\s*([^;]+)", evidencia) or re.search(r"melhoria #%d [^:]+:\s*([^;]+)" % m["id"], eventos)
        commits = re.findall(r"\b[0-9a-f]{7,40}\b", evidencia + " " + eventos)
        con.execute("UPDATE melhorias SET instalado=? WHERE id=?", (json.dumps({"arquivos": [artefato.group(1).strip()] if artefato else [],
            "commits": commits, "vigias": [], "agendamentos": [], "config": [], "processos": [],
            "rastro": "parcial" if artefato or commits else "desconhecido"}, ensure_ascii=False), m["id"]))
    """Bancos antigos: amplia o CHECK de estado (reconstrói a tabela) e acrescenta colunas novas."""
    sql = con.execute("SELECT sql FROM sqlite_master WHERE name='tarefas'").fetchone()[0]
    if "aguardando" not in sql:
        antigas = [r[1] for r in con.execute("PRAGMA table_info(tarefas)")]
        con.executescript(SCHEMA.split("CREATE TABLE IF NOT EXISTS tarefas (")[1].split("CREATE TABLE")[0].join(
            ["ALTER TABLE tarefas RENAME TO tarefas_velha;\nCREATE TABLE tarefas (", ""]))
        con.execute("INSERT INTO tarefas(%s) SELECT %s FROM tarefas_velha" % (",".join(antigas), ",".join(antigas)))
        con.execute("DROP TABLE tarefas_velha")
        con.commit()
    sql = con.execute("SELECT sql FROM sqlite_master WHERE name='tarefas'").fetchone()[0]
    if "cancelada" not in sql:
        _reconstruir(con, "tarefas")
    con.execute("CREATE INDEX IF NOT EXISTS ix_tarefas_ref ON tarefas(ref)")
    if "historico" not in [r[1] for r in con.execute("PRAGMA table_info(pr_retornos)")]:
        con.execute("ALTER TABLE pr_retornos ADD COLUMN historico INTEGER NOT NULL DEFAULT 0")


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
def tarefa_nova(titulo, nivel=2, projeto="", executor="", brief="", tipo="", quando_sobrar=False):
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
            "INSERT INTO tarefas(projeto,titulo,nivel,executor,brief,criado,atualizado,tipo,quando_sobrar) VALUES (?,?,?,?,?,?,?,?,?)",
            (projeto, titulo.strip(), nivel, executor, brief, t, t, tipo or _tipo(titulo), 1 if quando_sobrar else 0))
        evento(con, "tarefa", "nova #%d %s" % (cur.lastrowid, titulo.strip()))
        tid = cur.lastrowid
        try:
            from . import cerebro
            rec = cerebro.recomendar(titulo + " " + brief)
            con.execute("INSERT INTO decisoes_nivel(tarefa_id,criado,tipo,nivel_sugerido,nivel_usado,confianca,sinais,conflitos) VALUES (?,?,?,?,?,?,?,?)",
                        (tid, t, tipo or _tipo(titulo), rec["nivel"], nivel, rec["confianca"],
                         json.dumps(rec["sinais"], ensure_ascii=False), json.dumps(rec["conflitos"], ensure_ascii=False)))
        except Exception:
            pass  # a sugestão é observacional; falha não pode cancelar a tarefa
    m = re.match(r"(?i)^ajuste\b.*?(?:\bPR\s*#|\bdo\s*#)(\d+)\b", titulo.strip())
    if m:
        pr_voltou(int(m.group(1)), "tarefa de ajuste: " + titulo.strip(), "ajuste")
    return tid


def _original_pr(con, pr):
    # "#N" solto só no título; em brief/resultado exige "PR #N" ou "pull/N" (evita casar "tarefa #N", "Melhoria #N").
    n = re.escape(str(pr))
    forte = re.compile(r"(?i)(?:\bPR\s*#\s*|/pull/)" + n + r"\b")
    solto = re.compile(r"(?i)(?<![\w#])#" + n + r"\b")
    for r in con.execute("SELECT * FROM tarefas ORDER BY criado, id"):
        if re.match(r"(?i)^(ajuste|melhoria)\b", r["titulo"]):
            continue
        if solto.search(r["titulo"] or "") or any(forte.search(r[c] or "") for c in ("brief", "resultado", "ref")):
            return r
    return None


def _originais_prs(con, prs):
    """Primeira tarefa de cada PR, numa só passagem pela tabela (mesma regra de _original_pr)."""
    pendentes = {str(int(pr)) for pr in prs if pr is not None}
    encontrados = {}
    solto = re.compile(r"(?i)(?<![\w#])#(\d+)\b")
    forte = re.compile(r"(?i)(?:\bPR\s*#\s*|/pull/)(\d+)\b")
    for t in con.execute("SELECT * FROM tarefas ORDER BY criado,id"):
        if not pendentes:
            break
        if re.match(r"(?i)^(ajuste|melhoria)\b", t["titulo"]):
            continue
        candidatos = {m.group(1) for m in solto.finditer(t["titulo"] or "")}
        for campo in ("brief", "resultado", "ref"):
            candidatos.update(m.group(1) for m in forte.finditer(t[campo] or ""))
        for pr in candidatos & pendentes:
            encontrados[int(pr)] = t
            pendentes.remove(pr)
    return encontrados


def pr_voltou(pr, motivo, origem, quando=None, historico=False):
    pr = int(pr)
    if pr <= 0 or origem not in ("bloquear", "ajuste") or not motivo.strip():
        raise ValueError("PR, origem ou motivo inválido")
    instante = parse_instante(quando) if quando is not None else agora()
    dia = datetime.fromtimestamp(instante).date().isoformat()
    with conectar() as con:
        original = _original_pr(con, pr)
        cur = con.execute("INSERT OR IGNORE INTO pr_retornos(pr,origem,motivo,dia,tarefa_id,quando,historico) VALUES (?,?,?,?,?,?,?)",
                          (pr, origem, motivo.strip(), dia, original["id"] if original else None, instante, int(historico)))
        if not cur.rowcount:
            return original["id"] if original else None
        if original:
            if historico:
                con.execute("UPDATE tarefas SET voltas=voltas+1, entrega=CASE WHEN entrega IN ('primeira','') THEN 'voltou' ELSE entrega END WHERE id=?", (original["id"],))
            else:
                con.execute("UPDATE tarefas SET voltas=voltas+1, entrega=CASE WHEN entrega IN ('primeira','') THEN 'voltou' ELSE entrega END, atualizado=? WHERE id=?", (agora(), original["id"]))
            evento(con, "tarefa", "#%d voltou da revisão (PR #%d, %s): %s" % (original["id"], pr, origem, motivo.strip()))
            return original["id"]
        evento(con, "tarefa", "PR #%d voltou sem tarefa ligada: %s" % (pr, motivo.strip()))
    return None


def pr_orfaos():
    with conectar() as con:
        return con.execute("SELECT COUNT(DISTINCT pr) FROM pr_retornos WHERE tarefa_id IS NULL").fetchone()[0]


def retrabalho(dias=7):
    desde = agora() - dias * 86400
    with conectar() as con:
        tarefas = _linhas(con.execute("SELECT id, modelo, executor, tipo, voltas FROM tarefas WHERE (criado>=? OR id IN "
                                    "(SELECT tarefa_id FROM pr_retornos WHERE quando>=?)) AND titulo NOT LIKE 'Ajuste%'", (desde, desde)))
        motivos = _linhas(con.execute("SELECT tarefa_id, motivo FROM pr_retornos WHERE quando>=? AND tarefa_id IS NOT NULL", (desde,)))
    from collections import Counter
    por_tarefa = {}
    for m in motivos:
        por_tarefa.setdefault(m["tarefa_id"], []).append(m["motivo"])
    saida = {}
    for campo in ("modelo", "tipo"):
        grupos = {}
        for t in tarefas:
            chave = (t["modelo"] or t["executor"] or "?") if campo == "modelo" else (t["tipo"] or "—")
            g = grupos.setdefault(chave, {"total": 0, "voltaram": 0, "motivos": Counter()})
            g["total"] += 1
            g["voltaram"] += bool(t["voltas"])
            g["motivos"].update(por_tarefa.get(t["id"], []))
        saida[campo] = [{"nome": nome, "total": g["total"], "voltaram": g["voltaram"],
                         "percentual": round(100 * g["voltaram"] / g["total"], 1),
                         "motivos": [{"texto": k[:120], "quantidade": v} for k, v in g["motivos"].most_common(5)]}
                        for nome, g in sorted(grupos.items())]
    saida["orfaos"] = pr_orfaos()
    return saida


def _mudar(tid, estado, agente=None, resultado=None, motivo=None, *, conexao=None):
    t = agora()
    with (conectar() if conexao is None else nullcontext(conexao)) as con:
        r = con.execute("SELECT * FROM tarefas WHERE id=?", (tid,)).fetchone()
        if not r:
            raise KeyError("tarefa %s não existe" % tid)
        if estado == "pega" and r["estado"] in ("pega", "feita") and r["agente"] and agente != r["agente"]:
            raise ValueError("tarefa %s já está %s com %s" % (tid, r["estado"], r["agente"]))
        campos = {"estado": estado, "atualizado": t}
        if estado == "pega" and not r["iniciado"]:
            campos["iniciado"] = t
        if estado in ("feita", "aguardando", "bloqueada"):
            campos["concluido"] = t
        if estado != "bloqueada":
            campos["espera"] = ""
        if agente:
            campos["agente"] = agente
        if resultado is not None:
            campos["resultado"] = resultado
        if motivo is not None:
            campos["resultado"] = "BLOQUEADA: " + motivo
        sql = "UPDATE tarefas SET " + ",".join("%s=?" % k for k in campos) + " WHERE id=?"
        con.execute(sql, list(campos.values()) + [tid])
        if estado in ("feita", "aguardando", "bloqueada", "cancelada"):
            con.execute("DELETE FROM fila_codex WHERE tarefa_id=?", (tid,))
        evento(con, "tarefa", "#%d → %s%s" % (tid, estado, " (%s)" % agente if agente else ""))


def _tipo(titulo):
    from . import cerebro
    return cerebro.tipo_de(titulo)


def tarefa_pegar(tid, agente, forcar=False):
    if not agente:
        raise ValueError("diga quem pegou (--agente)")
    if not forcar:
        from . import orcamento
        motivo = orcamento.em_espera(tarefa(tid))
        if motivo:
            raise ValueError("tarefa %s em espera: %s (use --forcar se for urgente)" % (tid, motivo))
    _mudar(int(tid), "pega", agente=agente)


def tarefa_feita(tid, resultado="", agente=None, tokens_in=0, tokens_out=0, modelo=None):
    """Nível 1–2 vai para 'aguardando' revisão; só `tarefa_revisada` a deixa 'feita'. Níveis 0 e 3 fecham direto."""
    t = tarefa(tid)
    estado = "aguardando" if t["nivel"] in (1, 2) else "feita"
    _mudar(int(tid), estado, agente=agente, resultado=resultado)
    with conectar() as con:
        con.execute("UPDATE tarefas SET tokens_in=tokens_in+?, tokens_out=tokens_out+?, modelo=COALESCE(?,modelo) WHERE id=?",
                    (int(tokens_in or 0), int(tokens_out or 0), modelo, int(tid)))
        if estado == "feita":
            con.execute("UPDATE tarefas SET entrega=? WHERE id=?", (_entrega(tarefa(tid)), int(tid)))
    return estado


def _entrega(t):
    return "quebrou" if t["gate_falhou"] else "voltou" if t["voltas"] else "primeira"


def tarefa_revisada(tid, por="orquestrador", forcar=False):
    t = tarefa(tid)
    if t["estado"] != "aguardando":
        raise ValueError("tarefa %s não está aguardando revisão (estado: %s)" % (tid, t["estado"]))
    with conectar() as con:
        pendente = con.execute("SELECT 1 FROM lancamentos WHERE tarefa_id=? AND finalizado_em IS NULL", (tid,)).fetchone()
        if pendente and not forcar:
            raise ValueError("#%s ainda finalizando: prova/commit do Orquestra não rodou; espere `orq esperar --feita %s`" % (tid, tid))
        con.execute("UPDATE tarefas SET estado='feita', entrega=?, atualizado=? WHERE id=?", (_entrega(t), agora(), int(tid)))
        evento(con, "tarefa", "#%s revisada por %s → feita (%s)" % (tid, por, _entrega(t)))


def tarefa_voltou(tid, motivo):
    """Revisão devolve a tarefa ao executor."""
    t = tarefa(tid)
    if t["estado"] not in ("aguardando", "feita"):
        raise ValueError("só volta tarefa aguardando revisão ou feita")
    with conectar() as con:
        con.execute("UPDATE tarefas SET estado='pega', voltas=voltas+1, resultado=?, concluido=NULL, atualizado=? WHERE id=?",
                    ("VOLTOU DA REVISÃO: " + motivo, agora(), int(tid)))
        evento(con, "tarefa", "#%s voltou da revisão: %s" % (tid, motivo))


def tarefa_gate(tid, falhou=True):
    with conectar() as con:
        con.execute("UPDATE tarefas SET gate_falhou=gate_falhou+? , atualizado=? WHERE id=?", (1 if falhou else 0, agora(), int(tid)))
        evento(con, "gate", "#%s gate %s" % (tid, "FALHOU" if falhou else "passou"))


_custos_placar = {"quando": 0, "mapa": {}}


def atualizar_custos_placar():
    """Custo por tarefa aceita (custo_total, ~10 s): o servidor chama em fundo; o placar só lê o cache."""
    from . import custo_total
    try:
        mapa = {t["id"]: t["equivalente_api_brl"] for t in custo_total.relatorio("mes", "tarefa")["itens"]}
    except (OSError, ValueError):
        return
    _custos_placar.update(quando=time.time(), mapa=mapa)


def placar(agrupar=("nivel", "modelo", "executor", "tipo"), custo_ao_vivo=False):
    """Entrega por executor, defeitos de PRs com janela de sete dias fechada e custo médio aceito.

    defeito_7d = revert, bug ou hotfix explícito. Hotfix 'provavel' (arquivo em comum) fica à parte em
    hotfix_provavel_7d e fora da nota: na conferência de 14/12, 4 de 5 eram falsos (issue #3)."""
    cols = ",".join("t." + c for c in agrupar)
    with conectar() as con:
        rs = _linhas(con.execute(
            "SELECT %s, COUNT(*) total, SUM(entrega='primeira' AND voltas=0) primeira, SUM(voltas>0) voltou, SUM(entrega='quebrou') quebrou, "
            "SUM(COALESCE(p.em_observacao,0)) em_observacao, "
            "SUM(COALESCE(p.janela_fechada,0)) janela_fechada, "
            "SUM(COALESCE(p.defeito,0)) defeito_7d, SUM(COALESCE(p.provavel,0)) hotfix_provavel_7d, "
            "SUM(CASE WHEN p.tarefa_id IS NULL OR p.em_observacao=0 THEN 1 ELSE 0 END) total_nota, "
            "SUM(CASE WHEN p.tarefa_id IS NULL OR p.em_observacao=0 THEN entrega='primeira' AND voltas=0 ELSE 0 END) primeira_nota "
            "FROM tarefas t LEFT JOIN (SELECT tarefa_id, SUM(janela_fechada=0) em_observacao, "
            "SUM(janela_fechada) janela_fechada, "
            "SUM(CASE WHEN janela_fechada=1 THEN CASE WHEN revert OR bug OR hotfix_forca='explicito' THEN 1.0 "
            "ELSE 0 END ELSE 0 END) defeito, "
            "SUM(janela_fechada=1 AND hotfix_forca='provavel' AND NOT revert AND NOT bug) provavel "
            "FROM pos_merge WHERE tarefa_id IS NOT NULL GROUP BY tarefa_id) p ON p.tarefa_id=t.id "
            "WHERE t.estado='feita' AND (t.entrega<>'' OR t.voltas>0) GROUP BY %s ORDER BY total DESC" % (cols, cols)))
    repos = {p.get("nome") for p in config.projetos() if p.get("repo")}
    padrao = config.projeto().get("nome")
    if custo_ao_vivo:
        atualizar_custos_placar()
    custos = _custos_placar["mapa"]
    with conectar() as con:
        tarefas = _linhas(con.execute("SELECT id,projeto,nivel,modelo,tipo,executor FROM tarefas WHERE estado='feita'"))
    for r in rs:
        r["taxa_primeira"] = round((r["primeira"] or 0) / r["total"], 2) if r["total"] else None
        relacionados = [t for t in tarefas if all(t[k] == r[k] for k in agrupar)]
        valores = [custos[t["id"]] for t in relacionados if t["id"] in custos]
        r["custo_medio_brl"] = round(sum(valores) / len(valores), 2) if valores else None
        if not any((t["projeto"] or padrao) in repos for t in relacionados):
            r["defeito_7d"] = r["hotfix_provavel_7d"] = None
    return rs


def placar_executores(desde=None):
    """Tarefas automáticas dos executores (subagentes e Codex) por modelo: quantas, quantas fecharam, tokens e custo equivalente."""
    q = ("SELECT modelo, executor, COUNT(*) total, SUM(estado='feita') feitas, SUM(estado='bloqueada') bloqueadas, SUM(estado='pega') rodando, "
         "SUM(tokens_in+tokens_out+tokens_cache) tokens, ROUND(SUM(COALESCE(custo_brl,0)),2) brl FROM tarefas WHERE auto=1")
    a = []
    if desde:
        q += " AND iniciado>=?"
        a.append(desde)
    with conectar() as con:
        return _linhas(con.execute(q + " GROUP BY modelo, executor ORDER BY brl DESC", a))


def cota_consumo(agente, ini, fim):
    """Pontos de cota consumidos entre dois instantes (leituras gravadas)."""
    with conectar() as con:
        def em(t):
            r = con.execute("SELECT usado_pct FROM cotas WHERE agente=? AND lido_em<=? ORDER BY id DESC LIMIT 1", (agente, t)).fetchone()
            if not r:
                r = con.execute("SELECT usado_pct FROM cotas WHERE agente=? ORDER BY id LIMIT 1", (agente,)).fetchone()
            return r[0] if r else None
        a, b = em(ini), em(fim)
    return round(max(0.0, b - a), 1) if a is not None and b is not None else None


ESPERA_DATA_HORA = 9      # "data:D" vence em D às 9h locais


def _espera_data_ts(v):
    """'AAAA-MM-DD' (às ESPERA_DATA_HORA h) ou 'AAAA-MM-DDTHH:MM' -> timestamp local; ValueError se inválida."""
    if "T" in v:
        return datetime.strptime(v, "%Y-%m-%dT%H:%M").timestamp()
    return datetime.strptime(v, "%Y-%m-%d").replace(hour=ESPERA_DATA_HORA).timestamp()


def _espera_valida(espera):
    """'' (indefinida), 'dono', 'data:AAAA-MM-DD[THH:MM]' ou 'tarefa:M'."""
    espera = (espera or "").strip()
    if espera in ("", "dono"):
        return espera
    tipo, _, v = espera.partition(":")
    if tipo == "data":
        try:
            ts = _espera_data_ts(v)
        except ValueError:
            raise ValueError("--espera data:AAAA-MM-DD ou data:AAAA-MM-DDTHH:MM inválida: %r" % espera)
        if ts <= agora():
            raise ValueError("data já passou: use dono ou uma data futura (%r)" % espera)
    elif tipo == "tarefa":
        if not v.isdigit():
            raise ValueError("--espera tarefa:M precisa de um número: %r" % espera)
        tarefa(int(v))
        espera = "tarefa:%d" % int(v)
    else:
        raise ValueError("--espera deve ser dono, data:AAAA-MM-DD[THH:MM] ou tarefa:M")
    return espera


def tarefa_bloqueada(tid, motivo, agente=None, espera=""):
    espera = _espera_valida(espera)
    _mudar(int(tid), "bloqueada", agente=agente, motivo=motivo)
    with conectar() as con:
        con.execute("UPDATE tarefas SET espera=? WHERE id=?", (espera, int(tid)))


def tarefa_cancelar(ids, motivo):
    if not motivo.strip():
        raise ValueError("motivo obrigatório")
    pids = []
    with conectar() as con:
        con.execute("BEGIN IMMEDIATE")
        for tid in ids:
            r = con.execute("SELECT estado, pid FROM tarefas WHERE id=?", (int(tid),)).fetchone()
            if not r or r["estado"] not in ("nova", "bloqueada", "pega"):
                raise ValueError("tarefa %s não pode ser cancelada (estado: %s)" % (tid, r["estado"] if r else "inexistente"))
            if r["estado"] == "pega" and r["pid"]:
                pids.append(r["pid"])
        for tid in ids:
            con.execute("UPDATE tarefas SET estado='cancelada', resultado=?, atualizado=? WHERE id=?", (motivo, agora(), int(tid)))
            con.execute("DELETE FROM fila_codex WHERE tarefa_id=?", (int(tid),))
            evento(con, "tarefa", "#%d cancelada: %s" % (tid, motivo))
    for pid in pids:
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def tarefa_substituir(antiga, nova):
    """Fecha a tarefa antiga; só a substituta acompanha a pendência."""
    with conectar() as con:
        con.execute("BEGIN IMMEDIATE")
        t = con.execute("SELECT estado FROM tarefas WHERE id=?", (antiga,)).fetchone()
        if not t or t["estado"] not in ("nova", "bloqueada"):
            raise ValueError("--substitui: tarefa %s não está nova nem bloqueada" % antiga)
        con.execute("UPDATE tarefas SET estado='cancelada', substituida_por=?, etapa=?, resultado=?, "
                    "espera='', atualizado=?, concluido=? WHERE id=?",
                    (int(nova), "segue #%d" % int(nova), "[substituída por #%d]" % int(nova), agora(), agora(), int(antiga)))
        evento(con, "tarefa", "#%d substituída por #%d" % (int(antiga), int(nova)))


def varrer_bloqueadas(agora_=None):
    """Devolve a 'nova' a bloqueada cuja espera acabou; nunca fecha nem cancela sozinha uma bloqueada comum.
    Retorna a lista de ids mexidos."""
    agora_ = agora_ or agora()
    dia = lambda t: datetime.fromtimestamp(t).strftime("%d/%m/%Y")
    mexidas = []
    with conectar() as con:
        for r in con.execute("SELECT id,substituida_por FROM tarefas WHERE estado IN ('nova','bloqueada') AND substituida_por IS NOT NULL"):
            con.execute("UPDATE tarefas SET estado='cancelada', resultado=?, espera='', atualizado=?, concluido=? WHERE id=?",
                        ("[substituída por #%d]" % r["substituida_por"], agora_, agora_, r["id"]))
            mexidas.append(r["id"])
        for r in _linhas(con.execute("SELECT * FROM tarefas WHERE estado='bloqueada' AND espera<>'' AND espera<>'dono' AND substituida_por IS NULL")):
            novo = None
            if r["espera"].startswith("data:"):
                if _espera_data_ts(r["espera"][5:]) <= agora_:
                    novo = ("nova", "[data chegou] " + r["resultado"])
            elif r["espera"].startswith("tarefa:"):
                m = con.execute("SELECT estado, atualizado FROM tarefas WHERE id=?", (int(r["espera"][7:]),)).fetchone()
                if m and m["estado"] in ("feita", "cancelada"):
                    novo = ("nova", "[%s terminou em %s] %s" % (r["espera"][7:], dia(m["atualizado"]), r["resultado"]))
            if novo:
                con.execute("UPDATE tarefas SET estado=?, resultado=?, espera='', substituida_por=NULL, atualizado=?, concluido=? WHERE id=?",
                            (novo[0], novo[1], agora_, agora_ if novo[0] == "feita" else None, r["id"]))
                evento(con, "tarefa", "#%d → %s: %s" % (r["id"], novo[0], novo[1][:100]))
                mexidas.append(r["id"])
    return mexidas


PARADA_BLOQ_S, PARADA_NOVA_S, PARADA_MAX, PARADA_PEGA_S = 3 * 86400, 7 * 86400, 15, 6 * 3600


def paradas(agora_=None):
    """Só lista (não muda estado), por projeto: bloqueadas que só o dono destrava, bloqueadas indefinidas > 3 dias sem mexer e
    novas sem agente > 7 dias e "pega" sem pid e sem mexer há > 6 h (executor morreu). {projeto: {"itens": [até 15], "mais": N}}."""
    agora_ = agora_ or agora()
    saida = {}
    with conectar() as con:
        for r in _linhas(con.execute("SELECT * FROM tarefas WHERE (estado IN ('bloqueada','nova') AND (agente='' OR agente IS NULL OR estado='bloqueada')) "
                                     "OR (estado='pega' AND (pid IS NULL OR pid=0))")):
            if r["estado"] == "pega":
                tipo = "pega_sem_processo" if agora_ - r["atualizado"] > PARADA_PEGA_S else None
                idade, motivo = agora_ - r["atualizado"], "pega por %s, sem processo vivo" % (r["agente"] or "?")
            elif r["estado"] == "bloqueada":
                tipo = "dono" if r["espera"] == "dono" else "indefinida" if not r["espera"] and not r["substituida_por"] and agora_ - r["atualizado"] > PARADA_BLOQ_S else None
                idade, motivo = agora_ - r["atualizado"], (r["resultado"] or "").splitlines()[0] if r["resultado"] else ""
            else:
                tipo = "nova_sem_agente" if agora_ - r["criado"] > PARADA_NOVA_S else None
                idade, motivo = agora_ - r["criado"], ""
            if tipo:
                saida.setdefault(r["projeto"] or "(sem projeto)", []).append(
                    {"id": r["id"], "titulo": r["titulo"], "tipo": tipo, "idade_s": int(idade), "motivo": motivo[:200]})
    return {p: {"itens": sorted(v, key=lambda x: -x["idade_s"])[:PARADA_MAX], "mais": max(0, len(v) - PARADA_MAX)} for p, v in sorted(saida.items())}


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


def tarefas_em(estados):
    """Só as tarefas nos estados dados (filtrado no SQL: o laço ao vivo não precisa ler as ~6 mil tarefas antigas)."""
    estados = list(estados)
    with conectar() as con:
        return _linhas(con.execute("SELECT * FROM tarefas WHERE estado IN (%s) ORDER BY atualizado DESC" % ",".join("?" * len(estados)), estados))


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


def msgs_lidas():
    """Marca todas as mensagens como lidas (botão do painel). Devolve quantas eram não lidas."""
    with conectar() as con:
        return con.execute("UPDATE mensagens SET lida=1 WHERE lida=0").rowcount


# ---------- cotas
STALE_S = 1800   # leitura sem atualização há mais de 30 min = desatualizada


def janela_do_nome(agente):
    """Duração da janela em horas pelo nome (`claude-5h` → 5; semanal/codex → 168)."""
    m = re.search(r"(\d+)\s*h\b", agente)
    return float(m.group(1)) if m else 168.0


def cota_registrar(agente, usado, renova=None, fonte="manual", janela_h=None, quando=None):
    usado = float(usado)
    if not 0 <= usado <= 100:
        raise ValueError("usado deve estar entre 0 e 100")
    renova = parse_instante(renova)
    t = quando or agora()          # `quando`: hora real da leitura (ex.: a do rollout do Codex), não a da coleta
    janela_h = janela_h or janela_do_nome(agente)
    with conectar() as con:
        ult = con.execute("SELECT * FROM cotas WHERE agente=? ORDER BY id DESC LIMIT 1", (agente,)).fetchone()
        # valor e janela iguais: só confirma (histórico leve), não grava linha nova
        if ult and ult["usado_pct"] == usado and ult["renova_em"] == renova:
            con.execute("UPDATE cotas SET confirmado_em=?, fonte=?, janela_h=? WHERE id=?", (t, fonte, janela_h, ult["id"]))
            return
        con.execute("INSERT INTO cotas(agente,usado_pct,renova_em,fonte,lido_em,janela_h,confirmado_em) VALUES (?,?,?,?,?,?,?)",
                    (agente, usado, renova, fonte, t, janela_h, t))


def ultima_renovacao(agente):
    with conectar() as con:
        r = con.execute("SELECT renova_em FROM cotas WHERE agente=? ORDER BY id DESC LIMIT 1", (agente,)).fetchone()
    return r[0] if r else None


def _ritmo_atual(con, ag, u, t, janela_h):
    """Pontos consumidos por hora (curta) ou por dia (semanal) pelas leituras do ciclo atual; None sem base."""
    span_h = 1.0 if janela_h <= 24 else 24.0
    ciclo = "ABS(COALESCE(renova_em,0)-?)<120"
    ref = con.execute("SELECT usado_pct, lido_em FROM cotas WHERE agente=? AND %s AND lido_em<=? ORDER BY id DESC LIMIT 1" % ciclo,
                      (ag, u["renova_em"] or 0, t - span_h * 3600)).fetchone()
    if not ref:
        ref = con.execute("SELECT usado_pct, lido_em FROM cotas WHERE agente=? AND %s ORDER BY id LIMIT 1" % ciclo, (ag, u["renova_em"] or 0)).fetchone()
    fim_t = u["confirmado_em"] or u["lido_em"]
    elapsed = (fim_t - ref["lido_em"]) if ref else 0
    if not ref or elapsed < 600:
        return 0.0
    # semanal: amostra curta (logo após renovar) conta como 6 h, senão 1 pt em 30 min vira 48 pts/dia
    por_h = max(0.0, u["usado_pct"] - ref["usado_pct"]) / (elapsed / 3600.0 if janela_h <= 24 else max(elapsed / 3600.0, 6.0))
    return por_h if janela_h <= 24 else por_h * 24.0


LIMITE_LEITURA_S = {"curta": 3600, "semanal": 21600}   # leitura mais velha que isto ganha a etiqueta cinza "lido há …"


def _leituras_do_ciclo(con, ag, u):
    rows = con.execute("SELECT usado_pct, lido_em, confirmado_em, id FROM cotas WHERE agente=? AND ABS(COALESCE(renova_em,0)-?)<120 ORDER BY id",
                       (ag, u["renova_em"] or 0)).fetchall()
    out = [(r["lido_em"], r["usado_pct"]) for r in rows[:-1]]
    if rows:
        out.append((rows[-1]["confirmado_em"] or rows[-1]["lido_em"], rows[-1]["usado_pct"]))
    return out


def _idade_real_s():
    """Idade máxima (s) para uma leitura real do Claude valer como está (config executor.json: claude_idade_real_min, padrão 30)."""
    try:
        from . import custo
        return float(custo.carregar_config("executor.json", {}).get("claude_idade_real_min", 30)) * 60
    except Exception:
        return 1800.0


def cotas(agora_=None):
    """Última leitura de cada IA/janela: confirmado × estimado, disponível, renova, ritmo atual × permitido, previsão de estouro."""
    t = agora_ or agora()
    saida = []
    with conectar() as con:
        for (ag,) in con.execute("SELECT DISTINCT agente FROM cotas ORDER BY agente").fetchall():
            u = con.execute("SELECT * FROM cotas WHERE agente=? ORDER BY id DESC LIMIT 1", (ag,)).fetchone()
            d = dict(u)
            jh = d.get("janela_h") or janela_do_nome(ag)
            d["janela_h"] = jh
            curta = jh <= 24
            d["confirmado"] = d["confirmado_em"] or d["lido_em"]
            d["confirmado_pct"] = d["usado_pct"]
            d["bloqueado"] = str(d.get("fonte") or "").endswith(":bloqueado")      # Codex ao vivo: ordinaryUsageAllowed=false ou limite atingido
            d["origem"], d["resetou"], d["fator"] = "confirmado", False, None
            ritmo_est = None
            est = None
            real_fresco = ag.startswith("claude-") and (t - d["confirmado"]) <= _idade_real_s()
            if real_fresco:                              # leitura real recente: usada como está, sem estimativa por cima
                d["origem"] = "real"
            elif ag.startswith("claude-"):               # leitura real velha: estimativa calibrada pelos transcripts
                try:
                    from . import estimativa
                    est = estimativa.estimar(ag, _leituras_do_ciclo(con, ag, u), d["renova_em"], jh, t)
                except Exception:
                    est = None
            if est:
                d.update(usado_pct=est["estimado_pct"], renova_em=est["renova_efetiva"], origem=est["origem"], resetou=est["resetou"], fator=est["fator"])
                ritmo_est = est["ritmo"]
            elif d["renova_em"] and d["renova_em"] <= t:   # sem estimativa (ex.: Codex): a janela renovou, zera sozinha
                per = jh * 3600.0
                d["renova_em"] += (int((t - d["renova_em"]) // per) + 1) * per
                d.update(usado_pct=0.0, origem="zerou na renovação", resetou=True)
            ini_dia = datetime.fromtimestamp(t).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            base = con.execute("SELECT usado_pct FROM cotas WHERE agente=? AND lido_em<? ORDER BY id DESC LIMIT 1", (ag, ini_dia)).fetchone()
            if not base:
                base = con.execute("SELECT usado_pct FROM cotas WHERE agente=? AND lido_em>=? ORDER BY id LIMIT 1", (ag, ini_dia)).fetchone()
            d["consumo_hoje"] = max(0.0, d["usado_pct"] - base["usado_pct"]) if base else 0.0
            d.update(ritmo(d["usado_pct"], d["renova_em"], t))
            d["restante"] = round(100 - d["usado_pct"], 1)
            d["disponivel_pct"] = d["restante"]
            horas = (d["renova_em"] - t) / 3600.0 if d["renova_em"] and d["renova_em"] > t else None
            d["horas_ate_renovar"] = round(horas, 2) if horas is not None else None
            d["ritmo_unidade"] = "pts/h" if curta else "pts/dia"
            if ritmo_est is not None:
                at = ritmo_est
            elif d["resetou"]:
                at = 0.0
            else:
                at = _ritmo_atual(con, ag, d, t, jh)
                if ag == "codex" and not curta:
                    ext = _ritmo_externo()
                    at = ext if ext is not None else at
            d["ritmo_atual"] = round(at, 1)
            if horas:
                d["ritmo_permitido"] = round(d["restante"] / (horas if curta else horas / 24.0), 1)
                if curta:
                    d["previsao_fim_pct"] = round(d["usado_pct"] + at * horas)
                else:
                    dias_restantes = horas / 24.0
                    dias_decorridos = max(jh / 24.0 - dias_restantes, 0.0)
                    # piso de 1 dia: logo após renovar, 1% em 30 min virava ~50 pts/dia e previsão > 300% (14/12)
                    if dias_decorridos < 2.0:
                        # início do ciclo (< 2 dias): 1 dia de pico (ex.: urgente #867, 15/12) não projeta a semana; média em 2 dias
                        taxa = max(d["usado_pct"] / 2.0, at * min(1.0, 2.0 / dias_restantes))
                    else:
                        taxa = max(d["usado_pct"] / dias_decorridos, at * min(1.0, 2.0 / dias_restantes))
                    d["previsao_fim_pct"] = round(d["usado_pct"] + taxa * dias_restantes)
            else:
                d["ritmo_permitido"] = d["previsao_fim_pct"] = None
            d["estoura"] = bool(d["previsao_fim_pct"] is not None and d["previsao_fim_pct"] > 100 and d["restante"] < 50)
            d["acima_ritmo"] = d["estoura"]          # o alerta só dispara pela previsão contra a janela
            d["idade_leitura_s"] = int(t - d["confirmado"])
            # leitura velha é só uma etiqueta cinza; o que é estimado nunca fica "desatualizado"
            d["leitura_velha"] = d["idade_leitura_s"] > LIMITE_LEITURA_S["curta" if curta else "semanal"]
            d["desatualizada"] = bool(d["leitura_velha"] and d["origem"] == "confirmado")
            d["parado_sem_consumo"] = bool(ag == "codex" and d["idade_leitura_s"] > 1800)
            d["texto_ritmo"] = "ritmo %s %s (permitido %s), previsão %s%% ao renovar" % (
                d["ritmo_atual"], d["ritmo_unidade"], d["ritmo_permitido"], d["previsao_fim_pct"])
            if d["previsao_fim_pct"] is not None and d["previsao_fim_pct"] > 100 and not d["estoura"]:
                d["texto_ritmo"] += " — ritmo alto, de olho"
            saida.append(d)
    return saida


def _ritmo_externo():
    try:
        from . import custos
        return custos.ritmo_codex_raw()
    except Exception:
        return None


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


def limpar_pulsos(dias=7):
    """Só os últimos 15 min de pulso são lidos (pulsos_recentes); o resto só engordava o banco (70 mil linhas em 01/12). Devolve quantas apagou."""
    with conectar() as con:
        return con.execute("DELETE FROM pulsos WHERE quando<?", (agora() - dias * 86400,)).rowcount


def pulsos_recentes(janela=900):
    with conectar() as con:
        return _linhas(con.execute(
            "SELECT agente, MAX(quando) quando, nota FROM pulsos WHERE quando>? GROUP BY agente",
            (agora() - janela,)))


def eventos(limite=50):
    with conectar() as con:
        return _linhas(con.execute("SELECT * FROM eventos ORDER BY id DESC LIMIT ?", (limite,)))


# ---------- ao vivo: etapa, pausa, vínculo com processo, duração média
def tarefa_etapa(tid, texto):
    with conectar() as con:
        if not con.execute("SELECT 1 FROM tarefas WHERE id=?", (int(tid),)).fetchone():
            raise KeyError("tarefa %s não existe" % tid)
        con.execute("UPDATE tarefas SET etapa=?, atualizado=? WHERE id=?", (texto, agora(), int(tid)))


def tarefa_pausar(tid, motivo):
    if not motivo.strip():
        raise ValueError("diga o motivo da pausa")
    with conectar() as con:
        if not con.execute("SELECT 1 FROM tarefas WHERE id=?", (int(tid),)).fetchone():
            raise KeyError("tarefa %s não existe" % tid)
        con.execute("UPDATE tarefas SET pausa=?, espera='', atualizado=? WHERE id=?", (motivo, agora(), int(tid)))
        evento(con, "pausa", "#%s pausada: %s" % (tid, motivo))


def tarefa_retomar(tid):
    with conectar() as con:
        con.execute("UPDATE tarefas SET pausa='', atualizado=? WHERE id=?", (agora(), int(tid)))
        evento(con, "pausa", "#%s retomada" % tid)


def tarefa_vincular(tid, pid=None, log=None, modelo=None):
    with conectar() as con:
        con.execute("UPDATE tarefas SET pid=COALESCE(?,pid), log=COALESCE(?,log), modelo=COALESCE(?,modelo) WHERE id=?",
                    (pid, log, modelo, int(tid)))


def tarefa(tid):
    with conectar() as con:
        r = con.execute("SELECT * FROM tarefas WHERE id=?", (int(tid),)).fetchone()
        if not r:
            raise KeyError("tarefa %s não existe" % tid)
        return dict(r)


_DURACAO_CACHE = {}       # (nivel, tipo) -> (quando, média); a média muda devagar, 12 varreduras por volta eram caras
DURACAO_TTL = 600


def duracao_media(nivel, tipo=""):
    """Média (s) das tarefas feitas do mesmo nível (e tipo, se houver ≥2 do tipo). None sem histórico. Cache de 10 min."""
    chave = (nivel, tipo)
    c = _DURACAO_CACHE.get(chave)
    if c and time.time() - c[0] < DURACAO_TTL:
        return c[1]
    v = _duracao_media(nivel, tipo)
    _DURACAO_CACHE[chave] = (time.time(), v)
    return v


def _duracao_media(nivel, tipo=""):
    with conectar() as con:
        def med(q, a):
            v = [r[0] for r in con.execute(q, a) if r[0] and r[0] > 0]
            return (sum(v) / len(v), len(v)) if v else (None, 0)
        if tipo:
            m, n = med("SELECT concluido-iniciado FROM tarefas WHERE estado IN ('feita','aguardando') AND nivel=? AND tipo=? AND iniciado IS NOT NULL AND concluido IS NOT NULL", (nivel, tipo))
            if n >= 2:
                return m
        m, n = med("SELECT concluido-iniciado FROM tarefas WHERE estado IN ('feita','aguardando') AND nivel=? AND iniciado IS NOT NULL AND concluido IS NOT NULL", (nivel,))
        return m
