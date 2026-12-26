import unittest

from orquestra import brief


class TestBriefTemplates(unittest.TestCase):
    def test_escopo_pede_arquivo_e_linha(self):
        self.assertIn("referências arquivo:linha dos trechos relevantes", brief.novo("Tarefa", tipo="codigo"))

    def test_tipos_de_codigo_incluem_casos_e_teste_vermelho(self):
        for tipo in ("codigo", "conserto", "bug"):
            with self.subTest(tipo=tipo):
                texto = brief.novo("Tarefa", tipo=tipo)
                for secao in ("## Casos que têm de funcionar", "## Não pode quebrar", "## Retornos anteriores da revisão", "## Regras do dono que valem aqui"):
                    self.assertIn(secao, texto)
                self.assertIn("Cada caso e cada contraexemplo vira teste; rode os testes novos SEM o conserto", texto)
                self.assertIn("orq retrabalho --dias 7 --json", texto)

    def test_leitura_e_mecanico_nao_incluem_casos(self):
        for texto in (brief.novo("Leitura", tipo="leitura"), brief.novo("Código", tipo="codigo", mecanico=True)):
            self.assertNotIn("## Casos que têm de funcionar", texto)
            self.assertNotIn("## Não pode quebrar", texto)
            self.assertNotIn("## Retornos anteriores da revisão", texto)
            self.assertNotIn("## Regras do dono que valem aqui", texto)
            self.assertNotIn("Cada caso e cada contraexemplo vira teste", texto)

    def test_decisao_inclui_opcoes_sem_blocos_de_codigo(self):
        texto = brief.novo("Decidir", tipo="decisao")
        self.assertIn("## Opções [PREENCHER: 2–3 opções com números, custo e risco; o que o dono já decidiu sobre isso]", texto)
        self.assertNotIn("## Casos que têm de funcionar", texto)

    def test_tipo_leitura_nao_inclui_opcoes(self):
        self.assertNotIn("## Opções", brief.novo("Ler", tipo="leitura"))

    def test_orienta_progresso_espera_e_diagnostico(self):
        texto = brief.novo("Tarefa")
        for trecho in ("orq tarefa etapa", "orq pulso", "orq esperar --feita <id> --timeout 6h", "examine o log"):
            self.assertIn(trecho, texto)


if __name__ == "__main__":
    unittest.main()
