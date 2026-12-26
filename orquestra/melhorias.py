"""Analisador de melhorias (skill auto-melhoria): lê o que aconteceu e grava sugestões com evidência. Só sugere."""
import glob
import json
import math
import os
import re
import subprocess
import time
from collections import Counter
from datetime import datetime, timedelta

from . import aovivo, coletores, config, custo, db, efeito, projeto, skills
from .modelos import SOL

PERGUNTA_ESTADO = re.compile(r"\b(status|estado|como (est[aá]|anda)|j[aá] terminou|cad[eê]|andamento|em que p[eé]|deu certo)\b", re.I)
TRIVIAL = re.compile(r"^(ls|cd|pwd|cat|echo|git (status|log|diff|add|commit)|head|tail|sleep|true|which|open)\b")
ATRIBUICOES_INICIAIS = re.compile(r"^\s*(?:[A-Za-z_]\w*=(?:'[^']*'|\"[^\"]*\"|[^\s;&]+)\s*(?:(?:;|&&)\s*)?)+")
NIVEL_DO_EXECUTOR = {"haiku": 1, "sonnet": 2, "orquestrador": 3, "script": 0, "codex": 2}
# Marco da implantação do placar novo, em horário local do orquestrador.
PLACAR_NOVO_DESDE = datetime(2026, 12, 2, 20, 0).timestamp()
TITULOS_AUTOMATICOS = ("Ajuste do PR", "Melhoria #", "Revisão cruzada", "Revisão do PR")
DIAGNOSTICOS = ("voltou2:", "repetido-tarefa:", "repetido-cmd:", "skill-otimizar:")
with open(os.path.join(os.path.dirname(__file__), "..", "config", "melhorias_ignorar.json"), encoding="utf-8") as _f:
    COMANDOS_IGNORADOS = json.load(_f)["comandos"]


def _janela(periodo):
    dias = 7 if periodo == "semana" else 1
    return time.time() - dias * 86400, dias


def _s(chave, problema, evidencia, proposta, ganho, custo_, executor, risco, prioridade, projeto_nome="orquestra"):
    return {"chave": chave, "problema": problema, "evidencia": evidencia, "proposta": proposta, "ganho": ganho,
            "custo": custo_, "executor": executor, "risco": risco, "prioridade": prioridade, "projeto": projeto_nome}


def tem_medida(m):
    return bool(m["metrica"]) and isinstance(m["linha_base"], (int, float)) and math.isfinite(m["linha_base"])


def projeto_da_memoria(caminho):
    pasta = os.path.basename(os.path.dirname(os.path.dirname(caminho)))
    for cfg in config.projetos():
        for campo in ("fonte", "pasta"):
            raiz = cfg.get(campo)
            if raiz and os.path.abspath(os.path.expanduser(raiz)).replace(os.sep, "-") == pasta:
                return cfg["nome"]
    for cfg in config.projetos():
        if cfg["nome"] in pasta:
            return cfg["nome"]
    return "orquestra"


def projeto_da_melhoria(chave, evidencia="", con=None):
    if chave.startswith("feedback:"):
        nome = chave.split(":", 1)[1]
        for p in glob.glob(os.path.join(config.claude_home(), "projects", "*", "memory", "*.md")):
            if os.path.splitext(os.path.basename(p))[0] != nome and os.path.basename(p) != nome:
                try:
                    with open(p, encoding="utf-8", errors="replace") as f:
                        if skills.frontmatter(f.read(4000)).get("name") != nome:
                            continue
                except OSError:
                    continue
            destino = projeto_da_memoria(p)
            if destino != "orquestra":
                return destino
        return "orquestra"
    if chave.startswith("gate:"):
        return config.projeto().get("nome") or "orquestra"
    if chave.startswith("voltou2:") and con:
        ids = re.findall(r"#(\d+)", evidencia)
        if ids:
            row = con.execute("SELECT projeto FROM tarefas WHERE id=?", (ids[0],)).fetchone()
            if row and row[0]:
                return row[0]
    return "orquestra"


def _norm(txt):
    return re.sub(r"\d+", "N", " ".join(txt.lower().split()))[:80]


def normalizar_comando(cmd):
    if any(re.search(p, cmd, re.I) for p in COMANDOS_IGNORADOS):
        return None
    cmd = re.sub(r"\s*(?:2>&1\s*)?\|\s*(?:tail|head)\s+-\d+\s*$", "", cmd)
    cmd = re.sub(r"\bdate\s+\+%H[^;]*;\s*date\s+\+%F\b", "date +%F; date +%H", cmd)
    cmd = re.sub(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}:\d{2}(?::\d{2})?\b", "<data>", cmd)
    cmd = re.sub(r"(?<![/\w])\d{10,13}(?!\w)", "<data>", cmd)
    cmd = re.sub(r"(?<=:)\d{2,5}\b|(?<=--port )\d{2,5}\b", "<porta>", cmd)
    cmd = re.sub(r"/private/tmp/claude-[^\s;]+|/tmp/[^\s;]+|[^\s;]*(?:scratchpad|wt-\d+)[^\s;]*", "<caminho>", cmd, flags=re.I)
    cmd = re.sub(r"\blocal_[0-9a-f-]+\b|\b[0-9a-f]{8}-[0-9a-f-]{27,}\b", "<id>", cmd, flags=re.I)
    cmd = re.sub(r"\b[0-9a-f]{7,40}\b|(?<![/\w])\b(?:pid[=: ]*)?\d{4,}\b", "<id>", cmd, flags=re.I)
    cmd = " ".join(cmd.split())
    if re.match(r"(?:\S*/)?orq\s", cmd):      # já é um comando `orq`: sugerir "virar comando" não tem sentido
        return None
    if re.search(r"\bpgrep\b.*\bsleep\b", cmd):  # espera de vaga já coberta por `orq lancar codex`
        return None
    if re.search(r"--fixadas\b|(?:--ids?|--sess(?:ao|ion))\s+<[^>]+>|<ids>|\$\{?\w+", cmd, re.I):
        return None
    if len([w for w in cmd.split() if w not in ("<id>", "<caminho>") and not w.startswith("-")]) < 2:
        return None
    return cmd


def chave_manual(problema, causa=None):
    if causa:
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", causa):
            raise ValueError("--causa deve ser um slug minúsculo")
        return "causa:" + causa
    txt = problema.lower()
    txt = re.sub(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b|\b\d{4}-\d{2}-\d{2}\b", "<data>", txt)
    txt = re.sub(r"\b\d+[ªº°]?\b|\b(?:primeir[ao]|segund[ao]|terceir[ao]|quart[ao]|quint[ao]|sext[ao]|s[eé]tim[ao]|oitav[ao]|non[ao]|d[eé]cim[ao])\b", "<n>", txt)
    return "manual:" + " ".join(txt.split())[:80]


# ------------------------------------------------------------------ heurísticas
# "dose-reserva-3", "dose-reserva-3 (#522)": rodadas numeradas do mesmo trabalho, não tarefa braçal repetida
RODADA = re.compile(r"-N[a-z]?(?: \(#N[^)]*\))?$")


def h_trabalho_repetido(ini, dias):
    out = []
    cont = Counter(_norm(t["titulo"]) for t in db.tarefas() if t["criado"] >= ini and t["nivel"] <= 2 and not t.get("auto") and t.get("projeto") != "gate"
                   and not t["titulo"].startswith(TITULOS_AUTOMATICOS) and not re.match(r"^Ajuste .*\bPR #\d+", t["titulo"]))
    for titulo, n in cont.items():
        if n >= 3 and not RODADA.search(titulo):
            out.append(_s("repetido-tarefa:" + titulo, "Mesma tarefa criada %d× à mão" % n, "título normalizado: “%s” (%d vezes no período)" % (titulo, n),
                          "Virar script, comando `orq`, sonda ou função de app (skill analise-vira-funcao).", "%d× menos retrabalho por período" % n,
                          "baixo (script pequeno)", "Sonnet", "baixo", n * 2.0))
    cmds, sessoes, dias_vistos = Counter(), {}, {}
    for s in coletores.claude_sessoes(horas=24 * dias):
        for bruto, dia in _bash_do_transcript(s.get("arquivo"), com_dia=True):
            c = normalizar_comando(bruto)
            if c:
                cmds[c] += 1
                sessoes.setdefault(c, set()).add(s.get("id_completo") or s.get("arquivo"))
                dias_vistos.setdefault(c, set()).add(dia)
    for c, n in cmds.most_common(5):
        if n >= 10 and (len(sessoes[c]) >= 2 or len(dias_vistos[c]) >= 2):
            out.append(_s("repetido-cmd:" + c, "Comando rodado %d× nas sessões" % n, "`%s` (redigido), %d vezes" % (c, n),
                          "Criar um script/atalho (ou comando `orq`) para esse passo e usá-lo nos briefs.", "menos tokens e erro de digitação",
                          "baixo", "Haiku", "baixo", n * 1.5))
    return out


def _bash_do_transcript(arq, com_dia=False):
    if not arq:
        return []
    saida = []
    for l in coletores._cauda(arq, 524288).split("\n"):
        if '"Bash"' not in l or '"command"' not in l:
            continue
        try:
            o = json.loads(l)
            for x in o["message"]["content"]:
                if x.get("type") == "tool_use" and x.get("name") == "Bash":
                    c = ATRIBUICOES_INICIAIS.sub("", (x.get("input") or {}).get("command", "")).strip()
                    c = aovivo.ocultar(c, 90)
                    if len(c) >= 25 and not TRIVIAL.match(c):
                        dia = (o.get("timestamp") or "")[:10] or time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(arq)))
                        saida.append((c, dia) if com_dia else c)
        except (ValueError, KeyError, TypeError):
            continue
    return saida


