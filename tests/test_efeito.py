import io
import json
import os
import sqlite3
import time
import unittest
from unittest import mock

from orquestra import cli, db, efeito, melhorias, metricas
from tests.base import Base

DIA = 86400


def orq(*a):
    out = io.StringIO()
    return cli.main(list(a), out), out.getvalue()


def cartao(chave="x:1", problema="p", **extra):
    s = melhorias._s(chave, problema, "ev", "prop", "g", "c", "Sonnet", "baixo", 5.0)
    s.update(extra)
    return s


class BaseEfeito(Base):
    def setUp(self):
        super().setUp()
        efeito._cache.update(t=0, rows=[])
        efeito._memo.clear()

    def velho(self, mid, dias):
        """Recua o instante em que o cartão foi aplicado."""
        with db.conectar() as con:
            con.execute("UPDATE melhorias SET aplicado_em=aplicado_em-? WHERE id=?", (dias * DIA, mid))


class TestMigracao(BaseEfeito):
    def test_banco_antigo_ganha_colunas_e_mantem_cartoes(self):
        p = os.environ["ORQUESTRA_DB"]
        os.makedirs(os.path.dirname(p))
        con = sqlite3.connect(p)
        con.executescript("""CREATE TABLE melhorias (
          id INTEGER PRIMARY KEY AUTOINCREMENT, chave TEXT NOT NULL, problema TEXT NOT NULL, evidencia TEXT DEFAULT '',
          proposta TEXT DEFAULT '', ganho TEXT DEFAULT '', custo TEXT DEFAULT '', executor TEXT DEFAULT '', risco TEXT DEFAULT '',
          prioridade REAL NOT NULL DEFAULT 0, estado TEXT NOT NULL DEFAULT 'sugerida' CHECK(estado IN ('sugerida','aplicada','aprovada','recusada','feita')),
          tarefa_id INTEGER, origem TEXT DEFAULT 'analise', criado REAL NOT NULL, atualizado REAL NOT NULL);
          INSERT INTO melhorias(chave,problema,estado,criado,atualizado) VALUES ('velha','Problema velho','feita',100,100);""")
        con.commit(); con.close()
        ls = melhorias.lista()
        self.assertEqual([m["problema"] for m in ls], ["Problema velho"])
        for campo in ("metrica", "linha_base", "linha_base_em", "meta", "efeito", "efeito_valor", "efeito_em", "aplicado_em"):
            self.assertIn(campo, ls[0])
        self.assertEqual(ls[0]["efeito"], "")


class TestJulgar(unittest.TestCase):
    def test_regras(self):
        j = efeito.julgar
        self.assertEqual(j(100, 80, None, "menor"), "funcionou")           # melhorou mais de 10%
        self.assertEqual(j(100, 95, None, "menor"), "nao_funcionou")       # melhora dentro do ruído
        self.assertEqual(j(100, 130, None, "menor"), "nao_funcionou")      # piorou
        self.assertEqual(j(75, 85, None, "maior"), "funcionou")
        self.assertEqual(j(75, 76, 80, "maior"), "nao_funcionou")
        self.assertEqual(j(75, 80, 80, "maior"), "funcionou")              # bateu a meta
        self.assertEqual(j(27, 0, 0, "menor"), "funcionou")
        self.assertEqual(j(None, 5, None, "menor"), "sem_medida")          # sem linha de base não se inventa
        self.assertEqual(j(10, None, None, "menor"), "aguardando")         # sem leitura nova ainda


class TestInferir(BaseEfeito):
    def test_mapeia_pela_origem_e_problema(self):
        i = efeito.inferir("metrica:gate_1a", "Métrica fora da meta: Gate verde na 1ª tentativa", "", 1.0)
        self.assertEqual((i["metrica"], i["meta"]), ("gate_1a", 80))
        i = efeito.inferir("repetido-cmd:orq status --json | python3", "Comando rodado 45× nas sessões", "`orq status`, 45 vezes", 1.0)
        self.assertEqual(i["metrica"], "cmd:orq status --json | python3")
        self.assertEqual(i["linha_base"], 45.0)                            # contagem registrada na análise do dia
        i = efeito.inferir("repetido-tarefa:gate #N", "Mesma tarefa criada 12× à mão", "", 1.0)
        self.assertEqual((i["metrica"], i["linha_base"]), ("tarefa:gate #N", 12.0))
        i = efeito.inferir("gate:release-gate", "Gate falhou 2× pelo mesmo motivo", "", 1.0)
        self.assertEqual(i["metrica"], "gate_1a")
        for chave in ("skill-otimizar:ponytail", "feedback:x", "manual:y", "cota-ritmo:codex:2026-11-08", "travamentos"):
            self.assertEqual(efeito.inferir(chave, "p", "", 1.0)["metrica"], "", chave)


