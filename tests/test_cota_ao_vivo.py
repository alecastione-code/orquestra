import json
import os
import time
from unittest import mock

from orquestra import coletores, db
from tests.base import Base

RESPOSTA = {"ordinaryUsageAllowed": True, "rateLimits": {"primary": {"usedPercent": 14, "windowDurationMins": 10080, "resetsAt": 1797893138},
                                                         "secondary": None, "rateLimitReachedType": None}}


class TestCotaAoVivo(Base):
    def limites(self, r):
        os.environ["ORQUESTRA_CODEX_LIMITES"] = json.dumps(r) if r is not None else ""
        self.addCleanup(os.environ.pop, "ORQUESTRA_CODEX_LIMITES", None)

    def test_parseia_resposta(self):
        self.limites(RESPOSTA)
        c = coletores.codex_cota_ao_vivo()
        self.assertEqual((c["usado_pct"], c["janela_min"], c["renova_em"], c["fonte"], c["bloqueado"]), (14.0, 10080, 1797893138.0, "codex:ao-vivo", False))
        self.assertAlmostEqual(c["lido_em"], time.time(), delta=5)

    def test_secundaria_maior_e_bloqueio(self):
        r = json.loads(json.dumps(RESPOSTA))
        r["rateLimits"]["secondary"] = {"usedPercent": 40, "windowDurationMins": 300, "resetsAt": 1797800000}
        r["ordinaryUsageAllowed"] = False
        self.limites(r)
        c = coletores.codex_cota_ao_vivo()
        self.assertEqual((c["usado_pct"], c["janela_min"], c["bloqueado"]), (40.0, 300, True))
        self.assertEqual(c["secundaria"][0]["usado_pct"], 14.0)

    def test_erro_vira_none(self):
        self.limites(None)
        self.assertIsNone(coletores.codex_cota_ao_vivo())
        os.environ["ORQUESTRA_CODEX_LIMITES"] = "{quebrado"
        self.assertIsNone(coletores.codex_cota_ao_vivo())

    def test_atualizar_grava_ao_vivo_com_cache(self):
        self.limites(RESPOSTA)
        coletores.codex_cota_atualizar()
        c = next(x for x in db.cotas() if x["agente"] == "codex")
        self.assertEqual(c["fonte"], "codex:ao-vivo")
        self.limites(None)
        self.assertIsNone(coletores.codex_cota_atualizar())      # dentro de 60 s: não abre outra leitura
        self.assertEqual(len([x for x in db.cotas() if x["agente"] == "codex"]), 1)

    def test_fallback_rollout_com_idade(self):
        self.limites(None)
        agora = time.time()
        linha = '{"primary":{"used_percent":33.0,"window_minutes":10080,"resets_at":%d}}' % (agora + 86400)
        p = self.escreve("codex/sessions/2026/12/15/rollout-x.jsonl", linha + "\n")
        os.utime(p, (agora - 1800, agora - 1800))
        coletores.codex_cota_atualizar()
        c = next(x for x in db.cotas() if x["agente"] == "codex")
        self.assertEqual((c["usado_pct"], c["fonte"]), (33.0, "codex:sessions"))
        self.assertGreaterEqual(c["idade_leitura_s"], 1790)

    def test_bloqueado_chega_ao_db_cotas(self):
        r = dict(RESPOSTA, ordinaryUsageAllowed=False)
        self.limites(r)
        coletores.codex_cota_atualizar()
        self.assertTrue(next(x for x in db.cotas() if x["agente"] == "codex")["bloqueado"])
