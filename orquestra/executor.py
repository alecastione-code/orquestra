"""Escolhe quem aproveita a sobra de cota semanal para executar tarefas."""
from . import cotas as cotas_mod, custo, db


PADRAO = {"horas_sobra": 48, "sobra_min": 15, "claude_5h_disp_min": 30,
          "claude_usado_teto": 90, "claude_idade_real_min": 30, "claude_5h_usado_teto": 70,
          "codex_usado_teto": 95, "codex_sol_teto": 85, "luna_para_sol": False, "idade_max_h": 6, "fila_muita": 4,
          "ritmo_folga": 1.5, "max_ajustes": 2, "codex_compactar_tokens": 150000}


def ritmo_estourado(usado_pct, horas_ate_renovar, horas_ciclo=168, folga=1.5):
    if usado_pct is None or horas_ate_renovar is None:
        return False
    return usado_pct >= 20 and usado_pct > folga * 100 * (horas_ciclo - horas_ate_renovar) / horas_ciclo


def _numero(n):
    return ("%.1f" % n).replace(".", ",") if n is not None else "—"


def decidir(fila=None):
    limites = dict(PADRAO, **custo.carregar_config("executor.json", {}))
    try:
        from . import coletores
        coletores.codex_cota_atualizar()      # decisão pelo usado de AGORA (ao vivo; cache 60 s)
    except Exception:
        pass
    from . import despacho
    contagem = despacho.contagem()
    fila = contagem["fila"] if fila is None else fila
    detalhe = "fila %d (Codex esperando %d · prontas %d); quadro: %d Codex com brief sem despacho (`orq tarefa pronta N --dir … --peso …` ou cancele); %d sem brief" % (
        fila, contagem["esperando"], contagem["prontas"], contagem["quadro"], contagem["sem_brief"])
    cotas = {c["agente"]: c for c in db.cotas()}
    claude = cotas.get("claude-semanal")
    cinco = cotas.get("claude-5h")
    codex = cotas.get("codex")
    dados_claude = {"sobra": 100 - claude["usado_pct"] if claude else None,
                    "horas": claude["horas_ate_renovar"] if claude else None,
                    "disp_5h": cinco["disponivel_pct"] if cinco else None}
    dados_codex = {"sobra": 100 - codex["usado_pct"] if codex else None,
                   "horas": codex["horas_ate_renovar"] if codex else None}
    if any(c is None or c["idade_leitura_s"] > limites["idade_max_h"] * 3600 for c in (claude, cinco, codex)):
        velhas = ["%s lida há %s" % (n, cotas_mod.idade_texto(c["idade_leitura_s"])) for n, c in
                  (("Claude semanal", claude), ("Claude 5 h", cinco), ("Codex", codex))
                  if c is not None and c["idade_leitura_s"] > limites["idade_max_h"] * 3600]
        ausentes = [n for n, c in (("Claude semanal", claude), ("Claude 5 h", cinco), ("Codex", codex)) if c is None]
        decisao, curto = "codex", "cota velha"
        motivo = "cota velha: %s; peça ao chat para informar (get_usage → orq cotas-informar -)" % "; ".join(
            velhas + ["%s sem leitura" % n for n in ausentes])
    elif fila >= limites["fila_muita"]:
        claude_ok = (claude["usado_pct"] < limites["claude_usado_teto"]
                     and cinco["usado_pct"] <= limites["claude_5h_usado_teto"]
                     and cinco["disponivel_pct"] >= limites["claude_5h_disp_min"])
        codex_ok = codex["usado_pct"] < limites["codex_usado_teto"] and not codex.get("bloqueado")
        previsao_claude = "%.0f" % claude["usado_pct"]
        previsao_codex = "%.0f" % codex["usado_pct"]
        curto = "fila %d; Claude %s%%, Codex %s%% usado" % (fila, previsao_claude, previsao_codex)
        if claude_ok and codex_ok:
            decisao = "os-dois"
            motivo = ("%d tarefas na fila; Claude %s%% usado (teto %s, 5 h %.0f%% usado), "
                      "Codex %s%% usado agora (teto %s); cada lançamento confere de novo" % (
                          fila, previsao_claude, limites["claude_usado_teto"], cinco["usado_pct"],
                          previsao_codex, limites["codex_usado_teto"]))
        elif claude_ok or codex_ok:
            decisao = "claude" if claude_ok else "codex"
            motivo = ("%d tarefas na fila; Claude %s%% usado (teto %s, 5 h %.0f%% usado), "
                      "Codex %s%% usado agora (teto %s); cada lançamento confere de novo" % (
                          fila, previsao_claude, limites["claude_usado_teto"], cinco["usado_pct"],
                          previsao_codex, limites["codex_usado_teto"]))
        else:
            decisao = "codex"
            motivo = ("os dois no teto; só urgente — %d tarefas na fila; Claude %s%% usado (teto %s, 5 h %.0f%% usado), "
                      "Codex %s%% usado agora (teto %s)" % (
                          fila, previsao_claude, limites["claude_usado_teto"], cinco["usado_pct"],
                          previsao_codex, limites["codex_usado_teto"]))
    else:
        claude_ok = (dados_claude["horas"] is not None and dados_claude["horas"] <= limites["horas_sobra"]
                     and dados_claude["sobra"] is not None and dados_claude["sobra"] >= limites["sobra_min"]
                     and claude["usado_pct"] < limites["claude_usado_teto"]
                     and dados_claude["disp_5h"] >= limites["claude_5h_disp_min"]
                     and cinco["usado_pct"] <= limites["claude_5h_usado_teto"])
        codex_ok = (dados_codex["horas"] is not None and dados_codex["horas"] <= limites["horas_sobra"]
                    and dados_codex["sobra"] is not None and dados_codex["sobra"] >= limites["sobra_min"]
                    and codex["usado_pct"] < limites["codex_usado_teto"] and not codex.get("bloqueado"))
        if claude_ok and (not codex_ok or dados_claude["horas"] <= dados_codex["horas"]):
            decisao = "claude"
            curto = "Claude: %s h, sobra %s pts" % (_numero(dados_claude["horas"]), _numero(dados_claude["sobra"]))
            motivo = "Claude renova em %s h e sobram %s pts (Codex: %s h, sobra %s); executa até %s%% usado" % (
                _numero(dados_claude["horas"]), _numero(dados_claude["sobra"]),
                _numero(dados_codex["horas"]), _numero(dados_codex["sobra"]), limites["claude_usado_teto"])
        elif codex_ok:
            decisao = "codex+"
            curto = "Codex: %s h, sobra %s pts" % (_numero(dados_codex["horas"]), _numero(dados_codex["sobra"]))
            motivo = "Codex renova em %s h e sobram %s pts (Claude: %s h, sobra %s); executa e assume revisões/levantamentos até %s%% usado" % (
                _numero(dados_codex["horas"]), _numero(dados_codex["sobra"]),
                _numero(dados_claude["horas"]), _numero(dados_claude["sobra"]), limites["codex_usado_teto"])
        elif ((codex["usado_pct"] >= limites["codex_usado_teto"] or codex.get("bloqueado"))
              and claude["usado_pct"] < limites["claude_usado_teto"]
              and cinco["usado_pct"] <= limites["claude_5h_usado_teto"]
              and cinco["disponivel_pct"] >= limites["claude_5h_disp_min"]):
            # dono 24/12: Codex parado e Claude com cota → Claude executa, sem perguntar, mesmo longe de renovar
            decisao = "claude"
            curto = "Codex no teto; Claude %.0f%% usado" % claude["usado_pct"]
            motivo = "Codex sem cota (%.0f%% usado, teto %s, renova em %s h); Claude executa até %s%% usado (agora %.0f%%, 5 h %.0f%%), sem pedir ok" % (
                codex["usado_pct"], limites["codex_usado_teto"], _numero(dados_codex["horas"]),
                limites["claude_usado_teto"], claude["usado_pct"], cinco["usado_pct"])
        else:
            decisao = "codex"
            curto = "sem sobra utilizável"
            motivo = "sem sobra utilizável (Claude: %s h, sobra %s pts; Codex: %s h, sobra %s pts)" % (
                _numero(dados_claude["horas"]), _numero(dados_claude["sobra"]),
                _numero(dados_codex["horas"]), _numero(dados_codex["sobra"]))
    motivo = detalhe + "; " + motivo
    curto = detalhe + "; " + curto
    return {"decisao": decisao, "motivo": motivo, "claude": dados_claude, "codex": dados_codex, "fila": fila,
            "esperando": contagem["esperando"], "prontas": contagem["prontas"], "quadro": contagem["quadro"], "sem_brief": contagem["sem_brief"]}, curto
