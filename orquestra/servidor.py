"""Servidor local do Orquestra: API JSON + painel. Só escuta em 127.0.0.1."""
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse, unquote

from . import __version__, acoes, triagem, autopiloto, cotas as cotas_mod, custos, metricas, skillcusto, transcritos, melhorias, projeto, timeline, vigia, aovivo, cerebro, custo, desperdicio, executores, hierarquia, painel, trabalhos, orcamento, coletores, config, db, skills, processos

INICIO = time.time()
VIVO_CLAUDE = 300     # sessão Claude com atividade nos últimos 5 min = viva
VIVO_PULSO = 900


def agentes(ret=None):
    ret = ret or coletores.retrato()
    out = []
    for s in ret.get("claude_sessoes", []):
        orq = s["nivel"] == 3
        out.append({"id": "claude:" + s["id"], "tipo": "orquestrador" if orq else "claude", "nome": s["titulo"], "detalhe": s["projeto"] + (" · " + s["branch"] if s.get("branch") else ""),
                    "modelo": s["modelo"], "nivel": s["nivel"], "tarefa": "", "ha_segundos": s["ha_segundos"],
                    "vivo": s["ha_segundos"] < VIVO_CLAUDE})
    for p in ret.get("codex_processos", []):
        out.append({"id": "codex:%d" % p["pid"], "tipo": "codex", "nome": p["pasta"], "modelo": p["modelo"],
                    "nivel": p["nivel"], "tarefa": ((p["tarefa"] + " — ") if p["tarefa"] else "") + p["titulo"],
                    "ha_segundos": p["ha_segundos"], "idade_log": p["idade_log"], "vivo": True})
    vivas_pastas = {p["pasta"] for p in ret.get("codex_processos", [])}
    for c in ret.get("codex_sessoes", []):
        if c["ha_segundos"] < VIVO_CLAUDE and c["projeto"] in vivas_pastas:
            continue   # a mesma execução já aparece pelo processo vivo (com o título do brief)
        out.append({"id": "codex-sessao:" + c["id"], "tipo": "codex", "nome": c["titulo"], "detalhe": c["projeto"] + " · " + c["origem"],
                    "modelo": c["modelo"], "nivel": c["nivel"], "tarefa": "", "ha_segundos": c["ha_segundos"], "vivo": c["ha_segundos"] < VIVO_CLAUDE,
                    "cota_pts": c["cota_pts"], "tokens": c["tokens"]})
    nomes = {a["nome"] for a in out}
    pegas = {t["agente"]: t for t in db.tarefas("pega") if not t.get("auto")}
    ids_sessao = {"claude:" + x["id"] for x in ret.get("claude_sessoes", [])}
    for pl in db.pulsos_recentes(VIVO_PULSO):
        if pl["agente"] in ids_sessao:
            continue                      # o pulso do hook é da mesma sessão que já aparece pelo transcript
        if pl["agente"] not in nomes:
            t = pegas.get(pl["agente"])
            tit = coletores.titulo_por_prefixo(pl["agente"].split(":", 1)[-1]) if pl["agente"].startswith("claude:") else None
            out.append({"id": "pulso:" + pl["agente"], "tipo": "claude", "nome": tit or pl["agente"], "detalhe": pl["agente"] if tit else "", "modelo": "?", "nivel": t["nivel"] if t else 2,
                        "tarefa": (t["titulo"] if t else pl["nota"]), "ha_segundos": int(time.time() - pl["quando"]), "vivo": True})
    for a in out:
        t = pegas.get(a["nome"])
        if t and not a["tarefa"]:
            a["tarefa"] = t["titulo"]
    out.sort(key=lambda a: (not a["vivo"], a["ha_segundos"]))
    return out


