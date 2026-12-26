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

    def cotas_previsao(self, claude_previsao=68, codex_previsao=89, cinco_usado=8, codex_usado=60, claude_usado=60):
        cotas = [
            {"agente": "claude-semanal", "idade_leitura_s": 0, "previsao_fim_pct": claude_previsao,
             "horas_ate_renovar": 120, "usado_pct": claude_usado, "disponivel_pct": 100 - claude_usado},
            {"agente": "claude-5h", "idade_leitura_s": 0, "previsao_fim_pct": 60,
             "horas_ate_renovar": 4, "usado_pct": cinco_usado, "disponivel_pct": 100-cinco_usado},
            {"agente": "codex", "idade_leitura_s": 0, "previsao_fim_pct": codex_previsao,
             "horas_ate_renovar": 120, "usado_pct": codex_usado, "disponivel_pct": 100 - codex_usado},
        ]
        return mock.patch("orquestra.db.cotas", return_value=cotas)

    def test_so_claude_sobrando(self):
        self.cotas()
        saida = self.decidir()
        self.assertTrue(saida.startswith("claude —"), saida)
        self.assertIn("executa até 90% usado", saida)

    def test_so_codex_sobrando(self):
        self.cotas(claude_h=120, codex_h=24)
        self.assertTrue(self.decidir().startswith("codex+ —"))

    def test_ambos_sobrando_renova_primeiro(self):
        self.cotas(claude_h=30, codex_h=20)
        self.assertTrue(self.decidir().startswith("codex+ —"))

    def test_nenhum_sobrando(self):
        self.cotas(claude_h=120, codex_h=120)
        self.assertTrue(self.decidir().startswith("codex —"))

    def test_teto_claude_usado_e_janela_5h(self):
        self.cotas(claude_usado=91)
        self.assertTrue(self.decidir().startswith("codex —"))
        with db.conectar() as con:
            con.execute("UPDATE cotas SET usado_pct=60 WHERE agente='claude-semanal'")
            con.execute("UPDATE cotas SET usado_pct=71 WHERE agente='claude-5h'")
        self.assertTrue(self.decidir().startswith("codex —"))

    def test_codex_libera_com_usado_14_mesmo_com_previsao_120(self):
        cotas = [{"agente": "claude-semanal", "idade_leitura_s": 0, "previsao_fim_pct": 99, "horas_ate_renovar": 120, "usado_pct": 60, "disponivel_pct": 40},
                 {"agente": "claude-5h", "idade_leitura_s": 0, "previsao_fim_pct": 60, "horas_ate_renovar": 4, "usado_pct": 8, "disponivel_pct": 92},
                 {"agente": "codex", "idade_leitura_s": 0, "previsao_fim_pct": 120, "horas_ate_renovar": 24, "usado_pct": 14, "disponivel_pct": 86}]
        with mock.patch("orquestra.db.cotas", return_value=cotas):
            saida = self.decidir()
            self.assertTrue(saida.startswith("codex+ —"), saida)
            self.assertIn("até 95% usado", saida)

    def test_codex_para_no_usado_95_ou_bloqueado(self):
        self.cotas(claude_h=120, codex_h=24, codex_usado=96)
        self.assertTrue(self.decidir().startswith("claude —"))
        with db.conectar() as con:
            con.execute("UPDATE cotas SET usado_pct=14, fonte='codex:ao-vivo:bloqueado' WHERE agente='codex'")
        self.assertTrue(self.decidir().startswith("claude —"))
        with db.conectar() as con:
            con.execute("UPDATE cotas SET fonte='codex:ao-vivo' WHERE agente='codex'")
        self.assertTrue(self.decidir().startswith("codex+ —"))

    def test_codex_no_teto_libera_claude_longe_de_renovar(self):
        self.cotas(claude_h=66, codex_h=65, claude_usado=49, codex_usado=99, cinco_usado=17)
        saida = self.decidir()
        self.assertTrue(saida.startswith("claude —"), saida)
        self.assertIn("sem pedir ok", saida)

    def test_codex_no_teto_nao_passa_dos_tetos_do_claude(self):
        for usado, cinco in ((91, 17), (49, 71)):
            self.cotas(claude_h=66, codex_h=65, claude_usado=usado, codex_usado=99, cinco_usado=cinco)
            self.assertTrue(self.decidir().startswith("codex —"))

    def test_claude_pode_executar_com_30_disponivel_na_janela_5h(self):
        self.cotas(cinco_usado=70)
        self.assertTrue(self.decidir().startswith("claude —"))

    def test_cota_velha(self):
        self.cotas()
        with db.conectar() as con:
            con.execute("UPDATE cotas SET confirmado_em=?, lido_em=? WHERE agente='claude-semanal'", (time.time() - 7 * 3600, time.time() - 7 * 3600))
        self.assertIn("cota velha", self.decidir())

    def test_json_e_linha_em_vagas(self):
        self.cotas()
        dado = json.loads(self.decidir("--json"))
        self.assertEqual(dado["decisao"], "claude")
        self.assertEqual(set(dado), {"decisao", "motivo", "claude", "codex", "fila", "esperando", "prontas", "quadro", "sem_brief"})
        self.assertEqual(dado["fila"], 0)
        self.assertEqual(set(dado["claude"]), {"sobra", "horas", "disp_5h"})
        self.assertEqual(set(dado["codex"]), {"sobra", "horas"})
        out = io.StringIO()
        self.assertEqual(cli.main(["vagas"], out), 0)
        self.assertTrue(out.getvalue().strip().splitlines()[-1].startswith("executor: claude ("))

    def test_fila_grande_com_os_dois_cabendo(self):
        with self.cotas_previsao():
            saida = self.decidir("--fila", "6")
            self.assertTrue(saida.startswith("os-dois — fila 6"), saida)
            self.assertIn("Claude 60% usado (teto 90, 5 h 8% usado)", saida)
            self.assertIn("Codex 60% usado agora (teto 95)", saida)

    def test_fila_grande_claude_fora_janela_5h_so_codex(self):
        with self.cotas_previsao(cinco_usado=80):
            self.assertTrue(self.decidir("--fila", "4").startswith("codex —"))

    def test_fila_grande_os_dois_no_teto(self):
        with self.cotas_previsao(claude_previsao=92, codex_previsao=97, cinco_usado=20, codex_usado=97, claude_usado=92):
            saida = self.decidir("--fila", "4")
            self.assertTrue(saida.startswith("codex —"), saida)
            self.assertIn("os dois no teto; só urgente", saida)

    def test_fila_grande_conta_tarefas_novas(self):
        for i in range(4):
            db.tarefa_nova("fila %d" % i)
        with self.cotas_previsao():
            dado = json.loads(self.decidir("--json"))
            self.assertEqual(dado["fila"], 0)
            self.assertEqual(dado["quadro"], 0)
            self.assertEqual(dado["sem_brief"], 4)
            self.assertEqual(json.loads(self.decidir("--json", "--fila", "1"))["fila"], 1)


