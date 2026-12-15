"""Teto de cota com dados e nomes fictícios."""
import importlib
import io
import json
import os
from datetime import datetime
from unittest import mock

from orquestra import cli, db, teto
from tests.base import Base


class TestTeto(Base):
    def setUp(self):
        super().setUp()
        self._antigo["ORQUESTRA_HOME"] = os.environ.get("ORQUESTRA_HOME")
        os.environ["ORQUESTRA_HOME"] = self.tmp
        teto._cache.update(chave=None, quando=0, dados=None)
        self.agora = datetime(2026, 12, 15, 12)

    def item(self, claude=0, codex=0, atribuicao="sessao_mae", brl=1):
        return {"id": 7, "titulo": "Tarefa fictícia", "executor": brl, "orquestrador": brl,
                "cota_pts": claude + codex, "claude_cota_pts": claude,
                "sessao_mae": "sessao-ficticia", "atribuicao": atribuicao}

    def rel(self, itens=None, brl=0):
        return {"orquestrador_dia_brl": brl, "itens": itens if itens is not None else []}

    def cota(self, agente="claude-semanal", hoje=0, usado=10, ritmo=0, renova_h=48, estoura=False):
        return {"agente": agente, "janela_h": 5 if agente == "claude-5h" else 168,
                "consumo_hoje": hoje, "usado_pct": usado, "ritmo_atual": ritmo,
                "ritmo_permitido": 10, "ritmo_unidade": "pts/h" if agente == "claude-5h" else "pts/dia",
                "previsao_fim_pct": 120 if estoura else 20,
                "renova_em": self.agora.timestamp() + renova_h * 3600, "estoura": estoura}

    def rodar(self, rel, cotas=(), cinco=0):
        with mock.patch.object(teto.custo_total, "relatorio", return_value=rel), \
             mock.patch.object(teto.db, "cotas", return_value=list(cotas)), \
             mock.patch.object(teto, "_pontos_5h", return_value=cinco), \
             mock.patch.object(teto.notificar, "enviar"):
            return teto.verificar(self.agora)

    def test_config_velha_cai_nos_novos_padroes(self):
        pasta = os.path.join(self.tmp, "config")
        os.makedirs(pasta)
        with open(os.path.join(pasta, "teto_orquestrador.json"), "w") as f:
            json.dump({"teto_dia_brl": 1000, "teto_tarefa_brl": 100, "pct_max": 2000,
                       "minimo_executor_brl": 1, "ligado": True}, f)
        self.assertEqual(teto.carregar(), teto.PADRAO)
        self.assertNotIn("teto_dia_brl", teto.carregar())

    def test_tarefa_5h_um_aviso_persistente(self):
        rel = self.rel([self.item()])
        self.assertEqual(len(self.rodar(rel, cinco=5)), 1)
        self.assertEqual(self.rodar(rel, cinco=5), [])
        importlib.reload(teto)
        self.assertEqual(self.rodar(rel, cinco=5), [])
        self.assertEqual(len([e for e in db.eventos() if e["tipo"] == "teto"]), 1)

    def test_pontos_5h_usam_fator_e_pesos_da_estimativa(self):
        balde = str(int(self.agora.timestamp() - 3600)) + "|claude-opus-5-5"
        with mock.patch.object(teto.transcritos, "carregar", return_value=[
            {"sessao": "sessao-ficticia", "baldes": {balde: (100, 0, 0, 0)}}]):
            c = {**self.cota("claude-5h", renova_h=2), "fator": 0.01}
            self.assertEqual(teto._pontos_5h("sessao-ficticia", c, self.agora), 3)

    def test_rateio_nao_dispara_tarefa_claude(self):
        self.assertEqual(self.rodar(self.rel([self.item(claude=20, atribuicao="rateio")]), cinco=40), [])

    def test_codex_direto_usa_pontos_da_sessao(self):
        self.assertEqual(len(self.rodar(self.rel([self.item(codex=2, atribuicao=None)]))), 1)

    def test_executor_claude_direto_recebe_pontos(self):
        item = self.item(atribuicao="rateio")
        row = {"fonte": "claude", "brl": 10, "tarefa_id": 7,
               "orquestrador": False, "sessao": "exec-ficticia"}
        with mock.patch.object(teto.custos, "linhas", return_value=[row]), \
             mock.patch.object(teto.db, "cota_consumo", return_value=2):
            self.assertEqual(len(self.rodar(self.rel([item]))), 1)
        self.assertIn("2.0% da cota semanal Claude", db.msgs("orquestrador")[0]["texto"])

    def test_estouro_com_hora_e_sem_estouro(self):
        rel = self.rel()
        self.assertEqual(self.rodar(rel, [self.cota(usado=90, ritmo=2, renova_h=12)]), [])
        teto._cache["dados"] = None
        self.assertEqual(len(self.rodar(rel, [self.cota(usado=90, ritmo=48, renova_h=12, estoura=True)])), 1)
        texto = db.msgs("orquestrador")[0]["texto"]
        self.assertIn("estoura 15/12 17:00", texto)
        self.assertIn("renova 16/12 00:00", texto)

    def test_projecao_nao_depende_do_sinal_estoura_do_orcamento(self):
        c = {**self.cota(usado=40, ritmo=240, renova_h=12), "previsao_fim_pct": 110}
        self.assertEqual(len(self.rodar(self.rel(), [c])), 1)

    def test_cota_ja_esgotada_nao_e_projecao(self):
        c = {**self.cota(usado=100, ritmo=240, renova_h=12), "previsao_fim_pct": 120}
        self.assertEqual(self.rodar(self.rel(), [c]), [])

    def test_parcela_orquestrador(self):
        self.assertEqual(len(self.rodar(self.rel([self.item(claude=9, atribuicao="rateio")]),
                                        [self.cota(hoje=10)])), 1)
        self.assertIn("90.0%", db.msgs("orquestrador")[0]["texto"])

    def test_dia_so_avisa_quando_ritmo_estoura(self):
        c = {**self.cota("codex", hoje=16), "previsao_fim_pct": 90}
        self.assertEqual(self.rodar(self.rel(), [c]), [])
        c["previsao_fim_pct"] = 120
        self.assertEqual(len(self.rodar(self.rel(), [c])), 1)

    def test_reais_so_comparacao(self):
        self.assertEqual(self.rodar(self.rel([self.item(brl=100000)], brl=100000),
                                    [self.cota(hoje=0.1)]), [])

    def test_desligado(self):
        with mock.patch.dict(os.environ, {"ORQUESTRA_TETO": "0"}):
            self.assertEqual(self.rodar(self.rel([self.item(claude=40)])), [])

    def test_cli_json(self):
        out = io.StringIO()
        with mock.patch.object(teto.custo_total, "relatorio", return_value=self.rel([self.item(claude=2)])), \
             mock.patch.object(teto.db, "cotas", return_value=[self.cota(hoje=4)]), \
             mock.patch.object(teto, "_pontos_5h", return_value=3):
            cli.main(["teto", "--json"], out=out)
        r = json.loads(out.getvalue())
        self.assertEqual(r["janelas"][0]["usado_pct"], 10)
        self.assertEqual(r["tarefas"][0]["claude_semanal_pct"], 2)
        self.assertEqual(r["tarefas"][0]["atribuicao"], "direta")
        self.assertEqual(r["parcela_orquestrador_pct"], 50)

    def test_cache_15_minutos(self):
        with mock.patch.object(teto.custo_total, "relatorio", return_value=self.rel()) as calcular, \
             mock.patch.object(teto.db, "cotas", return_value=[]):
            teto.resumo(self.agora)
            teto.resumo(self.agora.replace(minute=14))
            self.assertEqual(calcular.call_count, 1)
            teto.resumo(self.agora.replace(minute=15))
            self.assertEqual(calcular.call_count, 2)
