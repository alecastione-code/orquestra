import unittest
from datetime import datetime
from unittest import mock

from orquestra import custo_total, db
from tests.base import Base


class TestCustoTotal(Base):
    def tarefa(self, titulo, custo=0, modelo="claude-sonnet-5-5", sessao="", projeto="meu-app"):
        tid = db.tarefa_nova(titulo, nivel=0, projeto=projeto, executor="Claude Sonnet")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='feita', modelo=?, custo_brl=?, sessao_mae=?, entrega='primeira' WHERE id=?",
                        (modelo, custo, sessao, tid))
        return tid

    def linha_orq(self, valor, sessao="s", dia=None):
        return {"fonte": "claude", "dia": dia or datetime.now().strftime("%Y-%m-%d"), "sessao": sessao,
                "tarefa_id": None, "brl": valor, "orquestrador": True}

    def test_executor_dois_ajustes_orquestrador(self):
        tid = self.tarefa("PR #123 implementação", 10, sessao="s")
        self.tarefa("Ajuste 1 do PR #123", 2)
        self.tarefa("Ajuste 2 do PR #123", 3)
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[self.linha_orq(5)]):
            t = custo_total.relatorio(por="tarefa")["itens"][0]
        self.assertEqual(t["id"], tid)
        self.assertEqual((t["executor"], t["retrabalho"], t["orquestrador"], t["equivalente_api_brl"]), (10, 5, 5, 20))
        self.assertEqual(t["atribuicao"], "sessao_mae")
        self.assertIsNone(t["gate"])

    def test_rateio_proporcional(self):
        self.tarefa("Uma", 10)
        self.tarefa("Duas", 30)
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[self.linha_orq(20)]):
            itens = custo_total.relatorio(por="tarefa")["itens"]
        self.assertEqual([t["orquestrador"] for t in itens], [5, 15])
        self.assertEqual([t["atribuicao"] for t in itens], ["rateio", "rateio"])

    def test_quatro_amostras_sem_baseline(self):
        for n in range(4):
            self.tarefa("Direta %d" % n, 12, modelo="claude-opus-5-5")
        self.tarefa("Delegada", 3)
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[]):
            r = custo_total.relatorio()
        self.assertEqual(r["economia_amostras"], 0)
        self.assertEqual(r["baseline_por_classe"]["meu-app / pesado / leitura"], {"n": 4, "baseline": None, "motivo": "amostra < 5", "cota_pts": None})

    def test_cinco_amostras_usam_mediana_do_custo_medido(self):
        for valor in (8, 10, 12, 14, 100):
            self.tarefa("Direta", valor, modelo="claude-opus-5-5")
        self.tarefa("Delegada", 3)
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[]):
            r = custo_total.relatorio()
        self.assertEqual(r["baseline_por_classe"]["meu-app / pesado / leitura"]["baseline"], 12)
        self.assertEqual(r["economia_equivalente_api_brl"], 9)

    def test_trava_qualidade(self):
        tarefas = [{"pr": 1, "gate_falhou": i < 2, "ajustes": [], "voltas": i == 0} for i in range(10)]
        self.assertFalse(custo_total._qualidade(tarefas, 85, 15)["valida"])
        tarefas[1]["gate_falhou"] = False
        self.assertTrue(custo_total._qualidade(tarefas, 85, 15)["valida"])

    def test_api_e_cota_em_colunas_distintas(self):
        self.tarefa("Delegada", 10)
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[]), mock.patch("orquestra.custo_total.db.cota_consumo", return_value=7):
            r = custo_total.relatorio(por="tarefa")
        self.assertEqual(r["equivalente_api_brl"], 10)
        self.assertEqual(r["cota_pts"], 0)
        self.assertIsNone(r["cota_liberada_pts"])


if __name__ == "__main__":
    unittest.main()
