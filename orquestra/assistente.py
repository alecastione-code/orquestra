"""API local para assistentes: uma autorização, auditoria e projeções seguras para HTTP/MCP."""
import hashlib
import hmac
import json
import re
import secrets
import time
from datetime import datetime, timezone

from . import config, db

LEITURAS = {"read:saude", "read:cotas", "read:qualidade", "read:custo", "read:melhorias", "read:eventos", "read:metricas", "read:tarefas"}
ESCRITAS = {"write:tarefas", "write:comentar", "write:reteste"}
ESCOPOS = LEITURAS | ESCRITAS
ROTAS = {"saude": "read:saude", "cotas": "read:cotas", "qualidade": "read:qualidade", "custo": "read:custo",
         "melhorias": "read:melhorias", "eventos": "read:eventos", "metricas": "read:metricas", "tarefas": "read:tarefas"}


class Falha(Exception):
    def __init__(self, status, mensagem):
        self.status, self.mensagem = status, mensagem


def criar_chave(nome, escopos=None, expira=None):
    escopos = set(LEITURAS if escopos is None else escopos)
    if not nome.strip() or not escopos <= ESCOPOS:
        raise ValueError("nome ou escopo inválido")
    vencimento = datetime.strptime(expira, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() + 86400 if expira else None
    prefixo, segredo = secrets.token_hex(4), secrets.token_urlsafe(32)
    chave = "orq_%s_%s" % (prefixo, segredo)
    with db.conectar() as con:
        con.execute("INSERT INTO assistente_chaves(prefixo,hash,nome,escopos,expira_em,criado) VALUES(?,?,?,?,?,?)",
                    (prefixo, hashlib.sha256(chave.encode()).hexdigest(), nome.strip(), json.dumps(sorted(escopos)), vencimento, time.time()))
    return chave


def chave_por_token(token):
    m = re.fullmatch(r"orq_([0-9a-f]{8})_([A-Za-z0-9_-]+)", token or "")
    if not m:
        return None
    with db.conectar() as con:
        row = con.execute("SELECT * FROM assistente_chaves WHERE prefixo=?", (m[1],)).fetchone()
    if not row or not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), row["hash"]):
        return None
    return dict(row)


def autorizar(token, escopo):
    chave = chave_por_token(token)
    if not chave or chave["revogada"] or chave["expira_em"] and chave["expira_em"] <= time.time():
        raise Falha(401, "chave inválida")
    if escopo not in json.loads(chave["escopos"]):
        raise Falha(403, "escopo insuficiente")
    return chave


def auditar(chave_id, rota, metodo, status, pedido_por="", corpo="", resultado=""):
    with db.conectar() as con:
        con.execute("INSERT INTO assistente_auditoria(chave_id,quando,rota,metodo,status,pedido_por,corpo,resultado) VALUES(?,?,?,?,?,?,?,?)",
                    (chave_id, time.time(), rota, metodo, status, pedido_por[:120], corpo[:240], resultado[:120]))


def limitar(chave_id, escrita):
    limite = 10 if escrita else 60
    with db.conectar() as con:
        n = con.execute("SELECT count(*) FROM assistente_auditoria WHERE chave_id=? AND quando>=? AND metodo=?",
                        (chave_id, time.time() - 60, "POST" if escrita else "GET")).fetchone()[0]
    if n >= limite:
        raise Falha(429, "limite de requisições")


def mascarar(texto):
    """Preserva o texto útil e substitui identificadores pessoais e segredos."""
    texto = str(texto or "")
    texto = re.sub(r"https?://[^\s?#]+\?[^\s#]*", "[url]", texto, flags=re.I)
    texto = re.sub(r"\b(?:sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|(?:orq|muse)_[A-Za-z0-9_-]{12,}|Bearer\s+\S+|[A-Fa-f0-9]{32,}|[A-Za-z0-9+/]{32,}={0,2})\b", "[segredo]", texto, flags=re.I)
    texto = re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "[email]", texto)
    texto = re.sub(r"\b\d{5}-?\d{3}\b", "[cep]", texto)
    texto = re.sub(r"\b(?:\d{3}\.\d{3}\.\d{3}-\d{2}|\d{11}|\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|\d{14})\b", "[documento]", texto)
    texto = re.sub(r"(?<!\w)(?:\+?55\s*)?(?:\(?\d{2}\)?\s*)?9?\d{4}[-. ]?\d{4}(?!\w)", "[telefone]", texto)
    texto = re.sub(r"\b(?:Rua|R\.|Avenida|Av\.|Alameda|Travessa)\s+[^,;\n]+(?:,\s*(?:n[ºo.]?\s*)?\d+[\w/-]*)?", "[endereço]", texto, flags=re.I)
    def comprador(match):
        valor = match[2]
        return match[1] + "[comprador:%s]" % hashlib.sha256(valor.lower().encode()).hexdigest()[:8]
    return re.sub(r"(\b(?:responder|comprador|cliente|pergunta\s+de)\s+|@)(?=[A-Za-zÀ-ÿ0-9_.-]*\d)([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9_.-]{5,})", comprador, texto, flags=re.I)