def h_espera_sem_vigia(ini, dias):
    ms = [m for m in db.msgs(limite=500) if m["de"] == "dono" and m["criado"] >= ini and PERGUNTA_ESTADO.search(m["texto"])]
    if not ms:
        return []
    ex = " | ".join(aovivo.ocultar(m["texto"], 50) for m in ms[:3])
    return [_s("espera-sem-vigia", "O dono precisou perguntar o estado de tarefas (%d vez(es))" % len(ms), "mensagens do dono: %s" % ex,
               "Usar `orq esperar --feita/--falha/--travada` em segundo plano e o hook de pulso; avisar sozinho no fim do trabalho.",
               "o dono deixa de ter que perguntar", "baixo (comandos já existem)", "orquestrador", "baixo", 3.0 + len(ms))]


def h_barata_voltou(ini, dias):
    with db.conectar() as con:
        rows = con.execute("SELECT t.id, t.projeto, COUNT(*) AS n, GROUP_CONCAT(substr(r.motivo,1,80), char(31)) AS motivos FROM pr_retornos r JOIN tarefas t ON t.id=r.tarefa_id "
                           "WHERE r.quando>=? AND r.historico=0 AND t.auto=0 AND t.nivel IN (1,2) AND t.estado!='cancelada' "
                           "GROUP BY t.id HAVING n>=2 ORDER BY n DESC, t.id", (max(ini, PLACAR_NOVO_DESDE),)).fetchall()
    por_projeto = {}
    for r in rows:
        por_projeto.setdefault(r["projeto"] or "orquestra", []).append(r)
    out = []
    for destino, grupo in por_projeto.items():
        if len(grupo) < 2 and grupo[0]["n"] < 5:
            continue
        partes = []
        for r in grupo[:5]:
            motivos = Counter((r["motivos"] or "sem motivo").split("\x1f"))
            resumo = "; ".join("%s%s" % (motivo, " (%d×)" % n if n > 1 else "") for motivo, n in motivos.most_common(3))
            if len(motivos) > 3:
                resumo += "; +%d motivos" % (len(motivos) - 3)
            partes.append("#%d (%d×): %s" % (r["id"], r["n"], resumo))
        evidencia = "projeto %s: %s" % (destino, ", ".join(partes))
        chave = "voltou2:" + (destino + ":" if destino != "orquestra" else "")
        out.append(_s(chave, "%d tarefas voltaram da revisão" % len(grupo),
                      evidencia, "Revisar briefs, critérios de pronto e testes dos casos mais recorrentes; conferir o placar.",
                      "menos idas e vindas, menos tokens", "baixo", "orquestrador", "baixo", 6.0 + len(grupo), destino))
    return out


def h_cara_bracal(ini, dias):
    out = []
    bracais = [t for t in db.tarefas() if t["nivel"] == 3 and t["tipo"] in ("leitura", "script") and t["criado"] >= ini]
    if bracais:
        out.append(_s("caro-bracal", "%d tarefa(s) braçais feitas no nível 3" % len(bracais), "; ".join("#%d %s" % (t["id"], t["titulo"][:50]) for t in bracais[:4]),
                      "Descer essas tarefas para Haiku/script e revisar a regra do cérebro para esses termos.", "cota do orquestrador", "baixo", "orquestrador", "baixo", 4.0 + len(bracais)))
    desp = [e for e in db.eventos(500) if e["tipo"] == "desperdicio" and e["quando"] >= ini]
    if desp:
        out.append(_s("desperdicio-recorrente", "Detector de desperdício disparou %d× no período" % len(desp), desp[0]["texto"][:160],
                      "Mandar a varredura/leitura para Haiku desde o início; checar `orq desperdicio` antes de abrir sessão cara.", "economia no modelo caro",
                      "baixo", "orquestrador", "baixo", 5.0 + len(desp)))
    return out


def h_skill_sem_uso(ini, dias):
    usadas = set()
    for p in glob.glob(os.path.join(config.claude_home(), "projects", "*", "*.jsonl")):
        try:
            if os.path.getmtime(p) < time.time() - 7 * 86400 or os.path.basename(p) in config.ARQUIVOS_PROIBIDOS:
                continue
            with coletores._abrir(p, encoding="utf-8", errors="replace") as f:
                for l in f:
                    if '"name":"Skill"' in l or '"name": "Skill"' in l:
                        usadas.update(re.findall(r'"skill"\s*:\s*"([^"]+)"', l))
        except OSError:
            continue
    ativas = [s["nome"] for s in skills.listar() if s["ativa"]]
    sem = sorted(n for n in ativas if n not in usadas and n.split(":")[-1] not in usadas)
    if len(sem) < 3 or not usadas:
        return []
    return [_s("skills-sem-uso", "%d de %d skills ativas não foram usadas em 7 dias" % (len(sem), len(ativas)), "sem uso: " + ", ".join(sem[:15]) + ("…" if len(sem) > 15 else ""),
               "Desativar (reversível: `orq skill desativar`) ou reescrever a descrição das que nunca disparam; isso reduz o ruído de seleção.",
               "menos contexto carregado por sessão", "baixo (nada é apagado)", "orquestrador", "alto", 3.0)]


def h_cota_fora_do_ritmo(ini, dias):
    out = []
    for c in db.cotas():
        if c["acima_ritmo"]:
            out.append(_s("cota-ritmo:%s" % c["agente"], "Cota do %s fora do ritmo do dia" % c["agente"],
                          "%s (sobra %.0f%%, renova em %.1f dias)" % (c["texto_ritmo"], c["restante"], c["dias_ate_renovar"] or 0),
                          "Adiar o não urgente com `--quando-sobrar` e mandar leitura para Haiku/script; ver o que consumiu em `orq linha-do-tempo`.",
                          "evita zerar a cota antes da renovação", "baixo", "orquestrador", "baixo", 8.0))
    return out


def h_travamentos_e_gates(ini, dias):
    out, ev = [], [e for e in db.eventos(1000) if e["quando"] >= ini]
    trav = [e for e in ev if e["tipo"] == "alerta" and "TRAVADA" in e["texto"]]
    gate = [e for e in ev if e["tipo"] == "alerta" and "GATE FALHOU" in e["texto"]]
    if trav:
        out.append(_s("travamentos", "%d travamento(s) de agente no período" % len(trav), trav[0]["texto"][:160],
                      "Pôr `orq etapa`/pulso no brief e `--timeout` nas tarefas longas; olhar onde trava (log) antes de relançar.", "menos horas paradas", "baixo", "orquestrador", "baixo", 4.0 + len(trav)))
    # só o(s) check(s) que falharam. 01/12 (#187): suíte genérica ("Release tests 2/2") sem "· teste:" não diz o motivo; não agrupa
    por_motivo = Counter()
    with db.conectar() as con:
        for e in gate:
            motivo = e["texto"].split("): ", 1)[-1]
            if " · teste: " not in motivo and all(projeto.SUITE.match(x.strip()) for x in motivo.split(",")):
                continue
            pr = re.search(r"\bPR #(\d+)", e["texto"])
            tarefa = db._original_pr(con, int(pr.group(1))) if pr else None
            destino = (tarefa["projeto"] if tarefa and tarefa["projeto"] else config.projeto().get("nome")) or "orquestra"
            por_motivo[destino, motivo] += 1
    for (destino, motivo), n in por_motivo.items():
        if n >= 2:
            chave = "gate:" + (destino + ":" if destino != (config.projeto().get("nome") or "orquestra") else "") + motivo[:60]
            out.append(_s(chave, "Gate falhou %d× pelo mesmo motivo" % n, motivo[:160],
                          "Criar sonda/teste que pegue isso antes do PR (regra: mesmo erro 2× vira automação).", "menos PR quebrado", "médio", "Sonnet", "baixo", 7.0 + n,
                          destino))
    return out


