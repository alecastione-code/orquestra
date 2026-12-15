"""Escolhe quem aproveita a sobra de cota semanal para executar tarefas."""
from . import custo, db


PADRAO = {"horas_sobra": 48, "sobra_min": 15, "claude_5h_disp_min": 30,
          "claude_previsao_teto": 90, "claude_5h_usado_teto": 70,
          "codex_previsao_teto": 95, "idade_max_h": 6, "fila_muita": 4}


def _numero(n):
    return ("%.1f" % n).replace(".", ",") if n is not None else "—"


def decidir(fila=None):
    limites = dict(PADRAO, **custo.carregar_config("executor.json", {}))
    fila = len(db.tarefas("nova")) if fila is None else fila
    cotas = {c["agente"]: c for c in db.cotas()}
    claude = cotas.get("claude-semanal")
    cinco = cotas.get("claude-5h")
    codex = cotas.get("codex")
    dados_claude = {"sobra": 100 - claude["previsao_fim_pct"] if claude and claude["previsao_fim_pct"] is not None else None,
                    "horas": claude["horas_ate_renovar"] if claude else None,
                    "disp_5h": cinco["disponivel_pct"] if cinco else None}
    dados_codex = {"sobra": 100 - codex["previsao_fim_pct"] if codex and codex["previsao_fim_pct"] is not None else None,
                   "horas": codex["horas_ate_renovar"] if codex else None}
    if any(c is None or c["idade_leitura_s"] > limites["idade_max_h"] * 3600 for c in (claude, cinco, codex)):
        decisao, motivo, curto = "codex", "cota velha", "cota velha"
    elif fila >= limites["fila_muita"]:
        claude_ok = (claude["previsao_fim_pct"] is not None
                     and claude["previsao_fim_pct"] < limites["claude_previsao_teto"]
                     and cinco["usado_pct"] <= limites["claude_5h_usado_teto"]
                     and cinco["disponivel_pct"] >= limites["claude_5h_disp_min"])
        codex_ok = (codex["previsao_fim_pct"] is not None
                    and codex["previsao_fim_pct"] < limites["codex_previsao_teto"])
        previsao_claude = "—" if claude["previsao_fim_pct"] is None else "%.0f" % claude["previsao_fim_pct"]
        previsao_codex = "—" if codex["previsao_fim_pct"] is None else "%.0f" % codex["previsao_fim_pct"]
        curto = "fila %d; Claude %s%%, Codex %s%%" % (fila, previsao_claude, previsao_codex)
        if claude_ok and codex_ok:
            decisao = "os-dois"
            motivo = ("%d tarefas na fila; Claude previsão %s%% (teto %s, 5 h %.0f%% usado), "
                      "Codex previsão %s%% (teto %s); cada lançamento confere de novo" % (
                          fila, previsao_claude, limites["claude_previsao_teto"], cinco["usado_pct"],
                          previsao_codex, limites["codex_previsao_teto"]))
        elif claude_ok or codex_ok:
            decisao = "claude" if claude_ok else "codex"
            motivo = ("%d tarefas na fila; Claude previsão %s%% (teto %s, 5 h %.0f%% usado), "
                      "Codex previsão %s%% (teto %s); cada lançamento confere de novo" % (
                          fila, previsao_claude, limites["claude_previsao_teto"], cinco["usado_pct"],
                          previsao_codex, limites["codex_previsao_teto"]))
        else:
            decisao = "codex"
            motivo = ("os dois no teto; só urgente — %d tarefas na fila; Claude previsão %s%% (teto %s, 5 h %.0f%% usado), "
                      "Codex previsão %s%% (teto %s)" % (
                          fila, previsao_claude, limites["claude_previsao_teto"], cinco["usado_pct"],
                          previsao_codex, limites["codex_previsao_teto"]))
    else:
        claude_ok = (dados_claude["horas"] is not None and dados_claude["horas"] <= limites["horas_sobra"]
                     and dados_claude["sobra"] is not None and dados_claude["sobra"] >= limites["sobra_min"]
                     and claude["previsao_fim_pct"] < limites["claude_previsao_teto"]
                     and dados_claude["disp_5h"] >= limites["claude_5h_disp_min"]
                     and cinco["usado_pct"] <= limites["claude_5h_usado_teto"])
        codex_ok = (dados_codex["horas"] is not None and dados_codex["horas"] <= limites["horas_sobra"]
                    and dados_codex["sobra"] is not None and dados_codex["sobra"] >= limites["sobra_min"]
                    and codex["previsao_fim_pct"] < limites["codex_previsao_teto"])
        if claude_ok and (not codex_ok or dados_claude["horas"] <= dados_codex["horas"]):
            decisao = "claude"
            curto = "Claude: %s h, sobra %s pts" % (_numero(dados_claude["horas"]), _numero(dados_claude["sobra"]))
            motivo = "Claude renova em %s h e sobram %s pts (Codex: %s h, sobra %s); executa até previsão %s%%" % (
                _numero(dados_claude["horas"]), _numero(dados_claude["sobra"]),
                _numero(dados_codex["horas"]), _numero(dados_codex["sobra"]), limites["claude_previsao_teto"])
        elif codex_ok:
            decisao = "codex+"
            curto = "Codex: %s h, sobra %s pts" % (_numero(dados_codex["horas"]), _numero(dados_codex["sobra"]))
            motivo = "Codex renova em %s h e sobram %s pts (Claude: %s h, sobra %s); executa e assume revisões/levantamentos até previsão %s%%" % (
                _numero(dados_codex["horas"]), _numero(dados_codex["sobra"]),
                _numero(dados_claude["horas"]), _numero(dados_claude["sobra"]), limites["codex_previsao_teto"])
        else:
            decisao = "codex"
            curto = "sem sobra utilizável"
            motivo = "sem sobra utilizável (Claude: %s h, sobra %s pts; Codex: %s h, sobra %s pts)" % (
                _numero(dados_claude["horas"]), _numero(dados_claude["sobra"]),
                _numero(dados_codex["horas"]), _numero(dados_codex["sobra"]))
    return {"decisao": decisao, "motivo": motivo, "claude": dados_claude, "codex": dados_codex, "fila": fila}, curto
