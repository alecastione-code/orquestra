import unittest

from orquestra.executor import ritmo_estourado


class TestRitmoExecutor(unittest.TestCase):
    def test_44_porcento_faltando_151_h_estourou(self):
        self.assertTrue(ritmo_estourado(44, 151))

    def test_15_porcento_faltando_151_h_tem_carencia(self):
        self.assertFalse(ritmo_estourado(15, 151))

    def test_50_porcento_faltando_84_h_nao_estourou(self):
        self.assertFalse(ritmo_estourado(50, 84))

    def test_80_porcento_faltando_84_h_estourou(self):
        self.assertTrue(ritmo_estourado(80, 84))

    def test_none_nao_estoura(self):
        self.assertFalse(ritmo_estourado(None, 84))


if __name__ == "__main__":
    unittest.main()
