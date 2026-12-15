"""Custo estimado em R$ por tarefa (tokens × tabela editável em config/precos.json) + fatia da cota do Codex."""
import json
import os
import time
from datetime import date, datetime

from . import config, db

PADRAO = {"cambio_brl": 5.5, "modelo_orquestrador": "claude-opus-5-5", "cache_leitura_fracao": 0.1,
          "modelos": {"claude-haiku-5-5": {"entrada": 1.0, "saida": 5.0}, "claude-sonnet-5-5": {"entrada": 3.0, "saida": 15.0},
                      "claude-opus-5-5": {"entrada": 5.0, "saida": 25.0}, "claude-fable-5-1": {"entrada": 15.0, "saida": 75.0}}}


def _pastas():
    raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [os.path.join(config.casa_orquestra(), "config"), os.path.join(raiz, "config")]


def carregar_config(nome, padrao):
    """config/<nome>.json — a cópia em Application Support/Orquestra/config sobrepõe a do repositório."""
    for pasta in _pastas():
        p = os.path.join(pasta, nome)
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError):
                pass
    return padrao


def _carregar_com_fonte():
    if os.environ.get("ORQUESTRA_PRECOS"):
        cand = [os.environ["ORQUESTRA_PRECOS"]]
    else:
        cand = [os.path.join(p, "precos.json") for p in _pastas()]
    for p in cand:
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as f:
                    return json.load(f), p
            except (OSError, ValueError):
                pass
    return PADRAO, "padrão embutido"


def carregar():
    return _carregar_com_fonte()[0]


def frescor(tab=None, hoje=None):
    """Idade da tabela de preços ativa; datas ausentes/inválidas e o padrão embutido são velhos."""
    if tab is None:
        tab, fonte = _carregar_com_fonte()
    else:
        fonte = "padrão embutido" if tab == PADRAO else "tabela fornecida"
        candidatas = [os.environ["ORQUESTRA_PRECOS"]] if os.environ.get("ORQUESTRA_PRECOS") else [os.path.join(p, "precos.json") for p in _pastas()]
        for caminho in candidatas:
            try:
                with open(caminho, encoding="utf-8") as f:
                    if json.load(f) == tab:
                        fonte = caminho
                        break
            except (OSError, ValueError):
                pass
    vigencia = tab.get("vigencia") if isinstance(tab, dict) else None
    try:
        inicio = date.fromisoformat(vigencia)
        atual = hoje.date() if isinstance(hoje, datetime) else hoje or date.today()
        dias = (atual - inicio).days
        motivo = None
    except (TypeError, ValueError):
        dias, motivo = None, "vigência ausente ou inválida"
    try:
        limite = int(tab.get("validade_dias", 60))
        if limite < 0:
            raise ValueError
    except (TypeError, ValueError):
        limite = 60
    velha = fonte == "padrão embutido" or dias is None or dias > limite
    if fonte == "padrão embutido":
        motivo = "tabela padrão embutida"
    elif dias is not None and dias > limite:
        motivo = "validade excedida"
    return {"vigencia": vigencia, "dias": dias, "velha": velha, "limite_dias": limite,
            "fonte": fonte, "motivo": motivo}


def verificar_frescor(agora=None):
    """Avisa uma vez por vigência vencida; estado fica ao lado do banco local."""
    if os.environ.get("ORQUESTRA_PRECOS_AVISO") == "0":
        return False
    estado = os.path.join(os.path.dirname(config.caminho_db()), "precos-aviso.json")
    idade = frescor(hoje=agora.date() if isinstance(agora, datetime) else agora)
    if not idade["velha"]:
        return False
    chave = idade["vigencia"] or idade["motivo"]
    try:
        with open(estado, encoding="utf-8") as f:
            avisado = json.load(f).get("vigencia")
    except (OSError, ValueError, AttributeError):
        avisado = None
    if avisado == chave:
        return False
    dias = "%d dias" % idade["dias"] if idade["dias"] is not None else "idade desconhecida"
    texto = "Tabela de preços de %s (%s): confira os preços e o câmbio em config/precos.json e atualize vigencia." % (idade["vigencia"] or "vigência desconhecida", dias)
    os.makedirs(os.path.dirname(estado), exist_ok=True)
    tmp = estado + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"vigencia": chave}, f, ensure_ascii=False)
    os.replace(tmp, estado)
    db.msg("orquestra", "orquestrador", texto)
    from . import notificar
    notificar.enviar("Orquestra · preços", texto)
    return True


