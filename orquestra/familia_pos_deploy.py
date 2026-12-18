"""Conferência só leitura da família do caça-bugs após publicação em produção."""
import glob
import json
import os
import re
import subprocess
import time

from . import config, db

CADA_S = 1800
FAMILIA = re.compile(r"(?<![\w-])(SQLITE-LOCK|[NS]\d\db?)(?![\w-])", re.I)


def familia(tarefa):
    texto = " ".join(str(tarefa.get(k) or "") for k in ("titulo", "brief"))
    if not re.search(r"ca[cç]a.bugs|consert|corrig|fix|fam[ií]lia", texto, re.I):
        return None
    m = FAMILIA.search(texto)
    return m.group(1).upper() if m else None


def configuracao():
    arq = os.environ.get("ORQUESTRA_FAMILIA_POS_DEPLOY_CONFIG") or os.path.join(
        os.path.dirname(os.path.dirname(__file__)), "config", "familia_pos_deploy.json")
    with open(arq, encoding="utf-8") as f:
        return json.load(f)


def _projeto(tarefa):
    return config.projeto(tarefa.get("projeto")) if tarefa.get("projeto") else config.projeto()


def _qa(tarefa):
    p = _projeto(tarefa)
    return os.environ.get("ORQUESTRA_QA_DIR") or os.path.join(os.path.expanduser(p.get("pasta", "")), p.get("qa", "qa"))


def _regra(obj, chave):
    if isinstance(obj, dict):
        if str(obj.get("id") or obj.get("chave") or "").upper() == chave:
            n = next((obj[k] for k in ("n", "liquido") if isinstance(obj.get(k), int)), None)
            if n is None:
                n = next((v for k, v in obj.items() if k.startswith("numero_") and isinstance(v, int)), None)
            if n is not None:
                return {"n": n, "amostra": obj.get("amostra", [])}
        for k, v in obj.items():
            if str(k).upper() == chave and isinstance(v, dict):
                achou = _regra(dict(v, id=chave), chave)
                if achou:
                    return achou
            achou = _regra(v, chave)
            if achou:
                return achou
    elif isinstance(obj, list):
        for v in obj:
            achou = _regra(v, chave)
            if achou:
                return achou
    return None


def linha_base(tarefa, chave, antes):
    arquivos = glob.glob(os.path.join(_qa(tarefa), "*", "invariantes.json")) + glob.glob(os.path.join(_qa(tarefa), "*", "parte-C*.json"))
    for arq in sorted((a for a in arquivos if os.path.getmtime(a) < antes), key=os.path.getmtime, reverse=True):
        try:
            with open(arq, encoding="utf-8") as f:
                r = _regra(json.load(f), chave)
            if r:
                return r["n"], _limpar_amostra(r.get("amostra", []))
        except (OSError, ValueError, TypeError):
            continue
    return None, []


def _limpar_amostra(amostra):
    permitidos = {"conta_id", "item_id", "mlb", "sku", "variacao", "campanha_id", "anuncios", "lojas"}
    return [{k: v for k, v in x.items() if k in permitidos} for x in amostra[:5] if isinstance(x, dict)]


def registrar(con, tarefa, pr, chave):
    sha = (pr.get("mergeCommit") or {}).get("oid") or ""
    if not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
        return False
    anterior = con.execute("SELECT pr,estado FROM familias_pos_deploy WHERE tarefa_id=?", (tarefa["id"],)).fetchone()
    if anterior and anterior["pr"] == pr["number"]:
        return False
    if anterior and anterior["estado"] != "devolvida":
        return False
    mesclado = db.parse_instante(pr.get("mergedAt")) or db.agora()
    n, amostra = linha_base(tarefa, chave, mesclado)
    if n is None:
        try:
            n, amostra = _medir(tarefa, chave, configuracao())
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired):
            pass
    con.execute("INSERT INTO familias_pos_deploy(tarefa_id,pr,familia,sha,mesclado_em,base_n,base_amostra,atualizado) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(tarefa_id) DO UPDATE SET pr=excluded.pr,sha=excluded.sha,mesclado_em=excluded.mesclado_em,deploy_visto_em=NULL,base_n=excluded.base_n,base_amostra=excluded.base_amostra,estado='aguardando_deploy',falhas=0,avisou_falha=0,atualizado=excluded.atualizado",
                (tarefa["id"], pr["number"], chave, sha, mesclado, n, json.dumps(amostra), db.agora()))
    return True


