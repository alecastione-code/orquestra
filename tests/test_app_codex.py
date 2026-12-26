import subprocess
import unittest
from unittest import mock

from orquestra import app_codex


class TestAppCodex(unittest.TestCase):
    @mock.patch('orquestra.app_codex.time.sleep')
    @mock.patch('orquestra.app_codex.subprocess.run')
    def test_fechado_abre_e_espera(self, run, sleep):
        run.side_effect = [subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0),
                           subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0)]
        self.assertIsNone(app_codex.garantir_aberto())
        self.assertEqual(run.call_args_list[1].args[0],
                         ['open', '-g', '-j', '-a', '/Applications/ChatGPT.app'])
        sleep.assert_called_once()

    @mock.patch('orquestra.app_codex.subprocess.run')
    def test_aberto_nao_abre(self, run):
        run.return_value = subprocess.CompletedProcess([], 0)
        self.assertIsNone(app_codex.garantir_aberto())
        run.assert_called_once()

    @mock.patch('orquestra.app_codex.subprocess.run')
    def test_open_falha(self, run):
        run.side_effect = [subprocess.CompletedProcess([], 1),
                           subprocess.CompletedProcess([], 1, stderr='app indisponível')]
        self.assertIn('app indisponível', app_codex.garantir_aberto())
