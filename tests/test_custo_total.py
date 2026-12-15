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

    def test_quatro_amostras_sem_tokens_sem_baseline(self):
        for n in range(4):
            self.tarefa("Direta %d" % n, 12, modelo="claude-opus-5-5")
        self.tarefa("Delegada", 3)
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[]):
            r = custo_total.relatorio()
        self.assertEqual(r["economia_amostras"], 0)
        self.assertEqual(r["baseline_por_classe"]["meu-app / pesado / leitura"],
                         {"n": 4, "baseline": None, "tipo": "estimado", "motivo": "sem tokens para estimar", "cota_pts": None})

    def test_citacao_de_pr_nao_vira_entrega(self):
        tid = self.tarefa("Julgar rodada do PR #123", 3)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET resultado='PR #123 falhou no gate; revisar' WHERE id=?", (tid,))
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[]):
            t = custo_total.relatorio(por="tarefa")["itens"][0]
        self.assertIsNone(t["pr"])

    def test_pr_entregue_com_gate_falhou_na_fila(self):
        tid = self.tarefa("Consertar o produto", 3)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET resultado='PR #123 aberto; commit abc' WHERE id=?", (tid,))
        self.escreve("logs/fila.out", "12:00 #123 gate falhou, rerun: teste\n13:00 #123 MERGED abc\n")
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[]):
            t = custo_total.relatorio(por="tarefa")["itens"][0]
        self.assertEqual(t["pr"], 123)
        self.assertTrue(t["gate_conhecido"])
        self.assertTrue(t["gate_falhou"])

    def test_pasta_scratch_normaliza_projeto(self):
        self.tarefa("Delegada", 3, projeto="scratch-2026-10-31-070190")
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[]):
            t = custo_total.relatorio(por="tarefa")["itens"][0]
        self.assertEqual(t["classe"][0], "(scratch)")

    def test_pasta_configurada_e_repo_do_pr_normalizam_projeto(self):
        self.tarefa("Esteira", 3, projeto="esteira-meu-app")
        tid = self.tarefa("Conserto", 3, projeto="wt-conserto")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET resultado='PR aberto: https://github.com/dono/meu-app/pull/124' WHERE id=?", (tid,))
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[]), mock.patch(
                "orquestra.custo_total.config.projetos", return_value=[{"nome": "meu-app", "pasta": "/tmp/esteira-meu-app", "repo": "dono/meu-app"}]):
            itens = custo_total.relatorio(por="tarefa")["itens"]
        self.assertEqual([t["classe"][0] for t in itens], ["meu-app", "meu-app"])

    def test_pr_do_lancamento(self):
        tid = self.tarefa("Ajuste solicitado", 3)
        with db.conectar() as con:
            con.execute("INSERT INTO lancamentos(tarefa_id,pr,pr_novo,criado,pasta,sandbox) VALUES (?,?,?,?,?,?)",
                        (tid, 125, 0, 0, self.tmp, "workspace-write"))
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[]):
            t = custo_total.relatorio(por="tarefa")["itens"][0]
        self.assertEqual(t["pr"], 125)

    def test_baseline_estimado_e_medido(self):
        tid = self.tarefa("Delegada", 3)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET tokens_in=1000000, tokens_out=100000 WHERE id=?", (tid,))
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[]):
            r = custo_total.relatorio(por="tarefa")
        t = r["itens"][0]
        self.assertEqual(t["baseline_tipo"], "estimado")
        self.assertGreater(t["baseline"], 0)
        self.assertTrue(r["economia_estimativa"])
        for n in range(5):
            self.tarefa("Direta %d" % n, 12, modelo="claude-opus-5-5")
        with mock.patch("orquestra.custo_total.custos.linhas", return_value=[]):
            r = custo_total.relatorio(por="tarefa")
        t = r["itens"][0]
        self.assertEqual((t["baseline"], t["baseline_tipo"]), (12, "medido"))
        self.assertFalse(r["economia_estimativa"])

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