def listar():
    with db.conectar() as con:
        return [dict(r) for r in con.execute("SELECT f.*,t.titulo,t.etapa FROM familias_pos_deploy f JOIN tarefas t ON t.id=f.tarefa_id WHERE f.estado IN ('aguardando_deploy','aguardando_janela','aguardando_base','aguardando_medicao') ORDER BY f.tarefa_id")]


def _comando(chave, cfg):
    tipo = "N" if chave.startswith("N") else "S"
    return [p.format(**cfg) for p in cfg["comandos"].get(chave, cfg["comandos"][tipo])]


def comando_previsto(chave):
    return " ".join(_comando(chave, configuracao()))


def _medir(tarefa, chave, cfg):
    cmd = _comando(chave, cfg)
    entrada = None
    if chave.startswith("N"):
        arq = os.path.join(config.skills_ativas(), "caca-bugs", "scripts", "invariantes.js")
        with open(arq, encoding="utf-8") as f:
            js = f.read().removeprefix("#!/usr/bin/env node\n")
        entrada = ";(function(){\n" + js + "\n})();\n"
    r = subprocess.run(cmd, input=entrada, capture_output=True, text=True, timeout=cfg["timeout_s"])
    if r.returncode:
        raise RuntimeError("railway retornou %d" % r.returncode)
    if chave.startswith("N"):
        dados = json.loads(r.stdout.strip().splitlines()[-1])
        if any(a.get("id") == chave and "não avaliada" in a.get("aviso", "") for a in dados.get("avisos", [])):
            raise RuntimeError("invariante não avaliada")
        regra = next((x for x in dados.get("regras", []) if x.get("id") == chave), None)
        return (regra["n"], _limpar_amostra(regra.get("amostra", []))) if regra else (0, [])
    logs = [json.loads(l) for l in r.stdout.splitlines() if l.strip()]
    limite = time.time() - cfg["janela_medicao_h"] * 3600
    logs = [l for l in logs if db.parse_instante(l.get("timestamp")) and db.parse_instante(l["timestamp"]) >= limite]
    if chave == "SQLITE-LOCK":
        itens = [l for l in logs if "database is locked" in l.get("message", "").lower()]
    elif chave == "S13":
        itens = [l for l in logs if int(l.get("httpStatus") or l.get("status") or 0) in (502, 503)]
    elif chave == "S02":
        sonda = os.path.join(config.skills_ativas(), "caca-bugs", "scripts", "sondas", "s02-conversas-timeout.js")
        js = "const s=require(process.argv[1]);let x='';process.stdin.on('data',v=>x+=v);process.stdin.on('end',()=>process.stdout.write(JSON.stringify(s({servidor:{logs:JSON.parse(x)}}))));"
        resultado = subprocess.run(["node", "-e", js, sonda], input=json.dumps(logs), capture_output=True, text=True, timeout=10)
        if resultado.returncode:
            raise RuntimeError("sonda S02 falhou")
        sonda_achou = json.loads(resultado.stdout) is not None
        itens = [l for l in logs if "source_timeout" in l.get("message", "").lower() and not re.search(r"\bconta[=: ]+11\b", l.get("message", ""))]
        if sonda_achou and not itens:
            return 1, []
    else:
        raise RuntimeError("família S sem sonda configurada: " + chave)
    return len(itens), []


def _publicado(tarefa, sha):
    pasta = os.path.expanduser(os.environ.get("ORQUESTRA_FAMILIA_CHECKOUT") or configuracao().get("checkout", ""))
    if not pasta or not os.path.isdir(pasta):
        raise RuntimeError("checkout do projeto ausente")
    r = subprocess.run(["git", "-C", pasta, "merge-base", "--is-ancestor", sha, "origin/producao"], capture_output=True, timeout=15)
    if r.returncode not in (0, 1):
        raise RuntimeError("git merge-base falhou")
    return r.returncode == 0