def cartao_codex(ret, cs):
    """Cartão do Codex: aparece sempre, mesmo sem nada rodando (para não parecer desconectado)."""
    procs = ret.get("codex_processos", [])
    sess = ret.get("codex_sessoes", [])
    ultima = coletores.codex_ultima_execucao()
    cota = next((c for c in cs if c["agente"] == "codex"), None)
    ativas = [c for c in sess if c["ha_segundos"] < VIVO_CLAUDE]
    rodando = len(procs) or len(ativas)
    return {"estado": "rodando" if rodando else "parado", "rodando": rodando, "processos": len(procs), "sessoes_24h": len(sess),
            "ultima_execucao_s": int(time.time() - ultima) if ultima else None,
            "cota": ({"usado_pct": cota["usado_pct"], "disponivel_pct": cota["disponivel_pct"], "ritmo_atual": cota["ritmo_atual"],
                      "ritmo_unidade": cota["ritmo_unidade"], "previsao_fim_pct": cota["previsao_fim_pct"], "estoura": cota["estoura"],
                      "desatualizada": cota["desatualizada"], "leitura_velha": cota["leitura_velha"], "idade_leitura_s": cota["idade_leitura_s"],
                      "parado_sem_consumo": cota["parado_sem_consumo"]} if cota else None),
            "tokens_24h": {k: sum(c["tokens"].get(k, 0) for c in sess) for k in ("i", "o", "cr")},
            "pts_cota_24h": round(sum(c["cota_pts"] for c in sess), 1)}


def trabalhos_resumo(st):
    """Para a Visão: contagem por etapa e os concluídos de hoje com a hora de cada etapa."""
    if not st:
        return None
    por = {t["sessao"]: t for t in st["trabalhos"]}
    return {"contagem": st["contagem"], "gerado_em": st["gerado_em"], "concluidos_hoje": [{k: por[s][k] for k in ("titulo", "sessao", "pr", "etapas", "conferido_por", "ultima_frase")} for s in st["concluidos_hoje"] if s in por],
            "arquivar": st["arquivar"], "arquivadas_24h": st["arquivadas_24h"]}


def visao():
    from . import lancar
    ret = coletores.retrato()
    ag = agentes(ret)
    cs = db.cotas()
    ts = db.tarefas()
    contagem = {e: sum(1 for t in ts if t["estado"] == e) for e in db.ESTADOS}
    alertas = cotas_mod.alertas(cs, len(ret.get("codex_processos", [])))   # uma faixa por IA, só risco real de estouro
    foto = aovivo.fotografia()          # 14/11: 1 vez só por Visão (eram 3)
    itens_av = foto["itens"]
    st = trabalhos.ultimo()
    with db.conectar() as con:
        pedidos_muse = con.execute("SELECT count(*) FROM assistente_pedidos WHERE estado='pendente'").fetchone()[0]
    return {"codex": cartao_codex(ret, cs), "vagas": lancar.vagas(), "agentes": ag, "vivos": len(hierarquia.ativos(ag, itens_av)), "cotas": cs, "alertas": alertas,
            "tokens_hoje": ret.get("tokens_hoje", {}), "tokens_dias": ret.get("tokens_dias", {}),
            "tarefas_contagem": contagem, "mensagens": db.msgs(limite=8), "eventos": db.eventos(12), "pedidos_muse": pedidos_muse,
            "agendadas": ret.get("agendadas", []), "coletado_em": ret.get("quando"), "erros": ret.get("erros", []),
            "ao_vivo": foto["resumo"], "economia_dia": custo.economia_dia(), "desperdicio": desperdicio.analisar(ret.get("claude_sessoes", [])) + desperdicio.executores_caros(),
            "contexto": painel.alertas_contexto(itens_av), "esperando": painel.esperando(itens_av, st), "resumo_dia": painel.resumo_dia(itens_av, cs, status=st), "trabalhos": trabalhos_resumo(st), "arquivador": trabalhos.arquivador(st=st) if st else None, "placar_auto": db.placar_executores(time.time() - 86400 * 7), "fila_espera": len(orcamento.fila(cs)), "melhorias_sugeridas": len(melhorias.lista("sugerida")), "fila_parada": triagem.contagem(), "projeto_acompanhado": config.projeto().get("nome"), "gates_falhos": projeto._cache["dados"].get("gates_falhos", 0), "placar": db.placar(), "versao": __version__, "agora": time.time()}


