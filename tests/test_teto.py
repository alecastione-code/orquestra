"""Tetos e avisos isolados de dados reais."""
import importlib
import io
import json
import os
from datetime import datetime
from unittest import mock

from orquestra import cli, db, desperdicio, teto
from tests.base import Base


class TestTeto(Base):
    def setUp(self):
        super().setUp()
        self._antigo["ORQUESTRA_HOME"] = os.environ.get("ORQUESTRA_HOME")
        os.environ["ORQUESTRA_HOME"] = self.tmp
        teto._cache.update(chave=None, quando=0, dados=None)
        desperdicio._recentes.clear()
        self.agora = datetime(2026, 12, 15, 12)

    def item(self, orq=50, executor=2, atribuicao="sessao_mae"):
        return {"id": 7, "titulo": "Tarefa fictícia", "executor": executor,
                "orquestrador": orq, "sessao_mae": "sessao-ficticia", "atribuicao": atribuicao}

    def rel(self, dia=0, itens=None):
        return {"orquestrador_dia_brl": dia, "itens": itens if itens is not None else []}

    def _rodar(self, rel):
        with mock.patch.object(teto.custo_total, "relatorio", return_value=rel), mock.patch.object(teto.notificar, "enviar"):
            return teto.verificar(self.agora)

    def test_config_ausente_e_invalida(self):
        self.assertEqual(teto.carregar(), teto.PADRAO)
        pasta = os.path.join(self.tmp, "config")
        os.makedirs(pasta)
        with mock.patch.object(teto.config, "casa_orquestra", return_value=self.tmp):
            with open(os.path.join(pasta, "teto_orquestrador.json"), "w") as f:
                f.write('{"pct_max": "alto"}')
            self.assertEqual(teto.carregar(), teto.PADRAO)

    def test_teto_dia_uma_vez_e_persistente(self):
        self.assertEqual(len(self._rodar(self.rel(dia=1001))), 1)
        self.assertEqual(self._rodar(self.rel(dia=1001)), [])
        importlib.reload(teto)
        self.assertEqual(self._rodar(self.rel(dia=1001)), [])
        self.assertEqual(len([e for e in db.eventos() if e["tipo"] == "teto"]), 1)
        self.assertEqual(len([m for m in db.msgs("orquestrador") if "TETO" in m["texto"]]), 1)

    def test_percentual_e_minimo_executor(self):
        self.assertEqual(len(self._rodar(self.rel(itens=[self.item()]))), 1)
        self.assertEqual(self._rodar(self.rel(itens=[self.item()])), [])
        teto._cache["dados"] = None
        self.assertEqual(self._rodar(self.rel(itens=[self.item(orq=.6, executor=.9)])), [])

    def test_caminhando_so_com_desperdicio(self):
        self.assertEqual(self._rodar(self.rel(itens=[self.item(orq=30)])), [])
        teto._cache["dados"] = None
        desperdicio._recentes.append({"sessao": "sessao-ficticia", "sugestao": "Leitura em excesso", "hora": self.agora.timestamp()})
        self.assertEqual(len(self._rodar(self.rel(itens=[self.item(orq=30)]))), 1)
        self.assertIn("Caminhando para o teto", db.msgs("orquestrador")[0]["texto"])
        self.assertIn("Leitura em excesso", db.msgs("orquestrador")[0]["texto"])

    def test_executor_caro_alimenta_alerta_da_sessao_mae(self):
        tid = db.tarefa_nova("Execução fictícia", nivel=3, executor="Claude Sonnet")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET auto=1, custo_brl=2, iniciado=?, sessao_mae=?, modelo=?, ref=? WHERE id=?",
                        (self.agora.timestamp(), "sessao-ficticia", "claude-opus-5-5", "sub:ficticio", tid))
        with mock.patch.object(teto.notificar, "enviar"):
            desperdicio.verificar([], self.agora.timestamp())
        self.assertEqual(len(self._rodar(self.rel(itens=[self.item(orq=30)]))), 1)
        self.assertIn("subagente", db.msgs("orquestrador")[0]["texto"])

    def test_desligado(self):
        with mock.patch.dict(os.environ, {"ORQUESTRA_TETO": "0"}):
            self.assertEqual(self._rodar(self.rel(dia=200)), [])
        with mock.patch.object(teto, "carregar", return_value={**teto.PADRAO, "ligado": False}):
            self.assertEqual(self._rodar(self.rel(dia=200)), [])

    def test_cli_json(self):
        out = io.StringIO()
        with mock.patch.object(teto.custo_total, "relatorio", return_value=self.rel(dia=12, itens=[self.item()])):
            cli.main(["teto", "--json"], out=out)
        r = json.loads(out.getvalue())
        self.assertEqual(r["config"]["pct_max"], 2000)
        self.assertEqual(r["orquestrador_dia_brl"], 12)
        self.assertEqual(r["tarefas"][0]["pct"], 2500)
        self.assertEqual(r["alertados"], [])

    def test_calculo_cacheado_15_minutos(self):
        with mock.patch.object(teto.custo_total, "relatorio", return_value=self.rel()) as calcular:
            teto.resumo(self.agora)
            teto.resumo(self.agora.replace(minute=14))
            self.assertEqual(calcular.call_count, 1)
            teto.resumo(self.agora.replace(minute=15))
            self.assertEqual(calcular.call_count, 2)

    def test_rateio_nao_alerta_por_tarefa(self):
        self.assertEqual(self._rodar(self.rel(itens=[self.item(orq=500, atribuicao="rateio")])), [])

    def test_executor_caro_nao_notifica(self):
        tid = db.tarefa_nova("Execução fictícia", nivel=3, executor="Claude Sonnet")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET auto=1, custo_brl=2, iniciado=?, sessao_mae=?, modelo=?, ref=? WHERE id=?",
                        (self.agora.timestamp(), "sessao-ficticia", "claude-opus-5-5", "sub:ficticio", tid))
        with mock.patch.object(desperdicio, "coletores"), mock.patch("orquestra.notificar.enviar") as aviso:
            desperdicio.verificar([], self.agora.timestamp())
            desperdicio.verificar([], self.agora.timestamp() + 3600)
        aviso.assert_not_called()
        self.assertEqual(len(desperdicio._recentes), 1)