def h_correcoes_do_dono(ini, dias):
    out = []
    for p in glob.glob(os.path.join(config.claude_home(), "projects", "*", "memory", "*.md")):
        try:
            if os.path.getmtime(p) < ini or os.path.basename(p) == "MEMORY.md":
                continue
            with open(p, encoding="utf-8", errors="replace") as f:
                txt = f.read(4000)
        except OSError:
            continue
        fm = skills.frontmatter(txt)
        if "feedback" not in (fm.get("type", "") + txt[:400].lower()):
            continue
        nome = fm.get("name") or os.path.basename(p)
        out.append(_s("feedback:" + nome, "Correção recente do dono: %s" % aovivo.ocultar(fm.get("description", nome), 100),
                      "memória feedback `%s` atualizada" % nome, "Conferir se existe regra/sonda/brief que impeça a repetição; se não, criar (e citar a memória).",
                      "o dono não precisa corrigir de novo", "baixo", "orquestrador", "baixo", 5.0, projeto_da_memoria(p)))
    return out


def h_skills_custo(ini, dias):
    from . import skillcusto
    out = []
    for r in skillcusto.relatorio("semana")["skills"]:
        if r["acao"] == "manter" or r["usos"] < 2:
            continue
        if r["brl_carregar"] <= 5:
            continue
        if r["acao"] == "pausar":  # desligar skill é sempre decisão do dono
            out.append(_s("skill-pausar:" + r["skill"], "Skill %s cara demais para o resultado" % r["skill"],
                          "R$ %.2f/semana para carregar, %d resultados; %s" % (r["brl_carregar"], r["resultados"], r["porque"]),
                          "Pausar a skill (reversível: `orq skill desativar %s`) e reavaliar em 2 semanas." % r["skill"], "R$ %.2f/mês" % r["brl_total"],
                          "baixo", "orquestrador", "alto", 6.0 + r["pct_gasto"]))
        else:
            out.append(_s("skill-otimizar:" + r["skill"], "Skill %s pode ficar mais barata" % r["skill"],
                          "R$ %.2f/semana para carregar, %d usos; %s" % (r["brl_carregar"], r["usos"], r["porque"]), skillcusto.proposta_otimizar(r),
                          "menos tokens por uso", "baixo (edição de texto)", "Sonnet", "baixo", 3.0 + r["pct_gasto"]))
    return out


def h_metricas(ini, dias):
    from . import metricas
    out = []
    cs, extra = metricas.cartoes()
    for c in cs:
        if c["estado"] != "ruim" or c["id"] in efeito.DIARIAS:     # as diárias servem para medir o efeito, não geram cartão
            continue
        out.append(_s("metrica:" + c["id"], "Métrica fora da meta: %s" % c["titulo"],
                      "meta %s; últimas semanas %s %s (%s)" % (c["meta"], c["serie"], c["unidade"], extra["semanas"]),
                      "Aplicar a ação da skill: %s." % c["dica"], "voltar à meta", "baixo", "orquestrador", "baixo", 4.0))
    return out


HEURISTICAS = [h_skills_custo, h_metricas, h_trabalho_repetido, h_espera_sem_vigia, h_barata_voltou, h_cara_bracal, h_skill_sem_uso,
               h_cota_fora_do_ritmo, h_travamentos_e_gates, h_correcoes_do_dono]


# ------------------------------------------------------------------ persistência
SENSIVEL = re.compile(r"\b(pre[cç]o|ads|an[uú]ncio pago|dinheiro|reembolso|margem|produ[cç][aã]o|permiss|segredo|token|credencial|senha|apag|delet|exclu|remov|desativ|pausar|jeito do dono|fluxo do dono|como o dono)", re.I)


def classificar_risco(s):
    """Regra de decisão: 'alto' se mexe em dinheiro/preço/Ads/produção/permissões/segredos, apaga algo, desliga skill
    ou muda o jeito do dono trabalhar; senão 'baixo' (óbvia, reversível). Marcação explícita 'alto' vence."""
    if (s.get("risco") or "").lower().startswith("alto"):
        return "alto"
    txt = " ".join(str(s.get(k, "")) for k in ("problema", "proposta", "custo"))
    return "alto" if SENSIVEL.search(txt) else "baixo"


def decidir(s):
    """Risco baixo cria tarefa aprovada; risco alto aguarda decisão."""
    return "sugerida" if s["chave"].startswith("repetido-cmd:") or classificar_risco(s) == "alto" else "aprovada"


def registrar(s, origem="analise", estado=None, autoaprovar=True):
    """Grava sugestão por causa; ocorrências de caso aberto só acrescentam evidência."""
    if estado == "aplicada":
        if not s.get("artefato") or not s.get("uso") or not re.match(r"^\d{4}-\d{2}-\d{2}:\s*\S", s["uso"]):
            raise ValueError("aplicada exige artefato e uso datado")
        datetime.strptime(s["uso"][:10], "%Y-%m-%d")
    t = db.agora()
    risco = classificar_risco(s)
    evid = " ".join(s["evidencia"].split())[:700]
    linha = time.strftime("%Y-%m-%d", time.localtime(t)) + ": " + evid
    with db.conectar() as con:
        anterior = con.execute("SELECT m.*, t.estado AS tarefa_estado FROM melhorias m LEFT JOIN tarefas t ON t.id=m.tarefa_id "
                               "WHERE m.chave=? ORDER BY CASE WHEN m.estado IN ('sugerida','aprovada','aplicada') OR (m.estado!='recusada' AND m.tarefa_id IS NOT NULL AND t.estado!='feita') THEN 0 ELSE 1 END, m.id DESC LIMIT 1", (s["chave"],)).fetchone()
        if anterior:
            aberto = anterior["estado"] in ("sugerida", "aprovada", "aplicada") or (anterior["estado"] != "recusada" and anterior["tarefa_id"] and anterior["tarefa_estado"] != "feita")
            if aberto:
                linhas = anterior["evidencia"].splitlines()
                if linha not in linhas:
                    con.execute("UPDATE melhorias SET evidencia=?, atualizado=? WHERE id=?", ("\n".join((linhas + [linha])[-10:]), t, anterior["id"]))
                    db.evento(con, "melhoria-evidencia", "melhoria #%d: %s" % (anterior["id"], linha))
                return None
            antigas = [re.sub(r"^\d{4}-\d{2}-\d{2}: ", "", l) for l in anterior["evidencia"].splitlines()]
            if time.strftime("%Y-%m-%d", time.localtime(anterior["atualizado"])) == time.strftime("%Y-%m-%d", time.localtime(t)) or evid in antigas:
                return None
        cur = con.execute("INSERT INTO melhorias(chave,problema,evidencia,proposta,ganho,custo,executor,risco,prioridade,origem,projeto,criado,atualizado) "
                          "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (s["chave"], s["problema"], s["evidencia"], s["proposta"], s["ganho"], s["custo"],
                                                              s["executor"], risco, s["prioridade"], origem, s.get("projeto") or "orquestra", t, t))
        mid = cur.lastrowid
        con.execute("UPDATE melhorias SET evidencia=? WHERE id=?", (linha, mid))
        db.evento(con, "melhoria", "sugerida #%d: %s" % (mid, s["problema"]))
    _preparar_medida(mid, s, t)
    if estado == "aplicada":
        aplicada(mid, s.get("artefato"), s.get("uso"), s)
    elif autoaprovar and decidir(dict(s, risco=risco)) == "aprovada":
        _aplicar(mid)
    return mid


def _aplicar(mid):
    """Baixo risco e reversível: cria a tarefa já no quadro, avisa em uma linha no painel e ao orquestrador."""
    m = _get(mid)
    if m["chave"].startswith("repetido-cmd:"):
        raise ValueError("comando repetido exige aprovação do dono")
    tid = _criar_tarefa(m)
    with db.conectar() as con:
        con.execute("UPDATE melhorias SET estado='aprovada', aprovada_por='auto', tarefa_id=?, atualizado=? WHERE id=?", (tid, db.agora(), mid))
        db.evento(con, "melhoria", "melhoria #%d aprovada automaticamente (risco baixo): %s → tarefa #%d" % (mid, m["problema"][:100], tid))
    db.msg("orquestra", "orquestrador", "Melhoria #%d aprovada automaticamente (risco baixo): %s → tarefa #%d. Recuse no painel se discordar." % (mid, m["problema"][:90], tid))