class Erro(Exception):
    def __init__(self, codigo, msg):
        self.codigo, self.msg = codigo, msg


def api_get(caminho, q):
    if caminho == "/api/vagas":
        from . import lancar
        return lancar.vagas()
    if caminho == "/api/visao":
        return visao()
    if caminho == "/api/ao-vivo":
        return aovivo.fotografia()
    if caminho == "/api/tarefas":
        tab = custo.carregar()
        ts = db.tarefas((q.get("estado") or [None])[0], (q.get("projeto") or [None])[0])
        auto = [t for t in ts if t.get("auto")]
        ts = [t for t in ts if not t.get("auto")] + auto[:int((q.get("auto") or [80])[0])]      # as automáticas são centenas: só as mais recentes
        cs = db.cotas()
        for t in ts:
            t["custo"] = custo.resumo(t, tab)
            t["espera"] = orcamento.em_espera(t, cs)
        return ts
    if caminho == "/api/hierarquia":
        if not config.projetos():
            return {"aviso": "não configurado: veja docs/ADVANCED.md"}
        try:
            return hierarquia.retrato(agentes())
        except hierarquia.RegraNaoEncontrada as e:
            raise Erro(404, str(e))
    if caminho == "/api/projeto" or caminho.startswith("/api/projeto/"):
        if not config.projetos():
            return {"aviso": "não configurado: veja docs/ADVANCED.md"}
        nome = unquote(caminho[len("/api/projeto/"):]) if caminho.startswith("/api/projeto/") else None
        if nome and nome not in [p["nome"] for p in config.projetos()]:
            return {"erro": "projeto desconhecido: " + nome}
        return projeto.retrato(nome or None)
    if caminho == "/api/metricas" and not config.projetos():
        return {"aviso": "não configurado: veja docs/ADVANCED.md"}
    if caminho == "/api/vigia":
        return vigia.rodadas()
    if caminho == "/api/linha-do-tempo":
        return timeline.dia((q.get("dia") or [None])[0])
    if caminho == "/api/melhorias":
        return melhorias.lista((q.get("estado") or [None])[0])
    if caminho == "/api/desperdicio":
        return desperdicio.analisar(coletores.retrato().get("claude_sessoes", []))
    if caminho == "/api/fila":
        return orcamento.fila()
    if caminho == "/api/placar":
        return db.placar()
    if caminho == "/api/placar-executores":
        return db.placar_executores(time.time() - 86400 * 7)
    if caminho == "/api/executores":      # a sincronização é do laço de coleta (a cada minuto), não do pedido
        return [t for t in db.tarefas() if t.get("auto")]
    if caminho == "/api/status":          # o laço de status recalcula a cada 30 s (gh pr view etc.)
        fix = set(x for x in (q.get("fixadas") or [""])[0].split(",") if x)
        return trabalhos.status(fixadas=fix) if fix else (trabalhos.ultimo() or trabalhos.status())
    if caminho == "/api/resumo-dia":
        return painel.resumo_dia(aovivo.fotografia()["itens"])
    if caminho == "/api/custos":
        return custos.relatorio((q.get("periodo") or ["semana"])[0], (q.get("por") or ["modelo"])[0])
    if caminho == "/api/economia":
        return {"economia_dia": custo.economia_dia(), "precos": custo.carregar()}
    if caminho == "/api/metricas":
        return metricas.resumo()
    if caminho == "/api/skills-custo":
        return skillcusto.relatorio((q.get("periodo") or ["semana"])[0])
    if caminho == "/api/mensagens":
        return db.msgs((q.get("agente") or [None])[0], limite=int((q.get("limite") or [100])[0]))
    if caminho == "/api/cotas":
        return db.cotas()
    if caminho == "/api/agentes":
        return agentes()
    if caminho == "/api/skills":
        sc = skillcusto.por_nome("semana")
        return [dict(x, custo=sc.get(x["nome"])) for x in skills.listar()]
    if caminho == "/api/projetos":
        return db.projetos()
    if caminho == "/api/recomendar":
        return cerebro.recomendar((q.get("q") or [""])[0], db.cotas(), db.placar())
    raise Erro(404, "rota inexistente")


