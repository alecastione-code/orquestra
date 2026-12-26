"""First-run CLI and isolation checks."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from orquestra import cli


ROOT = pathlib.Path(__file__).resolve().parents[1]


class ZeroConfig(unittest.TestCase):
    def test_first_run_and_essential_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            env = dict(os.environ, HOME=tmp, ORQUESTRA_HOME=str(home / "orq"),
                       ORQUESTRA_SEM_GH="1", ORQUESTRA_CODEX_HOME=str(home / "codex"),
                       ORQUESTRA_CLAUDE_HOME=str(home / "claude"), PATH="/usr/bin:/bin",
                       ORQUESTRA_PS="", ORQUESTRA_PS_PP="")
            for key in ("ORQUESTRA_DB", "ORQ_TAREFA", "ORQ_AGENTE", "ORQUESTRA_PROJETOS"):
                env.pop(key, None)
            commands = [
                ["tarefa", "nova", "First task"], ["tarefa", "lista"], ["vagas"], ["status"],
                ["--help"], ["msgs"], ["cotas"], ["custos"], ["precos"],
                ["projeto", "lista"], ["projeto", "ver"], ["executor"],
                ["msg", "me", "hello"], ["tarefa", "lista"], ["lancar", "--help"],
                ["tarefa", "pronta", "--help"], ["esperar", "--help"], ["teto"],
            ]
            for args in commands:
                with self.subTest(args=args):
                    p = subprocess.run([sys.executable, "-m", "orquestra.cli", *args],
                                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=20)
                    output = p.stdout + p.stderr
                    self.assertEqual(p.returncode, 0, output)
                    for forbidden in ("Traceback", "Runner.Worker", "PASSAGEM", "Seller", "dono"):
                        self.assertNotIn(forbidden, output)
            self.assertTrue((home / "orq" / "orquestra.db").is_file())
            p = subprocess.run([sys.executable, "-m", "orquestra.cli", "--help-all"],
                               cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0)
            self.assertIn("pendentes-conferir", p.stdout)

    def test_status_does_not_query_another_home(self):
        with mock.patch.dict(os.environ, {"ORQUESTRA_HOME": "/tmp/other-orquestra"}):
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("cross-home request")):
                self.assertIsNone(cli._status_do_servidor(set()))