def aplicada(mid, artefato, uso, extra=None):
    m = _get(mid)
    if not artefato or not uso or not re.match(r"^\d{4}-\d{2}-\d{2}:\s*\S", uso):
        raise ValueError("aplicada exige --artefato e --uso 'AAAA-MM-DD: onde foi usado'")
    datetime.strptime(uso[:10], "%Y-%m-%d")
    if m["estado"] not in ("sugerida", "aprovada"):
        raise ValueError("melhoria %s já está %s" % (mid, m["estado"]))
    if m["tarefa_id"] and db.tarefa(m["tarefa_id"])["estado"] != "feita":
        raise ValueError("tarefa vinculada ainda não está feita")
    with db.conectar() as con:
        instalado = {"arquivos": [x.strip() for x in artefato.split(",") if x.strip()], "commits": re.findall(r"\b[0-9a-f]{7,40}\b", artefato),
                     "vigias": (extra or {}).get("vigias", []), "agendamentos": (extra or {}).get("agendamentos", []),
                     "config": (extra or {}).get("config", []), "processos": (extra or {}).get("processos", []), "rastro": "informado"}
        con.execute("UPDATE melhorias SET evidencia_aplicacao=?, instalado=?, atualizado=? WHERE id=?",
                    ("artefato: %s; uso: %s" % (artefato, uso), json.dumps(instalado, ensure_ascii=False), db.agora(), mid))
    medida = _iniciar(mid, extra)
    estado = "aplicada" if medida["efeito"] == "aguardando" else "feita"
    with db.conectar() as con:
        con.execute("UPDATE melhorias SET estado=? WHERE id=?", (estado, mid))
        db.evento(con, "melhoria-aplicada", "melhoria #%d %s: %s; %s" % (mid, estado, artefato, uso))
    return _get(mid)


def analisar(periodo="dia", simular=False):
    ini, dias = _janela(periodo)
    novas = []
    candidatas = []
    for h in HEURISTICAS:
        try:
            candidatas.extend(h(ini, dias))
        except Exception as e:  # uma heurística quebrada não derruba as outras
            if not simular:
                with db.conectar() as con:
                    db.evento(con, "melhoria", "heurística %s falhou: %s" % (h.__name__, e))
    aprovadas = 0
    for s in sorted(candidatas, key=lambda x: -x["prioridade"]):
        if len(novas) >= 5:
            break
        auto = not s["chave"].startswith(DIAGNOSTICOS) and decidir(s) == "aprovada" and aprovadas < 3
        if simular:
            with db.conectar() as con:
                anterior = con.execute("SELECT m.*, t.estado AS tarefa_estado FROM melhorias m LEFT JOIN tarefas t ON t.id=m.tarefa_id "
                                       "WHERE m.chave=? ORDER BY CASE WHEN m.estado IN ('sugerida','aprovada','aplicada') OR (m.estado!='recusada' AND m.tarefa_id IS NOT NULL AND t.estado!='feita') THEN 0 ELSE 1 END, m.id DESC LIMIT 1", (s["chave"],)).fetchone()
            if anterior:
                aberto = anterior["estado"] in ("sugerida", "aprovada", "aplicada") or (anterior["estado"] != "recusada" and anterior["tarefa_id"] and anterior["tarefa_estado"] != "feita")
                hoje = time.strftime("%Y-%m-%d", time.localtime())
                mesma_evidencia = " ".join(s["evidencia"].split())[:300] in [re.sub(r"^\d{4}-\d{2}-\d{2}: ", "", l) for l in anterior["evidencia"].splitlines()]
                if aberto or time.strftime("%Y-%m-%d", time.localtime(anterior["atualizado"])) == hoje or mesma_evidencia:
                    continue
            i = None
        else:
            i = registrar(s, autoaprovar=auto)
            if not i:
                continue
        novas.append(dict(s, id=i, estado="aprovada" if auto else "sugerida"))
        aprovadas += int(auto)
    if not simular:
        with db.conectar() as con:
            db.evento(con, "melhorias-analise", "%s: %d sugestão(ões) nova(s)" % (periodo, len(novas)))
    return sorted(novas, key=lambda x: -x["prioridade"])


def lista(estado=None):
    q, a = "SELECT * FROM melhorias", []
    if estado:
        q += " WHERE estado=?"; a.append(estado)
    with db.conectar() as con:
        return [dict(r) for r in con.execute(q + " ORDER BY CASE estado WHEN 'sugerida' THEN 0 WHEN 'aplicada' THEN 1 WHEN 'aprovada' THEN 1 ELSE 2 END, prioridade DESC, id DESC", a)]


def _get(mid):
    with db.conectar() as con:
        r = con.execute("SELECT * FROM melhorias WHERE id=?", (int(mid),)).fetchone()
    if not r:
        raise KeyError("melhoria %s não existe" % mid)
    return dict(r)


def _brief_melhoria(m):
    return "# Melhoria #%d\n\n## Problema\n%s\n\n## Evidência\n%s\n\n## Proposta\n%s\n\n## Ganho esperado\n%s\n\n## Custo / risco\n%s / %s\n" % (
        m["id"], m["problema"], m["evidencia"], m["proposta"], m["ganho"], m["custo"], m["risco"])


def _lancar_melhoria(m, brief, nivel, substitui=None):
    """Grava o brief em arquivo e lança pelo caminho normal (Codex; luna se N1, sol se N2/N3; respeita vagas e cota). → id da tarefa."""
    if m.get("projeto") not in ("", "orquestra", None):
        raise ValueError("melhoria de %s não pode lançar no Orquestra" % m["projeto"])
    from . import lancar
    fonte = config.fonte_orquestra()
    if not fonte:
        raise ValueError("ORQUESTRA_FONTE não configurada (checkout git do Orquestra)")
    if not os.path.isdir(fonte) or subprocess.run(["git", "-C", fonte, "rev-parse", "--show-toplevel"], capture_output=True).returncode:
        raise ValueError("ORQUESTRA_FONTE não é um repositório git: %s" % fonte)
    pasta = os.path.join(os.path.dirname(config.caminho_db()), "briefs-melhorias")
    os.makedirs(pasta, exist_ok=True)
    arq = os.path.join(pasta, "melhoria-%d.md" % m["id"])
    with open(arq, "w", encoding="utf-8") as f:
        f.write(brief)
    r = lancar.lancar(arq, "gpt-6-luna" if nivel <= 1 else SOL, fonte, pr_novo=True, branch="executor/melhoria-%d" % m["id"],
                      titulo="Melhoria #%d: %s" % (m["id"], m["problema"][:90]), projeto="orquestra", resultado=os.path.join(pasta, "melhoria-%d-RESULTADO.md" % m["id"]),
                      **({"substitui": substitui} if substitui else {}))
    return r["tarefa"]


def _nivel_lancamento(m):
    """Risco baixo com executor 'orquestrador' lança como Sonnet (N2 → Codex sol); o orquestrador revisa o resultado."""
    exe = (m["executor"] or "").lower()
    nivel = next((v for k, v in NIVEL_DO_EXECUTOR.items() if k in exe), 2)
    return 2 if nivel == 3 and (m["risco"] or "").lower() == "baixo" else nivel


def _lancavel(m):
    """Lança sozinho: risco baixo e executor que não é o dono. Risco alto espera o dono."""
    return not m["chave"].startswith("repetido-cmd:") and (m["risco"] or "").lower() == "baixo" and "dono" not in (m["executor"] or "").lower()


def _criar_tarefa(m):
    """Tarefa da melhoria aprovada. Risco baixo e executor que não é dono/orquestrador: lança sozinho. O resto (ou lançamento que falhou)
    fica bloqueada esperando o dono, visível em `orq esperando`, em vez de parada e muda."""
    nivel = _nivel_lancamento(m)
    brief = _brief_melhoria(m)
    destino = m.get("projeto") or "orquestra"
    if destino != "orquestra":
        tid = db.tarefa_nova("Melhoria #%d: %s" % (m["id"], m["problema"][:90]), nivel, destino, m["executor"], brief, "melhoria")
        db.tarefa_bloqueada(tid, "encaminhada ao orquestrador de %s" % destino, espera="dono")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET pausa=? WHERE id=?", ("encaminhada ao orquestrador de %s" % destino, tid))
            db.evento(con, "melhoria", "melhoria #%d encaminhada a %s" % (m["id"], destino))
        para = config.projeto(destino).get("tarefa_orquestrador")
        if para:
            db.msg("orquestra", para, "Melhoria #%d encaminhada a %s: %s → tarefa #%d." % (m["id"], destino, m["problema"][:90], tid))
        return tid
    if _lancavel(m):
        from . import lancar
        try:
            return _lancar_melhoria(m, brief, nivel)
        except lancar.CotaRecusada as e:
            # Codex sem cota: o Claude executa (`orq executor`), sem pedir ok ao dono (memória codex-sem-cota-claude-executa).
            tid = db.tarefa_nova("Melhoria #%d: %s" % (m["id"], m["problema"][:90]), nivel, "orquestra", m["executor"], brief, "melhoria")
            with db.conectar() as con:
                db.evento(con, "melhoria", "melhoria #%d não lançada, tarefa #%d nova: %s" % (m["id"], tid, str(e)[:150]))
            return tid
        except Exception as e:
            motivo = "lançamento automático falhou (%s)" % str(e)[:150]
    else:
        motivo = "risco %s, executor %s: o dono ou o orquestrador decide e lança" % (m["risco"], m["executor"] or "?")
    tid = db.tarefa_nova("Melhoria #%d: %s" % (m["id"], m["problema"][:90]), nivel, "orquestra", m["executor"], brief, "melhoria")
    db.tarefa_bloqueada(tid, "melhoria aprovada não lançada: " + motivo, espera="dono")
    return tid