def preco(modelo, tab=None):
    tab = tab or carregar()
    ms = tab.get("modelos", {})
    if modelo in ms:
        return ms[modelo]
    for k, v in ms.items():
        if modelo and (k in modelo or modelo in k):
            return v
    return None


def custo_brl(modelo, entrada, saida, cache=0, tab=None, cache_escrita=0):
    """Tokens × tabela. `cache` = leitura de cache; `cache_escrita` à parte (preços distintos, com padrão 10% / 125% da entrada)."""
    tab = tab or carregar()
    p = preco(modelo, tab)
    if not p:
        return None
    pl = p.get("cache_leitura", p["entrada"] * tab.get("cache_leitura_fracao", 0.1))
    pe = p.get("cache_escrita", p["entrada"] * 1.25)
    usd = (entrada * p["entrada"] + saida * p["saida"] + cache * pl + cache_escrita * pe) / 1e6
    return round(usd * tab.get("cambio_brl", 5.5), 2)


def resumo(t, tab=None):
    """Repricing legado dos mesmos tokens; não é economia medida. Veja orq custo-total."""
    tab = tab or carregar()
    ent, sai = t.get("tokens_in") or 0, t.get("tokens_out") or 0
    fim = t.get("concluido") or time.time()
    fatia = None
    if not t.get("auto") and t.get("iniciado") and (t.get("modelo", "").startswith("gpt") or "codex" in (t.get("agente") or "") or "codex" in (t.get("executor") or "").lower()):
        fatia = db.cota_consumo("codex", t["iniciado"], fim)
    r = {"estimativa": True, "tokens_in": ent, "tokens_out": sai, "fatia_cota_codex_pts": fatia,
         "custou": None, "teria_custado": None, "economia": None, "modelo_orquestrador": tab.get("modelo_orquestrador"),
         "nota_economia": "repricing, não é economia; veja orq custo-total"}
    if (ent or sai or t.get("custo_brl") is not None) and t.get("modelo"):
        cache = t.get("tokens_cache") or t.get("cache", 0)
        r["custou"] = t["custo_brl"] if t.get("custo_brl") is not None else custo_brl(t["modelo"], ent, sai, cache, tab)
        r["teria_custado"] = custo_brl(tab.get("modelo_orquestrador", "claude-opus-5-5"), ent, sai, cache, tab)
        if r["custou"] is not None and r["teria_custado"] is not None:
            r["economia"] = round(r["teria_custado"] - r["custou"], 2)
    partes = []
    if r["custou"] is not None and r["teria_custado"] is not None:
        partes.append("custou R$ %.2f (estimativa) / teria custado R$ %.2f no %s" % (r["custou"], r["teria_custado"], r["modelo_orquestrador"]))
    elif r["custou"] is not None:
        partes.append("custou R$ %.2f (equivalente, estimativa)" % r["custou"])
    if fatia is not None:
        partes.append("fatia da cota do Codex: %.1f pts" % fatia)
    r["texto"] = ("; ".join(partes) or "custo indisponível (sem tokens informados)") + "; repricing, não é economia; veja orq custo-total"
    return r


def economia_dia(dia=None):
    """Soma da economia estimada das tarefas concluídas hoje."""
    dia = dia or datetime.now().strftime("%Y-%m-%d")
    tab, total, n = carregar(), 0.0, 0
    for t in db.tarefas():
        if t["concluido"] and datetime.fromtimestamp(t["concluido"]).strftime("%Y-%m-%d") == dia and t["estado"] in ("feita", "aguardando"):
            e = resumo(t, tab)["economia"]
            if e:
                total += e
                n += 1
    return {"valor": round(total, 2), "tarefas": n, "estimativa": True}
