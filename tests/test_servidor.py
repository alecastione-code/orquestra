import json
import os
import threading
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from orquestra import servidor
from tests.base import Base


class TestServidor(Base):
    def setUp(self):
        super().setUp()
        self.srv = servidor.criar(porta=0)
        self.p = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        super().tearDown()

    def chama(self, caminho, corpo=None, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (self.p, caminho), data=json.dumps(corpo).encode() if corpo is not None else None, headers=h)
        try:
            with urllib.request.urlopen(r) as x:
                return x.status, json.loads(x.read() or b"null") if "json" in x.headers["Content-Type"] else x.read()
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_visao_e_tarefa(self):
        c, v = self.chama("/api/visao")
        self.assertEqual(c, 200)
        self.assertIn("agentes", v)
        c, r = self.chama("/api/tarefas", {"titulo": "t", "nivel": 1})
        self.assertEqual(c, 200)
        self.chama("/api/tarefas/%d" % r["id"], {"acao": "pegar", "agente": "x"})
        self.assertEqual(self.chama("/api/tarefas?estado=pega")[1][0]["agente"], "x")

    def test_skill_exige_confirmacao(self):
        c, e = self.chama("/api/skills", {"nome": "a", "acao": "desativar"})
        self.assertEqual(c, 400)
        self.assertIn("confirma", e["erro"])

    def test_recomendar(self):
        self.assertEqual(self.chama("/api/recomendar", {"descricao": "decidir preço"})[1]["nivel"], 3)

    def test_disparar_limpeza_worktrees_chama_script_do_zelador(self):
        with tempfile.TemporaryDirectory() as pasta:
            zelador = os.path.join(pasta, "zelador")
            os.mkdir(zelador)
            script = os.path.join(zelador, "limpa-worktrees-auto.sh")
            with open(script, "w"):
                pass
            with patch.object(servidor.config, "pasta_logs_codex", return_value=pasta), patch.object(servidor.subprocess, "run") as run:
                servidor.disparar_limpeza_worktrees()
            run.assert_called_once_with([script], check=False)

    def test_painel_e_seguranca(self):
        c, corpo = self.chama("/")
        self.assertEqual(c, 200)
        self.assertEqual(self.chama("/../orquestra/db.py")[0], 404)
        self.assertEqual(self.chama("/api/mensagens", {"texto": "oi"}, {"Origin": "http://evil.com"})[0], 403)
        self.assertEqual(self.chama("/api/visao", None, {"Host": "evil.com"})[0], 403)


if __name__ == "__main__":
    unittest.main()


class TestLimpezaWorktreesLoop(unittest.TestCase):
    def test_dispara_a_cada_intervalo_injetado(self):
        sonos = []
        with patch.object(servidor, 'disparar_limpeza_worktrees') as d:
            servidor.limpeza_worktrees_em_loop(dormir=sonos.append, intervalo=3600, vezes=3)
        self.assertEqual(d.call_count, 3)
        self.assertEqual(sonos, [3600, 3600, 3600])