def aprovar(mid):
    m = _get(mid)
    if m["estado"] != "sugerida":
        raise ValueError("melhoria %s já está %s" % (mid, m["estado"]))
    tid = _criar_tarefa(m)
    with db.conectar() as con:
        con.execute("UPDATE melhorias SET estado='aprovada', aprovada_por='dono', tarefa_id=?, atualizado=? WHERE id=?", (tid, db.agora(), m["id"]))
        db.evento(con, "melhoria", "aprovada #%d → tarefa #%d" % (m["id"], tid))
    return tid


def recusar(mid, motivo=""):
    m = _get(mid)
    if m["estado"] not in ("sugerida", "aprovada", "aplicada"):
        raise ValueError("melhoria %s já está %s" % (mid, m["estado"]))
    with db.conectar() as con:
        con.execute("UPDATE melhorias SET estado='recusada', decisao_dono='', atualizado=? WHERE id=?", (db.agora(), m["id"]))
        db.evento(con, "melhoria", "recusada #%d %s" % (m["id"], motivo))


def feita(mid):
    m = _get(mid)
    with db.conectar() as con:
        con.execute("UPDATE melhorias SET estado='feita', decisao_dono='', atualizado=? WHERE id=?", (db.agora(), int(mid)))
        db.evento(con, "melhoria", "feita #%s" % mid)


def _sugestao_unica(con, chave, problema, proposta):
    row = con.execute("SELECT id,problema FROM melhorias WHERE chave=? AND estado='sugerida' LIMIT 1", (chave,)).fetchone()
    if row:
        if row["problema"] != problema:
            con.execute("UPDATE melhorias SET problema=?, atualizado=? WHERE id=?", (problema, db.agora(), row["id"]))
        return
    # recusada com o mesmo texto não volta (laço #322–#327: triar recusa, fechamento recriava a cada rodada)
    if con.execute("SELECT 1 FROM melhorias WHERE chave=? AND problema=? AND estado='recusada' AND COALESCE(efeito_nota,'')!='sem pendentes' LIMIT 1", (chave, problema)).fetchone():
        return
    con.execute("INSERT INTO melhorias(chave,problema,proposta,estado,origem,criado,atualizado) VALUES (?,?,?,'sugerida','fechamento',?,?)",
                (chave, problema, proposta, db.agora(), db.agora()))


def fechar_pendentes(agora=None):
    """Fecha aplicações julgadas, vencidas ou sem contador; a decisão humana fica marcada no cartão."""
    agora = agora or db.agora()
    with db.conectar() as con:
        for m in [dict(r) for r in con.execute("SELECT * FROM melhorias WHERE estado IN ('aplicada','feita')")]:
            idade = agora - (m["aplicado_em"] or m["criado"])
            if m["estado"] == "feita":
                if m["efeito"] == "aguardando" and idade >= 7 * 86400 and m["efeito_nota"] != "sem leitura em 7 dias":
                    con.execute("UPDATE melhorias SET efeito_nota='sem leitura em 7 dias' WHERE id=?", (m["id"],))
                continue
            t = con.execute("SELECT estado FROM tarefas WHERE id=?", (m["tarefa_id"],)).fetchone() if m["tarefa_id"] else None
            pronto = t and t["estado"] == "feita" or not m["tarefa_id"] and agora - (m["aplicado_em"] or m["criado"]) >= 2 * 86400
            if not pronto:
                continue
            e = m["efeito"]
            if e == "aguardando" and idade < 7 * 86400:
                continue
            if e not in ("funcionou", "nao_funcionou", "voltou", "sem_recorrencia", "nao_mensuravel", "sem_medida", "aguardando"):
                continue
            nota = m["efeito_nota"] or ("sem leitura em 7 dias" if e == "aguardando" else "sem contador disponível" if e in ("nao_mensuravel", "sem_medida") else "efeito medido")
            con.execute("UPDATE melhorias SET estado='feita', efeito_nota=?, atualizado=? WHERE id=?", (nota, agora, m["id"]))
            db.evento(con, "melhoria-fechada", "melhoria-fechada #%d → feita/%s: %s" % (m["id"], e, nota))
            if e in ("nao_funcionou", "voltou"):
                _sugestao_unica(con, "rever:%d" % m["id"], "Rever melhoria #%d" % m["id"], "Avaliar causa do efeito e desinstalação segura.")
        ids = [r[0] for r in con.execute("SELECT id FROM melhorias WHERE estado='feita' AND ((efeito IN ('nao_mensuravel','sem_medida') AND (COALESCE(metrica,'')='' OR linha_base IS NULL)) OR efeito_nota='sem leitura em 7 dias') ORDER BY id")]
        if ids:
            _sugestao_unica(con, "criar-metricas-pendentes", "Criar métrica para: " + ", ".join("#%d" % i for i in ids),
                            "Adicionar contador verificável e linha de base aos cartões listados.")
        else:      # nada mais a listar: o cartão de pendentes se encerra sozinho
            con.execute("UPDATE melhorias SET estado='recusada', efeito_nota='sem pendentes', atualizado=? WHERE chave='criar-metricas-pendentes' AND estado='sugerida'", (agora,))


def _desinstalacao(mid, agora):
    m = _get(mid)
    if m["desinstalar_tarefa_id"] or m["decisao_dono"]:
        return
    rastro = json.loads(m["instalado"] or "{}")
    desligou = bool(re.search(r"\b(deslig|desativ|remov|parou|pausou)\w*\b", " ".join(str(m[k] or "") for k in ("problema", "proposta", "evidencia_aplicacao")), re.I))
    if rastro.get("rastro") != "informado" or desligou:
        motivo = "Desfazer pode religar algo e aumentar custo" if desligou else "Rastro de instalação desconhecido"
        with db.conectar() as con:
            con.execute("UPDATE melhorias SET decisao_dono=? WHERE id=?", (motivo + ": desinstalar melhoria #%d?" % mid, mid))
        return
    brief = "Desinstalar melhoria #%d. Rastro: %s\nReverter código (git revert ou remoção limpa); testes verdes. Parar/remover vigias, agendamentos, processos e config listados. Registrar a prova no resultado.\n" % (mid, m["instalado"])
    tid = db.tarefa_nova("Desinstalar melhoria #%d" % mid, 1, m["projeto"] or "orquestra", "Codex", brief, "melhoria")
    with db.conectar() as con:
        con.execute("UPDATE melhorias SET desinstalar_tarefa_id=? WHERE id=?", (tid, mid))
        db.evento(con, "melhoria", "melhoria #%d → tarefa #%d de desinstalação" % (mid, tid))


