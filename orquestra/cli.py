"""CLI `orq`: o quadro comum para Claude, Codex e o orquestrador."""
import argparse
import csv
import json
import os
import subprocess
import sys
from datetime import datetime

from . import config, db, skills, cerebro
from .modelos import SOL


def _quando(t):
    return datetime.fromtimestamp(t).strftime("%d/%m %H:%M") if t else "—"


def _ler_brief(v):
    if v and os.path.isfile(v):
        with open(v, encoding="utf-8", errors="replace") as f:
            return f.read()
    return v or ""


def _eu():
    return os.environ.get("ORQ_AGENTE", "orquestrador")


def _ler_json(caminho):
    if caminho == "-":
        return json.loads(sys.stdin.read())
    with open(os.path.expanduser(caminho), encoding="utf-8") as f:
        return json.load(f)


def _dur(s):
    if s is None:
        return "—"
    return "%ds" % s if s < 60 else "%dmin" % (s // 60) if s < 3600 else "%dh%02d" % (s // 3600, s % 3600 // 60)


def _ao_vivo():
    """Pede ao servidor (tem o histórico de CPU); sem servidor, tira uma fotografia local."""
    import urllib.request
    if os.environ.get("ORQUESTRA_HOME") or os.environ.get("ORQUESTRA_DB"):
        from . import aovivo
        return aovivo.AMOSTRADOR.amostrar()
    try:
        with urllib.request.urlopen("http://127.0.0.1:4747/api/ao-vivo", timeout=3) as r:
            return json.loads(r.read())
    except Exception:
        from . import aovivo
        return aovivo.AMOSTRADOR.amostrar()


def _status_do_servidor(fixadas):
    """O servidor já tem as ~5.000 sessões do app em cache: responde em milissegundos o que a CLI leva 2–3 s para ler do zero.
    None (calcula local) com banco de teste/cópia (ORQUESTRA_DB) ou sem servidor."""
    if os.environ.get("ORQUESTRA_DB") or os.environ.get("ORQUESTRA_HOME"):
        return None
    import urllib.parse
    import urllib.request
    try:
        q = "?" + urllib.parse.urlencode({"fixadas": ",".join(sorted(fixadas))}) if fixadas else ""
        with urllib.request.urlopen("http://127.0.0.1:%d/api/status%s" % (config.PORTA, q), timeout=5) as r:
            d = json.loads(r.read())
        return d if isinstance(d, dict) and "trabalhos" in d else None
    except Exception:
        return None


def montar(tudo=False):
    p = argparse.ArgumentParser(prog="orq", description="Quadro comum de orquestração (Claude + Codex).")
    s = p.add_subparsers(dest="cmd", required=True)

    ch = s.add_parser("chave").add_subparsers(dest="sub", required=True)
    ch_n = ch.add_parser("criar"); ch_n.add_argument("--nome", required=True); ch_n.add_argument("--escopos", default=None); ch_n.add_argument("--expira")
    ch.add_parser("listar")
    ch_r = ch.add_parser("revogar"); ch_r.add_argument("id", type=int)
    ch_a = ch.add_parser("auditoria"); ch_a.add_argument("id", type=int, nargs="?")
    s.add_parser("mcp")
    s.add_parser("pendentes")
    mu = s.add_parser("muse").add_subparsers(dest="sub", required=True)
    mu_a = mu.add_parser("aprovar"); mu_a.add_argument("id", type=int)

    ef = s.add_parser("encerrar-fundo", help="encaminha para o encerrar-fundo instalado")
    ef.add_argument("args", nargs=argparse.REMAINDER)

    t = s.add_parser("tarefa", help="cria e acompanha tarefas").add_subparsers(dest="sub", required=True)
    n = t.add_parser("nova"); n.add_argument("titulo"); n.add_argument("--nivel", type=int, default=2)
    n.add_argument("--projeto", default=""); n.add_argument("--brief", default=""); n.add_argument("--executor", default="")
    n.add_argument("--tipo", default=""); n.add_argument("--quando-sobrar", "--nao-urgente", dest="quando_sobrar", action="store_true")
    g = t.add_parser("pegar"); g.add_argument("id", type=int); g.add_argument("--agente", default=None); g.add_argument("--forcar", action="store_true")
    f = t.add_parser("feita"); f.add_argument("id", type=int); f.add_argument("--resultado", default=""); f.add_argument("--agente")
    f.add_argument("--tokens-in", type=int, default=0); f.add_argument("--tokens-out", type=int, default=0); f.add_argument("--modelo")
    rv = t.add_parser("revisada"); rv.add_argument("id", type=int); rv.add_argument("--por", default="orquestrador"); rv.add_argument("--forcar", action="store_true")
    vo = t.add_parser("voltou"); vo.add_argument("id", type=int); vo.add_argument("--motivo", required=True)
    vp = t.add_parser("voltou-pr"); vp.add_argument("pr", type=int); vp.add_argument("--motivo", required=True); vp.add_argument("--origem", required=True, choices=["bloquear", "ajuste"])
    gt = t.add_parser("gate"); gt.add_argument("id", type=int); gt.add_argument("--falhou", action="store_true")
    b = t.add_parser("bloqueada"); b.add_argument("id", type=int); b.add_argument("--motivo", required=True); b.add_argument("--agente"); b.add_argument("--tipo", choices=TIPOS_BLOQUEIO)
    b.add_argument("--espera", default="", help="o que destrava: dono, data:AAAA-MM-DD ou tarefa:M (sem isto, indefinida)")
    e = t.add_parser("etapa"); e.add_argument("id", type=int); e.add_argument("texto")
    pz = t.add_parser("pausar"); pz.add_argument("id", type=int); pz.add_argument("--motivo", required=True)
    rt = t.add_parser("retomar"); rt.add_argument("id", type=int)
    cf = t.add_parser("cancelar-fila"); cf.add_argument("id", type=int)
    tc = t.add_parser("cancelar"); tc.add_argument("ids", nargs="+", type=int); tc.add_argument("--motivo", required=True)
    l = t.add_parser("lista"); l.add_argument("--estado", choices=db.ESTADOS); l.add_argument("--projeto"); l.add_argument("--json", action="store_true")
    tp = t.add_parser("pronta"); tp.add_argument("id", type=int); tp.add_argument("--dir", required=True)
    tp.add_argument("--peso", required=True, choices=["leve", "pesado"]); tp.add_argument("--modelo", default=SOL)
    tp.add_argument("--projeto", default=""); tp.add_argument("--brief", help="arquivo com o brief atualizado (troca o texto da tarefa)")
    pm = tp.add_mutually_exclusive_group()
    pm.add_argument("--pr", type=int); pm.add_argument("--pr-novo", action="store_true")
    tp.add_argument("--branch"); tp.add_argument("--resultado"); tp.add_argument("--urgente", action="store_true")

    m = s.add_parser("msg", help="envia uma mensagem"); m.add_argument("para"); m.add_argument("texto"); m.add_argument("--de", default=None)
    ms = s.add_parser("msgs", help="lista mensagens"); ms.add_argument("--agente", default=None); ms.add_argument("--todas", action="store_true")

    c = s.add_parser("cota", help="consulta ou informa a cota de um agente"); c.add_argument("agente", nargs="?"); c.add_argument("--usado", type=float)
    c.add_argument("--renova", default=None); c.add_argument("--janela-h", type=float, default=None); c.add_argument("--json", default=None, metavar="ARQUIVO")
    ci = s.add_parser("cotas-informar"); ci.add_argument("arquivo", help="arquivo JSON ou - para stdin: {plan:{windows:[{label,percentUsed,resetsAt}]}}")
    s.add_parser("cotas", help="mostra as cotas dos agentes")
    ex = s.add_parser("executor", help="mostra o estado do executor"); ex.add_argument("--json", action="store_true"); ex.add_argument("--fila", type=int)

    pl = s.add_parser("pulso"); pl.add_argument("--agente", default=None); pl.add_argument("nota", nargs="?", default="")

    pj = s.add_parser("projeto", help="lista e consulta projetos").add_subparsers(dest="sub", required=True)
    pn = pj.add_parser("novo"); pn.add_argument("nome"); pn.add_argument("--descricao", default="")
    pj.add_parser("lista")
    pv = pj.add_parser("ver"); pv.add_argument("nome", nargs="?", default=None); pv.add_argument("--json", action="store_true")

    pr = s.add_parser("processo"); pr.add_argument("acao", choices=["pausar", "retomar", "encerrar"]); pr.add_argument("pid"); pr.add_argument("--sim", action="store_true")
    lt = s.add_parser("linha-do-tempo"); lt.add_argument("--dia", default=None); lt.add_argument("--md", action="store_true"); lt.add_argument("--json", action="store_true")
    es = s.add_parser("esperar"); es.add_argument("--falha", action="store_true"); es.add_argument("--merge", action="store_true")
    es.add_argument("--feita", action="append"); es.add_argument("--pr", type=int, action="append"); es.add_argument("--arquivo", action="append"); es.add_argument("--padrao", action="append")
    es.add_argument("--travada", action="store_true"); es.add_argument("--timeout", default="55m")
    lc = s.add_parser("lancar", help="lança uma tarefa no Codex"); lc.add_argument("executor", choices=["codex"]); lc.add_argument("--brief", required=True)
    lc.add_argument("--modelo", default=SOL); lc.add_argument("--dir", required=True); lc.add_argument("--titulo"); lc.add_argument("--projeto", default="")
    lc.add_argument("--forcar", action="store_true")
    lc.add_argument("--substitui", type=int, help="tarefa nova/bloqueada N que esta relançamento substitui")
    lc.add_argument("--peso", choices=["leve", "pesado"]); lc.add_argument("--urgente", action="store_true")
    modo = lc.add_mutually_exclusive_group()
    modo.add_argument("--pr-novo", action="store_true"); modo.add_argument("--pr", type=int); modo.add_argument("--leitura", action="store_true")
    lc.add_argument("--branch"); lc.add_argument("--resultado"); lc.add_argument("--avisar"); lc.add_argument("--esperar", action="store_true")
    lc.add_argument("--sandbox", choices=["read-only", "workspace-write", "danger-full-access"])
    lc.add_argument("--motivo-acesso")
    lc.add_argument("--descartar-local", action="store_true", help="guarda e limpa mudanças locais no worktree do PR")
    vg = s.add_parser("vagas", help="mostra as vagas e tarefas em espera"); vg.add_argument("--json", action="store_true")
    ts = s.add_parser("teste", help="espera vaga de teste e roda o comando: orq teste -- node --test arquivo"); ts.add_argument("comando", nargs=argparse.REMAINDER)
    jb = s.add_parser("jobs"); jb.add_argument("--json", action="store_true"); jb.add_argument("--encerrar-vencidos", action="store_true"); jb.add_argument("--seco", action="store_true")
    ew = s.add_parser("_esperar-vaga"); ew.add_argument("id", type=int)
    fl = s.add_parser("_finalizar-lancamento"); fl.add_argument("id"); fl.add_argument("rc", type=int)
    bf = s.add_parser("brief").add_subparsers(dest="sub", required=True)
    bn = bf.add_parser("novo"); bn.add_argument("--titulo", required=True); bn.add_argument("--nivel", type=int, default=2); bn.add_argument("--projeto", default=""); bn.add_argument("--saida"); bn.add_argument("--mecanico", action="store_true"); bn.add_argument("--tipo", default="")
    bv = bf.add_parser("validar"); bv.add_argument("arquivo")
    dr = s.add_parser("diario"); dr.add_argument("linha"); dr.add_argument("--arquivo")
    tr = s.add_parser("triar", help="fecha o que tem prova (PR mesclado etc.) e lista o resto para o dono"); tr.add_argument("--simular", action="store_true"); tr.add_argument("--sem-avisar", action="store_true")
    ml_cmd = s.add_parser("melhorias")
    ml_cmd.set_defaults(estado=None, json=False)
    ml = ml_cmd.add_subparsers(dest="sub")
    ma = ml.add_parser("analisar"); mg = ma.add_mutually_exclusive_group(); mg.add_argument("--dia", action="store_true"); mg.add_argument("--semana", action="store_true"); ma.add_argument("--simular", action="store_true")
    mmed = ml.add_parser("medir", help="mede o efeito dos cartões aplicados/feitos há N dias"); mmed.add_argument("--dias", type=int, default=2); mmed.add_argument("--forcar", action="store_true"); mmed.add_argument("--json", action="store_true")
    msen = ml.add_parser("sentinela", help="confere recorrência e suspeitas por lote"); msen.add_argument("--simular", action="store_true")
    ml.add_parser("sincronizar", help="alinha o estado das aprovadas ao da tarefa (feita, cancelada, sumida)")
    ml.add_parser("relancar", help="tenta de novo lançar as aprovadas de risco baixo paradas (máx. 3)")
    mlst = ml.add_parser("lista"); mlst.add_argument("--estado", choices=["sugerida", "aplicada", "aprovada", "recusada", "feita"]); mlst.add_argument("--json", action="store_true")
    m1 = s.add_parser("melhoria").add_subparsers(dest="sub", required=True)
    for nome in ("aprovar", "recusar", "feita"):
        x = m1.add_parser(nome); x.add_argument("id", type=int)
    mapl = m1.add_parser("aplicada"); mapl.add_argument("id", type=int); mapl.add_argument("--artefato", required=True); mapl.add_argument("--uso", required=True)
    mm = m1.add_parser("metrica", help="troca a métrica do cartão e recalcula a linha de base"); mm.add_argument("id", type=int); mm.add_argument("metrica")
    mm.add_argument("--dias", help="dias AAAA-MM-DD da linha de base, separados por vírgula"); mm.add_argument("--linha-base", type=float)
    mm.add_argument("--meta", type=float); mm.add_argument("--meta-fator", type=float, help="meta = linha de base × fator")
    mn = m1.add_parser("nova"); mn.add_argument("--problema", required=True); mn.add_argument("--evidencia", default=""); mn.add_argument("--proposta", default="")
    mn.add_argument("--metrica", default=""); mn.add_argument("--meta", type=float); mn.add_argument("--linha-base", type=float); mn.add_argument("--base-em", help="AAAA-MM-DD")
    mn.add_argument("--aplicada", action="store_true", help="cadastra aplicada com evidência de artefato e uso")
    mn.add_argument("--causa"); mn.add_argument("--artefato"); mn.add_argument("--uso")
    mn.add_argument("--ganho", default=""); mn.add_argument("--custo", default=""); mn.add_argument("--executor", default="Sonnet"); mn.add_argument("--risco", default="baixo")
    pc = s.add_parser("pendentes-conferir", help="confere a seção Pendente da PASSAGEM com PRs e tarefas"); pc.add_argument("arquivo"); pc.add_argument("--aplicar", action="store_true")
    s.add_parser("pr-parados", help="PRs abertos parados (só leitura)"); s.add_parser("prs-mesclados-abertos", help="tarefas abertas ligadas a PR mesclado (só leitura)")
    fp = s.add_parser("familias-pos-deploy", help="famílias esperando conferência no ar"); fp.add_argument("--json", action="store_true")
    s.add_parser("fila"); dz = s.add_parser("desperdicio"); dz.add_argument("--json", action="store_true")
    ap = s.add_parser("autopiloto"); ap.add_argument("acao", nargs="?", choices=["destravar"])
    pc = s.add_parser("placar"); pc.add_argument("--json", action="store_true")
    pm = s.add_parser("pos-merge", help="recoleta defeitos pós-merge (GitHub só leitura)")
    pm.add_argument("--reconstruir", action="store_true", help="limpa os resultados e reinicia a coleta")
    retr = s.add_parser("retrabalho"); retr.add_argument("--dias", type=int, default=7); retr.add_argument("--json", action="store_true")
    retr.add_argument("--reconstruir", action="store_true"); retr.add_argument("--aplicar", action="store_true")
    ex = s.add_parser("executores"); ex.add_argument("--json", action="store_true"); ex.add_argument("--limite", type=int, default=15)
    st_ = s.add_parser("status", help="mostra as sessões em andamento"); st_.add_argument("--json", action="store_true"); st_.add_argument("--fixadas", default="", help="ids (local_… ou CLI) das sessões fixadas, separados por vírgula")
    ar_ = s.add_parser("arquivada"); ar_.add_argument("sessao"); ar_.add_argument("--motivo", default="")
    s.add_parser("arquivador-erro", help="anota o erro de uma rodada do arquivador (aparece no cartão Arquivador)").add_argument("linha")
    s.add_parser("ponte").add_argument("--json", action="store_true")
    rd = s.add_parser("resumo-dia"); rd.add_argument("--json", action="store_true")
    es = s.add_parser("esperando"); es.add_argument("--json", action="store_true")
    av = s.add_parser("ao-vivo"); av.add_argument("--json", action="store_true")
    zl = s.add_parser("zelador", help="triagem do Ao vivo para o zelador (JSON: fantasmas, decisao, mensagem)")
    zl.add_argument("--fixadas", default="", help="ids local_… das sessões fixadas, separados por vírgula")
    zl.add_argument("--avisados", default=os.path.expanduser("~/.orquestra-zelador-avisados"))
    sc = s.add_parser("skills"); sc.add_argument("acao", nargs="?", choices=["custo"]); sc.add_argument("--semana", action="store_true")
    sc.add_argument("--mes", action="store_true"); sc.add_argument("--json", action="store_true")
    cu = s.add_parser("custos", help="resume os custos por período"); cg = cu.add_mutually_exclusive_group(); cg.add_argument("--dia", action="store_true"); cg.add_argument("--semana", action="store_true"); cg.add_argument("--mes", action="store_true")
    cu.add_argument("--por", default="modelo", choices=["projeto", "tarefa", "modelo", "agente"]); cu.add_argument("--json", action="store_true")
    cu.add_argument("--csv", action="store_true"); cu.add_argument("--md", action="store_true")
    pc = s.add_parser("precos", help="vigência e modelos sem preço vistos nos últimos 7 dias"); pc.add_argument("--json", action="store_true")
    ct = s.add_parser("custo-total"); ctg = ct.add_mutually_exclusive_group()
    ctg.add_argument("--dia", action="store_true"); ctg.add_argument("--semana", action="store_true"); ctg.add_argument("--mes", action="store_true")
    ct.add_argument("--json", action="store_true"); ct.add_argument("--por", choices=["classe", "tarefa"], default="classe")
    s.add_parser("teto").add_argument("--json", action="store_true")
    se_ = s.add_parser("sessao", help="data, hora e paradas do zelador para iniciar uma sessão"); se_.add_argument("--marcar", action="store_true", help="grava a data de hoje como rodada diária do zelador")
    s.add_parser("rendimento").add_argument("--json", action="store_true")
    mt = s.add_parser("metricas"); mt.add_argument("--json", action="store_true")
    sk = s.add_parser("skill"); sk.add_argument("acao", choices=["ativar", "desativar"]); sk.add_argument("nome")

    r = s.add_parser("recomendar"); r.add_argument("descricao"); r.add_argument("--json", action="store_true")
    cn = s.add_parser("calibrar-nivel"); cn.add_argument("--json", action="store_true")
    cn.add_argument("--csv", metavar="ARQ"); cn.add_argument("--reconstruir", action="store_true")
    if not tudo:
        essenciais = {"tarefa", "msg", "msgs", "status", "lancar", "teste", "executor", "vagas", "cotas", "cota", "custos", "precos", "projeto"}
        s.metavar = "{" + ",".join(sorted(essenciais)) + "}"
        s._choices_actions = [acao for acao in s._choices_actions if acao.dest in essenciais]
        p.epilog = "Use orq --help-all para ver todos os comandos."
    return p


TIPOS_BLOQUEIO = ("acesso", "dono", "dependencia", "cota", "externo", "incompleto")


def main(argv=None, out=None):
    out = out or sys.stdout
    P = lambda *a, **k: print(*a, file=out, **k)
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["--help-all"]:
        montar(tudo=True).print_help(file=out)
        return 0
    a = montar().parse_args(argv)
    try:
        if not config.projetos() and (a.cmd in ("pr-parados", "prs-mesclados-abertos", "metricas") or
                                    (a.cmd == "projeto" and a.sub == "ver") or
                                    (a.cmd == "melhorias" and a.sub == "lista")):
            P("não configurado: veja docs/ADVANCED.md")
            return 0
        if a.cmd == "teste":
            from . import teste
            return teste.rodar(a.comando[1:] if a.comando[:1] == ["--"] else a.comando)
        elif a.cmd == "encerrar-fundo":
            return subprocess.run(["encerrar-fundo", *a.args]).returncode
        elif a.cmd == "mcp":
            from . import mcp_servidor
            mcp_servidor.main()
        elif a.cmd == "chave":
            from . import assistente
            if a.sub == "criar":
                escopos = None if a.escopos is None else [x.strip() for x in a.escopos.split(",")]
                P(assistente.criar_chave(a.nome, escopos, a.expira))
            elif a.sub == "listar":
                with db.conectar() as con:
                    for x in con.execute("SELECT id,prefixo,nome,escopos,expira_em,revogada,criado FROM assistente_chaves ORDER BY id"):
                        P(json.dumps(dict(x), ensure_ascii=False))
            elif a.sub == "revogar":
                with db.conectar() as con:
                    cur = con.execute("UPDATE assistente_chaves SET revogada=1 WHERE id=?", (a.id,))
                P("chave revogada" if cur.rowcount else "chave inexistente")
            else:
                with db.conectar() as con:
                    q = "SELECT id,chave_id,quando,rota,metodo,status,pedido_por,corpo,resultado FROM assistente_auditoria"
                    rows = con.execute(q + (" WHERE chave_id=?" if a.id else "") + " ORDER BY id DESC LIMIT 100", (a.id,) if a.id else ())
                    for x in rows:
                        P(json.dumps(dict(x), ensure_ascii=False))
        elif a.cmd == "pendentes":
            with db.conectar() as con:
                for x in con.execute("SELECT id,acao,alvo,pedido_por,criado FROM assistente_pedidos WHERE estado='pendente' ORDER BY id"):
                    P(json.dumps(dict(x), ensure_ascii=False))
                for x in con.execute("SELECT id,tarefa_id,pedido_por,criado FROM assistente_retestes WHERE estado='pendente' ORDER BY id"):
                    P(json.dumps(dict(x), ensure_ascii=False))
        elif a.cmd == "muse":
            with db.conectar() as con:
                x = con.execute("SELECT * FROM assistente_pedidos WHERE id=? AND estado='pendente'", (a.id,)).fetchone()
            if not x:
                raise ValueError("pedido pendente inexistente")
            if x["acao"] == "pausar":
                db.tarefa_pausar(int(x["alvo"]), x["motivo"])
            elif x["acao"] == "cancelar":
                db.tarefa_cancelar([int(x["alvo"])], x["motivo"])
            elif x["acao"] == "aprovar_melhoria":
                from . import melhorias
                m = melhorias._get(int(x["alvo"]))
                if m["estado"] != "sugerida":
                    raise ValueError("melhoria já decidida")
                tid = db.tarefa_nova("Melhoria #%d: %s" % (m["id"], m["problema"][:90]), melhorias._nivel_lancamento(m),
                                    m["projeto"] or "orquestra", m["executor"], melhorias._brief_melhoria(m), "melhoria")
                db.tarefa_bloqueada(tid, "aguarda decisão de lançamento do dono", espera="dono")
                with db.conectar() as con:
                    con.execute("UPDATE melhorias SET estado='aprovada', aprovada_por='dono', tarefa_id=?, atualizado=? WHERE id=?",
                                (tid, db.agora(), m["id"]))
            else:
                raise ValueError("ação requer execução manual do dono: %s" % x["acao"])
            with db.conectar() as con:
                con.execute("UPDATE assistente_pedidos SET estado='aprovado' WHERE id=?", (a.id,))
            P("pedido %d aprovado" % a.id)
        elif a.cmd == "tarefa":
            if a.sub == "pronta":
                from . import despacho
                r = despacho.preparar(a.id, a.dir, a.peso, a.modelo, a.projeto, a.pr, a.pr_novo, a.branch, a.resultado, a.urgente,
                                     brief=open(a.brief, encoding="utf-8").read() if a.brief else None)
                if r.get("aviso"):
                    print(r["aviso"], file=sys.stderr)
                P("tarefa %d pronta para Codex" % a.id)
            elif a.sub == "cancelar":
                db.tarefa_cancelar(a.ids, a.motivo); P("%d tarefa(s) cancelada(s)" % len(a.ids))
            elif a.sub == "cancelar-fila":
                from . import lancar
                lancar.cancelar_fila(a.id); P("fila da tarefa %d cancelada" % a.id)
            elif a.sub == "nova":
                executor_claude = any(x in a.executor.lower() for x in ("sonnet", "haiku", "opus"))
                if executor_claude and (a.titulo.startswith("Executar brief") or a.tipo.lower() in {"codigo", "conserto", "script"}):
                    print("aviso: execução no Claude; pela regra do dono (02/12) vai para o Codex: orq lancar codex --brief … --dir …", file=sys.stderr)
                P(db.tarefa_nova(a.titulo, a.nivel, a.projeto, a.executor, _ler_brief(a.brief), a.tipo, a.quando_sobrar))
            elif a.sub == "pegar":
                db.tarefa_pegar(a.id, a.agente or os.environ.get("ORQ_AGENTE", ""), a.forcar)
                P("tarefa %d pega" % a.id)
            elif a.sub == "etapa":
                db.tarefa_etapa(a.id, a.texto); P("etapa da tarefa %d: %s" % (a.id, a.texto))
            elif a.sub == "pausar":
                db.tarefa_pausar(a.id, a.motivo); P("tarefa %d pausada" % a.id)
            elif a.sub == "retomar":
                db.tarefa_retomar(a.id); P("tarefa %d retomada" % a.id)
            elif a.sub == "feita":
                est = db.tarefa_feita(a.id, a.resultado, a.agente, a.tokens_in, a.tokens_out, a.modelo)
                P("tarefa %d %s" % (a.id, "aguardando revisão (orq tarefa revisada %d)" % a.id if est == "aguardando" else "feita"))
                from . import custo
                P(custo.resumo(db.tarefa(a.id))["texto"])
            elif a.sub == "revisada":
                db.tarefa_revisada(a.id, a.por, a.forcar); P("tarefa %d revisada → feita" % a.id)
            elif a.sub == "voltou":
                db.tarefa_voltou(a.id, a.motivo); P("tarefa %d voltou ao executor" % a.id)
            elif a.sub == "voltou-pr":
                tid = db.pr_voltou(a.pr, a.motivo, a.origem)
                P("PR #%d voltou: %s" % (a.pr, "tarefa #%d" % tid if tid else "órfão"))
            elif a.sub == "gate":
                db.tarefa_gate(a.id, a.falhou); P("gate da tarefa %d: %s" % (a.id, "FALHOU" if a.falhou else "passou"))
            elif a.sub == "bloqueada":
                ag = a.agente or os.environ.get("ORQ_AGENTE", "")
                executor = ag.startswith("codex-") or bool(os.environ.get("ORQ_TAREFA"))
                if executor and a.tipo in (None, "incompleto"):
                    print("trabalho incompleto não é bloqueio: continue iterando até o critério de pronto; "
                          "bloqueie só por motivo externo (--tipo acesso|dono|dependencia|cota|externo)", file=sys.stderr)
                    return 3
                motivo = "[%s] %s" % (a.tipo, a.motivo) if a.tipo else a.motivo
                db.tarefa_bloqueada(a.id, motivo, a.agente, a.espera); P("tarefa %d bloqueada" % a.id)
            else:
                ts = db.tarefas(a.estado, a.projeto)
                if a.json:
                    P(json.dumps(ts, ensure_ascii=False, indent=1))
                else:
                    for x in ts:
                        P("#%-4d %-9s N%d %-14s %-12s %s" % (x["id"], x["estado"], x["nivel"], x["agente"] or "—", x["projeto"] or "—", x["titulo"]))
        elif a.cmd == "msg":
            P("mensagem %d enviada" % db.msg(a.de or _eu(), a.para, a.texto))
        elif a.cmd == "msgs":
            for x in reversed(db.msgs(a.agente, nao_lidas=not a.todas, marcar=bool(a.agente and not a.todas))):
                P("[%s] %s → %s: %s" % (_quando(x["criado"]), x["de"], x["para"], x["texto"]))
        elif a.cmd == "cota":
            if a.json:
                from . import cotas as cotas_mod
                ags = cotas_mod.informar(_ler_json(a.json)); P("cotas informadas: %s" % ", ".join(ags))
            else:
                if not a.agente or a.usado is None:
                    raise ValueError("use: orq cota <agente> --usado N [--renova DATA] [--janela-h H], ou --json ARQUIVO")
                db.cota_registrar(a.agente, a.usado, a.renova, "informado", a.janela_h); P("cota de %s: %.0f%% usado" % (a.agente, a.usado))
        elif a.cmd == "cotas-informar":
            from . import cotas as cotas_mod
            ags = cotas_mod.informar(_ler_json(a.arquivo)); P("cotas informadas: %s" % ", ".join(ags))
        elif a.cmd == "cotas":
            from . import cotas as cotas_mod
            cs = db.cotas()
            if not cs:
                P("sem cotas registradas (as IAs informam com `orq cota` ou `orq cotas-informar`)")
            for c in cs:
                P("%-34s usado %5.1f%%  disponível %5.1f%%  renova %s (em %s h)  %s%s%s" % (
                    cotas_mod.nome(c["agente"]), c["usado_pct"], c["disponivel_pct"], _quando(c["renova_em"]), c["horas_ate_renovar"],
                    c["texto_ritmo"],
                    "  ⚠ VAI ESTOURAR" if c["estoura"] else "",
                    "  [%s%s %s%% há %s%s]" % ("estimado; " if c["origem"] == "estimado" else "zerou na renovação; " if c["resetou"] else "", "real" if c["origem"] in ("estimado", "real") else "confirmado", c["confirmado_pct"],
                                                  cotas_mod.idade_texto(c["idade_leitura_s"]), ", leitura velha" if c["leitura_velha"] else "")
                    + ("  [%s, lida há %s%s; previsão só informa]" % ("ao vivo" if "ao-vivo" in str(c.get("fonte")) else "fonte rollout",
                                                               cotas_mod.idade_texto(c["idade_leitura_s"]), ", BLOQUEADO" if c.get("bloqueado") else "")
                       if c["agente"] == "codex" else "")))
        elif a.cmd == "executor":
            from . import executor
            d, _ = executor.decidir(a.fila)
            P(json.dumps(d, ensure_ascii=False) if a.json else "%s — %s" % (d["decisao"], d["motivo"]))
        elif a.cmd == "pulso":
            db.pulso(a.agente or _eu(), a.nota); P("pulso de %s" % (a.agente or _eu()))
        elif a.cmd == "projeto":
            if a.sub == "novo":
                db.projeto_novo(a.nome, a.descricao); P("projeto %s" % a.nome)
            elif a.sub == "ver":
                from . import projeto
                d = projeto.atualizar(a.nome)
                if a.json:
                    P(json.dumps(d, ensure_ascii=False, indent=1))
                else:
                    P("erro: %s" % d["erro"] if d["erro"] else "%s: %d PR(s) abertos" % (a.nome or config.projeto().get("nome", "projeto"), len(d["prs"])))
                    for p in d["prs"]:
                        P("#%-4d %-10s %-32s %s" % (p["numero"], p["gate"].upper(), p["ramo"][:32], p["titulo"][:60]))
                    for r in d["deploys"][:5]:
                        P("deploy %-10s %-14s %s" % (r["resultado"], r["workflow"][:14], r["titulo"][:60]))
            else:
                for x in db.projetos():
                    P("%-24s %s  %s" % (x["nome"], x["tarefas"] or "", x["descricao"]))
        elif a.cmd == "processo":
            from . import acoes
            r = {"pausar": acoes.pausar, "retomar": acoes.retomar}.get(a.acao, lambda i: acoes.encerrar(i, a.sim))(a.pid)
            P("%s: pid %d, %d processo(s)" % (r["acao"], r["pid"], r["processos"]))
        elif a.cmd == "linha-do-tempo":
            from . import timeline
            P(json.dumps(timeline.dia(a.dia), ensure_ascii=False, indent=1) if a.json else timeline.markdown(a.dia))
        elif a.cmd == "esperar":
            from . import esperar
            if len(a.arquivo or []) != len(a.padrao or []):
                P("ERRO: --arquivo e --padrao devem formar pares")
                return 1
            cod, linha = esperar.esperar(a.falha, a.merge, a.feita, a.travada, esperar.parse_timeout(a.timeout),
                                        prs=a.pr, arquivos=list(zip(a.arquivo or [], a.padrao or [])))
            P(linha)
            return cod
        elif a.cmd == "lancar":
            from . import lancar
            if a.sandbox == "danger-full-access" and not (a.motivo_acesso or "").strip():
                print("orq: --sandbox danger-full-access exige --motivo-acesso TEXTO", file=sys.stderr)
                return 2
            r = lancar.lancar(a.brief, a.modelo, a.dir, a.titulo, a.projeto, a.forcar, a.peso, a.urgente,
                              a.pr_novo, a.branch, a.pr, a.leitura, a.resultado, a.avisar, a.sandbox,
                              lancador_pid=os.getpid() if a.esperar else None, substitui=a.substitui,
                              motivo_acesso=a.motivo_acesso, descartar_local=a.descartar_local)
            if r.get("aviso"):
                print(r["aviso"], file=sys.stderr)
            P("na fila: posição %d (%s; %d rodando)" % (r["posicao"], r["peso"], r["rodando"]) if r.get("fila") else
              "tarefa %d · codex %s · pid %d · log %s" % (r["tarefa"], r["modelo"], r["pid"], r["log"]))
            if a.esperar:
                P(lancar.esperar_resultado(r["tarefa"]))
                P(r["resultado"])
        elif a.cmd == "_esperar-vaga":
            from . import lancar
            lancar.esperar_vaga(a.id)
        elif a.cmd == "_finalizar-lancamento":
            from . import lancar
            lancar.finalizar(int(a.id.lstrip("O")), a.rc)
        elif a.cmd == "vagas":
            from . import lancar
            v = lancar.vagas()
            if a.json:
                P(json.dumps(v, ensure_ascii=False))
            else:
                P(" ".join(v["vagas"]))
                from . import despacho
                quadro = despacho.contagem()
                P("quadro: %d Codex com brief sem despacho (`orq tarefa pronta N --dir … --peso …` ou cancele); %d sem brief" %
                  (quadro["quadro"], quadro["sem_brief"]))
                c = v["carga"]
                P("carga 1m %s · 5m %s · memória livre %s" %
                  ("indisponível" if c["1m"] is None else "%.1f" % c["1m"],
                   "indisponível" if c["5m"] is None else "%.1f" % c["5m"],
                   "indisponível" if c["memoria_livre_pct"] is None else "%.1f%%" % c["memoria_livre_pct"]))
                if v["fora_do_codex"]:
                    P("fora do Codex: " + ", ".join(v["fora_do_codex"]))
                if v["freio"]:
                    P("freio: " + v["freio"])
                P("ocioso: última ação " + v["ocioso"])
                for x in v["rodando"]:
                    P("pid %d · %s · %s · %s · %s · há %s%s" % (x["pid"], x["modelo"], x["peso"], "#%s %s" % (x["tarefa"], x["titulo"]) if x["tarefa"] else x["titulo"], x["chat"], _dur(x["ha_segundos"]), " [acesso total]" if x["acesso_total"] else ""))
                for x in v["fila"]:
                    P("fila %d · %s · #%d %s · há %s%s" % (x["posicao"], x["prioridade"], x["tarefa"], x["titulo"], _dur(x["ha_segundos"]), " [acesso total]" if x["acesso_total"] else ""))
                from . import executor
                d, curto = executor.decidir()
                P("executor: %s (%s)" % (d["decisao"], curto))
        elif a.cmd == "jobs":
            from . import processos
            if a.encerrar_vencidos:
                rs = processos.encerrar_vencidos(seco=a.seco)
                for r in rs:
                    P("%s pid %d · %s · log parado há %s · %s" % ("encerraria" if r["encerrar"] and a.seco else "encerrado" if r["encerrar"] else "não encerra",
                                                                  r["pid"], r["comando"][:80], _dur(r["parado_s"]), r["motivo"]))
                if not rs:
                    P("nenhum job vencido")
                return 0
            js = processos.jobs()
            if a.json:
                P(json.dumps(js, ensure_ascii=False))
            else:
                for j in js:
                    marcas = [m for m, ok in (("solto", j["solto"]), ("vencido", j["vencido"])) if ok]
                    if j.get("espera_filho"):
                        marcas.append("espera filho %s" % j["espera_filho"])
                    elif j.get("encerra_em_s") is not None:
                        marcas.append("encerra em ~%s" % _dur(j["encerra_em_s"]))
                    P("pid %d · ppid %d · há %s · %s · log %s%s%s" % (
                        j["pid"], j["ppid"], _dur(j["idade_s"]), j["cwd"] or "cwd ?",
                        j["log"] or "sem log", " parado há %s" % _dur(j["log_parado_s"]) if j["log"] else "",
                        " · " + ", ".join(marcas) if marcas else ""))
                    P("   " + j["comando"][:120])
                if not js:
                    P("nenhum job em segundo plano")
        elif a.cmd == "brief":
            from . import brief
            if a.sub == "novo":
                txt = brief.novo(a.titulo, a.nivel, a.projeto, a.mecanico, a.tipo)
                if a.saida:
                    with open(os.path.expanduser(a.saida), "w", encoding="utf-8") as f:
                        f.write(txt)
                    P("brief criado em %s" % a.saida)
                else:
                    P(txt)
            else:
                with open(a.arquivo, encoding="utf-8") as f:
                    v = brief.validar(f.read())
                P("OK: brief completo" if v["ok"] else "INCOMPLETO: seções ausentes %s; %d campo(s) [PREENCHER]" % (v["secoes_ausentes"] or "nenhuma", v["por_preencher"]))
                return 0 if v["ok"] else 1
        elif a.cmd == "diario":
            from . import brief
            P("diário: %s" % brief.diario(a.linha, a.arquivo))
        elif a.cmd == "triar":
            from . import triagem
            r = triagem.triar(simular=a.simular, avisar=not a.sem_avisar)
            P("%s: %d tarefa(s) fecham por regra, %d ficam, %d melhoria(s) recusadas" % ("SIMULAÇÃO" if a.simular else "triagem", len(r["fechadas"]), len(r["restam"]), len(r["melhorias"])))
            for tid, acao, motivo in r["fechadas"]:
                P("  #%d %s: %s" % (tid, acao, motivo))
            for mid, motivo in r["melhorias"]:
                P("  melhoria #%d recusada: %s" % (mid, motivo))
            for d, ch in r["grupos"].items():
                P("  lista para %s: %d item(ns) %s" % (d, len(ch), " ".join(ch[:triagem.MAX_LISTA])))
        elif a.cmd == "melhorias":
            from . import melhorias
            if a.sub == "analisar":
                novas = melhorias.analisar("semana" if a.semana else "dia", simular=a.simular)
                P("%d sugestão(ões) nova(s)" % len(novas))
                for m in novas:
                    P("#%-3s [%.0f] %s\n   ↳ %s" % (m["id"] or "sim", m["prioridade"], m["problema"], m["proposta"]))
                if not a.semana and not a.simular:
                    for m in melhorias.medir():
                        P("efeito #%-3d %s" % (m["id"], m["efeito"]))
            elif a.sub == "sincronizar":
                ms = melhorias.sincronizar()
                P("%d melhoria(s) alinhada(s)" % len(ms))
                for i, e in ms:
                    P("#%-3d → %s" % (i, e))
            elif a.sub == "relancar":
                rs = melhorias.relancar()
                P("%d melhoria(s) tentada(s)" % len(rs))
                for i, antiga, nova in rs:
                    P("#%-3d tarefa %d → %s" % (i, antiga, "nova #%d" % nova if nova else "falhou (ver pausa e alertas)"))
            elif a.sub == "medir":
                med = melhorias.medir(a.dias, forcar=a.forcar)
                if a.json:
                    P(json.dumps(med, ensure_ascii=False, indent=1))
                for m in ([] if a.json else med):
                    P("#%-3d %-13s base %s → %s (meta %s) · %s · %s" % (m["id"], m["efeito"], m["linha_base"], m["efeito_valor"], m["meta"], m["metrica"], m["problema"][:60]))
                if not a.json:
                    r = melhorias.resumo_efeito()
                    P("%d funcionaram · %d não · %d voltaram · %d provável ok · %d sem métrica · %d sem medida · %d não mensuráveis · %d aguardando" % (r["funcionou"], r["nao_funcionou"], r["voltou"], r["sem_recorrencia"], r["sem_metrica"], r["sem_medida"], r["nao_mensuravel"], r["aguardando"]))
            elif a.sub == "sentinela":
                from . import sentinela
                r = sentinela.rodar(simular=a.simular)
                P("%d voltaram · %d sem recorrência · %d aguardando · %d suspeitas" % (r["voltou"], r["sem_recorrencia"], r["aguardando"], r["suspeitas"]))
                for m in r["mudancas"]:
                    P("#%d %s → %s: %s" % (m["id"], m["chave"], m["efeito"], m["nota"]))
            else:
                ls = melhorias.lista(a.estado)
                if a.json:
                    P(json.dumps(ls, ensure_ascii=False, indent=1))
                else:
                    abertas = [m for m in ls if m["estado"] in ("sugerida", "aprovada", "aplicada") and not m["decisao_dono"]]
                    decisoes = [m for m in ls if m["decisao_dono"]]
                    feitas = [m for m in ls if m["estado"] in ("feita", "desinstalada")]
                    sem = sum((m["efeito"] in ("sem_medida", "nao_mensuravel") and not melhorias.tem_medida(m)) or m["efeito_nota"] == "sem leitura em 7 dias" for m in feitas)
                    P("%d em andamento · Precisa de você (%d) · %d feitas (%d funcionou, %d não funcionou) · %d sem métrica [PROBLEMA]" %
                      (len(abertas), len(decisoes), len(feitas), sum(m["efeito"] == "funcionou" for m in feitas),
                       sum(m["efeito"] == "nao_funcionou" for m in feitas), sem))
                    P("%d aprovadas pelo dono · %d auto (tarefa criada) · %d aplicadas" %
                      (sum(m["aprovada_por"] == "dono" for m in ls), sum(m["aprovada_por"] == "auto" for m in ls),
                       sum(m["estado"] == "aplicada" for m in ls)))
                for m in ([] if a.json else [x for x in ls if x["estado"] in ("sugerida", "aprovada", "aplicada") and not x["decisao_dono"]]):
                    rotulo = ("aprovada pelo dono" if m["aprovada_por"] == "dono" else "auto (tarefa criada)" if m["aprovada_por"] == "auto" else "aprovada (origem desconhecida)") if m["estado"] == "aprovada" else m["estado"]
                    P("#%-3d %-26s %-13s [%.0f] %s  (%s · %s)" % (m["id"], rotulo, m["efeito"] or "-", m["prioridade"], m["problema"], m["executor"], m["risco"]))
                if not a.json:
                    P("Precisa de você (%d)" % len(decisoes))
                    for m in decisoes:
                        P("#%-3d %s: %s" % (m["id"], m["problema"], m["decisao_dono"]))
        elif a.cmd == "melhoria":
            from . import melhorias
            if a.sub == "aprovar":
                P("melhoria %d aprovada → tarefa %d" % (a.id, melhorias.aprovar(a.id)))
            elif a.sub == "recusar":
                melhorias.recusar(a.id); P("melhoria %d recusada" % a.id)
            elif a.sub == "feita":
                melhorias.feita(a.id); P("melhoria %d feita" % a.id)
            elif a.sub == "aplicada":
                m = melhorias.aplicada(a.id, a.artefato, a.uso); P("melhoria %d %s" % (a.id, m["estado"]))
            elif a.sub == "metrica":
                m = melhorias.definir_metrica(a.id, a.metrica, a.dias.split(",") if a.dias else None, a.linha_base, a.meta, a.meta_fator)
                P("melhoria %d: %s · base %s · meta %s · %s" % (a.id, m["metrica"], m["linha_base"], m["meta"], m["efeito"]))
            else:
                if a.aplicada and (not a.artefato or not a.uso):
                    raise ValueError("--aplicada exige --artefato e --uso")
                nova = melhorias._s(melhorias.chave_manual(a.problema, a.causa), a.problema, a.evidencia, a.proposta, a.ganho, a.custo, a.executor, a.risco, 5.0)
                nova.update(metrica=a.metrica, meta=a.meta, linha_base=a.linha_base,
                            linha_base_em=datetime.strptime(a.base_em, "%Y-%m-%d").timestamp() if a.base_em else None,
                            artefato=a.artefato, uso=a.uso)
                i = melhorias.registrar(nova, "manual", "aplicada" if a.aplicada else None)
                P("melhoria %s" % (i if i else "já existe (mesma chave)"))
        elif a.cmd == "pendentes-conferir":
            from . import esquecidos
            itens = esquecidos.conferir_pendentes(a.arquivo)
            for st, texto, prova, _ in itens:
                P("%-9s %s  (%s)" % (st, texto, prova or "sem referência"))
            if a.aplicar:
                P("removidos: %d" % esquecidos.aplicar_pendentes(a.arquivo, itens))
        elif a.cmd == "pr-parados":
            from . import esquecidos
            r = esquecidos.prs_parados()
            for x in r:
                P("PR #%d parado há %dh: %s" % (x["pr"], int(x["horas"]), x["motivo"]))
            P("PRs abertos parados: %d" % len(r))
        elif a.cmd == "prs-mesclados-abertos":
            from . import esquecidos
            r = esquecidos.tarefas_de_pr_mesclado(esquecidos._gh_prs("merged", "number,mergedAt,mergeCommit"))
            for t, pr in r:
                P("tarefa #%d [%s] ligada ao PR #%d MERGED: %s" % (t["id"], t["estado"], pr["number"], t["titulo"][:80]))
            P("tarefas abertas ligadas a PR mesclado: %d" % len(r))
        elif a.cmd == "familias-pos-deploy":
            from . import familia_pos_deploy
            r = familia_pos_deploy.listar()
            if a.json:
                P(json.dumps(r, ensure_ascii=False))
            else:
                for x in r:
                    P("tarefa #%d PR #%d %s [%s]: %s" % (x["tarefa_id"], x["pr"], x["familia"], x["estado"], x["etapa"]))
                P("famílias esperando: %d" % len(r))
        elif a.cmd == "fila":
            from . import orcamento
            fl = orcamento.fila()
            for t in fl:
                P("#%-4d EM ESPERA  %s\n   ↳ %s" % (t["id"], t["titulo"], t["espera"]))
            if not fl:
                P("nenhuma tarefa em espera por orçamento")
        elif a.cmd == "autopiloto":
            from . import autopiloto
            d = autopiloto.destravar() if a.acao == "destravar" else autopiloto.estado()
            P("autopiloto: %s; religadas sem progresso: %d" % ("freio" if d["freio"] else "liberado", d["seguidas"]))
        elif a.cmd == "desperdicio":
            from . import desperdicio
            ach = desperdicio.analisar(__import__("orquestra.coletores", fromlist=["x"]).claude_sessoes())
            if a.json:
                P(json.dumps(ach, ensure_ascii=False, indent=1))
            for x in ([] if a.json else ach):
                P("%s (%s): %s" % (x["projeto"], x["modelo"], x["sugestao"]))
            if not ach and not a.json:
                P("sem desperdício detectado (limite: >15 leituras/testes em 10 min no nível 3)")
        elif a.cmd == "placar":
            rs = db.placar(custo_ao_vivo=True)
            if a.json:
                P(json.dumps(rs, ensure_ascii=False, indent=1))
            for r in ([] if a.json else rs):
                P("N%d %-18s %-16s %-9s total %-3d primeira %-3d voltou %-3d quebrou %-3d defeito 7d %s (+%s prov.) · em observação %d · custo médio %s" % (
                    r["nivel"], r["modelo"] or "?", r["executor"] or "—", r["tipo"] or "—", r["total"], r["primeira"] or 0,
                    r["voltou"] or 0, r["quebrou"] or 0, "—" if r["defeito_7d"] is None else str(r["defeito_7d"]), "—" if r["hotfix_provavel_7d"] is None else str(r["hotfix_provavel_7d"]),
                    r["em_observacao"] or 0, "—" if r["custo_medio_brl"] is None else "R$ %.2f" % r["custo_medio_brl"]))
            if not rs and not a.json:
                P("placar vazio: nenhuma tarefa revisada ainda")
            if not a.json:
                P("órfãos: %d PRs voltaram sem tarefa ligada" % db.pr_orfaos())
                import time as _t
                for r in db.placar_executores(_t.time() - 7 * 86400):
                    P("executores (7 d) %-22s %-28s %3d tarefas · %d feitas · %d bloqueadas · %d rodando · ≈ R$ %.2f" % (
                        r["modelo"] or "?", r["executor"] or "—", r["total"], r["feitas"] or 0, r["bloqueadas"] or 0, r["rodando"] or 0, r["brl"] or 0))
        elif a.cmd == "pos-merge":
            from . import pos_merge
            if a.reconstruir:
                P("reconstrução preparada para %d repositório(s); rode `orq pos-merge` para coletar (máx. 60 chamadas gh por rodada)" % pos_merge.reconstruir())
            else:
                P(json.dumps(pos_merge.coletar(), ensure_ascii=False, indent=1))
        elif a.cmd == "retrabalho":
            if a.dias < 1 or (a.aplicar and not a.reconstruir):
                raise ValueError("use --dias >= 1; --aplicar exige --reconstruir")
            if a.reconstruir:
                from . import retrabalho as retrabalho_mod
                r = retrabalho_mod.reconstruir(a.dias, a.aplicar)
                P(json.dumps(r, ensure_ascii=False, indent=1) if a.json else
                  "reconstruído: %d retornos; por executor: %s; órfãos: %d\n%s" % (r["total"], r["por_executor"], r["orfaos"], r["nota"]))
            else:
                r = db.retrabalho(a.dias)
                if a.json:
                    P(json.dumps(r, ensure_ascii=False, indent=1))
                else:
                    for campo in ("modelo", "tipo"):
                        for item in r[campo]:
                            P("%s %-24s total %d voltaram %d (%.1f%%) motivos: %s" % (
                                campo, item["nome"], item["total"], item["voltaram"], item["percentual"],
                                "; ".join(m["texto"] for m in item["motivos"])))
                    P("órfãos: %d" % r["orfaos"])
        elif a.cmd == "status":
            import time as _t
            from . import trabalhos
            t0 = _t.perf_counter()
            fix = set(x for x in a.fixadas.split(",") if x)
            r = _status_do_servidor(fix) or trabalhos.status(fixadas=fix)
            trabalhos.registrar_tempo_status(_t.perf_counter() - t0)       # meta < 1 s; aparece no cartão Arquivador
            if a.json:
                P(json.dumps(r, ensure_ascii=False, indent=1))
            else:
                P("  ".join("%s %d" % (k.replace("_", " "), v) for k, v in r["contagem"].items() if v))
                for t in r["trabalhos"]:
                    P("%-15s %-6s %s%s" % (t["estado"].upper(), ("#%d" % t["pr"]["numero"]) if t["pr"] else "—", t["titulo"][:70], "  [arquivar: %s]" % t["arquivar_motivo"] if t["arquivar"] else ""))
        elif a.cmd == "arquivada":
            from . import trabalhos
            trabalhos.registrar_arquivada(a.sessao, a.motivo)
            P("registrado")
        elif a.cmd == "arquivador-erro":
            from . import trabalhos
            trabalhos.registrar_erro_arquivador(a.linha)
            P("erro anotado")
        elif a.cmd == "ponte":
            from . import ponte
            r = ponte.sincronizar()
            if r is None:
                return 0                      # sem token no Keychain: não faz nada e sai calado
            if a.json:
                P(json.dumps(r, ensure_ascii=False))
            elif r["erro"]:
                print("orq ponte: %s" % r["erro"], file=sys.stderr)
                return 1
            else:
                P("ponte: foto enviada, %d comando(s) aplicado(s)" % r["comandos"])
        elif a.cmd == "executores":
            from . import executores
            r = executores.sincronizar()
            ts = [t for t in db.tarefas() if t.get("auto")][:a.limite]
            if a.json:
                P(json.dumps({"sincronizacao": r, "tarefas": ts}, ensure_ascii=False, indent=1))
            else:
                P("sincronizado: %(novas)d nova(s), %(atualizadas)d atualizada(s) (%(subagentes)d subagentes, %(codex)d rollouts do Codex)" % r)
                for t in ts:
                    P("#%-4d %-10s %-18s %-9s %s\n      ↳ mãe %s · %s tok · ≈ R$ %s · %s" % (
                        t["id"], t["estado"], (t["modelo"] or "?")[:18], datetime.fromtimestamp(t["iniciado"]).strftime("%d/%m %H:%M") if t["iniciado"] else "—",
                        t["titulo"][:70], (t["sessao_mae"] or "—")[:8], t["tokens_in"] + t["tokens_out"] + t["tokens_cache"], "%.2f" % t["custo_brl"] if t["custo_brl"] is not None else "—",
                        (t["resultado"] or "").splitlines()[0][:80] if t["resultado"] else "sem resultado"))
        elif a.cmd in ("resumo-dia", "esperando"):
            from . import painel
            itens = _ao_vivo()["itens"]
            r = painel.resumo_dia(itens) if a.cmd == "resumo-dia" else painel.esperando(itens)
            if a.json:
                P(json.dumps(r, ensure_ascii=False, indent=1))
            elif a.cmd == "resumo-dia":
                for l in r["linhas"]:
                    P(l)
            else:
                for w in r:
                    P("%s — parada há %s\n   “%s”\n   %s" % (w["titulo"], _dur(w["parada_s"]), w["frase"][:150], w["link"] or "(o app não conhece o id desta sessão)"))
                pa = db.paradas()
                for proj, g in pa.items():
                    P("%s — paradas:" % proj)
                    for x in g["itens"]:
                        P("   #%d [%s] há %s · %s%s" % (x["id"], x["tipo"].replace("_", " "), "%dd" % (x["idade_s"] // 86400) if x["idade_s"] >= 86400 else _dur(x["idade_s"]), x["titulo"][:70], " · " + x["motivo"][:100] if x["motivo"] else ""))
                    if g["mais"]:
                        P("   +%d" % g["mais"])
                if not r and not pa:
                    P("ninguém esperando você")
        elif a.cmd == "zelador":
            from . import painel
            P(json.dumps(painel.triagem_zelador(_ao_vivo()["itens"], [x for x in a.fixadas.split(",") if x], a.avisados), ensure_ascii=False, indent=1))
        elif a.cmd == "ao-vivo":
            snap = _ao_vivo()
            if not config.projetos() and not snap["itens"] and not a.json:
                P("sem sessões ativas")
                return 0
            if a.json:
                P(json.dumps(snap, ensure_ascii=False, indent=1))
            else:
                r = snap["resumo"]
                P("ativas %d · travadas %d · esperando dono %d · pausadas %d · falhas %d  (energia: %s)" % (
                    r["ativa"], r["travada"], r["esperando_dono"], r["pausada"], r["falhou"], snap.get("energia", "?")))
                for i in snap["itens"]:
                    P("%-16s %-15s N%d cpu %-5s %-9s %s\n   ↳ %s | etapa: %s" % (
                        i["id"], i["estado"].upper(), i["nivel"], i["cpu"] if i["cpu"] is not None else "—",
                        _dur(i["tempo_s"]), (i["titulo"] or i["nome"])[:70], i["motivo"], (i["etapa_agente"] or i["etapa"] or "—")[:90]))
        elif a.cmd == "custos":
            from . import custos, transcritos
            transcritos.atualizar()
            rel = custos.relatorio("mes" if a.mes else "semana" if a.semana else "dia", a.por)
            if a.json:
                P(json.dumps(rel, ensure_ascii=False, indent=1))
            elif a.csv:
                P(custos.csv_texto(rel), end="")
            elif a.md:
                P(custos.markdown(rel), end="")
            else:
                P("Custos (%s) — ESTIMATIVA, equivalente a preço de API: R$ %.2f  · Claude %.2f · Codex %.2f (%.1f%% do ciclo atual; %.1f pts no período) · máquina %.2f · CI %.2f" % (
                    rel["periodo"], rel["total_brl"], rel["partes"]["claude"], rel["partes"]["codex"], rel["codex"]["cota_pct"], rel["codex"]["pontos_periodo"], rel["partes"]["maquina"], rel["partes"]["ci"]))
                P("repricing, não é economia: R$ %.2f; veja orq custo-total" % rel["economia_vs_orquestrador"])
                from . import rendimento
                P(rendimento.linha(rel["rendimento"]))
                for g in rel["agrupado"][:12]:
                    P("  %-44s R$ %9.2f   in %-10d out %-9d cache-leit %-12d cache-esc %d" % (g["chave"][:44], g["brl"], g["tin"], g["tout"], g["cache_leitura"], g["cache_escrita"]))
                for al in rel["alertas"]:
                    P("⚠ " + al)
        elif a.cmd == "precos":
            from . import custo, custos, transcritos
            transcritos.atualizar()
            rel = custos.relatorio("semana")
            r = {**custo.frescor(), "modelos_sem_preco_7_dias": rel["sem_preco"]}
            if a.json:
                P(json.dumps(r, ensure_ascii=False, indent=1))
            else:
                P("Vigência: %s · idade: %s · limite: %d dias · fonte: %s" % (
                    r["vigencia"] or "desconhecida", "%d dias" % r["dias"] if r["dias"] is not None else "desconhecida", r["limite_dias"], r["fonte"]))
                P("Modelos sem preço vistos nos últimos 7 dias: " + (", ".join(r["modelos_sem_preco_7_dias"]) or "nenhum"))
        elif a.cmd == "custo-total":
            from . import custo_total
            rel = custo_total.relatorio("mes" if a.mes else "dia" if a.dia else "semana", a.por)
            P(json.dumps(rel, ensure_ascii=False, indent=1) if a.json else custo_total.texto(rel))
        elif a.cmd == "teto":
            from . import teto
            r = teto.resumo()
            if a.json:
                P(json.dumps(r, ensure_ascii=False, indent=1))
            else:
                for j in r["janelas"]:
                    P("%s: %.1f%% usado; ritmo %.1f %s (permitido %s); previsão %s%% ao renovar" %
                      (j["agente"], j["usado_pct"], j["ritmo_atual"], j["ritmo_unidade"],
                       j["ritmo_permitido"], j["previsao_fim_pct"]))
                P("Orquestrador hoje: %s%% dos pontos Claude (≈ R$ %.2f equivalente API, só comparação)" %
                  (r["parcela_orquestrador_pct"], r["orquestrador_dia_brl"]))
                for t in r["tarefas"]:
                    P("  #%d %s [Claude %s; Codex %s]: Claude 5 h %.2f%%, semanal %.2f%%; Codex semanal %.2f%% (≈ R$ %.2f equivalente API)" %
                      (t["id"], t["titulo"][:45], t["atribuicao"], t["atribuicao_codex"] or "—",
                       t["claude_5h_pct"], t["claude_semanal_pct"], t["codex_semanal_pct"], t["equivalente_api_brl"]))
                P("Alertados: %s" % (", ".join(r["alertados"]) or "nenhum"))
        elif a.cmd == "rendimento":
            from . import rendimento
            r = rendimento.calcular()
            if a.json:
                P(json.dumps(r, ensure_ascii=False, indent=1))
            else:
                P("Rendimento da assinatura — ESTIMATIVA, ciclo semanal atual")
                for nome in ("claude", "codex"):
                    x = r[nome]
                    P("%s: %s%% da cota usada; equivalente API %s" % (nome.capitalize(), x["cota_usada_pct"] if x["cota_usada_pct"] is not None else "—",
                      "R$ %.2f" % x["equivalente_api_brl"] if x["equivalente_api_brl"] is not None else "indisponível"))
                    P("  1 ponto vale %s; 100%% vale %s; plano no ciclo %s" % tuple(
                        "R$ %.2f" % x[k] if x[k] is not None else "informe o valor do plano" if k == "custo_assinatura_ciclo_brl" else "indisponível"
                        for k in ("brl_por_ponto", "api_se_100pct", "custo_assinatura_ciclo_brl")))
                    P("  rendimento %s; projetado %s; sobra %s%% (%s)" % (
                        "%.1f×" % x["rendimento_x"] if x["rendimento_x"] is not None else "indisponível",
                        "%.1f×" % x["rendimento_real_x"] if x["rendimento_real_x"] is not None else "indisponível",
                        x["sobra_pct"] if x["sobra_pct"] is not None else "—",
                        "R$ %.2f" % x["desperdicio_brl"] if x["desperdicio_brl"] is not None else "informe o valor do plano"))
                P(rendimento.linha(r))
        elif a.cmd == "metricas":
            from . import metricas
            m = metricas.resumo()
            if a.json:
                P(json.dumps(m, ensure_ascii=False, indent=1))
            for c in ([] if a.json else m["cartoes"]):
                P("%-46s %-10s atual %-8s meta %-18s %s" % (c["titulo"], c["estado"].upper(), c["atual"], c["meta"], c["serie"]))
        elif a.cmd == "skills" and a.acao == "custo":
            from . import skillcusto, transcritos
            transcritos.atualizar()
            r = skillcusto.relatorio("mes" if a.mes else "semana")
            if a.json:
                P(json.dumps(r, ensure_ascii=False, indent=1))
            else:
                P("Custo por skill (%s) — ESTIMATIVA · total Claude R$ %.2f" % (r["periodo"], r["total_claude_brl"]))
                for x in r["skills"][:20]:
                    P("%-34s usos %-3d carregar R$ %-7.2f guiado R$ %-8.2f (%.1f%% do gasto) R$/resultado %-8s → %s" % (
                        x["skill"][:34], x["usos"], x["brl_carregar"], x["brl_guiado"], x["pct_gasto"], x["custo_por_resultado"] if x["custo_por_resultado"] is not None else "—", x["acao"].upper()))
        elif a.cmd == "skills":
            for x in skills.listar():
                P("%-34s %s" % (x["nome"], "ativa" if x["ativa"] else "DESATIVADA"))
        elif a.cmd == "sessao":
            P(datetime.now().strftime("%Y-%m-%d\n%H:%M"))
            caminho = os.path.expanduser("~/.orquestra-zelador-paradas-dia")
            if a.marcar:
                with open(caminho, "w", encoding="utf-8") as f:
                    f.write(datetime.now().strftime("%Y-%m-%d") + "\n")
            try:
                with open(caminho, encoding="utf-8", errors="replace") as f:
                    conteudo = f.read().rstrip()
            except FileNotFoundError:
                conteudo = "(sem arquivo de paradas)"
            P(conteudo or "(sem paradas)")
        elif a.cmd == "skill":
            (skills.ativar if a.acao == "ativar" else skills.desativar)(a.nome)
            P("skill %s %s" % (a.nome, "ativada" if a.acao == "ativar" else "desativada (link movido, nada apagado)"))
        elif a.cmd == "recomendar":
            rec = cerebro.recomendar(a.descricao, db.cotas(), db.placar())
            if a.json:
                P(json.dumps(rec, ensure_ascii=False, indent=1))
            else:
                P("Nível %d · %s (%s)%s" % (rec["nivel"], rec["executor"], rec["modelo"], " · precisa do dono" if rec["dono"] else ""))
                P(rec["porque"])
        elif a.cmd == "calibrar-nivel":
            from . import calibrar_nivel
            if a.reconstruir:
                n = calibrar_nivel.reconstruir()
                calibrar_nivel.rotular()
                if not a.json:
                    P("%d decisões reconstruídas" % n)
            dados = calibrar_nivel.dataset()
            if a.csv:
                with open(a.csv, "w", newline="", encoding="utf-8") as f:
                    w = csv.DictWriter(f, fieldnames=dados["linhas"][0].keys() if dados["linhas"] else
                                       ("tarefa_id", "criado", "tipo", "nivel_sugerido", "nivel_usado", "confianca", "sinais", "conflitos", "rotulo", "rotulado_em", "motivo", "titulo"))
                    w.writeheader()
                    for linha in dados["linhas"]:
                        w.writerow({**linha, "sinais": json.dumps(linha["sinais"], ensure_ascii=False),
                                    "conflitos": json.dumps(linha["conflitos"], ensure_ascii=False)})
            if a.json:
                P(json.dumps(dados, ensure_ascii=False, indent=1))
            else:
                for nome in ("por_tipo", "por_palavra"):
                    P(nome + ":")
                    for chave, v in dados[nome].items():
                        P("  %s: n=%d certo=%.1f%% baixo=%.1f%% talvez_alto=%.1f%%" %
                          (chave, v["n"], v["certo_pct"], v["baixo_pct"], v["talvez_alto_pct"]))
                P("Candidatas a subir (n≥5): " + ", ".join(dados["candidatas_subir"]))
                P("Candidatas a descer (n≥5): " + ", ".join(dados["candidatas_descer"]))
    except (KeyError, ValueError, PermissionError, OSError) as e:
        print("orq: %s" % (e.args[0] if e.args else e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