# Rotas pesadas (subprocessos gh/ps, leitura de transcritos): com a máquina carregada levavam 10-120 s
# e a tela ficava presa na 1ª aba. 14/11: a resposta fica guardada; passou de CACHE_SEG, quem pede recebe a guardada na
# hora e o recálculo sai em 2º plano (1 por vez por rota). Só o 1º pedido de cada rota espera (os demais esperam junto,
# sem calcular de novo). Um POST marca tudo como velho e o GET seguinte espera até ESPERA_POS_POST pelo valor novo.
_ROTAS_LENTAS = {"/api/visao", "/api/tarefas", "/api/hierarquia", "/api/projeto", "/api/executores", "/api/status",
                 "/api/resumo-dia", "/api/desperdicio", "/api/custos", "/api/metricas", "/api/skills-custo", "/api/agentes",
                 "/api/skills", "/api/linha-do-tempo", "/api/ao-vivo"}
ESPERA_POS_POST = 0.25
_cache_get = {}
_cache_trava = threading.Lock()


def cache_seg():
    """Validade da resposta guardada (s). ORQUESTRA_CACHE_SEG=0 desliga (os testes usam 0)."""
    try:
        return float(os.environ.get("ORQUESTRA_CACHE_SEG", "15"))
    except ValueError:
        return 15.0


def api_get_cache(caminho, query):
    ttl = cache_seg()
    if ttl <= 0 or caminho not in _ROTAS_LENTAS:
        return api_get(caminho, parse_qs(query))
    chave = caminho + "?" + query
    with _cache_trava:
        item = _cache_get.get(chave)
        if item is None:                                   # 1º pedido: calcula aqui; quem chegar junto espera este
            item = _cache_get[chave] = {"valor": None, "em": 0.0, "pronto": False, "calculando": True, "sujo": False, "ev": threading.Event()}
            dono = True
        else:
            dono = False
            velho = item["pronto"] and time.time() - item["em"] >= ttl
            if velho and not item["calculando"]:
                item["calculando"] = True
                item["ev"] = threading.Event()
                threading.Thread(target=_recalcular, args=(chave, caminho, query), daemon=True).start()
    if dono:
        return _recalcular(chave, caminho, query, levantar=True)
    if not item["pronto"]:
        item["ev"].wait(120)
        if not item["pronto"]:
            return api_get(caminho, parse_qs(query))       # o 1º cálculo falhou: tenta por conta própria
    elif item["sujo"] and item["calculando"]:
        item["ev"].wait(ESPERA_POS_POST)                   # depois de um POST: dá uma chance ao valor novo
    return item["valor"]


def _recalcular(chave, caminho, query, levantar=False):
    with _cache_trava:
        item = _cache_get.get(chave)
    try:
        v = api_get(caminho, parse_qs(query))
    except Exception as e:
        with _cache_trava:
            if item is not None:
                item["calculando"] = False
                item["ev"].set()
                if not item["pronto"]:
                    _cache_get.pop(chave, None)
        if levantar:
            raise
        print("[cache] recálculo de %s falhou: %s" % (caminho, e), file=sys.stderr)
        return None
    with _cache_trava:
        if item is not None:
            item.update(valor=v, em=time.time(), pronto=True, calculando=False, sujo=False)
            item["ev"].set()
    return v