# ------------------------------------------------------------------ estado da melhoria acompanha a tarefa
def sincronizar():
    """Aprovada com tarefa feita → feita; tarefa cancelada → recusada (ou segue a que a substituiu); tarefa inexistente → volta a sugerida.
    → lista de (id, novo estado)."""
    mexidas = []
    with db.conectar() as con:
        for m in [dict(r) for r in con.execute("SELECT * FROM melhorias WHERE desinstalar_tarefa_id IS NOT NULL AND estado!='desinstalada'")]:
            t = con.execute("SELECT estado FROM tarefas WHERE id=?", (m["desinstalar_tarefa_id"],)).fetchone()
            if t and t["estado"] == "feita":
                con.execute("UPDATE melhorias SET estado='desinstalada', decisao_dono='', atualizado=? WHERE id=?", (db.agora(), m["id"]))
                db.evento(con, "melhoria-desinstalada", "melhoria #%d desinstalada" % m["id"])
                mexidas.append((m["id"], "desinstalada"))
        for m in [dict(r) for r in con.execute("SELECT * FROM melhorias WHERE estado='aprovada'")]:
            tid, t = m["tarefa_id"], None
            for _ in range(5):      # segue tarefa substituída (lancar --substitui) até a viva
                t = con.execute("SELECT id, estado, substituida_por, pausa, atualizado FROM tarefas WHERE id=?", (tid,)).fetchone() if tid else None
                if t and t["estado"] == "cancelada" and t["substituida_por"]:
                    tid = t["substituida_por"]
                else:
                    break
            if t and t["estado"] not in ("feita", "cancelada"):
                if tid != m["tarefa_id"]:
                    con.execute("UPDATE melhorias SET tarefa_id=?, atualizado=? WHERE id=?", (tid, db.agora(), m["id"]))
                if t["estado"] in ("bloqueada", "aguardando") and db.agora() - m["criado"] > 3 * 86400:
                    con.execute("UPDATE melhorias SET decisao_dono=? WHERE id=?", (t["pausa"] or "tarefa aguardando revisão", m["id"]))
                continue
            if not t:
                novo, extra, motivo = "sugerida", ", tarefa_id=NULL", "sem tarefa existente (#%s)" % (m["tarefa_id"] or "—")
            elif t["estado"] == "feita":
                novo, extra, motivo = "feita", "", "tarefa #%d feita" % t["id"]
            else:
                novo, extra, motivo = "recusada", "", "tarefa #%d cancelada" % t["id"]
            con.execute("UPDATE melhorias SET estado=?%s, decisao_dono='', efeito_nota=CASE WHEN ?='recusada' THEN ? ELSE efeito_nota END, atualizado=? WHERE id=?" % extra,
                        (novo, novo, motivo, db.agora(), m["id"]))
            db.evento(con, "melhoria-fechada" if novo in ("feita", "recusada") else "melhoria", "melhoria-fechada #%d → %s/%s: %s" % (m["id"], novo, m["efeito"], motivo))
            mexidas.append((m["id"], novo))
    fechar_pendentes()
    return mexidas


def _executor_libera_codex():
    """False se `orq executor` manda só Claude ou diz que os dois estão no teto."""
    try:
        from . import executor
        d, _ = executor.decidir()
    except Exception:
        return True
    return d["decisao"] != "claude" and "no teto" not in d["motivo"]


def relancar(limite=3):
    """Tenta de novo o lançamento das aprovadas de risco baixo cuja tarefa está nova/bloqueada sem fila nem processo (máx. `limite`).
    Sucesso: a tarefa antiga é cancelada e aponta para a nova. Falha: motivo na pausa da tarefa e em evento 'alerta'. → [(melhoria, tarefa antiga, nova|None)]."""
    with db.conectar() as con:
        cand = [dict(r) for r in con.execute(
            "SELECT m.*, t.id AS tid FROM melhorias m JOIN tarefas t ON t.id=m.tarefa_id "
            "LEFT JOIN fila_codex f ON f.tarefa_id=t.id "
            "WHERE m.estado='aprovada' AND m.chave NOT LIKE 'repetido-cmd:%' AND lower(m.risco)='baixo' AND COALESCE(m.projeto,'') IN ('','orquestra') "
            "AND t.estado IN ('nova','bloqueada') AND t.substituida_por IS NULL "
            "AND f.tarefa_id IS NULL AND COALESCE(t.pid,0)=0 ORDER BY m.prioridade DESC, m.id")]
    cand = [m for m in cand if _lancavel(m)]
    if not cand or not _executor_libera_codex():
        return []
    feitas = []
    for m in cand[:limite]:
        antiga = m["tid"]
        try:
            nova = _lancar_melhoria(m, _brief_melhoria(m), _nivel_lancamento(m), substitui=antiga)
            with db.conectar() as con:
                con.execute("UPDATE melhorias SET tarefa_id=?, atualizado=? WHERE id=?", (nova, db.agora(), m["id"]))
                db.evento(con, "melhoria", "melhoria #%d relançada: tarefa #%d → #%d" % (m["id"], antiga, nova))
            feitas.append((m["id"], antiga, nova))
        except Exception as e:
            motivo = "relançamento falhou (%s)" % str(e)[:150]
            with db.conectar() as con:
                con.execute("UPDATE tarefas SET pausa=?, atualizado=? WHERE id=?", (motivo, db.agora(), antiga))
                db.evento(con, "alerta", "melhoria #%d (tarefa #%d): %s" % (m["id"], antiga, motivo))
            feitas.append((m["id"], antiga, None))
    return feitas


# ------------------------------------------------------------------ efeito: a melhoria funcionou?
def _leitura(metrica, dias):
    try:
        return efeito.valor(metrica, dias)
    except Exception:       # métrica sem fonte (gh fora, sem transcript): fica sem leitura, não derruba a rodada
        return None


def _metrica_automatica(m):
    chave = m["chave"] or ""
    txt = " ".join(str(m.get(k) or "") for k in ("chave", "problema", "proposta", "ganho")).lower()
    if chave.startswith("repetido-cmd:") and re.search(r"\borq\s+status\b.*--fixadas\b", chave):
        return "status_fixadas_dia", None, ""
    inf = efeito.inferir(chave, m["problema"], m.get("evidencia") or "", m["criado"])
    if inf["metrica"]:
        return inf["metrica"], inf["meta"], ""
    if chave.startswith("repetido-cmd:"):
        return "cmd:" + chave.split(":", 1)[1], None, ""
    if chave.startswith("voltou2:"):
        destino = chave.split(":", 1)[1].strip(":")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", destino):
            destino = ""
        return "pr_retornos:" + (destino or m.get("projeto") or "orquestra"), None, ""
    if chave.startswith("repetido-tarefa:"):
        return "tarefa_qualquer:" + chave.split(":", 1)[1], None, ""
    if "tarefa" in txt and ("repetid" in txt or "mesmo título" in txt):
        return "tarefa_qualquer:" + _norm(m["problema"]), None, ""
    if "gate" in txt:
        return "gate_1a", efeito.META_PADRAO["gate_1a"], ""
    if re.search(r"trava(d|ment)", txt):
        return "travadas_dia", None, ""
    if "pergunta" in txt and "dono" in txt:
        return "perguntas", efeito.META_PADRAO["perguntas"], ""
    if any(x in txt for x in ("economia", "custo", "tokens", "contexto")):
        if "primeiro turno" in txt or "piso" in txt:
            metrica = "piso_primeiro_turno"
        elif "contexto" in txt or "opus" in txt and "turno" in txt:
            metrica = "contexto_opus_turno"
        elif "rodada" in txt:
            metrica = "custo_rodada_dia"
        else:
            metrica = "custo_dia"
        return metrica, None, ""
    return "", None, "mudança de texto/UI" if re.search(r"\b(texto|interface|ui|painel)\b", txt) else "regra de processo, sem contador"


def _preparar_medida(mid, extra=None, quando=None):
    m = _get(mid)
    extra = extra or {}
    quando = quando or m["aplicado_em"] or m["atualizado"] or m["criado"]
    auto, meta_auto, motivo = _metrica_automatica(m)
    metrica = extra.get("metrica") or (auto if m["efeito"] == "nao_mensuravel" and auto == "status_fixadas_dia" else m["metrica"] or auto)
    meta = extra.get("meta") if extra.get("meta") is not None else m["meta"] if m["meta"] is not None else meta_auto
    base = extra.get("linha_base") if extra.get("linha_base") is not None else (None if metrica == "status_fixadas_dia" and m["metrica"] != metrica else m["linha_base"])
    if metrica and base is None:
        base = _leitura(metrica, efeito.dias_antes(quando))
    try:
        base = float(base) if base is not None else None
        if base is not None and not math.isfinite(base):
            base = None
    except (TypeError, ValueError):
        base = None
    novo = "aguardando" if metrica and base is not None else "nao_mensuravel"
    nota = "" if novo == "aguardando" else "fonte sem leitura nos 3 dias anteriores" if metrica else motivo
    base_em = (extra.get("linha_base_em") or (m["linha_base_em"] if m["linha_base"] is not None else quando)) if base is not None else None
    with db.conectar() as con:
        con.execute("UPDATE melhorias SET metrica=?, meta=?, linha_base=?, linha_base_em=?, efeito=?, efeito_nota=? WHERE id=?",
                    (metrica, meta, base, base_em, novo, nota, mid))
    return _get(mid)


def contar_tarefa(chave, dias):
    """Tarefas criadas à mão (nível ≤ 2) nesses dias cujo título normalizado é `chave`."""
    dias = set(dias)
    return sum(1 for t in db.tarefas() if not t.get("auto") and t.get("projeto") != "gate" and t["nivel"] <= 2 and _norm(t["titulo"]) == chave
               and time.strftime("%Y-%m-%d", time.localtime(t["criado"])) in dias)


