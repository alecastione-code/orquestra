import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from orquestra import lancar, teste


class TestFreio(unittest.TestCase):
    def _freio(self, usado, horas, folga=1.5):
        with mock.patch.object(lancar.db, "cotas", return_value=[{"agente": "codex", "usado_pct": usado, "horas_ate_renovar": horas}]), \
             mock.patch.object(lancar, "_limites_executor", return_value={"ritmo_folga": folga}):
            return lancar.freio_ritmo()

    def test_segura_so_sol_nao_urgente(self):
        freio = self._freio(48, 151)
        self.assertIn("48% usado", freio)
        sol = {"urgente": 0, "modelo": "gpt-6.2-sol"}
        self.assertTrue(lancar._segura_ritmo(sol, freio))
        self.assertFalse(lancar._segura_ritmo(dict(sol, urgente=1), freio))
        self.assertFalse(lancar._segura_ritmo(dict(sol, modelo="gpt-6-luna"), freio))

    def test_no_ritmo_sem_renovacao_ou_desligado_nao_segura(self):
        for args in ((50, 84), (48, None), (48, 151, 0)):
            self.assertIsNone(self._freio(*args))


class TestRodadas(unittest.TestCase):
    def test_terceiro_ajuste_exige_rumo(self):
        with mock.patch.object(lancar, "_limites_executor", return_value={"max_ajustes": 2}):
            lancar._checar_rodadas("Tres casos ajuste 2", "")
            lancar._checar_rodadas("Tres casos revisao 5", "")
            lancar._checar_rodadas("Ajuste do PR #1071: x", "")
            with self.assertRaisesRegex(ValueError, "Rumo decidido"):
                lancar._checar_rodadas("Tres casos ajuste 3", "Conserte. Rumo decidido:")
            lancar._checar_rodadas("Tres casos ajuste 3", "x\nRumo decidido: dividir em dois PRs\n")


class TestVagaTeste(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        p = mock.patch.dict(os.environ, ORQ_VAGAS_TESTE=pasta.name)
        p.start(); self.addCleanup(p.stop)

    def test_devolve_o_codigo_do_comando(self):
        self.assertEqual(teste.rodar([sys.executable, "-c", "raise SystemExit(3)"]), 3)
        self.assertEqual(teste.rodar(["/nao/existe"]), 127)

    def test_terceiro_espera_e_sem_vaga_nao_roda(self):
        a, b = teste._tentar(), teste._tentar()
        self.addCleanup(b.close)
        with mock.patch.object(subprocess, "run") as run:
            self.assertEqual(teste.rodar(["x"], dormir=lambda s: None, espera_max=-1), 75)
            run.assert_not_called()
        threading.Timer(0.2, a.close).start()
        self.assertEqual(teste.rodar([sys.executable, "-c", ""], dormir=lambda s: time.sleep(0.05)), 0)

    def test_so_leitura_trava_abrindo_para_ler_e_sem_trava_roda_assim_mesmo(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"ORQ_VAGAS_TESTE": d}):
            for n in range(teste.VAGAS):
                p = os.path.join(d, "vaga-%d.lock" % n)
                open(p, "a").close()
                os.chmod(p, 0o400)
            a, b = teste._tentar(), teste._tentar()
            self.assertTrue(a and b)
            self.assertIsNone(teste._tentar())
            a.close(); b.close()
        with mock.patch.object(teste, "_tentar", side_effect=PermissionError("só leitura")):
            self.assertEqual(teste.rodar([sys.executable, "-c", "raise SystemExit(3)"]), 3)


if __name__ == "__main__":
    unittest.main()