class TestClaudeReal(Base):
    """110: leitura real fresca vale como está; previsão não trava."""

    def setUp(self):
        super().setUp()
        self.agora = time.time()

    def real(self, agente, usado, horas, idade_min=0):
        db.cota_registrar(agente, usado, self.agora + horas * 3600, "claude:informado", quando=self.agora - idade_min * 60)

    def cota(self, agente):
        return next(c for c in db.cotas() if c["agente"] == agente)

    def decidir(self, *args):
        out = io.StringIO()
        self.assertEqual(cli.main(["executor", *args], out), 0)
        return out.getvalue().strip()

    def test_real_fresco_e_usado_como_esta_sem_estimativa(self):
        self.real("claude-semanal", 26, 40, idade_min=5)
        with mock.patch("orquestra.estimativa.estimar", return_value={"estimado_pct": 70.0, "base_pct": 26, "confirmado_t": 0, "fator": 1, "tokens_ponderados": 1,
                                                                    "resetou": False, "renova_efetiva": self.agora + 40 * 3600, "ritmo": 50.0, "origem": "estimado"}) as est:
            c = self.cota("claude-semanal")
        est.assert_not_called()
        self.assertEqual((c["usado_pct"], c["origem"]), (26.0, "real"))

    def test_real_de_2h_vira_estimativa_marcada(self):
        self.real("claude-semanal", 26, 40, idade_min=120)
        with mock.patch("orquestra.estimativa.estimar", return_value={"estimado_pct": 31.0, "base_pct": 26, "confirmado_t": 0, "fator": 1, "tokens_ponderados": 1,
                                                                    "resetou": False, "renova_efetiva": self.agora + 40 * 3600, "ritmo": 5.0, "origem": "estimado"}):
            c = self.cota("claude-semanal")
        self.assertEqual((c["usado_pct"], c["origem"], c["confirmado_pct"]), (31.0, "estimado", 26.0))

    def test_claude_liberado_com_real_26_mesmo_com_previsao_alta(self):
        self.real("claude-semanal", 26, 24, idade_min=3)
        self.real("claude-5h", 10, 4, idade_min=3)
        db.cota_registrar("codex", 90, self.agora + 120 * 3600, "codex:ao-vivo")
        saida = self.decidir()
        self.assertTrue(saida.startswith("claude —"), saida)
        self.assertIn("sobram 74,0 pts", saida)          # sobra = 100 − usado real

    def test_5h_real_75_bloqueia_claude(self):
        self.real("claude-semanal", 26, 24, idade_min=3)
        self.real("claude-5h", 75, 4, idade_min=3)
        db.cota_registrar("codex", 90, self.agora + 120 * 3600, "codex:ao-vivo")
        self.assertTrue(self.decidir().startswith("codex —"))

    def test_cota_velha_diz_qual_leitura_e_pede_informar(self):
        self.real("claude-semanal", 26, 24, idade_min=7 * 60)
        self.real("claude-5h", 10, 4, idade_min=3)
        db.cota_registrar("codex", 14, self.agora + 120 * 3600, "codex:ao-vivo")
        saida = self.decidir()
        self.assertIn("cota velha: Claude semanal lida há 7 h", saida)
        self.assertIn("orq cotas-informar", saida)