class TestAplicarEMedir(BaseEfeito):
    def test_aplicar_grava_linha_de_base_e_fica_aguardando(self):
        with mock.patch.object(efeito, "valor", return_value=100.0):
            mid = melhorias.registrar(cartao("a:1", metrica="custo_dia", meta=80), "manual", estado="aplicada")
        m = melhorias._get(mid)
        self.assertEqual((m["estado"], m["metrica"], m["linha_base"], m["efeito"], m["meta"]), ("aplicada", "custo_dia", 100.0, "aguardando", 80.0))
        self.assertAlmostEqual(m["linha_base_em"], time.time(), delta=5)
        self.assertAlmostEqual(m["aplicado_em"], time.time(), delta=5)
        self.assertIsNone(m["tarefa_id"])                                  # cadastro direto não cria tarefa

    def test_linha_de_base_explicita_dos_relatorios_vale(self):
        mid = melhorias.registrar(cartao("a:2", metrica="custo_dia", linha_base=321.5, linha_base_em=1794000000.0), "manual", estado="aplicada")
        m = melhorias._get(mid)
        self.assertEqual((m["linha_base"], m["linha_base_em"]), (321.5, 1794000000.0))

    def test_sem_metrica_vira_sem_medida(self):
        mid = melhorias.registrar(cartao("a:3"), "manual", estado="aplicada")
        self.assertEqual(melhorias._get(mid)["efeito"], "sem_medida")

    def test_medir_respeita_dias_e_marca_efeito(self):
        with mock.patch.object(efeito, "valor", return_value=100.0):
            novo = melhorias.registrar(cartao("n:1", metrica="custo_dia"), "manual", estado="aplicada")
            velho = melhorias.registrar(cartao("n:2", metrica="custo_dia"), "manual", estado="aplicada")
            pior = melhorias.registrar(cartao("n:3", metrica="custo_dia"), "manual", estado="aplicada")
            sem = melhorias.registrar(cartao("n:4"), "manual", estado="aplicada")
        self.velho(velho, 3)
        self.velho(pior, 3)
        with mock.patch.object(efeito, "valor", side_effect=lambda m, dias, agora=None: 60.0 if len(dias) else None):
            r = melhorias.medir(dias=2)
        self.assertEqual(melhorias._get(novo)["efeito"], "aguardando")      # só tem 0 dia
        self.assertEqual(melhorias._get(sem)["efeito"], "sem_medida")
        m = melhorias._get(velho)
        self.assertEqual((m["efeito"], m["efeito_valor"]), ("funcionou", 60.0))
        self.assertIsNotNone(m["efeito_em"])
        self.assertEqual({x["id"] for x in r}, {velho, pior})
        with db.conectar() as con:
            con.execute("UPDATE melhorias SET linha_base=40 WHERE id=?", (pior,))
        with mock.patch.object(efeito, "valor", return_value=60.0):
            melhorias.medir(dias=2, forcar=True)
        self.assertEqual(melhorias._get(pior)["efeito"], "nao_funcionou")

    def test_cartao_antigo_sem_campos_e_preenchido_pela_origem_sem_inventar_base(self):
        t = time.time() - 5 * DIA
        with db.conectar() as con:
            for chave in ("metrica:gate_1a", "skill-otimizar:x", "metrica:tempo_ar"):
                con.execute("INSERT INTO melhorias(chave,problema,estado,origem,criado,atualizado) VALUES (?,?,?,?,?,?)", (chave, "p " + chave, "aplicada", "analise", t, t))
        with mock.patch.object(efeito, "valor", side_effect=lambda m, dias, agora=None: 90.0 if m == "gate_1a" else None):
            melhorias.medir(dias=2)
        por = {m["chave"]: m for m in melhorias.lista()}
        g = por["metrica:gate_1a"]
        self.assertEqual((g["metrica"], g["linha_base"], g["meta"]), ("gate_1a", 90.0, 80.0))
        self.assertAlmostEqual(g["linha_base_em"], t, delta=1)
        self.assertEqual(por["skill-otimizar:x"]["efeito"], "sem_medida")
        self.assertEqual(por["metrica:tempo_ar"]["efeito"], "sem_medida")   # métrica sem série na data: sem linha de base
        self.assertEqual(por["metrica:tempo_ar"]["metrica"], "tempo_ar")

    def test_feita_grava_linha_de_base_se_ainda_nao_tinha(self):
        with db.conectar() as con:
            t = time.time()
            con.execute("INSERT INTO melhorias(chave,problema,estado,origem,criado,atualizado) VALUES ('perguntas','p','aprovada','manual',?,?)", (t, t))
        mid = melhorias.lista()[0]["id"]
        with mock.patch.object(efeito, "valor", return_value=9.0):
            melhorias.feita(mid)
        m = melhorias._get(mid)
        self.assertEqual(m["estado"], "feita")
        self.assertIn(m["efeito"], ("sem_medida", "aguardando"))

    def test_resumo_conta_efeitos(self):
        with db.conectar() as con:
            t = time.time()
            for i, e in enumerate(["funcionou", "funcionou", "nao_funcionou", "sem_medida", "aguardando", ""]):
                con.execute("INSERT INTO melhorias(chave,problema,estado,efeito,criado,atualizado) VALUES (?,?,?,?,?,?)", ("k%d" % i, "p", "aplicada", e, t, t))
            con.execute("INSERT INTO melhorias(chave,problema,estado,efeito,criado,atualizado) VALUES ('s','p','sugerida','funcionou',?,?)", (t, t))
        r = melhorias.resumo_efeito()
        self.assertEqual((r["funcionou"], r["nao_funcionou"], r["sem_medida"], r["aguardando"]), (2, 1, 2, 1))   # '' conta como sem_medida; sugerida fica de fora