def contar_tarefa_qualquer(chave, dias):
    """Como contar_tarefa, mas conta qualquer tarefa com esse título (automática, do gate, de qualquer nível)."""
    dias = set(dias)
    return sum(1 for t in db.tarefas() if _norm(t["titulo"]) == chave and time.strftime("%Y-%m-%d", time.localtime(t["criado"])) in dias)


def contar_cmd(prefixo, horas):
    """Conta comandos pela forma estável, sem identificadores de sessão."""
    return sum(1 for ss in coletores.claude_sessoes(horas=horas) for c in _bash_do_transcript(ss.get("arquivo")) if normalizar_comando(c) == prefixo)


def contar_cmd_dias(prefixo, dias):
    """Conta só comandos datados na janela, sem vazar o dia do registro para a base."""
    raiz = config.claude_home()
    cache = getattr(contar_cmd_dias, "cache", {})
    if cache.get("raiz") != raiz or time.time() - cache.get("em", 0) > 300:
        contagens = Counter()
        for arq in glob.glob(os.path.join(raiz, "projects", "*", "*.jsonl")):
            try:
                comandos = _bash_do_transcript(arq, com_dia=True)
            except OSError:
                continue
            for cmd, dia in comandos:
                forma = normalizar_comando(cmd)
                if forma:
                    contagens[forma, dia] += 1
        cache = {"raiz": raiz, "em": time.time(), "contagens": contagens, "dias": {dia for _, dia in contagens}}
        contar_cmd_dias.cache = cache
    return sum(cache["contagens"][prefixo, dia] for dia in dias) if set(dias) & cache["dias"] else None


def _iniciar(mid, extra=None, quando=None):
    """Inicia a medição ao aplicar, tentando novamente uma base ainda ilegível."""
    quando = quando or db.agora()
    m = _preparar_medida(mid, extra, quando)
    with db.conectar() as con:
        con.execute("UPDATE melhorias SET aplicado_em=COALESCE(aplicado_em, ?) WHERE id=?", (quando, mid))
    return _get(mid)


def definir_metrica(mid, metrica, dias=None, linha_base=None, meta=None, meta_fator=None):
    """Troca a métrica de um cartão e recalcula a linha de base (média/valor nos `dias` AAAA-MM-DD, ou `linha_base` explícita). meta_fator: meta = base × fator.
    Zera o efeito: o cartão volta a aguardar a próxima medição."""
    m = _get(mid)
    base = linha_base if linha_base is not None else (_leitura(metrica, dias) if dias else None)
    if meta is None and meta_fator is not None and base is not None:
        meta = base * meta_fator
    with db.conectar() as con:
        estado = "aplicada" if m["estado"] == "feita" and m["evidencia_aplicacao"] and metrica and base is not None else m["estado"]
        con.execute("UPDATE melhorias SET metrica=?, linha_base=?, linha_base_em=?, meta=?, efeito=?, efeito_nota=?, estado=?, efeito_valor=NULL, efeito_em=NULL WHERE id=?",
                    (metrica, base, db.agora() if base is not None else None, meta, "aguardando" if metrica and base is not None else "nao_mensuravel",
                     "" if metrica and base is not None else "fonte sem leitura nos 3 dias anteriores" if metrica else "regra de processo, sem contador", estado, int(mid)))
        db.evento(con, "melhoria", "métrica #%s → %s (base %s, meta %s)" % (mid, metrica, base, meta))
    return _get(mid)


# ------------------------------------------------------------------ métrica retroativa (brief 106)
_RETRO_TEXTO = (      # (regex no problema+proposta+chave, métrica do catálogo); a primeira que casa vale
    (r"retrabalho|voltou da revis|voltou (duas|2) vezes|devolvid", "retrabalho"),
    (r"trava(d|ment)", "travadas_dia"),
    (r"status.*(fixad|sess)|(fixad|sess).*status", "status_fixadas_dia"),
    (r"passar a vez|passagem|1º turno|primeiro turno|piso", "piso_primeiro_turno"),
    (r"corre[cç][aãõo]\w* do dono|feedback do dono|mem[oó]ria.*dono", "correcoes"),
    (r"monitor|sleep|until|espera", "turnos_espera_dia"),
    (r"minutos de gate|gate lento|demora do gate|\bci\b.*(lent|demor|minut)|\bgate\b", "minutos_gate"),
    (r"contexto.*(opus|turno)|opus.*turno", "contexto_opus_turno"),
    (r"tokens.*pr\b|tokens por pr", "tokens_pr"),
    (r"custo|economia|tokens", "custo_dia"),
)


def decidir_retro(m):
    """→ (saida, metrica_ou_motivo, linha_base, quando). saida: 'catalogo' | 'contador' | 'sem_metrica'. Só leitura."""
    quando = m["aplicado_em"] or m["criado"]
    chave = m["chave"] or ""
    txt = " ".join(str(m.get(k) or "") for k in ("chave", "problema", "proposta")).lower()
    saida, metrica = "", ""
    if chave.startswith(("repetido-cmd:", "repetido-tarefa:", "voltou2:")):
        saida, metrica = "contador", _metrica_automatica(m)[0]
        if any(p in metrica for p in ("/private/tmp", "/tmp/", "claude-501", "scratchpad")):
            return "sem_metrica", "contador dependia de pasta temporária", None, quando
    elif chave.startswith(("metrica:", "gate:")):
        saida, metrica = "catalogo", efeito.inferir(chave, m["problema"], m.get("evidencia") or "", m["criado"])["metrica"]
    else:
        for rx, nome in _RETRO_TEXTO:
            if re.search(rx, txt):
                saida, metrica = "catalogo", nome
                break
    if not metrica:
        motivo = "mudança de texto/UI" if re.search(r"\b(texto|interface|ui|painel)\b", txt) else "conserto pontual ou regra de processo, sem contador"
        return "sem_metrica", motivo, None, quando
    base = _leitura(metrica, efeito.dias_antes(quando))
    if base is None:
        return "sem_metrica", "sem série para %s na data de aplicação" % metrica, None, quando
    if saida == "contador" and float(base) == 0:
        return "sem_metrica", "contador sem histórico antes da aplicação (base 0)", None, quando
    return saida, metrica, float(base), quando


def aplicar_retro(mid, saida, alvo, base, quando):
    """Grava a decisão de decidir_retro. Métrica: mesma gravação de definir_metrica, mas com a data antiga; senão marca 'sem_metrica' (fora do cartão de pendentes)."""
    meta = efeito.META_PADRAO.get(alvo) if saida != "sem_metrica" else None
    with db.conectar() as con:
        if saida == "sem_metrica":
            con.execute("UPDATE melhorias SET efeito='sem_metrica', efeito_nota=?, atualizado=? WHERE id=?", ("sem métrica possível: " + alvo, db.agora(), int(mid)))
        else:
            con.execute("UPDATE melhorias SET metrica=?, linha_base=?, linha_base_em=?, meta=COALESCE(meta,?), efeito='aguardando', efeito_nota='', efeito_valor=NULL, efeito_em=NULL, aplicado_em=?, evidencia_aplicacao=COALESCE(NULLIF(evidencia_aplicacao,''),'métrica retroativa (brief 106)'), atualizado=? WHERE id=?",
                        (alvo, base, quando, meta, db.agora(), db.agora(), int(mid)))
        db.evento(con, "melhoria", "métrica retroativa #%s → %s (%s)" % (mid, alvo, "base %s" % base if saida != "sem_metrica" else "sem métrica"))


def pendentes_retro():
    with db.conectar() as con:
        return [dict(r) for r in con.execute("SELECT * FROM melhorias WHERE estado='feita' AND ((efeito IN ('nao_mensuravel','sem_medida') AND (COALESCE(metrica,'')='' OR linha_base IS NULL)) OR efeito_nota='sem leitura em 7 dias') ORDER BY id")]


