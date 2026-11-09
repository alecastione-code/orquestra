import json
import os
import threading
import time
import urllib.error
import urllib.request

from orquestra import db, hierarquia, servidor
from tests.base import Base

SKILL = """# Orquestrar

## Hierarquia (do mais barato ao mais caro)

| Nível | Executor | Para quê | Nunca para |
|---|---|---|---|
| 0 | Script (sem modelo) | checagens | julgamento |
| 1 | Claude **Haiku** | leitura | decidir |
| 2 | Claude **Sonnet** | código | dinheiro |
| 3 | Modelo do orquestrador | brief | trabalho braçal |
| — | Codex com navegador | sessão logada | o que a API resolve |

**Subir de nível** só quando: falhou 2×.
Segunda linha. **Descer** sempre que for mecânico.

## Orçamento
texto fora da seção
"""


class TestParser(Base):
    def test_le_niveis_lateral_e_subir_descer(self):
        r = hierarquia.interpretar(SKILL)
        self.assertEqual([n["nivel"] for n in r["niveis"]], [0, 1, 2, 3])
        self.assertEqual(r["niveis"][1], {"nivel": 1, "executor": "Claude Haiku", "para_que": "leitura", "nunca_para": "decidir"})
        self.assertEqual(r["lateral"]["executor"], "Codex com navegador")
        self.assertEqual(r["subir_descer"], "Subir de nível só quando: falhou 2×. Segunda linha. Descer sempre que for mecânico.")

    def test_secao_ausente(self):
        with self.assertRaises(hierarquia.RegraNaoEncontrada):
            hierarquia.interpretar("# nada\n## Outra\n")

    def test_arquivo_ausente(self):
        with self.assertRaises(hierarquia.RegraNaoEncontrada) as c:
            hierarquia.regra()
        self.assertIn("regra não encontrada em", str(c.exception))
        self.assertIn("orquestrar", str(c.exception))


class TestRota(Base):
    def setUp(self):
        super().setUp()
        self.srv = servidor.criar(porta=0)
        self.p = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        super().tearDown()

    def get(self):
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/api/hierarquia" % self.p) as x:
                return x.status, json.loads(x.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_sem_arquivo_devolve_erro_legivel(self):
        c, r = self.get()
        self.assertEqual(c, 404)
        self.assertIn("regra não encontrada em", r["erro"])

    def test_contadores_por_nivel(self):
        self.escreve("claude/skills/orquestrar/SKILL.md", SKILL)
        a = db.tarefa_nova("ler logs", 1)
        db.tarefa_pegar(a, "agente-a")
        b = db.tarefa_nova("codar tela", 2)
        db.tarefa_pegar(b, "agente-b")
        db.tarefa_feita(b, "ok")           # nível 2 vai a 'aguardando', conta como concluída hoje
        c_ = db.tarefa_nova("antiga", 2)
        db.tarefa_pegar(c_, "agente-c")
        db.tarefa_feita(c_, "ok")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET concluido=? WHERE id=?", (time.time() - 3 * 86400, c_))
        c, r = self.get()
        self.assertEqual(c, 200)
        n = {x["nivel"]: x for x in r["niveis"]}
        self.assertEqual(n[2]["concluidas_hoje"], 1)
        self.assertEqual(n[1]["concluidas_hoje"], 0)
        self.assertEqual(n[1]["ativos"], 1)
        self.assertEqual([t for t in n[1]["titulos"]], ["ler logs"])
        self.assertEqual(n[3]["ativos"], 0)
        self.assertTrue(r["fonte"].endswith("orquestrar/SKILL.md"))
        self.assertIn("Subir de nível", r["subir_descer"])
