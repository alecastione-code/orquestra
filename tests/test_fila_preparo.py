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

    def _prova_em_curso(self, pasta, estado="aguardando"):
        tid = db.tarefa_nova("Prova", executor="codex")
        with db.conectar() as con:
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,pasta,pr) VALUES (?,?,?,?)", (tid, 1000, pasta, 1))
            con.execute("UPDATE tarefas SET estado=?,pid=123 WHERE id=?", (estado, tid))
        return tid

    def test_pr_espera_prova_sem_ocupar_vaga_nem_travar_fila(self):
        prova = self._prova_em_curso(self.repo, "cancelada")
        a, b, c = self.enfileirar(), self.enfileirar(), self.enfileirar()
        outra = os.path.join(self.tmp, "outra")
        os.mkdir(outra)
        with db.conectar() as con:
            con.execute("UPDATE fila_codex SET pr=1, criado=tarefa_id")
            con.execute("UPDATE fila_codex SET pasta=? WHERE tarefa_id=?", (outra, b))
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,pasta,pr) VALUES (?,?,?,?)", (c, 1001, self.repo, 1))
        with mock.patch.object(lancar, "_pid_do_lancamento", side_effect=lambda pid, tid: tid == prova), \
             mock.patch.object(lancar.time, "time", return_value=2000), \
             mock.patch.object(lancar.coletores, "codex_processos", return_value=[]), \
             mock.patch.object(lancar.processos, "pesados_fora", return_value=[]), \
             mock.patch.object(commit, "publicar_remoto", return_value=False), \
             mock.patch.object(commit, "preparar", return_value=("head", "", [])) as preparar, \
             mock.patch.object(lancar.subprocess, "Popen") as popen:
            popen.return_value.pid = 456
            self.assertIsNone(lancar._despachar(a))
            self.assertIsNone(lancar._despachar(a))
            preparar.assert_not_called()
            popen.assert_not_called()
            self.assertEqual(lancar._despachar(b)["tarefa"], b)
            with db.conectar() as con:
                fila = con.execute("SELECT estado FROM fila_codex WHERE tarefa_id=?", (a,)).fetchone()
                self.assertEqual(fila["estado"], "esperando")
                con.execute("UPDATE lancamentos SET finalizado_em=2000 WHERE tarefa_id=?", (prova,))
            self.assertEqual(lancar._despachar(a)["tarefa"], a)
        self.assertEqual(sum(e["tipo"] == "fila-worktree-ocupada" and e["texto"].startswith("#%d " % a)
                             for e in db.eventos()), 1)

    def test_preparar_recusa_prova_viva_com_arvore_limpa_ou_suja(self):
        commit.git(self.repo, "-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-qm", "base", "--allow-empty")
        head = commit.git(self.repo, "rev-parse", "HEAD").stdout
        alias = os.path.join(self.tmp, "alias")
        os.symlink(self.repo, alias)
        prova = self._prova_em_curso(alias)
        with mock.patch.object(lancar, "_pid_do_lancamento", side_effect=lambda pid, tid: tid == prova):
            for suja in (False, True):
                with self.subTest(suja=suja):
                    if suja:
                        self.escreve("repo/novo.txt", "prova")
                    antes = commit.git(self.repo, "status", "--porcelain").stdout
                    with mock.patch.object(commit, "git", wraps=commit.git) as git:
                        with self.assertRaisesRegex(ValueError, "lançamento em curso"):
                            commit.preparar(self.repo, True, limpar=True)
                        git.assert_not_called()
                    self.assertEqual(commit.git(self.repo, "rev-parse", "HEAD").stdout, head)
                    self.assertEqual(commit.git(self.repo, "status", "--porcelain").stdout, antes)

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
            db.tarefa_bloqueada(anterior, "tentativa encerrada")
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

    def test_esperador_morto_recupera_cabeca(self):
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
            self.assertIsNone(lancar._despachar(b))
            lancar.recriar_esperadores()
            self.assertEqual(lancar._despachar(a)["tarefa"], a)
        self.assertNotEqual(db.tarefa(a)["estado"], "bloqueada")
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM eventos WHERE tipo='fila-esperador-recriado'").fetchone()[0], 1)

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
        with self.assertRaisesRegex(commit.WorktreeOcupada, "a.txt, novo.txt"):
            commit.preparar(self.repo, True, False, limpar=True)
        self.assertEqual(commit.git(self.repo, "rev-parse", "HEAD").stdout.strip(), head)
        self.assertEqual(commit.git(self.repo, "status", "--porcelain").stdout, " M a.txt\n?? novo.txt\n")
        for nome, valor in (("a.txt", "mudado\n"), ("novo.txt", "novo\n")):
            with open(os.path.join(self.repo, nome)) as f:
                self.assertEqual(f.read(), valor)
        alias = os.path.join(self.tmp, "alias")
        os.symlink(self.repo, alias)
        anterior = db.tarefa_nova("Anterior")
        with db.conectar() as con:
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,pasta,finalizado_em) VALUES (?,0,?,?)",
                        (anterior, alias, time.time() + 1))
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

    def test_recusa_exclusao_e_mudanca_so_no_indice(self):
        commit.git(self.repo, "-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-qm", "base", "--allow-empty")
        self.escreve("repo/novo.txt", "preparado")
        commit.git(self.repo, "add", "novo.txt")
        indice = os.path.join(self.repo, ".git", "index")
        with open(indice, "rb") as arquivo:
            antes = arquivo.read()
        anterior = db.tarefa_nova("Anterior")
        with db.conectar() as con:
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,pasta,finalizado_em) VALUES (?,0,?,?)",
                        (anterior, self.repo, time.time() + 1))
        with self.assertRaisesRegex(commit.WorktreeOcupada, "novo.txt"):
            commit.preparar(self.repo, True, False, limpar=True)
        os.unlink(os.path.join(self.repo, "novo.txt"))
        with self.assertRaisesRegex(commit.WorktreeOcupada, "novo.txt"):
            commit.preparar(self.repo, True, False, limpar=True)
        with open(indice, "rb") as arquivo:
            self.assertEqual(arquivo.read(), antes)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "novo.txt")))

    def test_preparar_aborta_merge_pendente_com_backup(self):
        git = lambda *args: subprocess.run(["git", "-C", self.repo, *args], check=True, capture_output=True, text=True)
        git("config", "user.email", "test@example.com")
        git("config", "user.name", "Test")
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("base\n")
        with open(os.path.join(self.repo, "fora.txt"), "w") as f:
            f.write("base\n")
        git("add", "a.txt", "fora.txt")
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
        with open(os.path.join(self.repo, "indice.txt"), "w") as f:
            f.write("automatico\n")
        git("add", "indice.txt")
        git("commit", "-am", "outro")
        git("checkout", principal)
        subprocess.run(["git", "-C", self.repo, "merge", "outro"], capture_output=True)
        with open(os.path.join(self.repo, "a.txt"), "a") as f:
            f.write("resolucao parcial\n")
        with open(os.path.join(self.repo, "fora.txt"), "w") as f:
            f.write("alterado fora do merge\n")
        with open(os.path.join(self.repo, "indice.txt"), "a") as f:
            f.write("editado depois do merge\n")
        self.assertNotEqual(subprocess.run(["git", "-C", self.repo, "merge", "--abort"], capture_output=True).returncode, 0)
        limpos = []
        original = subprocess.run
        def ps_ou_git(args, **kwargs):
            if args[0] == "ps":
                return subprocess.CompletedProcess(args, 0, "", "")
            return original(args, **kwargs)
        with mock.patch.object(commit.subprocess, "run", side_effect=ps_ou_git):
            commit.preparar(self.repo, True, False, limpos, limpar=True, descartar_local=True)
        self.assertEqual(git("rev-parse", "HEAD").stdout.strip(), head)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "MERGE_HEAD")))
        self.assertEqual(git("status", "--porcelain").stdout, "")
        with open(os.path.join(limpos[0], "indice.patch")) as f:
            self.assertIn("automatico", f.read())
        with open(os.path.join(limpos[0], "status.txt")) as f:
            status = f.read()
        self.assertIn("HEAD " + head, status)
        self.assertIn("MERGE_HEAD ", status)
        with open(os.path.join(limpos[0], "rastreados", "a.txt")) as f:
            self.assertIn("resolucao parcial", f.read())
        with open(os.path.join(limpos[0], "rastreados", "fora.txt")) as f:
            self.assertEqual(f.read(), "alterado fora do merge\n")


    def test_preparo_nao_segura_o_banco_e_cancelar_no_meio_nao_inicia(self):
        tid = self.enfileirar()

        def preparar(*args, **kwargs):
            with mock.patch.dict(os.environ, {"ORQUESTRA_DB_TIMEOUT": "0.2"}):
                db.tarefa_cancelar([tid], "dono cancelou")   # travaria se o preparo segurasse a escrita
            return "head", "", []

        with mock.patch.object(commit, "publicar_remoto", return_value=False), \
             mock.patch.object(commit, "preparar", side_effect=preparar) as preparo, \
             mock.patch.object(lancar.app_codex, "garantir_aberto"), \
             mock.patch.object(lancar.coletores, "codex_processos", return_value=[]), \
             mock.patch.object(lancar.processos, "pesados_fora", return_value=[]), \
             mock.patch.object(lancar.subprocess, "Popen") as popen:
            lancar.esperar_vaga(tid, dormir=lambda _: self.fail("fila cancelada"))
            popen.assert_not_called()
        preparo.assert_called_once()
        self.assertEqual(db.tarefa(tid)["estado"], "cancelada")

    def test_cancelamentos_entre_leitura_e_preparo_e_antes_do_popen(self):
        for momento in ("seleção", "preparo", "popen"):
            with self.subTest(momento=momento):
                tid = self.enfileirar()

                def cancelar(*args, **kwargs):
                    if momento == "preparo":
                        lancar.cancelar_fila(tid)
                    else:
                        db.tarefa_cancelar([tid], "dono cancelou")
                    return True

                with mock.patch.object(lancar, "_cabe", side_effect=cancelar if momento == "seleção" else None, return_value=True), \
                     mock.patch.object(commit, "publicar_remoto", side_effect=cancelar if momento == "preparo" else None, return_value=False), \
                     mock.patch.object(commit, "preparar", return_value=("head", "", [])) as preparar, \
                     mock.patch.object(lancar.app_codex, "garantir_aberto", side_effect=cancelar if momento == "popen" else None), \
                     mock.patch.object(lancar.coletores, "codex_processos", return_value=[]), \
                     mock.patch.object(lancar.processos, "pesados_fora", return_value=[]), \
                     mock.patch.object(lancar.subprocess, "Popen") as popen:
                    lancar.esperar_vaga(tid, dormir=lambda _: self.fail("fila cancelada"))
                    popen.assert_not_called()
                    self.assertEqual(preparar.call_count, int(momento == "popen"))
                self.assertIsNone(db.tarefa(tid)["pid"])

    def test_sem_pr_nao_limpa(self):
        subprocess.run(["git", "-C", self.repo, "-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-q", "--allow-empty", "-m", "base"], check=True)
        caminho = os.path.join(self.repo, "solto.txt")
        with open(caminho, "w") as f:
            f.write("x")
        commit.preparar(self.repo, True, False, [])
        self.assertTrue(os.path.exists(caminho))