def _curto(valor):
    return mascarar(valor)[:300]


def _atendimento(tarefa):
    titulo = tarefa["titulo"] or ""
    return ((tarefa["projeto"] and tarefa["projeto"] == config.projeto().get("nome") and re.search(r"responder|pergunta|chat|avaliação|pedido|cliente|comprador", titulo, re.I))
            or "atendimento" in str(tarefa["nivel"]).lower() or "atendimento" in str(tarefa["tipo"]).lower())


def _tarefa_publica(tarefa):
    idade = max(0, int(time.time() - tarefa["atualizado"]))
    if _atendimento(tarefa):
        return {"id": tarefa["id"], "estado": tarefa["estado"], "idade_s": idade, "titulo": "[tarefa de atendimento]"}
    return {k: tarefa[k] for k in ("id", "estado", "criado", "atualizado", "voltas", "gate_falhou")} | {
        "titulo": _curto(tarefa["titulo"]), "resultado_curto": _curto(tarefa["resultado"]), "idade_s": idade}


def _desde(valor):
    if not valor:
        return 0.0
    try:
        return float(valor)
    except (TypeError, ValueError):
        try:
            return datetime.fromisoformat(str(valor).replace("Z", "+00:00")).timestamp()
        except ValueError:
            raise Falha(400, "desde inválido")