def medir(dias=2, agora=None, forcar=False):
    """Para cada cartão aplicado ou feito há pelo menos `dias` dias: lê a métrica de novo e marca o efeito (funcionou/nao_funcionou) comparando
    com a linha de base e a meta. Cartão sem métrica é sem_medida. Mede no máximo uma vez a cada 20 h (forcar ignora). Devolve os cartões medidos."""
    agora = agora or db.agora()
    efeito._memo.clear()
    sincronizar()
    out = []
    for m in lista():
        if m["estado"] not in ("aplicada", "feita"):
            continue
        if m["efeito"] in ("sem_metrica", "voltou", "sem_recorrencia"):   # esses a sentinela confere
            continue
        if not m["aplicado_em"] and m["estado"] == "feita" and m["linha_base_em"] and m["linha_base"] is not None:
            with db.conectar() as con:     # feita sem aplicada(): a linha de base marca o início (senão nunca seria medida)
                con.execute("UPDATE melhorias SET aplicado_em=? WHERE id=?", (m["linha_base_em"], m["id"]))
            m = dict(m, aplicado_em=m["linha_base_em"])
        if not m["evidencia_aplicacao"] and not m["aplicado_em"]:
            continue
        if m["efeito"] == "nao_mensuravel" and m["metrica"] != "status_fixadas_dia" and _metrica_automatica(m)[0] == "status_fixadas_dia":
            m = _preparar_medida(m["id"], quando=m["aplicado_em"] or m["atualizado"])
        if not m["efeito"]:
            m = _iniciar(m["id"], quando=m["aplicado_em"] or m["atualizado"])
        if not tem_medida(m):
            m = _preparar_medida(m["id"], quando=m["aplicado_em"] or m["atualizado"])
        if not tem_medida(m) or agora - (m["aplicado_em"] or agora) < dias * 86400:
            continue
        if not forcar and m["efeito_em"] and agora - m["efeito_em"] < 20 * 3600:
            continue
        desde = efeito.inicio_depois(m)
        v = _leitura(m["metrica"], efeito.dias_depois(desde, agora))
        if m["metrica"].startswith("tarefa:") and not v and contar_tarefa_qualquer(m["metrica"][7:], efeito.dias_depois(desde, agora)):
            v = None      # a tarefa segue sendo criada (automática ou do gate), só saiu da contagem "à mão": não prova que funcionou
            e = "sem_medida"
        else:
            e = efeito.julgar(m["linha_base"], v, m["meta"], efeito.melhor_se(m["metrica"]))
        with db.conectar() as con:
            falha_desde = (m["falha_desde"] or m["efeito_em"] or agora) if e == "nao_funcionou" and m["efeito"] == "nao_funcionou" else agora if e == "nao_funcionou" else None
            con.execute("UPDATE melhorias SET efeito=?, efeito_valor=?, efeito_em=?, efeito_nota=?, falha_desde=? WHERE id=?",
                        (e, v, agora, "contagem zero sem confirmação do transcript" if e == "sem_medida" else "", falha_desde, m["id"]))
            db.evento(con, "melhoria-efeito", "#%d %s: base %s → %s (meta %s)" % (m["id"], e, m["linha_base"], v, m["meta"]))
        if e == "nao_funcionou" and m["efeito"] == "nao_funcionou" and m["efeito_em"] and agora - m["efeito_em"] >= 3 * 86400:
            _desinstalacao(m["id"], agora)
        out.append({"id": m["id"], "problema": m["problema"], "metrica": m["metrica"], "efeito": e, "linha_base": m["linha_base"], "efeito_valor": v, "meta": m["meta"]})
    fechar_pendentes(agora)
    return out


def resumo_efeito():
    """Contagem dos cartões aplicados/feitos por efeito (sem efeito gravado conta como sem_medida)."""
    r = {"funcionou": 0, "nao_funcionou": 0, "voltou": 0, "sem_recorrencia": 0, "sem_metrica": 0, "sem_medida": 0, "nao_mensuravel": 0, "aguardando": 0}
    for m in lista():
        if m["estado"] in ("aplicada", "feita", "desinstalada") or m["efeito"] == "nao_mensuravel":
            r[m["efeito"] if m["efeito"] in r else "sem_medida"] += 1
    return r


def migrar_medidas():
    """Reclassifica o estoque antigo; pode rodar novamente sem alterar cartões já revisados."""
    with db.conectar() as con:
        ids = [r["id"] for r in con.execute("SELECT id FROM melhorias WHERE estado IN ('feita','aplicada','aprovada') AND COALESCE(efeito,'') IN ('','sem_medida','nao_mensuravel') ORDER BY id")]
    contagens = {"aguardando": 0, "nao_mensuravel": 0}
    for mid in ids:
        antigo = _get(mid)
        novo = _preparar_medida(mid, quando=antigo["aplicado_em"] or antigo["atualizado"])
        if any(novo[k] != antigo[k] for k in ("metrica", "meta", "linha_base", "linha_base_em", "efeito", "efeito_nota")):
            contagens[novo["efeito"]] += 1
    return contagens


def migrar_legado():
    """Migração explícita: consolida cartões antigos e corrige estados sem medida."""
    contagens = {"sem_medida": 0, "voltou2_fundidas": 0, "voltou2_chaves": 0, "aprovacoes_auto": 0, "aprovacoes_dono": 0}
    with db.conectar() as con:
        for m in con.execute("SELECT * FROM melhorias ORDER BY id").fetchall():
            if m["estado"] == "aplicada" and not tem_medida(m):
                con.execute("UPDATE melhorias SET estado='feita', efeito='sem_medida' WHERE id=?", (m["id"],))
                contagens["sem_medida"] += 1
            if not m["aprovada_por"]:
                auto = con.execute("SELECT 1 FROM eventos WHERE tipo='melhoria' AND texto LIKE ? LIMIT 1", ("melhoria #%d aprovada automaticamente%%" % m["id"],)).fetchone()
                dono = con.execute("SELECT 1 FROM eventos WHERE tipo='melhoria' AND texto LIKE ? LIMIT 1", ("aprovada #%d →%%" % m["id"],)).fetchone()
                if auto or dono:
                    con.execute("UPDATE melhorias SET aprovada_por=? WHERE id=?", ("auto" if auto else "dono", m["id"]))
                    contagens["aprovacoes_auto" if auto else "aprovacoes_dono"] += 1
        grupos = {}
        for m in con.execute("SELECT * FROM melhorias WHERE chave LIKE 'voltou2:%' AND estado IN ('sugerida','aprovada') ORDER BY criado,id").fetchall():
            destino = m["projeto"] or projeto_da_melhoria(m["chave"], m["evidencia"], con)
            chave = "voltou2:" + (destino + ":" if destino != "orquestra" else "")
            grupos.setdefault(chave, []).append(m)
        for chave, grupo in grupos.items():
            mais_antiga = grupo[0]
            evidencia = "\n".join(dict.fromkeys(l for m in grupo for l in (m["evidencia"] or "").splitlines()))
            aprovada = next((m for m in grupo if m["estado"] == "aprovada"), None)
            con.execute("UPDATE melhorias SET chave=?, evidencia=?, estado=?, tarefa_id=?, aprovada_por=? WHERE id=?",
                        (chave, evidencia, "aprovada" if aprovada else mais_antiga["estado"],
                         aprovada["tarefa_id"] if aprovada else mais_antiga["tarefa_id"],
                         aprovada["aprovada_por"] if aprovada else mais_antiga["aprovada_por"], mais_antiga["id"]))
            contagens["voltou2_chaves"] += int(mais_antiga["chave"] != chave)
            for m in grupo[1:]:
                con.execute("UPDATE melhorias SET estado='recusada', efeito_nota=?, chave=? WHERE id=?",
                            ("fundida em melhoria #%d" % mais_antiga["id"], chave, m["id"]))
                contagens["voltou2_fundidas"] += 1
    return contagens


# ------------------------------------------------------------------ rodada diária às 22:00
HORA_RODADA = 22


def deve_rodar(agora=None):
    """True se já passou das 22:00 de hoje e a análise do dia ainda não rodou."""
    agora = agora or datetime.now()
    if agora.hour < HORA_RODADA:
        return False
    inicio = agora.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    with db.conectar() as con:
        r = con.execute("SELECT 1 FROM eventos WHERE tipo='melhorias-analise' AND quando>=? AND texto LIKE 'dia:%'", (inicio,)).fetchone()
    return r is None


def rodada_diaria(agora=None):
    if not deve_rodar(agora):
        return None
    from . import triagem
    for passo in (triagem.triar, sincronizar, relancar):
        try:
            passo()
        except Exception as e:
            with db.conectar() as con:
                db.evento(con, "alerta", "melhorias %s falhou: %s" % (passo.__name__, e))
    novas = analisar("dia")
    try:
        medir()
    except Exception as e:
        with db.conectar() as con:
            db.evento(con, "melhoria", "medir falhou: %s" % e)
    try:
        from . import sentinela
        sentinela.rodar()
    except Exception as e:
        with db.conectar() as con:
            db.evento(con, "melhoria", "sentinela falhou: %s" % e)
    if novas:
        try:
            from . import notificar
            notificar.enviar("Orquestra · melhorias", "%d sugestão(ões) nova(s) para você aprovar (aba Melhorias)." % len(novas))
        except Exception:
            pass
    return novas
