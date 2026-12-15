import os
import importlib
import io
from unittest.mock import patch

from orquestra import autopiloto, db
from tests.base import Base


class TestAutopiloto(Base):
    def setUp(self):
        super().setUp()
        self.escreve("logs/fila.sh", "#!/bin/zsh\n")
        self.iniciadas = []

    def rodar(self, viva, agora=10_000):
        return autopiloto.rodada(agora, viva=lambda: viva, iniciar=self.iniciadas.append)

    def eventos(self):
        return [e["texto"] for e in db.eventos() if e["tipo"] == "autopiloto"]

    def test_fila_viva_nao_mexe(self):
        self.assertEqual(self.rodar(True), "fila viva")
        self.assertEqual((self.iniciadas, self.eventos()), ([], []))

    def test_fila_morta_religa_uma_vez_e_registra(self):
        self.assertEqual(self.rodar(False), "religada")
        self.assertEqual(self.iniciadas, [os.environ["ORQUESTRA_LOGS_CODEX"]])
        self.assertEqual(self.rodar(False, agora=10_300), "esperando")   # dentro de 10 min não insiste
        self.assertEqual(len(self.iniciadas), 1)
        self.assertEqual(self.rodar(False, agora=10_700), "religada")
        self.assertEqual(len(self.eventos()), 2)

    def test_sem_acesso_avisa_uma_vez_por_hora_e_nao_religa(self):
        os.remove(os.path.join(os.environ["ORQUESTRA_LOGS_CODEX"], "fila.sh"))
        self.assertEqual(self.rodar(False), "sem acesso")
        self.assertEqual(self.rodar(False, agora=10_600), "sem acesso")
        self.assertEqual(self.iniciadas, [])
        self.assertEqual(len(self.eventos()), 1)
        self.assertIn("sem acesso", self.eventos()[0])

    def test_desligado_por_variavel(self):
        os.environ["ORQUESTRA_AUTOPILOTO"] = "0"
        try:
            self.assertEqual(self.rodar(False), "desligado")
        finally:
            os.environ.pop("ORQUESTRA_AUTOPILOTO")
        self.assertEqual(self.iniciadas, [])

    def test_tres_religadas_sem_progresso_freiam_uma_vez(self):
        self.escreve("logs/fila.out", "erro 1\nerro 2\n")
        with patch("orquestra.notificar.enviar") as aviso:
            for t in (10_000, 10_700, 11_400):
                self.assertEqual(self.rodar(False, t), "religada")
            self.assertEqual(self.rodar(False, 12_100), "freio")
            self.assertEqual(self.rodar(False, 12_800), "freio")
        self.assertEqual(len(self.iniciadas), 3)
        aviso.assert_called_once()
        self.assertTrue(any("erro 2" in e for e in self.eventos()))
        self.assertEqual(autopiloto.estado()["seguidas"], 3)
        self.escreve("logs/fila.out", "erro 1\nerro 2\nprogresso\n")
        self.assertEqual(self.rodar(True, 13_000), "fila viva")
        self.assertFalse(autopiloto.estado()["freio"])

    def test_linha_nova_ou_fila_viva_resetam_contagem(self):
        self.rodar(False, 10_000)
        self.escreve("logs/fila.out", "linha nova\n")
        self.rodar(False, 10_700)
        self.assertEqual(autopiloto.estado()["seguidas"], 1)
        self.assertEqual(self.rodar(True, 11_400), "fila viva")
        self.assertEqual(autopiloto.estado()["seguidas"], 0)

    def test_estado_sobrevive_reload_e_destravar(self):
        self.rodar(False)
        mod = importlib.reload(autopiloto)
        self.assertEqual(mod.estado()["seguidas"], 1)
        from orquestra import cli
        saida = io.StringIO()
        self.assertEqual(cli.main(["autopiloto"], saida), 0)
        self.assertIn("religadas sem progresso: 1", saida.getvalue())
        self.assertEqual(cli.main(["autopiloto", "destravar"], io.StringIO()), 0)
        self.assertEqual(mod.estado()["seguidas"], 0)
        self.assertFalse(mod.estado()["freio"])

    def test_gate_mesma_falha_normalizada_e_refila_manual(self):
        p = self.escreve("logs/fila.out", (
            "10:00 #12 gate falhou, rerun: tests/b.js,tests/a.js run 123\n"
            "10:10 #12 FALHOU 2x (tests/a.js,tests/b.js run 456)\n"
            "10:20 #12 gate falhou, rerun: tests/b.js,tests/a.js run 789\n"))
        with patch("orquestra.notificar.enviar") as aviso:
            self.assertEqual(len(autopiloto.vigiar_gate()), 1)
            self.assertEqual(autopiloto.vigiar_gate(), [])
            aviso.assert_called_once()
            with open(p, "a") as f:
                f.write("10:30 #12 refila (pedido manual)\n")
                f.write("10:40 #12 gate falhou, rerun: tests/a.js,tests/b.js run 222\n")
            self.assertEqual(autopiloto.vigiar_gate(), [])
            with open(p, "a") as f:
                f.write("10:50 #12 gate falhou, rerun: tests/a.js,tests/b.js run 333\n")
                f.write("11:00 #12 gate falhou, rerun: tests/a.js,tests/b.js run 444\n")
            self.assertEqual(len(autopiloto.vigiar_gate()), 1)
        with open(p) as f:
            self.assertEqual(f.read().count("freio: mesma falha 3x"), 2)
        self.assertEqual(aviso.call_count, 2)
        self.assertEqual(sum(e["tipo"] == "gate" for e in db.eventos()), 2)

    def test_gate_falhas_diferentes_nao_freiam(self):
        self.escreve("logs/fila.out", "10:00 #12 gate falhou, rerun: erro a\n10:10 #12 gate falhou, rerun: erro b\n10:20 #12 gate falhou, rerun: erro c\n")
        with patch("orquestra.notificar.enviar") as aviso:
            self.assertEqual(autopiloto.vigiar_gate(), [])
        aviso.assert_not_called()

    def test_freio_desligado_nao_muda_fila(self):
        p = self.escreve("logs/fila.out", "10:00 #12 gate falhou, rerun: erro\n10:10 #12 gate falhou, rerun: erro\n10:20 #12 gate falhou, rerun: erro\n")
        os.environ["ORQUESTRA_FREIO"] = "0"
        try:
            self.assertEqual(autopiloto.vigiar_gate(), [])
        finally:
            os.environ.pop("ORQUESTRA_FREIO")
        with open(p) as f:
            self.assertNotIn("freio:", f.read())

    def test_gate_assinatura_com_parentese_freia_uma_vez(self):
        self.escreve("logs/fila.out", "10:00 #12 gate falhou, rerun: sem resposta (rerun #1)\n" * 3)
        with patch("orquestra.notificar.enviar") as aviso:
            self.assertEqual(len(autopiloto.vigiar_gate()), 1)
            self.assertEqual(autopiloto.vigiar_gate(), [])
        self.assertEqual(aviso.call_count, 1)