def ler(rota, params):
    from . import efeito, custo_total
    if rota == "melhorias":
        with db.conectar() as con:
            rows = con.execute("SELECT id,estado,problema,proposta,evidencia,efeito,metrica,linha_base,efeito_valor,efeito_nota,risco,criado,atualizado FROM melhorias ORDER BY id DESC LIMIT 200").fetchall()
            duplicadas = con.execute("SELECT coalesce(sum(n-1),0) FROM (SELECT count(*) n FROM melhorias GROUP BY chave HAVING n>1)").fetchone()[0]
        itens = [dict(r, problema=_curto(r["problema"]), proposta=_curto(r["proposta"]), evidencia=_curto(r["evidencia"]),
                      metrica=r["metrica"] if r["metrica"] in efeito.METRICAS else mascarar(r["metrica"]),
                      efeito_nota=_curto(r["efeito_nota"])) for r in rows]
        return {"itens": itens, "resumo": {"aprovadas": sum(x["estado"] == "aprovada" for x in itens),
                                          "aplicadas_com_medida": sum(x["estado"] in ("aplicada", "feita") and x["efeito_valor"] is not None for x in itens),
                                          "sem_medida": sum(x["estado"] in ("aplicada", "feita") and x["efeito_valor"] is None for x in itens),
                                          "duplicadas": duplicadas,
                                          "risco_alto_esperando": sum(x["estado"] == "sugerida" and x["risco"] == "alto" for x in itens)}}
    if rota == "metricas":
        nome = params.get("nome")
        if nome:
            if nome not in efeito.METRICAS:
                raise Falha(400, "métrica desconhecida")
            from datetime import timedelta
            hoje = datetime.now().date()
            dias = [(hoje - timedelta(days=i)).isoformat() for i in range(7, 0, -1)]
            return {"nome": nome, "serie": [{"dia": dia, "valor": efeito.valor(nome, [dia])} for dia in dias]}
        return {"catalogo": {k: {"titulo": v[0], "unidade": v[1], "melhor_se": v[2]} for k, v in efeito.METRICAS.items()}}
    if rota == "cotas":
        itens = []
        for c in db.cotas():
            item = {k: c.get(k) for k in ("agente", "janela_h", "usado_pct", "renova_em", "ritmo_atual", "ritmo_unidade", "previsao_fim_pct", "estoura", "idade_leitura_s")}
            ritmo = c.get("ritmo_atual") or 0
            horas = (100 - c["usado_pct"]) / ritmo * (1 if c["janela_h"] <= 24 else 24) if ritmo > 0 else None
            item["estouro_em"] = time.time() + horas * 3600 if horas is not None and c.get("renova_em") and time.time() + horas * 3600 < c["renova_em"] else None
            itens.append(item)
        rel = custo_total.relatorio("semana", "tarefa")
        aceitas = rel.get("itens") or []
        orq = sum(x.get("claude_cota_pts", 0) for x in aceitas if not x.get("direta"))
        executor = sum(x.get("cota_pts", 0) for x in aceitas) - orq + sum(x.get("claude_cota_pts", 0) for x in aceitas if x.get("direta"))
        return {"itens": itens, "alerta_por": "percentual_da_cota", "consumo_7d_pts": {"orquestrador": round(orq, 2), "executor": round(executor, 2)}}
    if rota == "custo":
        rel = custo_total.relatorio("semana", "tarefa")
        itens = [{"id": x["id"], "dia": x["dia"], "tokens_total": x["tokens_executor"] + x["tokens_orquestrador"],
                  "tokens_executor": x["tokens_executor"], "tokens_orquestrador": x["tokens_orquestrador"],
                  "cota_pts": x["cota_pts"], "voltas": x["voltas"]} for x in rel.get("itens", [])]
        return {"itens": itens, "tarefas_aceitas": rel["tarefas_aceitas"], "tokens_por_tarefa_aceita":
                round(sum(x["tokens_total"] for x in itens) / len(itens)) if itens else None}
    if rota == "tarefas":
        with db.conectar() as con:
            rows = con.execute("SELECT id,estado,criado,atualizado,voltas,gate_falhou,titulo,resultado,projeto,nivel,tipo FROM tarefas ORDER BY id DESC LIMIT 200").fetchall()
        return {"itens": [_tarefa_publica(r) for r in rows]}
    if rota == "saude":
        from . import aovivo
        ativos = [{k: x.get(k) for k in ("tipo", "modelo", "tarefa_id", "estado", "tempo_s")}
                  for x in (aovivo.AMOSTRADOR.ultima.get("itens") or []) if x.get("vivo")]
        for x in ativos:
            x["desde"] = time.time() - x["tempo_s"] if x["tempo_s"] is not None else None
        with db.conectar() as con:
            rows = con.execute("SELECT id,estado,criado,atualizado,espera FROM tarefas WHERE estado IN ('pega','aguardando','bloqueada') ORDER BY atualizado DESC LIMIT 100").fetchall()
        return {"agentes_ativos": ativos, "tarefas": [{"id": r["id"], "estado": r["estado"], "desde": r["criado"],
                              "idade_s": max(0, int(time.time()-r["atualizado"])), "espera_dono": r["espera"] == "dono"} for r in rows]}
    if rota == "qualidade":
        with db.conectar() as con:
            gate = con.execute("SELECT count(*) n, sum(gate_falhou) falhas, sum(CASE WHEN voltas>0 THEN 1 ELSE 0 END) retrabalho FROM tarefas WHERE estado='feita'").fetchone()
            pos = con.execute("SELECT count(*) n, sum(CASE WHEN bug=1 OR hotfix=1 OR revert=1 THEN 1 ELSE 0 END) defeitos FROM pos_merge WHERE janela_fechada=1").fetchone()
            ar = con.execute("SELECT avg(deploy_visto_em-mesclado_em) FROM familias_pos_deploy WHERE deploy_visto_em IS NOT NULL").fetchone()[0]
        return {"gate_primeira_pct": round(100*(gate["n"]-(gate["falhas"] or 0))/gate["n"], 1) if gate["n"] else None,
                "retrabalho_pct": round(100*(gate["retrabalho"] or 0)/gate["n"], 1) if gate["n"] else None,
                "defeitos_pos_merge_7d": pos["defeitos"] or 0, "prs_observados": pos["n"], "tempo_ate_ar_s": ar}
    if rota == "eventos":
        desde, cursor = _desde(params.get("desde")), int(params.get("cursor") or 0)
        with db.conectar() as con:
            rows = con.execute("SELECT id,quando,tipo,texto FROM eventos WHERE quando>=? AND id>? ORDER BY id LIMIT 100", (desde, cursor)).fetchall()
        return {"itens": [dict(r, tipo=mascarar(r["tipo"]), texto=_curto(r["texto"])) for r in rows], "cursor": rows[-1]["id"] if rows else cursor}
    raise Falha(404, "rota inexistente")


