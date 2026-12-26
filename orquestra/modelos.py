"""Nomes dos modelos Sol usados em lançamentos e no histórico."""

SOL = "gpt-6.2-sol"
SOL_LEGADO = "gpt-6-sol"


def atualizar_sol(modelo):
    if modelo == SOL_LEGADO:
        return SOL, "%s é legado; usando %s" % (SOL_LEGADO, SOL)
    return modelo, None
