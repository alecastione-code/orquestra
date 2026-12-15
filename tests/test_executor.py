import io
import json
import time
from unittest import mock

from orquestra import cli, db
from tests.base import Base


class TestExecutor(Base):
    def setUp(self):
        super().setUp()
        self.estimativa = mock.patch("orquestra.estimativa.estimar", return_value=None)
        self.estimativa.start()

    def tearDown(self):
        self.estimativa.stop()
        super().tearDown()

    def cota(self, agente, usado, horas, idade_h=0):
        agora = time.time()
        db.cota_registrar(agente, usado, agora + horas * 3600, "teste", quando=agora - idade_h * 3600)

    def decidir(self, *args):
        out = io.StringIO()
        self.assertEqual(cli.main(["executor", *args], out), 0)
        return out.getvalue().strip()

    def cotas(self, claude_h=24, codex_h=120, claude_usado=60, codex_usado=60, cinco_usado=20):
        self.cota("claude-semanal", claude_usado, claude_h)
        self.cota("codex", codex_usado, codex_h)
        self.cota("claude-5h", cinco_usado, 4)

    def cotas_previsao(self, claude_previsao=68, codex_previsao=89, cinco_usado=8):
        cotas = [
            {"agente": "claude-semanal", "idade_leitura_s": 0, "previsao_fim_pct": claude_previsao,
             "horas_ate_renovar": 120, "usado_pct": 60, "disponivel_pct": 40},
            {"agente": "claude-5h", "idade_leitura_s": 0, "previsao_fim_pct": 60,
             "horas_ate_renovar": 4, "usado_pct": cinco_usado, "disponivel_pct": 100-cinco_usado},
            {"agente": "codex", "idade_leitura_s": 0, "previsao_fim_pct": codex_previsao,
             "horas_ate_renovar": 120, "usado_pct": 60, "disponivel_pct": 40},
        ]
        return mock.patch("orquestra.db.cotas", return_value=cotas)

    def test_so_claude_sobrando(self):
        self.cotas()
        saida = self.decidir()
        self.assertTrue(saida.startswith("claude —"), saida)
        self.assertIn("executa até previsão 90%", saida)

    def test_so_codex_sobrando(self):
        self.cotas(claude_h=120, codex_h=24)
        self.assertTrue(self.decidir().startswith("codex+ —"))

    def test_ambos_sobrando_renova_primeiro(self):
        self.cotas(claude_h=30, codex_h=20)
        self.assertTrue(self.decidir().startswith("codex+ —"))

    def test_nenhum_sobrando(self):
        self.cotas(claude_h=120, codex_h=120)
        self.assertTrue(self.decidir().startswith("codex —"))

    def test_teto_claude_previsao_e_janela_5h(self):
        self.cotas(claude_usado=78)
        self.assertTrue(self.decidir().startswith("codex —"))
        with db.conectar() as con:
            con.execute("UPDATE cotas SET usado_pct=60 WHERE agente='claude-semanal'")
            con.execute("UPDATE cotas SET usado_pct=71 WHERE agente='claude-5h'")
        self.assertTrue(self.decidir().startswith("codex —"))

    def test_codex_para_na_previsao_95(self):
        self.cotas(claude_h=120, codex_h=24, codex_usado=82)
        self.assertTrue(self.decidir().startswith("codex —"))

    def test_claude_pode_executar_com_30_disponivel_na_janela_5h(self):
        self.cotas(cinco_usado=70)
        self.assertTrue(self.decidir().startswith("claude —"))

    def test_cota_velha(self):
        self.cotas()
        with db.conectar() as con:
            con.execute("UPDATE cotas SET confirmado_em=?, lido_em=? WHERE agente='claude-semanal'", (time.time() - 7 * 3600, time.time() - 7 * 3600))
        self.assertIn("codex — cota velha", self.decidir())

    def test_json_e_linha_em_vagas(self):
        self.cotas()
        dado = json.loads(self.decidir("--json"))
        self.assertEqual(dado["decisao"], "claude")
        self.assertEqual(set(dado), {"decisao", "motivo", "claude", "codex", "fila"})
        self.assertEqual(dado["fila"], 0)
        self.assertEqual(set(dado["claude"]), {"sobra", "horas", "disp_5h"})
        self.assertEqual(set(dado["codex"]), {"sobra", "horas"})
        out = io.StringIO()
        self.assertEqual(cli.main(["vagas"], out), 0)
        self.assertTrue(out.getvalue().strip().splitlines()[-1].startswith("executor: claude ("))

    def test_fila_grande_com_os_dois_cabendo(self):
        with self.cotas_previsao():
            saida = self.decidir("--fila", "6")
            self.assertTrue(saida.startswith("os-dois — 6 tarefas na fila"), saida)
            self.assertIn("Claude previsão 68% (teto 90, 5 h 8% usado)", saida)
            self.assertIn("Codex previsão 89% (teto 95)", saida)

    def test_fila_grande_claude_fora_janela_5h_so_codex(self):
        with self.cotas_previsao(cinco_usado=80):
            self.assertTrue(self.decidir("--fila", "4").startswith("codex —"))

    def test_fila_grande_os_dois_no_teto(self):
        with self.cotas_previsao(claude_previsao=92, codex_previsao=97, cinco_usado=20):
            saida = self.decidir("--fila", "4")
            self.assertTrue(saida.startswith("codex —"), saida)
            self.assertIn("os dois no teto; só urgente", saida)

    def test_fila_grande_conta_tarefas_novas(self):
        for i in range(4):
            db.tarefa_nova("fila %d" % i)
        with self.cotas_previsao():
            dado = json.loads(self.decidir("--json"))
            self.assertEqual(dado["fila"], 4)
            self.assertEqual(dado["decisao"], "os-dois")
            self.assertEqual(json.loads(self.decidir("--json", "--fila", "1"))["fila"], 1)
