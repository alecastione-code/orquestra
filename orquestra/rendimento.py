"""Rendimento estimado das assinaturas na janela semanal atual."""
from datetime import datetime, timedelta

from . import custo, db, transcritos


def por_ia(janela, equivalente_api_brl, valor_plano_brl, ia):
    """Transforma o uso informado da cota em equivalente API e rendimento do plano."""
    r = dict(cota_usada_pct=None, equivalente_api_brl=equivalente_api_brl, brl_por_ponto=None,
             api_se_100pct=None, custo_assinatura_ciclo_brl=None, rendimento_x=None,
             rendimento_real_x=None, previsao_fim_pct=None, sobra_pct=None, desperdicio_brl=None,
             motivo=None, estimativa=True)
    if not janela or not janela.get("renova_em"):
        r["equivalente_api_brl"] = None
        r["motivo"] = "janela semanal não informada"
        return r
    usado = janela.get("confirmado_pct", janela["usado_pct"])
    r["cota_usada_pct"] = usado
    previsao = janela.get("previsao_fim_pct")
    if previsao is not None:
        r["previsao_fim_pct"] = min(100.0, max(usado, previsao))
        r["sobra_pct"] = max(0.0, 100.0 - r["previsao_fim_pct"])
    else:
        r["motivo_previsao"] = "sem previsão para o fim do ciclo"
    if equivalente_api_brl is None or equivalente_api_brl <= 0 or usado <= 0:
        r["motivo"] = "sem tokens com preço de API no ciclo ou cota usada igual a zero"
    else:
        r["brl_por_ponto"] = equivalente_api_brl / usado
        r["api_se_100pct"] = r["brl_por_ponto"] * 100
    if valor_plano_brl is None or valor_plano_brl <= 0:
        r["motivo_plano"] = "informe o valor do plano"
    else:
        ciclo = valor_plano_brl * 7 / 30.44 if ia == "claude" else valor_plano_brl
        r["custo_assinatura_ciclo_brl"] = ciclo
        if r["api_se_100pct"] is not None:
            r["rendimento_x"] = r["api_se_100pct"] / ciclo
            if r["previsao_fim_pct"] is not None:
                r["rendimento_real_x"] = r["rendimento_x"] * r["previsao_fim_pct"] / 100
        if r["sobra_pct"] is not None:
            r["desperdicio_brl"] = r["sobra_pct"] * ciclo / 100
    return r


def economia_cota(linhas, brl_por_ponto, pontos_codex):
    """Repricing legado dos mesmos tokens; não é economia medida. Veja orq custo-total."""
    r = dict(economia_pct_cota_claude=None, pontos_claude_evitados=None,
             pontos_codex_gastos=pontos_codex, veredito=None, motivo=None, estimativa=True,
             nota_economia="repricing, não é economia; veja orq custo-total")
    if not brl_por_ponto:
        r["motivo"] = "sem conversão entre API e pontos da cota do Claude"
        return r
    if not linhas or any(x["real_brl"] is None or x["contrafactual_brl"] is None for x in linhas):
        r["motivo"] = "sem tokens ou preço de API para todo o trabalho do ciclo"
        return r
    if pontos_codex is None:
        r["motivo"] = "janela do Codex não informada"
        return r
    if pontos_codex > 0 and not any(x["ia"] == "codex" for x in linhas):
        r["motivo"] = "cota do Codex usada sem tokens dos rollouts no ciclo"
        return r
    contrafactual = sum(x["contrafactual_brl"] for x in linhas) / brl_por_ponto
    if contrafactual <= 0:
        r["motivo"] = "sem tokens no ciclo"
        return r
    real_claude = sum(x["real_brl"] for x in linhas if x["ia"] == "claude") / brl_por_ponto
    evitados = contrafactual - real_claude
    pct = 100 * evitados / contrafactual
    r.update(economia_pct_cota_claude=pct, pontos_claude_evitados=evitados,
             veredito=("economizando %.1f%% da cota do Claude" % pct if pct >= 0 else
                       "gastando %.1f%% a mais da cota do Claude" % -pct))
    return r


def calcular(agora=None):
    """Lê cotas e transcritos; não grava nem atualiza dados."""
    agora = agora or datetime.now()
    ts = agora.timestamp()
    janelas = {c["agente"]: c for c in db.cotas(ts)}
    tab = custo.carregar()
    planos = custo.carregar_config("planos.json", {})
    dados = {}
    linhas = []
    for ia, nome in (("claude", "claude-semanal"), ("codex", "codex")):
        janela = janelas.get(nome)
        renova = janela.get("renova_em") if janela else None
        inicio = datetime.fromtimestamp(renova) - timedelta(days=7) if renova else None
        total = 0.0
        valido = bool(inicio)
        if ia == "claude" and inicio:
            # shortcut: transcritos Claude são agregados por dia; o dia da borda entra inteiro.
            for d in transcritos.carregar("claude"):
                for dia, modelos in d["dias"].items():
                    if not (inicio.date().isoformat() <= dia <= agora.date().isoformat()):
                        continue
                    for modelo, v in modelos.items():
                        real = custo.custo_brl(modelo, v["i"], v["o"], v["cr"], tab, v["cw"])
                        cf = custo.custo_brl(tab.get("modelo_orquestrador", "claude-opus-5-5"), v["i"], v["o"], v["cr"], tab, v["cw"])
                        if not (v["i"] or v["o"] or v["cr"] or v["cw"]):
                            continue
                        linhas.append(dict(ia=ia, real_brl=real, contrafactual_brl=cf))
                        if real is None:
                            valido = False
                        else:
                            total += real
        elif inicio:
            for d in transcritos.carregar("codex"):
                if d.get("janela") != int(renova) or d.get("inicio_ep", 0) > ts:
                    continue
                v = d["tokens"]
                if not (v["i"] or v["o"] or v["cr"] or v["cw"]):
                    continue
                real = custo.custo_brl(d["modelo"], v["i"], v["o"], v["cr"], tab, v["cw"])
                cf = custo.custo_brl(tab.get("modelo_orquestrador", "claude-opus-5-5"), v["i"], v["o"], v["cr"], tab, v["cw"])
                linhas.append(dict(ia=ia, real_brl=real, contrafactual_brl=cf))
                if real is None:
                    valido = False
                else:
                    total += real
        equivalente = total if valido and total > 0 else None
        valor = (planos.get(ia) or {}).get("valor_mensal_brl" if ia == "claude" else "valor_semanal_brl")
        dados[ia] = por_ia(janela, equivalente, valor, ia)
    dados["economia"] = economia_cota(linhas, dados["claude"]["brl_por_ponto"], dados["codex"]["cota_usada_pct"])
    return dict(dados, estimativa=True)


def linha(r):
    def vezes(ia):
        x = r[ia]["rendimento_x"]
        return "%.1f×" % x if x is not None else "indisponível"
    return "Rendimento: Claude %s · Codex %s · %s (ESTIMATIVA; repricing, não é economia; veja orq custo-total)" % (
        vezes("claude"), vezes("codex"), r["economia"]["veredito"] or r["economia"]["motivo"])
