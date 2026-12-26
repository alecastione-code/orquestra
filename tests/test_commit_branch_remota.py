import os
import subprocess
import tempfile
import unittest
from unittest import mock

from orquestra import commit, db


def g(pasta, *a):
    return subprocess.run(["git", *a], cwd=pasta, check=True, capture_output=True, text=True).stdout.strip()


class TestBranchRemota(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orq-br-")
        env = mock.patch.dict(os.environ, ORQUESTRA_DB=os.path.join(self.tmp, "orq.db"), ORQUESTRA_PS="")
        env.start()
        self.addCleanup(env.stop)
        self.remote = os.path.join(self.tmp, "r.git")
        subprocess.run(["git", "init", "--bare", "-b", "main", self.remote], check=True, capture_output=True)
        self.a = self.clone("a")
        self.escreve(self.a, "f.txt", "um\n")
        g(self.a, "add", "."); g(self.a, "commit", "-m", "i")
        g(self.a, "push", "-u", "origin", "main")
        g(self.a, "checkout", "-b", "fix/x")
        g(self.a, "push", "-u", "origin", "fix/x")
        self.b = self.clone("b")
        g(self.b, "checkout", "fix/x")

    def clone(self, nome):
        p = os.path.join(self.tmp, nome)
        subprocess.run(["git", "clone", "-q", self.remote, p], check=True, capture_output=True)
        g(p, "config", "user.email", "t@e.com"); g(p, "config", "user.name", "T")
        return p

    def escreve(self, pasta, nome, txt):
        with open(os.path.join(pasta, nome), "w") as f:
            f.write(txt)

    def avanca_remoto(self, nome="remoto.txt", txt="r\n"):
        self.escreve(self.b, nome, txt)
        g(self.b, "add", "."); g(self.b, "commit", "-m", "remoto")
        g(self.b, "push", "origin", "fix/x")
        return g(self.b, "rev-parse", "HEAD")

    def test_preparar_integra_branch_remota(self):
        sha = self.avanca_remoto()
        _, _, conflito = commit.preparar(self.a, branch_existente=True)
        self.assertEqual(conflito, [])
        g(self.a, "merge-base", "--is-ancestor", sha, "HEAD")

    def test_ajuste_descarta_commit_local_sem_push(self):
        sha = self.avanca_remoto()
        self.escreve(self.a, "sobra.txt", "s\n")
        g(self.a, "add", "."); g(self.a, "commit", "-m", "sem push")
        sobra = g(self.a, "rev-parse", "HEAD")
        self.escreve(self.a, "novo.txt", "arquivo preservado no backup\n")
        limpos = []
        _, _, conflito = commit.preparar(self.a, branch_existente=True, limpo=limpos, limpar=True, descartar_local=True)
        self.assertEqual(conflito, [])
        g(self.a, "merge-base", "--is-ancestor", sha, "HEAD")
        r = subprocess.run(["git", "merge-base", "--is-ancestor", sobra, "HEAD"], cwd=self.a)
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(limpos and limpos[-1].startswith("refs/orquestra/sem-push/"))
        self.assertEqual(g(self.a, "rev-parse", limpos[-1]), sobra)
        with open(os.path.join(limpos[0], "nao-rastreados", "novo.txt")) as arquivo:
            self.assertEqual(arquivo.read(), "arquivo preservado no backup\n")
        self.assertFalse(os.path.exists(os.path.join(self.a, "novo.txt")))

    def test_recusa_commit_local_sem_mudar_refs(self):
        sha = self.avanca_remoto()
        g(self.a, "commit", "--allow-empty", "-m", "trabalho externo")
        head = g(self.a, "rev-parse", "HEAD")
        refs = g(self.a, "show-ref")
        with self.assertRaisesRegex(commit.WorktreeOcupada, head + " trabalho externo"):
            commit.preparar(self.a, True, limpar=True)
        self.assertEqual(g(self.a, "rev-parse", "HEAD"), head)
        self.assertEqual(g(self.a, "show-ref"), refs)
        self.assertNotEqual(g(self.a, "rev-parse", "origin/fix/x"), sha)

    def test_commit_publicado_com_ref_local_desatualizada(self):
        g(self.a, "commit", "--allow-empty", "-m", "já publicado")
        head = g(self.a, "rev-parse", "HEAD")
        # Publica com outro clone para deixar origin/fix/x de a desatualizado.
        g(self.b, "fetch", self.a, "fix/x")
        g(self.b, "push", "origin", "FETCH_HEAD:fix/x")
        self.assertNotEqual(g(self.a, "rev-parse", "origin/fix/x"), head)
        limpos = []
        commit.preparar(self.a, True, limpar=True, limpo=limpos)
        self.assertEqual(g(self.a, "rev-parse", "HEAD"), head)
        self.assertEqual(limpos, [])

    def test_commit_finalizador_sem_push_e_excecao(self):
        self.escreve(self.a, "local.txt", "l\n")
        head = g(self.a, "rev-parse", "HEAD")
        tid = db.tarefa_nova("Meu lançamento")
        with db.conectar() as con:
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,pasta) VALUES (?,0,?)", (tid, self.a))
        commit.finalizar(tid, self.a, head, "fix/x", 1, False,
                        os.path.join(self.tmp, "mensagem"), None, "teste", remoto=False)
        final = g(self.a, "rev-parse", "HEAD")
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT commit_final FROM lancamentos WHERE tarefa_id=?", (tid,)).fetchone()[0], final)
            con.execute("UPDATE lancamentos SET finalizado_em=1 WHERE tarefa_id=?", (tid,))
        limpos = []
        commit.preparar(self.a, True, limpar=True, limpo=limpos)
        self.assertEqual(g(self.a, "rev-parse", limpos[0]), final)
        self.assertEqual(g(self.a, "rev-parse", "HEAD"), head)

    def test_finalizar_reintegra_push_rejeitado(self):
        self.escreve(self.a, "local.txt", "l\n")
        head = g(self.a, "rev-parse", "HEAD")
        sha = self.avanca_remoto()
        msg = os.path.join(self.tmp, "m.txt")
        with open(msg, "w") as f:
            f.write("local\n")
        r = commit.finalizar(1, self.a, head, "fix/x", "http://pr", False, msg, None, "t")
        self.assertIn("push concluído", r)
        self.assertEqual(g(self.a, "rev-parse", "HEAD"), g(self.remote, "rev-parse", "fix/x"))
        g(self.a, "merge-base", "--is-ancestor", sha, "HEAD")

    def test_finalizar_avisa_pr_ainda_conflitante(self):
        self.escreve(self.a, "local.txt", "l\n")
        head = g(self.a, "rev-parse", "HEAD")
        msg = os.path.join(self.tmp, "m.txt")
        with open(msg, "w") as f:
            f.write("local\n")
        gh = os.path.join(self.tmp, "gh")
        with open(gh, "w") as f:
            f.write('#!/bin/sh\nprintf \'{"mergeable":"CONFLICTING"}\\n\'\n')
        os.chmod(gh, 0o755)
        with mock.patch.object(commit.projeto_mod, "gh_exe", return_value=gh):
            resultado = commit.finalizar(1, self.a, head, "fix/x", 42, False, msg, None, "t")
        self.assertIn("; PR ainda CONFLICTING", resultado)

    def test_finalizar_conflito_aborta_e_levanta(self):
        self.escreve(self.a, "f.txt", "local\n")
        head = g(self.a, "rev-parse", "HEAD")
        self.avanca_remoto("f.txt", "remoto\n")
        msg = os.path.join(self.tmp, "m.txt")
        with open(msg, "w") as f:
            f.write("local\n")
        with self.assertRaises(ValueError):
            commit.finalizar(1, self.a, head, "fix/x", "http://pr", False, msg, None, "t")
        self.assertNotEqual(subprocess.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=self.a, capture_output=True).returncode, 0)

    def test_preparar_conflito_na_branch_remota(self):
        self.escreve(self.a, "f.txt", "local\n")
        g(self.a, "commit", "-am", "loc")
        self.avanca_remoto("f.txt", "remoto\n")
        _, _, conflito = commit.preparar(self.a, branch_existente=True)
        self.assertEqual(conflito, ["f.txt"])


if __name__ == "__main__":
    unittest.main()
