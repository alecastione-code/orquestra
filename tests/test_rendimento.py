import unittest

from orquestra import rendimento


class RendimentoTest(unittest.TestCase):
    def setUp(self):
        self.janela = {"renova_em": 9999999999, "usado_pct": 40, "previsao_fim_pct": 60}

    def test_claude(self):
        r = rendimento.por_ia(self.janela, 800, 1100, "claude")
        self.assertEqual(r["brl_por_ponto"], 20)
        self.assertEqual(r["api_se_100pct"], 2000)
        self.assertAlmostEqual(r["custo_assinatura_ciclo_brl"], 252.96, places=1)
        self.assertAlmostEqual(r["rendimento_x"], 7.9, places=1)
        self.assertEqual(r["sobra_pct"], 40)
        self.assertAlmostEqual(r["desperdicio_brl"], 101.18, places=1)

    def test_economia_com_metade_do_trabalho_no_codex(self):
        # Real Claude R$ 50 + Codex R$ 50; contrafactual R$ 100 + R$ 100 = 2x o real.
        # Claude evita (200 - 50) / 20 = 7,5 pontos de 10; logo 75%.
        linhas = [{"ia": "claude", "real_brl": 50, "contrafactual_brl": 100},
                  {"ia": "codex", "real_brl": 50, "contrafactual_brl": 100}]
        r = rendimento.economia_cota(linhas, 20, 3)
        self.assertEqual(r["pontos_claude_evitados"], 7.5)
        self.assertEqual(r["pontos_codex_gastos"], 3)
        self.assertEqual(r["economia_pct_cota_claude"], 75)

    def test_sem_valor_do_plano(self):
        r = rendimento.por_ia(self.janela, 800, None, "claude")
        self.assertEqual(r["brl_por_ponto"], 20)
        self.assertEqual(r["sobra_pct"], 40)
        self.assertIsNone(r["custo_assinatura_ciclo_brl"])
        self.assertEqual(r["motivo_plano"], "informe o valor do plano")

    def test_sem_janela(self):
        r = rendimento.por_ia(None, 800, 1100, "claude")
        self.assertIsNone(r["cota_usada_pct"])
        self.assertIsNone(r["equivalente_api_brl"])
        self.assertIsNone(r["brl_por_ponto"])
        self.assertIn("janela semanal não informada", r["motivo"])

    def test_codex_sem_tokens_nao_inventa_economia(self):
        linhas = [{"ia": "claude", "real_brl": 50, "contrafactual_brl": 100}]
        r = rendimento.economia_cota(linhas, 20, 5)
        self.assertIsNone(r["economia_pct_cota_claude"])
        self.assertIn("sem tokens", r["motivo"])


if __name__ == "__main__":
    unittest.main()