def _falha(x, tarefa, erro, agora):
    aviso = None
    with db.conectar() as con:
        con.execute("UPDATE familias_pos_deploy SET falhas=falhas+1,estado='aguardando_medicao',atualizado=? WHERE tarefa_id=?", (agora, x["tarefa_id"]))
        if x["falhas"] == 2 and not x["avisou_falha"]:
            txt = "família %s tarefa #%d: medição falhou 3x (%s)" % (x["familia"], x["tarefa_id"], str(erro)[:100])
            con.execute("UPDATE familias_pos_deploy SET avisou_falha=1 WHERE tarefa_id=?", (x["tarefa_id"],))
            db.evento(con, "alerta", txt)
            para = _projeto(tarefa).get("tarefa_orquestrador")
            if para:
                aviso = (para, txt)
    if aviso:
        db.msg("orquestra", *aviso)


def conferir(agora=None):
    agora = time.time() if agora is None else agora
    cfg = configuracao()
    for x in listar():
        t = db.tarefa(x["tarefa_id"])
        if t["estado"] != "aguardando":
            continue
        if x["base_n"] is None:
            try:
                n, amostra = _medir(t, x["familia"], cfg)
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as e:
                _falha(x, t, e, agora)
                continue
            with db.conectar() as con:
                con.execute("UPDATE familias_pos_deploy SET base_n=?,base_amostra=?,estado='aguardando_deploy',atualizado=? WHERE tarefa_id=? AND base_n IS NULL", (n, json.dumps(amostra), agora, x["tarefa_id"]))
            continue
        if not x["deploy_visto_em"]:
            try:
                publicado = _publicado(t, x["sha"])
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                continue
            if not publicado:
                continue
            with db.conectar() as con:
                con.execute("UPDATE familias_pos_deploy SET deploy_visto_em=?,estado='aguardando_janela',atualizado=? WHERE tarefa_id=? AND deploy_visto_em IS NULL", (agora, agora, x["tarefa_id"]))
            continue
        if agora - x["deploy_visto_em"] < cfg["janela_min_h"] * 3600:
            continue
        try:
            n, amostra = _medir(t, x["familia"], cfg)
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as e:
            _falha(x, t, e, agora)
            continue
        base = json.loads(x["base_amostra"] or "[]")
        velhos = {json.dumps(v, sort_keys=True) for v in base}
        novos = {json.dumps(v, sort_keys=True) for v in amostra}
        zerou = n == 0 or (bool(velhos) and not (velhos & novos))
        aviso = None
        with db.conectar() as con:
            estado = "feita" if zerou else ("bloqueada" if x["tentativas"] else "pega")
            etapa = "família %s zerou no ar (%s → %d)" % (x["familia"], x["base_n"] if x["base_n"] is not None else "?", n) if zerou else "família %s persiste no ar (%s → %d); amostra: %s" % (x["familia"], x["base_n"] if x["base_n"] is not None else "?", n, json.dumps(amostra, ensure_ascii=False))
            con.execute("UPDATE tarefas SET estado=?,etapa=?,resultado=trim(coalesce(resultado,'')||char(10)||?),concluido=?,atualizado=?,espera=?,voltas=voltas+? WHERE id=? AND estado='aguardando'", (estado, etapa, etapa, agora if estado != "pega" else None, agora, "dono" if estado == "bloqueada" else "", int(not zerou), x["tarefa_id"]))
            con.execute("UPDATE familias_pos_deploy SET tentativas=tentativas+?,falhas=0,estado=?,ultimo_n=?,atualizado=? WHERE tarefa_id=?", (int(not zerou), "concluida" if zerou else "devolvida" if estado == "pega" else "espera_dono", n, agora, x["tarefa_id"]))
            db.evento(con, "tarefa", "#%d %s" % (x["tarefa_id"], etapa))
            if estado == "bloqueada":
                para = _projeto(t).get("tarefa_orquestrador")
                if para:
                    aviso = (para, "tarefa #%d: %s; espera dono" % (x["tarefa_id"], etapa))
        if aviso:
            db.msg("orquestra", *aviso)


def vigiar(agora=None):
    agora = time.time() if agora is None else agora
    from . import esquecidos
    est = esquecidos._ler_estado()
    if agora - est.get("familias_em", 0) < CADA_S:
        return
    est["familias_em"] = agora
    esquecidos._gravar_estado(est)
    conferir(agora)