def limpar_cache_get():
    """Depois de um POST: tudo fica velho (o próximo GET recalcula em 2º plano e espera um pouco pelo valor novo)."""
    with _cache_trava:
        for item in _cache_get.values():
            item["em"] = 0.0
            item["sujo"] = True


def api_post(caminho, d):
    if caminho == "/api/tarefas":
        tid = db.tarefa_nova(d.get("titulo", ""), d.get("nivel", 2), d.get("projeto", ""), d.get("executor", ""), d.get("brief", ""),
                             d.get("tipo", ""), bool(d.get("quando_sobrar")))
        return {"id": tid}
    m = re.match(r"^/api/tarefas/(\d+)$", caminho)
    if m:
        tid, ac = int(m.group(1)), d.get("acao")
        if ac == "pegar":
            db.tarefa_pegar(tid, d.get("agente", ""))
        elif ac == "feita":
            db.tarefa_feita(tid, d.get("resultado", ""), d.get("agente"), d.get("tokens_in", 0), d.get("tokens_out", 0), d.get("modelo"))
        elif ac == "revisada":
            db.tarefa_revisada(tid, d.get("por", "dono"))
        elif ac == "voltou":
            db.tarefa_voltou(tid, d.get("motivo", "sem motivo"))
        elif ac == "gate":
            db.tarefa_gate(tid, bool(d.get("falhou", True)))
        elif ac == "bloqueada":
            db.tarefa_bloqueada(tid, d.get("motivo", "sem motivo"), d.get("agente"))
        elif ac in (None, "atualizar"):
            db.tarefa_atualizar(tid, **{k: d[k] for k in ("titulo", "nivel", "executor", "brief", "projeto") if k in d})
        else:
            raise Erro(400, "ação desconhecida")
        return {"ok": True}
    if caminho == "/api/mensagens" and d.get("acao") == "lidas":
        return {"marcadas": db.msgs_lidas()}
    if caminho == "/api/mensagens":
        return {"id": db.msg(d.get("de") or "dono", d.get("para") or "orquestrador", d.get("texto", ""))}
    if caminho == "/api/cotas":
        db.cota_registrar(d["agente"], d["usado"], d.get("renova"), "painel")
        return {"ok": True}
    if caminho == "/api/acoes":
        ac, iid, tid = d.get("acao"), d.get("id", ""), d.get("tarefa_id")
        if ac == "pausar":
            return acoes.pausar(iid, tid)
        if ac == "retomar":
            return acoes.retomar(iid, tid)
        if ac == "encerrar":
            return acoes.encerrar(iid, d.get("confirmar"))
        if ac == "redistribuir":
            return acoes.redistribuir(tid, d.get("executor", ""), d.get("titulo"), d.get("nivel", 2))
        raise Erro(400, "ação desconhecida")
    if caminho == "/api/melhorias":
        if d.get("acao") == "analisar":
            return {"novas": len(melhorias.analisar("semana" if d.get("periodo") == "semana" else "dia"))}
        if d.get("acao") == "medir":
            return {"medidas": len(melhorias.medir(forcar=True))}
        raise Erro(400, "ação desconhecida")
    m = re.match(r"^/api/melhorias/(\d+)$", caminho)
    if m:
        ac = d.get("acao")
        if ac == "aprovar":
            return {"tarefa": melhorias.aprovar(int(m.group(1)))}
        if ac == "recusar":
            melhorias.recusar(int(m.group(1)), d.get("motivo", "")); return {"ok": True}
        if ac == "feita":
            melhorias.feita(int(m.group(1))); return {"ok": True}
        raise Erro(400, "ação desconhecida")
    if caminho == "/api/pulso":
        db.pulso(d.get("agente", "?"), d.get("nota", ""))
        return {"ok": True}
    if caminho == "/api/projetos":
        db.projeto_novo(d["nome"], d.get("descricao", ""))
        return {"ok": True}
    if caminho == "/api/recomendar":
        return cerebro.recomendar(d.get("descricao", ""), db.cotas(), db.placar())
    if caminho == "/api/skills/otimizar":
        return skillcusto.otimizar(d.get("nome", ""))
    if caminho == "/api/skills":
        if d.get("confirmar") is not True:
            raise Erro(400, "confirmação obrigatória (confirmar: true)")
        {"ativar": skills.ativar, "desativar": skills.desativar}.get(d.get("acao"), lambda n: (_ for _ in ()).throw(Erro(400, "ação inválida")))(d.get("nome"))
        return {"ok": True}
    raise Erro(404, "rota inexistente")


