import os
import subprocess
import time
from unittest import mock

from orquestra import db, melhorias, triagem
from tests.base import Base

VELHO = time.time() - 20 * 3600


def _gh(estados):
    return lambda repo, n: estados.get(n)


class TestTriagem(Base):
    def test_vigiar_fecha_em_30_min_sem_reenviar_listas(self):
        a = self._t("Ajuste do PR #40: x")
        agora = time.time()
        with mock.patch.object(triagem, "_estado_pr", _gh({40: "CLOSED"})), \
             mock.patch.object(triagem, "triar") as diario:
            triagem.vigiar(agora)
            self.assertEqual(self._estado(a), "cancelada")
            triagem.vigiar(agora + 1801)
            self.assertEqual(diario.call_count, 1)

    def _t(self, titulo, resultado="", projeto="", idade=VELHO):
        tid = db.tarefa_nova(titulo, 2, projeto)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='aguardando', resultado=?, atualizado=? WHERE id=?", (resultado, idade, tid))
        return tid

    def _estado(self, tid):
        return db.tarefa(tid)["estado"]

    def _triar(self, estados, **kw):
        with mock.patch.object(triagem, "_estado_pr", _gh(estados)), mock.patch("orquestra.notificar.enviar"):
            return triagem.triar(**kw)

    def test_pr_mesclado_fecha(self):
        a = self._t("Tarefa x", "PR #10 aberto; testes verdes")
        r = self._triar({10: "MERGED"})
        self.assertEqual(self._estado(a), "feita")
        self.assertEqual(r["fechadas"][0][:2], (a, "revisada"))
        with db.conectar() as con:
            self.assertTrue(con.execute("SELECT 1 FROM eventos WHERE tipo='triagem' AND texto LIKE ?", ("#%d revisada%%" % a,)).fetchone())

    def test_recente_nao_mexe(self):
        a = self._t("Tarefa x", "PR #10", idade=time.time() - 3600)
        self._triar({10: "MERGED"})
        self.assertEqual(self._estado(a), "aguardando")

    def test_revisao_cruzada_de_pr_fechado(self):
        a = self._t("Revisão cruzada gpt-6-sol do PR 20", "APROVAR")
        b = self._t("Revisão cruzada gpt-6-sol do PR 21", "APROVAR")
        self._triar({20: "CLOSED", 21: "OPEN"})
        self.assertEqual(self._estado(a), "feita")
        self.assertEqual(self._estado(b), "aguardando")

    def test_revisao_cruzada_com_mais_nova(self):
        a = self._t("Revisão cruzada gpt-6-sol do PR 30", "APROVAR")
        self._t("Revisão cruzada gpt-6-luna do PR 30", "APROVAR")
        self._triar({30: "OPEN"})
        self.assertEqual(self._estado(a), "feita")

    def test_ajuste_mesclado_e_closed_cancela(self):
        a = self._t("Ajuste do PR #40: x")
        b = self._t("Ajuste do PR #41: y")
        self._triar({40: "MERGED", 41: "CLOSED"})
        self.assertEqual(self._estado(a), "feita")
        self.assertEqual(self._estado(b), "cancelada")
        self.assertIn("CLOSED", db.tarefa(b)["resultado"])

    def test_pr_closed_no_resultado_cancela(self):
        a = self._t("Algo", "PR #50 aberto")
        self._triar({50: "CLOSED"})
        self.assertEqual(self._estado(a), "cancelada")

    def test_ramo_no_main(self):
        repo = os.path.join(self.tmp, "r")
        os.makedirs(repo)
        g = lambda *x: subprocess.run(["git", "-C", repo] + list(x), check=True, capture_output=True)
        g("init", "-q", "-b", "main"); g("config", "user.email", "a@b"); g("config", "user.name", "a")
        g("commit", "-q", "--allow-empty", "-m", "c1"); g("branch", "executor/feito"); g("checkout", "-q", "-b", "executor/aberto"); g("commit", "-q", "--allow-empty", "-m", "c2"); g("checkout", "-q", "main")
        a = self._t("Um", "feito no ramo executor/feito")
        b = self._t("Dois", "feito no ramo executor/aberto")
        with mock.patch.object(triagem, "_dir_git", lambda p: repo):
            self._triar({})
        self.assertEqual(self._estado(a), "feita")
        self.assertEqual(self._estado(b), "aguardando")

    def test_sem_prova_vai_para_lista_certa_e_nao_repete(self):
        a = self._t("Sem prova", "nada", projeto="orquestra")
        b = self._t("Outra", "nada", projeto="")
        r = self._triar({})
        self.assertEqual(self._estado(a), "aguardando")
        self.assertIn("T%d" % a, r["grupos"][triagem.DESTINO_ORQUESTRA])
        self.assertIn("T%d" % b, r["grupos"]["orquestrador-meu-app"] if "orquestrador-meu-app" in r["grupos"] else r["grupos"][triagem._destino("")])
        self.assertEqual(sum(len(v) for v in r["enviados"].values()), 2)
        r2 = self._triar({})
        self.assertEqual(r2["enviados"], {})
        n = len([m for m in db.msgs() if m["texto"].startswith("Fila parada")])
        self.assertEqual(n, 2)

    def test_lista_maximo_10(self):
        for i in range(13):
            self._t("T%d" % i, "nada")
        r = self._triar({})
        self.assertEqual(sum(len(v) for v in r["enviados"].values()), 10)

    def test_sem_gh_nao_quebra(self):
        a = self._t("Tarefa", "PR #10")
        with mock.patch("orquestra.notificar.enviar"):
            r = triagem.triar()           # ORQUESTRA_SEM_GH=1 no Base
        self.assertEqual(self._estado(a), "aguardando")
        self.assertEqual(r["fechadas"], [])

    def test_simular_nao_muda(self):
        a = self._t("Tarefa", "PR #10")
        r = self._triar({10: "MERGED"}, simular=True)
        self.assertEqual(self._estado(a), "aguardando")
        self.assertEqual(len(r["fechadas"]), 1)
        self.assertEqual(db.msgs(), [])


class TestTriagemMelhorias(Base):
    def _m(self, chave, problema, estado="sugerida", criado=None, atualizado=None):
        with db.conectar() as con:
            return con.execute("INSERT INTO melhorias(chave,problema,estado,criado,atualizado) VALUES (?,?,?,?,?)",
                               (chave, problema, estado, criado or time.time(), atualizado or time.time())).lastrowid

    def test_familia_recusada_e_expirada(self):
        rec = self._m("manual:x", "problema 1 igual", "recusada")
        fam = self._m("manual:x", "outro texto")
        fam2 = self._m("outra", "problema 2 igual")
        velha = self._m("v", "algo velho", criado=time.time() - 8 * 86400)
        nova = self._m("n", "algo novo")
        triagem.triar_melhorias()
        est = lambda i: melhorias._get(i)["estado"]
        self.assertEqual(est(fam), "recusada")
        self.assertEqual(est(fam2), "recusada")
        self.assertIn("família recusada #%d" % rec, melhorias._get(fam)["efeito_nota"])
        self.assertEqual(est(velha), "recusada")
        self.assertIn("expirou", melhorias._get(velha)["efeito_nota"])
        self.assertEqual(est(nova), "sugerida")

    def test_recusada_antiga_nao_vale_como_familia(self):
        self._m("k", "p", "recusada", atualizado=time.time() - 40 * 86400)
        n = self._m("k", "q")
        triagem.triar_melhorias()
        self.assertEqual(melhorias._get(n)["estado"], "sugerida")