def escrever(rota, dados, chave):
    pedido_por = dados.get("pedido_por")
    if not isinstance(pedido_por, str) or not pedido_por.strip():
        raise Falha(400, "pedido_por obrigatório")
    if rota == "tarefas":
        titulo = dados.get("titulo")
        if not isinstance(titulo, str) or not titulo.strip() or len(titulo) > 200:
            raise Falha(400, "título inválido")
        return {"id": db.tarefa_nova(titulo.strip()), "estado": "nova"}, 201
    if rota == "comentar":
        tipo, alvo, comentario = dados.get("tipo"), dados.get("id"), dados.get("comentario")
        if tipo not in ("tarefa", "melhoria") or not isinstance(alvo, int) or not isinstance(comentario, str) or not comentario.strip() or len(comentario) > 2000:
            raise Falha(400, "comentário inválido")
        tabela = "tarefas" if tipo == "tarefa" else "melhorias"
        with db.conectar() as con:
            if not con.execute("SELECT 1 FROM %s WHERE id=?" % tabela, (alvo,)).fetchone():
                raise Falha(404, "alvo inexistente")
            cur = con.execute("INSERT INTO assistente_comentarios(chave_id,tipo,alvo,texto,pedido_por,criado) VALUES(?,?,?,?,?,?)",
                              (chave["id"], tipo, alvo, comentario.strip(), pedido_por, time.time()))
        return {"id": cur.lastrowid}, 201
    if rota == "reteste":
        alvo = dados.get("tarefa_id")
        if not isinstance(alvo, int):
            raise Falha(400, "tarefa_id inválido")
        with db.conectar() as con:
            if not con.execute("SELECT 1 FROM tarefas WHERE id=?", (alvo,)).fetchone():
                raise Falha(404, "tarefa inexistente")
            cur = con.execute("INSERT INTO assistente_retestes(chave_id,tarefa_id,pedido_por,criado) VALUES(?,?,?,?)", (chave["id"], alvo, pedido_por, time.time()))
        return {"id": cur.lastrowid, "estado": "pendente"}, 202
    if rota == "pedido":
        acao = dados.get("acao")
        if acao not in ("pausar", "redistribuir", "cancelar", "encerrar", "aprovar_melhoria", "lancar_codex", "configurar"):
            raise Falha(400, "ação inválida")
        with db.conectar() as con:
            cur = con.execute("INSERT INTO assistente_pedidos(chave_id,acao,alvo,pedido_por,motivo,criado) VALUES(?,?,?,?,?,?)",
                              (chave["id"], acao, str(dados.get("alvo", ""))[:100], pedido_por.strip(), str(dados.get("motivo", ""))[:500], time.time()))
        return {"id": cur.lastrowid, "estado": "pendente"}, 202
    raise Falha(404, "rota inexistente")


def chamar(token, rota, metodo="GET", params=None):
    params = params or {}
    escopo = ROTAS.get(rota) if metodo == "GET" else {"tarefas": "write:tarefas", "comentar": "write:comentar", "reteste": "write:reteste", "pedido": "write:tarefas"}.get(rota)
    chave = chave_por_token(token)
    status, resultado = 200, ""
    try:
        if not escopo:
            raise Falha(404, "rota inexistente")
        chave = autorizar(token, escopo)
        limitar(chave["id"], metodo != "GET")
        if metodo == "GET":
            resposta = ler(rota, params)
        else:
            resposta, status = escrever(rota, params, chave)
            resultado = str(resposta.get("id", ""))
        return resposta, status
    except Falha as e:
        status, resultado = e.status, e.mensagem
        raise
    except (ValueError, TypeError) as e:
        status, resultado = 400, "parâmetros inválidos"
        raise Falha(400, resultado) from e
    except Exception:
        status, resultado = 500, "erro interno"
        raise
    finally:
        auditar(chave["id"] if chave else None, rota, metodo, status,
                str(params.get("pedido_por", "")) if metodo != "GET" else "",
                ",".join(sorted(params)) if metodo != "GET" else "", resultado)