class H(BaseHTTPRequestHandler):
    server_version = "Orquestra"

    def log_message(self, *a):
        pass

    def _host_ok(self):
        h = (self.headers.get("Host") or "").lower()
        return h in ("127.0.0.1:%d" % config.PORTA, "localhost:%d" % config.PORTA, "127.0.0.1", "localhost") or \
            re.match(r"^(127\.0\.0\.1|localhost):\d+$", h) is not None

    def _enviar(self, codigo, corpo, tipo="application/json; charset=utf-8"):
        if not isinstance(corpo, bytes):
            corpo = json.dumps(corpo, ensure_ascii=False).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(corpo)

    def _tratar(self, metodo):
        if not self._host_ok():
            return self._enviar(403, {"erro": "host não permitido"})
        u = urlparse(self.path)
        try:
            if u.path.startswith("/api/assistente/v1/"):
                from . import assistente
                rota = u.path.removeprefix("/api/assistente/v1/")
                token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                chamada = False
                try:
                    if metodo == "GET":
                        params = {k: v[0] for k, v in parse_qs(u.query).items()}
                    elif metodo == "POST":
                        if "json" not in (self.headers.get("Content-Type") or ""):
                            raise assistente.Falha(415, "use JSON")
                        n = int(self.headers.get("Content-Length") or 0)
                        if n > 10000:
                            raise assistente.Falha(413, "corpo grande demais")
                        params = json.loads(self.rfile.read(n) or b"{}")
                        if not isinstance(params, dict):
                            raise assistente.Falha(400, "corpo inválido")
                    else:
                        raise assistente.Falha(405, "método não permitido")
                    chamada = True
                    resposta, status = assistente.chamar(token, rota, metodo, params)
                    return self._enviar(status, resposta)
                except assistente.Falha as e:
                    if not chamada:
                        chave = assistente.chave_por_token(token)
                        assistente.auditar(chave["id"] if chave else None, rota, metodo, e.status)
                    return self._enviar(e.status, {"erro": e.mensagem})
                except (ValueError, TypeError):
                    chave = assistente.chave_por_token(token)
                    assistente.auditar(chave["id"] if chave else None, rota, metodo, 400)
                    return self._enviar(400, {"erro": "corpo inválido"})
                except Exception:
                    return self._enviar(500, {"erro": "erro interno"})
            if u.path in ("/api/custos.csv", "/api/custos.md") and metodo == "GET":
                qq = parse_qs(u.query)
                rel = custos.relatorio((qq.get("periodo") or ["semana"])[0], (qq.get("por") or ["modelo"])[0])
                return self._enviar(200, (custos.csv_texto(rel) if u.path.endswith("csv") else custos.markdown(rel)).encode(),
                                    ("text/csv" if u.path.endswith("csv") else "text/markdown") + "; charset=utf-8")
            if u.path == "/api/linha-do-tempo.md" and metodo == "GET":
                return self._enviar(200, timeline.markdown((parse_qs(u.query).get("dia") or [None])[0]).encode(), "text/markdown; charset=utf-8")
            if u.path.startswith("/api/"):
                if metodo == "GET":
                    return self._enviar(200, api_get_cache(u.path, u.query))
                org = self.headers.get("Origin")
                if org and not re.match(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$", org):
                    raise Erro(403, "origem não permitida")
                if "json" not in (self.headers.get("Content-Type") or ""):
                    raise Erro(415, "use Content-Type: application/json")
                n = int(self.headers.get("Content-Length") or 0)
                if n > 1_000_000:
                    raise Erro(413, "corpo grande demais")
                dados = json.loads(self.rfile.read(n) or b"{}")
                limpar_cache_get()
                return self._enviar(200, api_post(u.path, dados))
            if metodo != "GET":
                raise Erro(405, "método não permitido")
            rel = "index.html" if u.path in ("/", "") else u.path.lstrip("/")
            arq = os.path.normpath(os.path.join(config.pasta_web(), rel))
            if not arq.startswith(config.pasta_web() + os.sep) or not os.path.isfile(arq):
                raise Erro(404, "não encontrado")
            with open(arq, "rb") as f:
                return self._enviar(200, f.read(), (mimetypes.guess_type(arq)[0] or "application/octet-stream") + "; charset=utf-8")
        except Erro as e:
            self._enviar(e.codigo, {"erro": e.msg})
        except PermissionError as e:
            self._enviar(403, {"erro": str(e)})
        except (KeyError, ValueError, TypeError) as e:
            self._enviar(400, {"erro": str(e.args[0] if e.args else e)})
        except Exception as e:  # noqa
            self._enviar(500, {"erro": "erro interno: %s" % e})

    def do_GET(self):
        self._tratar("GET")

    def do_POST(self):
        self._tratar("POST")


def vigias_em_loop():
    while True:
        rodar_vigias()
        time.sleep(30)


_limpeza = {"em": 0.0}


def _limpar_de_6_em_6h():
    if time.time() - _limpeza["em"] > 6 * 3600:
        _limpeza["em"] = time.time()
        db.limpar_pulsos()


def rodar_vigias():
    """Cada vigia isolado: um transcrito apagado no meio da leitura (corrida rara) não pula os outros."""
    for nome, f in etapas_vigias():
        try:
            f()
        except FileNotFoundError:
            pass                  # sessão apagada entre listar e ler: a próxima volta (30 s) já não a vê
        except Exception as e:
            print("vigia %s falhou:" % nome, e, file=sys.stderr)


def etapas_vigias():
    from . import lancar, despacho, ocioso, esquecidos, familia_pos_deploy, pos_merge, teto, calibrar_nivel, custo
    return (("projeto", lambda: time.time() - projeto._cache["quando"] > 120 and projeto.atualizar()),
              ("freio-gate", autopiloto.vigiar_gate),
              ("desperdicio", desperdicio.verificar), ("teto-orquestrador", lambda: teto.verificar(min_intervalo=300)), ("precos", custo.verificar_frescor), ("orcamento", lambda: orcamento.verificar(min_intervalo=300)), ("melhorias", melhorias.rodada_diaria),
              ("limpeza", _limpar_de_6_em_6h), ("esperas-orfas", lancar.limpar_esperas), ("despacho", despacho.vigiar), ("ocioso", ocioso.vigiar), ("esquecidos", esquecidos.vigiar),
              ("familias-pos-deploy", familia_pos_deploy.vigiar),
              ("pos-merge", pos_merge.vigiar),
              ("triagem", triagem.vigiar),
              ("calibrar-nivel", calibrar_nivel.vigiar),
              ("custo-placar", lambda: time.time() - db._custos_placar["quando"] > 1800 and db.atualizar_custos_placar()))


def status_em_loop(primeiro_status=None):
    """Situação dos trabalhos a cada ≤ 60 s (arquivo status.json e Visão)."""
    while True:
        try:
            trabalhos.gravar_json()
        except Exception as e:
            print("status falhou:", e, file=sys.stderr)
        finally:
            if primeiro_status:
                primeiro_status.set()
                primeiro_status = None
        time.sleep(30)


def coletar_em_loop(primeira_coleta=None):
    while True:
        try:
            transcritos.atualizar(intervalo_varredura=300)
            executores.sincronizar()
            coletores.coletar_tudo_uma_vez()
        except Exception as e:  # nunca morre
            print("coleta falhou:", e, file=sys.stderr)
        finally:
            if primeira_coleta:
                primeira_coleta.set()
                primeira_coleta = None
        time.sleep(config.INTERVALO_COLETA)


def autopiloto_em_loop():
    while True:
        try:
            autopiloto.rodada()
        except Exception as e:
            print("autopiloto falhou:", e, file=sys.stderr)
        time.sleep(60)


def disparar_limpeza_worktrees():
    script = os.path.join(config.pasta_logs_codex(), "zelador", "limpa-worktrees-auto.sh")
    if os.path.isfile(script):
        subprocess.run([script], check=False)


def limpeza_worktrees_em_loop(dormir=time.sleep, intervalo=3600, vezes=None):
    """Dispara de hora em hora; o intervalo de 24 h é da trava do próprio script (limpeza.ultima)."""
    while vezes is None or vezes > 0:
        if vezes is not None:
            vezes -= 1
        try:
            disparar_limpeza_worktrees()
        except Exception as e:
            print("limpeza de worktrees falhou:", e, file=sys.stderr)
        dormir(intervalo)


class Servidor(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        """A tela desistiu antes da resposta (BrokenPipe/ConnectionReset): normal, não enche o log com traceback."""
        e = sys.exc_info()[1]
        if isinstance(e, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def aquecer(rotas=("/api/visao", "/api/tarefas", "/api/status", "/api/hierarquia", "/api/projeto", "/api/skills",
                   "/api/custos?periodo=semana&por=modelo", "/api/metricas"), pausa=0):
    """Na partida: calcula as rotas mais usadas em 2º plano, para nem o 1º pedido da tela esperar."""
    for r in rotas:
        if pausa:
            time.sleep(pausa)
        caminho, _, query = r.partition("?")
        try:
            api_get_cache(caminho, query)
        except Exception as e:
            print("[cache] aquecer %s falhou: %s" % (r, e), file=sys.stderr)


def criar(porta=None):
    return Servidor((config.HOST, porta if porta is not None else config.PORTA), H)


LOG_MAX = 5 * 1024 * 1024


def aparar_log(caminho=None, maximo=LOG_MAX, manter=512 * 1024):
    """Na partida: log acima de `maximo` fica só com a cauda (`manter` bytes). O launchd abre o arquivo em modo append."""
    caminho = caminho or os.path.join(config.casa_orquestra(), "logs", "servidor.log")
    try:
        if os.path.getsize(caminho) <= maximo:
            return False
        with open(caminho, "rb") as f:
            f.seek(-manter, 2)
            cauda = f.read()
        with open(caminho, "r+b") as f:
            f.write(b"[log aparado na partida]\n" + cauda[cauda.find(b"\n") + 1:])
            f.truncate()
        return True
    except OSError:
        return False


def _apos(eventos, alvo):
    for evento in eventos:
        evento.wait()
    alvo()


def main():
    aparar_log()
    srv = criar()
    primeira_coleta = threading.Event()
    primeiro_status = threading.Event()
    threading.Thread(target=coletar_em_loop, args=(primeira_coleta,), daemon=True).start()
    threading.Thread(target=aovivo.loop, daemon=True).start()
    threading.Thread(target=_apos, args=((primeira_coleta,), vigias_em_loop), daemon=True).start()
    threading.Thread(target=status_em_loop, args=(primeiro_status,), daemon=True).start()
    threading.Thread(target=autopiloto_em_loop, daemon=True).start()
    threading.Thread(target=limpeza_worktrees_em_loop, daemon=True).start()
    threading.Thread(target=processos.encerrar_em_loop, daemon=True).start()
    threading.Thread(target=_apos, args=((primeira_coleta, primeiro_status), lambda: aquecer(pausa=2)), daemon=True).start()
    print("Orquestra em http://%s:%d" % (config.HOST, config.PORTA), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
