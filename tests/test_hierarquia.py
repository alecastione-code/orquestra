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

    def test_agentes_resumo_e_feed(self):
        self.escreve("claude/skills/orquestrar/SKILL.md", SKILL)
        a = db.tarefa_nova("ler logs", 1)
        db.tarefa_pegar(a, "agente-a")
        b = db.tarefa_nova("codar tela", 2)
        db.tarefa_pegar(b, "agente-b")
        db.tarefa_feita(b, "ok")
        c = db.tarefa_nova("decidir", 3)
        db.tarefa_pegar(c, "agente-c")
        db.tarefa_feita(c, "ok")
        with db.conectar() as con:
            db.evento(con, "melhoria", "ruído fora do feed")
        _, r = self.get()
        n = {x["nivel"]: x for x in r["niveis"]}
        ag = n[1]["agentes"]
        self.assertEqual([x["titulo"] for x in ag], ["ler logs"])
        for campo in ("id", "etapa", "cpu", "tempo_s", "estado"):
            self.assertIn(campo, ag[0])
        # o gate do próprio unittest pode aparecer como card N0 no Ao vivo; por isso compara com a soma dos níveis
        self.assertEqual(r["resumo"], {"ativos": sum(x["ativos"] for x in r["niveis"]), "hoje": 2, "pct_abaixo_n3": 50})
        self.assertGreaterEqual(r["resumo"]["ativos"], 1)
        self.assertLessEqual(len(r["feed"]), 8)
        self.assertTrue(r["feed"])
        self.assertNotIn("melhoria", [f["tipo"] for f in r["feed"]])
        self.assertNotIn("melhoria", [f["tipo"] for f in r["feed"]])

    def test_finalizado_nao_conta_como_agora(self):
        self.escreve("claude/skills/orquestrar/SKILL.md", SKILL)
        a = db.tarefa_nova("ler logs", 1)
        db.tarefa_pegar(a, "agente-a")
        self.get()                          # o Ao vivo vê a tarefa viva
        db.tarefa_feita(a, "ok")
        from orquestra import aovivo
        aovivo.AMOSTRADOR.ultima["quando"] = 0
        _, r = self.get()
        self.assertEqual({x["nivel"]: x["ativos"] for x in r["niveis"]}[1], 0)

    def test_feed_em_frases_com_titulo_e_nivel(self):
        self.escreve("claude/skills/orquestrar/SKILL.md", SKILL)
        a = db.tarefa_nova("Pirâmide animada", 2)
        db.tarefa_pegar(a, "sonnet-1")
        db.tarefa_feita(a, "ok")
        db.tarefa_revisada(a, "orquestrador")
        b = db.tarefa_nova("Ler faturas", 1)
        db.tarefa_pegar(b, "haiku-1")
        db.tarefa_bloqueada(b, "sem acesso")
        db.tarefa_pegar(b, "haiku-1")                     # evento repetido não duplica a frase
        _, r = self.get()
        f = {x["texto"]: x["nivel"] for x in r["feed"]}
        self.assertEqual(f["Começou: Ler faturas"], 1)
        self.assertEqual(f["Revisada pelo orquestrador: Pirâmide animada"], 2)
        self.assertEqual(f["Travou: sem acesso — Ler faturas"], 1)
        self.assertEqual(len(f), len(r["feed"]))
        self.assertFalse([x for x in f if "→" in x or x.startswith("#")])

    def test_frase_por_transicao(self):
        t = {"titulo": "Gate do CI · testes 2/2", "resultado": ""}
        ev = lambda tipo, tx: {"tipo": tipo, "texto": tx}
        self.assertEqual(hierarquia.frase(ev("tarefa", "#9 → feita (x)"), t), "Terminou: Gate do CI · testes 2/2")
        self.assertEqual(hierarquia.frase(ev("tarefa", "#9 revisada por orq → feita (pr)"), t), "Revisada pelo orquestrador: Gate do CI · testes 2/2")
        self.assertEqual(hierarquia.frase(ev("tarefa", "#9 voltou da revisão: teste falha"), t), "Voltou para corrigir: Gate do CI · testes 2/2 — teste falha")
        self.assertEqual(hierarquia.frase(ev("vigia", "rodada #9: ok em 12s"), t), "Rodada do vigia terminou — ok")
        self.assertEqual(hierarquia.frase(ev("gate", "#9 gate passou"), t), "Gate passou: Gate do CI · testes 2/2")
        self.assertIsNone(hierarquia.frase(ev("tarefa", "#9 → nova"), t))
        self.assertIsNone(hierarquia.frase(ev("tarefa", "#9 → feita"), None))

    def test_subagentes_por_modelo_e_cabecalho_batem_com_a_piramide(self):
        self.escreve("claude/skills/orquestrar/SKILL.md", SKILL)
        for titulo, nivel, ag in (("Código da tela", 2, "claude:sonnet-sub"), ("Ler faturas", 1, "claude:haiku-sub")):
            t = db.tarefa_nova(titulo, nivel)
            db.tarefa_pegar(t, ag)
            db.pulso(ag, "trabalhando")
        _, r = self.get()
        n = {x["nivel"]: x for x in r["niveis"]}
        self.assertIn("Código da tela", [a["titulo"] for a in n[2]["agentes"]])
        self.assertIn("Ler faturas", [a["titulo"] for a in n[1]["agentes"]])
        self.assertEqual(servidor.visao()["vivos"], r["resumo"]["ativos"])

    def test_ativos_une_cabecalho_e_ao_vivo_sem_repetir(self):
        ag = [{"id": "claude:a", "nivel": 2, "nome": "Sonnet (subagente)", "tarefa": "", "vivo": True},
              {"id": "claude:b", "nivel": 1, "nome": "Haiku (subagente)", "tarefa": "ler", "vivo": True},
              {"id": "claude:c", "nivel": 3, "nome": "parado", "tarefa": "", "vivo": False}]
        r = hierarquia.ativos(ag)
        self.assertEqual({(x["id"], x["nivel"]) for x in r if x["id"].startswith("claude:")}, {("claude:a", 2), ("claude:b", 1)})
        self.assertEqual(len({x["id"] for x in r}), len(r))