class TestMetricasNovas(BaseEfeito):
    def test_cartoes_novos_no_orq_metricas(self):
        cs, _ = metricas.cartoes()
        ids = [c["id"] for c in cs]
        for novo in ("custo_dia", "custo_dia_opus", "custo_dia_sonnet", "rodadas_igual_dia", "minutos_gate", "minutos_build"):
            self.assertIn(novo, ids)
        self.assertTrue(all(len(c["serie"]) == 4 for c in cs))

    def test_agregar_media_por_dia(self):
        pd = {"2026-11-08": (100.0, 1), "2026-11-09": (50.0, 1)}
        self.assertEqual(efeito.agregar(pd, ["2026-11-08", "2026-11-09", "2026-11-10"]), 75.0)
        self.assertIsNone(efeito.agregar({}, ["2026-11-08"]))

    def test_custo_por_dia_e_modelo(self):
        linhas = [{"fonte": "claude", "dia": "2026-11-08", "modelo": "claude-opus-5-5", "brl": 100.0},
                  {"fonte": "claude", "dia": "2026-11-08", "modelo": "claude-sonnet-5-5", "brl": 30.0},
                  {"fonte": "claude", "dia": "2026-11-09", "modelo": "claude-opus-5-5", "brl": 60.0}]
        with mock.patch.object(efeito.custos, "linhas", return_value=linhas):
            dias = ["2026-11-08", "2026-11-09"]
            self.assertEqual(efeito.valor("custo_dia", dias), 95.0)
            self.assertEqual(efeito.valor("custo_dia_opus", dias), 80.0)
            self.assertEqual(efeito.valor("custo_dia_sonnet", dias), 15.0)

    def test_minutos_de_gate_e_de_build(self):
        with mock.patch.object(efeito.sellerturbo, "runs_ci", return_value=[("2026-11-09", 20.0), ("2026-11-09", 10.0), ("2026-11-08", 30.0)]):
            self.assertEqual(efeito.valor("minutos_gate", ["2026-11-08", "2026-11-09"]), 20.0)
        with mock.patch.object(efeito.trabalhos, "deploys_minutos", return_value=[("2026-11-09", 14.0)]):
            self.assertEqual(efeito.valor("minutos_build", ["2026-11-09"]), 14.0)

    def test_tarefa_repetida_conta_por_dia(self):
        for _ in range(3):
            db.tarefa_nova("Conferir fila 7 no ar", nivel=1)
        hoje = time.strftime("%Y-%m-%d")
        self.assertEqual(efeito.valor("tarefa:conferir fila N no ar", [hoje]), 3.0)


class TestCli(BaseEfeito):
    def test_lista_mostra_efeito_e_medir_roda(self):
        with mock.patch.object(efeito, "valor", return_value=100.0):
            mid = melhorias.registrar(cartao("c:1", "Cortar custo", metrica="custo_dia"), "manual", estado="aplicada")
        self.velho(mid, 3)
        with mock.patch.object(efeito, "valor", return_value=50.0):
            rc, out = orq("melhorias", "medir")
        self.assertEqual(rc, 0)
        self.assertIn("#%d" % mid, out)
        self.assertIn("funcionou", out)
        rc, out = orq("melhorias", "lista")
        self.assertIn("funcionou", out)
        js = json.loads(orq("melhorias", "lista", "--json")[1])
        self.assertEqual(js[0]["efeito"], "funcionou")

    def test_nova_com_metrica_base_e_aplicada(self):
        rc, out = orq("melhoria", "nova", "--problema", "Casca mínima", "--metrica", "custo_dia_opus", "--meta", "200", "--linha-base", "227.5",
                      "--base-em", "2026-11-09", "--aplicada")
        self.assertEqual(rc, 0)
        m = melhorias.lista()[0]
        self.assertEqual((m["estado"], m["metrica"], m["linha_base"], m["meta"], m["efeito"]), ("aplicada", "custo_dia_opus", 227.5, 200.0, "aguardando"))
        self.assertEqual(time.strftime("%Y-%m-%d", time.localtime(m["linha_base_em"])), "2026-11-09")

    def test_analisar_dia_tambem_mede(self):
        with mock.patch("orquestra.melhorias.medir", return_value=[]) as med:
            orq("melhorias", "analisar", "--dia")
        med.assert_called_once()

    def test_rodada_diaria_mede(self):
        from datetime import datetime
        with mock.patch("orquestra.melhorias.medir", return_value=[]) as med:
            melhorias.rodada_diaria(datetime.now().replace(hour=22, minute=5))
        med.assert_called_once()


if __name__ == "__main__":
    unittest.main()
