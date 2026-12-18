import os
import subprocess
import time
from unittest import mock

from orquestra import commit, db, lancar
from tests.base import Base


class TestFilaPreparo(Base):
    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.tmp, "repo")
        subprocess.run(["git", "init", "-q", self.repo], check=True)

    def enfileirar(self, avisar="mae"):
        tid = db.tarefa_nova("Fila", executor="codex", projeto="meu-app", brief="Faça")
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,pasta,criado,sandbox,avisar) VALUES (?,?,?,?,?,?)",
                        (tid, "leve", self.repo, time.time() + tid / 1000, "workspace-write", avisar))
        return tid

    def test_merge_pula_cabeca_e_despacha_proxima(self):
        a, b = self.enfileirar(), self.enfileirar()
        git_dir = os.path.join(self.repo, ".git")
        with open(os.path.join(git_dir, "MERGE_HEAD"), "w") as f:
            f.write("merge pendente\n")
        real = lancar._despachar
        def despachar(tid):
            return real(tid) if tid == a else {"tarefa": b}
        with mock.patch.object(lancar, "_despachar", side_effect=despachar) as launch, \
             mock.patch.object(lancar.commit, "preparar", side_effect=ValueError("fatal: Exiting because of an unresolved conflict\nmais detalhes")), \
             mock.patch.object(lancar.coletores, "codex_processos", return_value=[]), \
             mock.patch.object(lancar.processos, "pesados_fora", return_value=[]):
            lancar.esperar_vaga(a, dormir=lambda _: self.fail("não deveria dormir"))
        self.assertEqual([c.args[0] for c in launch.call_args_list], [a, b])
        self.assertEqual(db.tarefa(a)["estado"], "bloqueada")
        self.assertIn("preparar falhou: fatal: Exiting because of an unresolved conflict", db.tarefa(a)["resultado"])
        with db.conectar() as con:
            self.assertIsNone(con.execute("SELECT estado FROM fila_codex WHERE tarefa_id=?", (a,)).fetchone())
            self.assertEqual(con.execute("SELECT COUNT(*) FROM eventos WHERE tipo='fila-pulou'").fetchone()[0], 1)
        for destino in ("mae", "orquestrador-meu-app"):
            self.assertIn("git -C %s merge --abort" % self.repo, db.msgs(destino)[0]["texto"])

    def test_erro_generico_usa_primeira_linha(self):
        a = self.enfileirar()
        with mock.patch.object(lancar.commit, "preparar", side_effect=ValueError("erro genérico\ndetalhes")), \
             mock.patch.object(lancar.coletores, "codex_processos", return_value=[]), \
             mock.patch.object(lancar.processos, "pesados_fora", return_value=[]):
            lancar.esperar_vaga(a, dormir=lambda _: self.fail("não deveria dormir"))
        self.assertIn("preparar falhou: erro genérico", db.tarefa(a)["resultado"])
        self.assertIn("conserte a pasta", db.msgs("mae")[0]["texto"])

    def test_preparar_ok_nao_pula(self):
        a = self.enfileirar()
        with mock.patch.object(lancar.commit, "preparar", return_value=("head", "", [])), \
             mock.patch.object(lancar.commit, "publicar_remoto", return_value=False), \
             mock.patch.object(lancar, "codex_bin", return_value="codex"), \
             mock.patch.object(lancar.subprocess, "Popen") as popen, \
             mock.patch.object(lancar.coletores, "codex_processos", return_value=[]), \
             mock.patch.object(lancar.processos, "pesados_fora", return_value=[]):
            popen.return_value.pid = 123
            lancar.esperar_vaga(a)
        self.assertNotEqual(db.tarefa(a)["estado"], "bloqueada")
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM eventos WHERE tipo='fila-pulou'").fetchone()[0], 0)

    def _despachar_com_limpeza(self, anterior):
        if anterior:
            with db.conectar() as con:
                con.execute("INSERT INTO lancamentos(tarefa_id,criado,pasta) VALUES (?,?,?)", (anterior, time.time() - 50, self.repo))
        a = self.enfileirar()
        with db.conectar() as con:
            con.execute("UPDATE fila_codex SET pr=1 WHERE tarefa_id=?", (a,))
        def preparar(pasta, *args, **kw):
            args[2].append("/bk/wt-1")
            return ("head", "", [])
        with mock.patch.object(lancar.commit, "preparar", side_effect=preparar), \
             mock.patch.object(lancar.commit, "publicar_remoto", return_value=False), \
             mock.patch.object(lancar, "codex_bin", return_value="codex"), \
             mock.patch.object(lancar.subprocess, "Popen") as popen, \
             mock.patch.object(lancar.coletores, "codex_processos", return_value=[]), \
             mock.patch.object(lancar.processos, "pesados_fora", return_value=[]):
            popen.return_value.pid = 123
            lancar.esperar_vaga(a)
        return a, popen.call_args.args[0][-1]

    def test_limpeza_avisa_tarefa_anterior_e_prompt(self):
        ant = db.tarefa_nova("Anterior", executor="codex", projeto="meu-app", brief="x")
        a, prompt = self._despachar_com_limpeza(ant)
        res = db.tarefa(ant)["resultado"]
        self.assertIn("[worktree limpo pelo #%d: diff salvo em /bk/wt-1/mudancas.patch; reaplicar: git apply /bk/wt-1/mudancas.patch]" % a, res)
        self.assertIn("mudanças não commitadas da tarefa #%d" % ant, prompt)
        self.assertIn("/bk/wt-1/status.txt", prompt)
        self.assertIn("mudanças da tarefa anterior #%d" % ant, db.msgs("mae")[0]["texto"])

    def test_limpeza_sem_tarefa_anterior_nao_quebra(self):
        a, prompt = self._despachar_com_limpeza(None)
        self.assertIn("mudanças não commitadas da tarefa anterior,", prompt)
        self.assertNotEqual(db.tarefa(a)["estado"], "bloqueada")

    def test_esperador_morto_pula_cabeca(self):
        a, b = self.enfileirar(), self.enfileirar()
        with db.conectar() as con:
            con.execute("UPDATE fila_codex SET criado=?,esperador_pid=? WHERE tarefa_id=?", (time.time() - 120, 99999999, a))
        with mock.patch.object(lancar.coletores, "codex_processos", return_value=[]), \
             mock.patch.object(lancar.processos, "pesados_fora", return_value=[]), \
             mock.patch.object(lancar.commit, "preparar", return_value=("head", "", [])), \
             mock.patch.object(lancar, "codex_bin", return_value="codex"), \
             mock.patch.object(lancar.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "")), \
             mock.patch.object(lancar.subprocess, "Popen") as popen:
            popen.return_value.pid = 123
            self.assertEqual(lancar._despachar(b)["tarefa"], b)
        self.assertEqual(db.tarefa(a)["estado"], "bloqueada")
        self.assertIn("esperador morreu; relance", db.msgs("mae")[0]["texto"])

    def test_esperador_recente_nao_e_pulado(self):
        a, b = self.enfileirar(), self.enfileirar()
        with db.conectar() as con:
            con.execute("UPDATE fila_codex SET esperador_pid=? WHERE tarefa_id=?", (99999999, a))
        with mock.patch.object(lancar.coletores, "codex_processos", return_value=[]), \
             mock.patch.object(lancar.processos, "pesados_fora", return_value=[]):
            self.assertIsNone(lancar._despachar(b))
        self.assertEqual(db.tarefa(a)["estado"], "nova")

    def test_preparar_salva_diff_e_nao_rastreados_sem_mudar_head(self):
        subprocess.run(["git", "-C", self.repo, "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", self.repo, "config", "user.name", "Test"], check=True)
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("base\n")
        subprocess.run(["git", "-C", self.repo, "add", "a.txt"], check=True)
        subprocess.run(["git", "-C", self.repo, "commit", "-qm", "local"], check=True)
        head = commit.git(self.repo, "rev-parse", "HEAD").stdout.strip()
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("mudado\n")
        with open(os.path.join(self.repo, "novo.txt"), "w") as f:
            f.write("novo\n")
        limpos = []
        original = subprocess.run
        def ps_ou_git(args, **kwargs):
            if args[0] == "ps":
                return subprocess.CompletedProcess(args, 0, "", "")
            return original(args, **kwargs)
        with mock.patch.object(commit.subprocess, "run", side_effect=ps_ou_git):
            commit.preparar(self.repo, True, False, limpos, limpar=True)
        self.assertEqual(commit.git(self.repo, "rev-parse", "HEAD").stdout.strip(), head)
        self.assertEqual(commit.git(self.repo, "status", "--porcelain").stdout, "")
        with open(os.path.join(limpos[0], "mudancas.patch")) as f:
            self.assertIn("mudado", f.read())
        with open(os.path.join(limpos[0], "nao-rastreados", "novo.txt")) as f:
            self.assertEqual(f.read(), "novo\n")

    def test_preparar_aborta_merge_pendente_com_backup(self):
        git = lambda *args: subprocess.run(["git", "-C", self.repo, *args], check=True, capture_output=True, text=True)
        git("config", "user.email", "test@example.com")
        git("config", "user.name", "Test")
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("base\n")
        git("add", "a.txt")
        git("commit", "-qm", "base")
        principal = git("branch", "--show-current").stdout.strip()
        git("branch", "outro")
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("main\n")
        git("commit", "-am", "main")
        head = git("rev-parse", "HEAD").stdout.strip()
        git("checkout", "outro")
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("outro\n")
        git("commit", "-am", "outro")
        git("checkout", principal)
        subprocess.run(["git", "-C", self.repo, "merge", "outro"], capture_output=True)
        limpos = []
        original = subprocess.run
        def ps_ou_git(args, **kwargs):
            if args[0] == "ps":
                return subprocess.CompletedProcess(args, 0, "", "")
            return original(args, **kwargs)
        with mock.patch.object(commit.subprocess, "run", side_effect=ps_ou_git):
            commit.preparar(self.repo, True, False, limpos, limpar=True)
        self.assertEqual(git("rev-parse", "HEAD").stdout.strip(), head)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "MERGE_HEAD")))
        self.assertTrue(os.path.isfile(os.path.join(limpos[0], "mudancas.patch")))


    def test_sem_pr_nao_limpa(self):
        subprocess.run(["git", "-C", self.repo, "-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-q", "--allow-empty", "-m", "base"], check=True)
        caminho = os.path.join(self.repo, "solto.txt")
        with open(caminho, "w") as f:
            f.write("x")
        commit.preparar(self.repo, True, False, [])
        self.assertTrue(os.path.exists(caminho))
