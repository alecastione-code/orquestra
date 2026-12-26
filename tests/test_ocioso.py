import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from orquestra import commit, db, ocioso


class OciosoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, ORQUESTRA_HOME=self.tmp.name,
                              ORQUESTRA_DB=os.path.join(self.tmp.name, "orq.db"))
        self.env.start()
        self.addCleanup(self.env.stop)
        with db.conectar():
            pass
        ocioso._ultimo = 0
        ocioso._zero_desde = None
        ocioso._cache = (0, [])
        self.cfg = {"nome": "app", "repo": "owner/repo", "pasta": self.tmp.name, "tarefa_orquestrador": "orquestrador"}
        self.pr = {"number": 12, "headRefName": "fix/a", "isDraft": False, "updatedAt": ""}
        self.patches = [patch.object(ocioso.config, "projeto", return_value=self.cfg),
                        patch.object(ocioso.coletores, "codex_processos", return_value=[{}]),
                        patch.object(ocioso.processos, "pesados_fora", return_value=[]),
                        patch.object(ocioso.lancar, "_cabe", return_value=True),
                        patch.object(ocioso, "_prs", return_value=[self.pr]),
                        patch.object(ocioso, "_commit", return_value=1000),
                        patch.object(ocioso, "_tarefa_viva", return_value=False)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_bloqueio_lanca_ajuste_e_limita_por_dia(self):
        def iniciar(*args, **kwargs):
            self.assertTrue(kwargs["ajuste_ocioso"])
            ocioso._evento("ajuste #12 lançado como #42")  # o despacho real registra ao iniciar
            return {"tarefa": 42}

        agora = __import__("time").time()
        with patch.object(ocioso, "_commit", return_value=agora - 2000), \
             patch.object(ocioso, "_veredito", return_value=("BLOQUEAR", "erro x", agora - 1000, agora - 1000)), \
             patch.object(ocioso, "_fora_diff", return_value=False), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso.lancar, "lancar", side_effect=iniciar) as lancar:
            self.assertEqual(ocioso.vigiar(agora), {"tarefa": 42})
            ocioso._ultimo = 0
            self.assertEqual(ocioso.vigiar(agora + 100), {"tarefa": 42})
            ocioso._ultimo = 0
            self.assertEqual(ocioso.vigiar(agora + 200), "limite")
            self.assertEqual(lancar.call_count, 2)

    def test_recusa_avisa_uma_vez_sem_gastar_limite_e_tenta_proximo(self):
        outro = dict(self.pr, number=13)
        caminho = self.tmp.name
        os.mkdir(os.path.join(caminho, ".git"))

        def lancar_teste(*args, pr, ajuste_ocioso, **kwargs):
            tid = db.tarefa_nova("Ajuste", projeto="app", brief="Faça")
            with db.conectar() as con:
                con.execute("INSERT INTO fila_codex(tarefa_id,peso,criado,pasta,pr,ajuste_ocioso) VALUES (?,?,?,?,?,?)",
                            (tid, "leve", time.time(), caminho, pr, int(ajuste_ocioso)))
            return ocioso.lancar._despachar(tid)

        erro = commit.TrabalhoAlheio(caminho, "abc", ["abc trabalho local"], [])
        with patch.object(ocioso, "_prs", return_value=[self.pr, outro]), \
             patch.object(ocioso, "_veredito", return_value=("BLOQUEAR", "erro x", 1500, 1500)), \
             patch.object(ocioso, "_fora_diff", return_value=False), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(commit, "publicar_remoto", return_value=False), \
             patch.object(commit, "preparar", side_effect=[erro, ("head", "", []), erro, ("head", "", [])]), \
             patch.object(ocioso.lancar.app_codex, "garantir_aberto", return_value=None), \
             patch.object(ocioso.lancar, "_linkar_node_modules"), \
             patch.object(ocioso.lancar, "lancar", side_effect=lancar_teste) as lancar, \
             patch.object(ocioso.lancar.subprocess, "Popen", return_value=Mock(pid=123)):
            self.assertEqual(ocioso.vigiar(2000)["pid"], 123)
            self.assertEqual(ocioso.vigiar(2100)["pid"], 123)
        self.assertEqual([c.kwargs["pr"] for c in lancar.call_args_list], [12, 13, 12, 13])
        msgs = db.msgs("orquestrador")
        self.assertEqual(len(msgs), 1)
        self.assertIn("PR #12", msgs[0]["texto"])
        self.assertIn("abc trabalho local", msgs[0]["texto"])
        self.assertEqual(ocioso._ajustes_hoje(12, time.time()), 0)
        self.assertEqual(ocioso._ajustes_hoje(13, time.time()), 2)

    def test_vigiar_respeita_lancamento_pendente_e_recente(self):
        self.patches[-1].stop()
        agora = time.time()
        tid = db.tarefa_nova("ajuste", executor="codex")
        with db.conectar() as con:
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,pr) VALUES (?,?,?)", (tid, agora, 12))
        with patch.object(ocioso, "_commit", return_value=agora - 2000), \
             patch.object(ocioso, "_veredito", return_value=("BLOQUEAR", "erro", agora - 1000, agora - 1000)), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso, "_fora_diff", return_value=False), \
             patch.object(ocioso.lancar, "lancar", return_value={"tarefa": 42}) as lancar:
            self.assertIsNone(ocioso.vigiar(agora))
            with db.conectar() as con:
                con.execute("UPDATE lancamentos SET finalizado_em=? WHERE tarefa_id=?", (agora - 180, tid))
            ocioso._ultimo = 0
            self.assertIsNone(ocioso.vigiar(agora))
            with db.conectar() as con:
                con.execute("UPDATE lancamentos SET finalizado_em=? WHERE tarefa_id=?", (agora - 1200, tid))
            ocioso._ultimo = 0
            self.assertEqual(ocioso.vigiar(agora), {"tarefa": 42})
            lancar.assert_called_once()
            with db.conectar() as con:     # órfão: sem finalizado_em, tarefa parada há 20 min → não segura o PR
                con.execute("UPDATE lancamentos SET finalizado_em=NULL WHERE tarefa_id=?", (tid,))
                con.execute("UPDATE tarefas SET estado='bloqueada', atualizado=? WHERE id=?", (agora - 1200, tid))
                con.execute("DELETE FROM eventos WHERE tipo='ocioso'")
            ocioso._ultimo = 0
            self.assertEqual(ocioso.vigiar(agora), {"tarefa": 42})

    def _vigiar_prova_antiga(self, estado_ps, comando_ps, estado="aguardando"):
        self.patches[-1].stop()
        agora = 10000
        tid = db.tarefa_nova("ajuste", executor="codex")
        with db.conectar() as con:
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,pr) VALUES (?,?,?)", (tid, agora - 1200, 12))
            con.execute("UPDATE tarefas SET estado=?,pid=123,atualizado=? WHERE id=?", (estado, agora - 900, tid))
        def ps(args, **kwargs):
            texto = estado_ps if args[-1] == "stat=" else comando_ps % tid
            return Mock(returncode=0 if texto else 1, stdout=texto)
        with patch.object(ocioso.time, "time", return_value=agora), \
             patch.object(ocioso, "_veredito", return_value=("BLOQUEAR", "erro", agora - 1000, agora - 1000)), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso, "_fora_diff", return_value=False), \
             patch.object(ocioso.lancar.subprocess, "run", side_effect=ps), \
             patch.object(ocioso.lancar, "lancar", return_value={"tarefa": 42}) as lancar:
            ocioso.vigiar(agora)
            return lancar.call_count

    def test_prova_viva_antiga_impede_relancamento(self):
        self.assertEqual(self._vigiar_prova_antiga("S", "/usr/bin/python3 -m orquestra.cli _finalizar-lancamento O%d 0"), 0)

    def test_prova_com_pid_morto_ha_mais_de_10_min_permite_relancamento(self):
        self.assertEqual(self._vigiar_prova_antiga("", ""), 1)

    def test_pid_reaproveitado_permite_relancamento(self):
        self.assertEqual(self._vigiar_prova_antiga("S", "echo O%d -m orquestra.cli _finalizar-lancamento"), 1)

    def test_revisado_depois_do_bloqueio_nao_lanca_ajuste(self):
        base = datetime(2026, 12, 17, 3, 20).timestamp()
        fila = os.path.join(self.tmp.name, "fila-unica.out")
        with open(fila, "w") as f:
            f.write("03:13 #12 revisado por fixo\n03:14 #897 revisado por fixo\n")
        os.utime(fila, (base, base))
        with patch.object(ocioso, "_commit", return_value=base - 3600), \
             patch.object(ocioso, "_veredito", return_value=("BLOQUEAR", "erro", base - 480, base - 480)), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso.lancar, "lancar") as lancar:
            self.assertIsNone(ocioso.vigiar(base))
            lancar.assert_not_called()

    def test_revisado_antes_do_bloqueio_lanca_ajuste(self):
        base = datetime(2026, 12, 17, 3, 20).timestamp()
        fila = os.path.join(self.tmp.name, "fila-unica.out")
        with open(fila, "w") as f:
            f.write("03:00 #12 revisado por fixo\n")
        os.utime(fila, (base, base))
        with patch.object(ocioso, "_commit", return_value=base - 600), \
             patch.object(ocioso, "_veredito", return_value=("BLOQUEAR", "erro", base - 480, base - 480)), \
             patch.object(ocioso, "_fora_diff", return_value=False), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso.lancar, "lancar", return_value={"tarefa": 42}) as lancar:
            self.assertEqual(ocioso.vigiar(base), {"tarefa": 42})
            lancar.assert_called_once()

    def test_revisado_na_virada_do_dia(self):
        base = datetime(2026, 12, 17, 0, 10).timestamp()
        fila = os.path.join(self.tmp.name, "fila-unica.out")
        with open(fila, "w") as f:
            f.write("23:59 #12 revisado por fixo\n00:03 #99 revisado por fixo\n")
        os.utime(fila, (base, base))
        self.assertFalse(ocioso._revisado_depois(self.tmp.name, 12, datetime(2026, 12, 17, 0, 2).timestamp()))
        self.assertTrue(ocioso._revisado_depois(self.tmp.name, 12, datetime(2026, 12, 16, 23, 58).timestamp()))

    def test_revisado_no_minuto_do_bloqueio_aprova_head(self):
        fila = os.path.join(self.tmp.name, "fila-unica.out")
        with open(fila, "w") as f:
            f.write("05:43 #12 revisado por fixo (; fila) @2026-12-17T05:43\n")
        commit = datetime(2026, 12, 17, 5, 40).timestamp()
        bloqueio = datetime(2026, 12, 17, 5, 43, 5).timestamp()
        with patch.object(ocioso, "_commit", return_value=commit), \
             patch.object(ocioso, "_veredito", return_value=("BLOQUEAR", "erro", bloqueio, bloqueio)), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso.lancar, "lancar") as lancar:
            self.assertIsNone(ocioso.vigiar(bloqueio + 400))
            lancar.assert_not_called()

    def test_revisado_antes_do_bloqueio_mas_depois_do_commit(self):
        fila = os.path.join(self.tmp.name, "fila-unica.out")
        with open(fila, "w") as f:
            f.write("05:41 #12 revisado por fixo @2026-12-17T05:41\n")
        self.assertTrue(ocioso._revisado_depois(self.tmp.name, 12, datetime(2026, 12, 17, 5, 40).timestamp()))
        self.assertFalse(ocioso._revisado_depois(self.tmp.name, 12, datetime(2026, 12, 17, 5, 42).timestamp()))

    def test_novo_commit_dispara_revisao_uma_vez(self):
        with patch.object(ocioso, "_veredito", return_value=(None, "", 0, 0)), \
             patch.object(ocioso, "_reservado", return_value=False), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso.subprocess, "Popen") as popen:
            self.assertEqual(ocioso.vigiar(2000), "revisão #12")
            self.assertEqual(popen.call_count, 1)

    def test_ajuste_ativo_segura_revisao(self):
        with patch.object(ocioso, "_veredito", return_value=(None, "", 0, 0)), \
             patch.object(ocioso, "_reservado", return_value=False), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso, "_tarefa_viva", return_value=True), \
             patch.object(ocioso.subprocess, "Popen") as popen:
            self.assertNotEqual(ocioso.vigiar(2000), "revisão #12")
            self.assertEqual(popen.call_count, 0)

    def test_aprovado_com_so_merge_da_main_nao_revisa_de_novo(self):
        with patch.object(ocioso, "_veredito", return_value=(None, "", 0, 0)), \
             patch.object(ocioso, "_reservado", return_value=False), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso, "_revisado_em", return_value=900), \
             patch.object(ocioso, "_so_main_desde_revisao", return_value=True), \
             patch.object(ocioso.subprocess, "Popen") as popen:
            self.assertNotEqual(ocioso.vigiar(2000), "revisão #12")
            self.assertEqual(popen.call_count, 0)

    def test_aprovado_com_commit_proprio_revisa(self):
        with patch.object(ocioso, "_veredito", return_value=(None, "", 0, 0)), \
             patch.object(ocioso, "_reservado", return_value=False), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso, "_revisado_em", return_value=900), \
             patch.object(ocioso, "_so_main_desde_revisao", return_value=False), \
             patch.object(ocioso.subprocess, "Popen") as popen:
            self.assertEqual(ocioso.vigiar(2000), "revisão #12")
            self.assertEqual(popen.call_count, 1)

    def test_trem_nao_dispara_revisao_mas_pr_comum_dispara(self):
        trem = dict(self.pr, number=904, headRefName="trem/fila-20261217-0253")
        with patch.object(ocioso, "_prs", return_value=[trem, self.pr]), \
             patch.object(ocioso, "_veredito", return_value=(None, "", 0, 0)), \
             patch.object(ocioso, "_reservado", return_value=False), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso.subprocess, "Popen") as popen:
            self.assertEqual(ocioso.vigiar(2000), "revisão #12")
            self.assertEqual(popen.call_count, 1)
            self.assertEqual(popen.call_args.args[0][2], "12")

    def test_trem_nao_dispara_ajuste_mas_pr_comum_dispara(self):
        agora = __import__("time").time()
        trem = dict(self.pr, number=904, headRefName="trem/fila-20261217-0253")
        with patch.object(ocioso, "_prs", return_value=[trem, self.pr]), \
             patch.object(ocioso, "_commit", return_value=agora - 2000), \
             patch.object(ocioso, "_veredito", return_value=("BLOQUEAR", "erro x", agora - 1000, agora - 1000)), \
             patch.object(ocioso, "_fora_diff", return_value=False), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso.lancar, "lancar", return_value={"tarefa": 42}) as lancar:
            self.assertEqual(ocioso.vigiar(agora), {"tarefa": 42})
            lancar.assert_called_once()
            self.assertEqual(lancar.call_args.kwargs["pr"], 12)

    def test_achado_fora_diff_so_avisa(self):
        with patch.object(ocioso, "_commit", return_value=800), \
             patch.object(ocioso, "_veredito", return_value=("BLOQUEAR", "src/a.py:1 erro", 900, 900)), \
             patch.object(ocioso, "_fora_diff", return_value=True), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso.lancar, "lancar") as lancar:
            self.assertEqual(ocioso.vigiar(2000), "aviso fora do diff")
            lancar.assert_not_called()

    def _bloqueio_com_ok(self, linhas):
        if linhas is not None:
            with open(os.path.join(self.tmp.name, "fila-unica.ok"), "w", encoding="utf-8") as f:
                f.write(linhas)
        with patch.object(ocioso, "_commit", return_value=800), \
             patch.object(ocioso, "_veredito", return_value=("BLOQUEAR", "B5 sem arquivo", 900, 900)), \
             patch.object(ocioso, "_fora_diff", return_value=False), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso.lancar, "lancar", return_value={"tarefa": 42}) as lancar:
            return ocioso.vigiar(2000), lancar

    def test_pr_aprovado_na_fila_so_avisa(self):
        r, lancar = self._bloqueio_com_ok("11\n12\n")
        self.assertEqual(r, "aviso aprovado")
        lancar.assert_not_called()

    def test_pr_fora_da_fila_ok_lanca_ajuste(self):
        r, lancar = self._bloqueio_com_ok("112\n121\n")
        self.assertEqual(r, {"tarefa": 42})
        lancar.assert_called_once()

    def test_sem_fila_ok_lanca_ajuste(self):
        r, lancar = self._bloqueio_com_ok(None)
        self.assertEqual(r, {"tarefa": 42})

    def test_cruzada_mais_recente_aprova_sem_result(self):
        log = os.path.join(self.tmp.name, "vigia-rev-12.log")
        with open(log, "w") as f:
            f.write("17:15 inicio #12 --sol\n17:16 cruzada rc=1 BLOQUEAR senha\nRESULT BLOQUEAR\n"
                    "17:38 inicio #12 --sol\n17:40 cruzada rc=3 SEM-VAGA\n17:42 cruzada rc=0 APROVAR\n")
        mtime = datetime.now().replace(hour=17, minute=43, second=0, microsecond=0).timestamp()
        os.utime(log, (mtime, mtime))
        self.assertEqual(ocioso._veredito(log), ("APROVAR", "", mtime, mtime - 60))
        with patch.object(ocioso, "_commit", return_value=mtime - 30 * 60), \
             patch.object(ocioso.lancar, "lancar") as lancar:
            self.assertIsNone(ocioso.vigiar(mtime + 60))
            lancar.assert_not_called()

    def test_commit_depois_do_bloqueio_antes_do_mtime(self):
        with patch.object(ocioso, "_commit", return_value=1500), \
             patch.object(ocioso, "_veredito", return_value=("BLOQUEAR", "erro", 1800, 1200)), \
             patch.object(ocioso.lancar, "lancar") as lancar:
            self.assertIsNone(ocioso.vigiar(2000))
            lancar.assert_not_called()

    def test_veredito_na_virada_do_dia(self):
        log = os.path.join(self.tmp.name, "vigia-rev-12.log")
        with open(log, "w") as f:
            f.write("23:59 inicio #12 --sol\n23:59 cruzada rc=1 BLOQUEAR erro\nRESULT BLOQUEAR\n")
        mtime = datetime.now().replace(hour=0, minute=1, second=0, microsecond=0).timestamp()
        os.utime(log, (mtime, mtime))
        esperado = (datetime.fromtimestamp(mtime) - timedelta(days=1)).replace(hour=23, minute=59).timestamp()
        self.assertEqual(ocioso._veredito(log), ("BLOQUEAR", "23:59 cruzada rc=1 BLOQUEAR erro", mtime, esperado))

    def test_sem_vaga_e_desligado(self):
        with patch.object(ocioso.lancar, "_cabe", return_value=False), patch.object(ocioso, "_prs") as prs:
            self.assertIsNone(ocioso.vigiar(2000))
            prs.assert_not_called()
        ocioso._ultimo = 0
        os.makedirs(os.path.join(self.tmp.name, "config"))
        with open(os.path.join(self.tmp.name, "config", "ocioso.json"), "w") as f:
            f.write('{"ligado": false}')
        with patch.object(ocioso, "_prs") as prs:
            self.assertIsNone(ocioso.vigiar(2100))
            prs.assert_not_called()

    def test_pgrep_exclui_proprio_pid(self):
        linha = "%d python vigia-rev-20261204.sh 12 --sol\n" % os.getpid()
        with patch.object(ocioso.subprocess, "run") as run:
            run.return_value.stdout = linha
            self.assertFalse(ocioso._rodando(12))

    def test_achado_com_arquivo_fora_do_diff(self):
        with patch.object(ocioso.projeto, "_rodar", return_value="src/alterado.py\n"):
            self.assertTrue(ocioso._fora_diff(12, "src/outro.py:14 falhou", "owner/repo"))
            self.assertFalse(ocioso._fora_diff(12, "src/alterado.py:14 falhou", "owner/repo"))
            self.assertFalse(ocioso._fora_diff(12, "falhou sem arquivo", "owner/repo"))

    def _sem_arquivo(self, commits, revisao=None):
        self.pr["commits"] = commits
        if revisao:
            fila = os.path.join(self.tmp.name, "fila-unica.out")
            with open(fila, "w") as f:
                f.write(revisao)
            os.utime(fila, (1_800_000_000, 1_800_000_000))
        with patch.object(ocioso, "_commit", return_value=1_800_000_000 + 600), \
             patch.object(ocioso, "_veredito", return_value=("BLOQUEAR", "B5 sem arquivo", 1_800_000_900, 1_800_000_900)), \
             patch.object(ocioso, "_rodando", return_value=False), \
             patch.object(ocioso.lancar, "lancar", return_value={"tarefa": 42}) as lancar:
            return ocioso.vigiar(1_800_002_000), lancar

    def _c(self, quando, titulo):
        return {"committedDate": quando.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "messageHeadline": titulo}

    def test_sem_arquivo_so_merge_da_main_desde_revisao_avisa(self):
        base = datetime.fromtimestamp(1_800_000_000)
        rev = "%s #12 revisado por fixo\n" % base.strftime("%H:%M")
        r, lancar = self._sem_arquivo([self._c(base + timedelta(minutes=5), "Merge branch 'main' into fix/a")], rev)
        self.assertEqual(r, "aviso fora do diff")
        lancar.assert_not_called()

    def test_sem_arquivo_com_commit_proprio_desde_revisao_lanca(self):
        base = datetime.fromtimestamp(1_800_000_000)
        rev = "%s #12 revisado por fixo\n" % base.strftime("%H:%M")
        r, lancar = self._sem_arquivo([self._c(base + timedelta(minutes=3), "corrige coisa"),
                                       self._c(base + timedelta(minutes=5), "Merge branch 'main' into fix/a")], rev)
        self.assertEqual(r, {"tarefa": 42})
        lancar.assert_called_once()

    def test_sem_arquivo_sem_revisao_ultimo_commit_normal_lanca(self):
        r, lancar = self._sem_arquivo([self._c(datetime(2026, 12, 18), "Merge branch 'main' into fix/a"),
                                       self._c(datetime(2026, 12, 18, 1), "corrige coisa")])
        self.assertEqual(r, {"tarefa": 42})
        lancar.assert_called_once()

    def test_revisado_depois_usa_revisado_em(self):
        fila = os.path.join(self.tmp.name, "fila-unica.out")
        with open(fila, "w") as f:
            f.write("03:13 #12 revisado por fixo\n")
        base = datetime(2026, 12, 17, 3, 20).timestamp()
        os.utime(fila, (base, base))
        self.assertEqual(ocioso._revisado_em(self.tmp.name, 12), datetime(2026, 12, 17, 3, 13).timestamp())
        self.assertIsNone(ocioso._revisado_em(self.tmp.name, 99))
        self.assertTrue(ocioso._revisado_depois(self.tmp.name, 12, base - 600))
        self.assertFalse(ocioso._revisado_depois(self.tmp.name, 12, base))

    def test_alerta_apos_quinze_minutos(self):
        tid = db.tarefa_nova("fila", executor="codex", brief="x")
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,pasta,criado) VALUES (?,'pesado','/tmp',0)", (tid,))
        ocioso._zero_desde = 1000
        with patch.object(ocioso.coletores, "codex_processos", return_value=[]), patch.object(ocioso, "_prs") as prs:
            self.assertEqual(ocioso.vigiar(2000), "aviso de ociosidade")
            prs.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class TarefaVivaTest(unittest.TestCase):
    """Regressão 16/12: '%PR #%d%%' % pr dava ValueError e o vigia morria a cada minuto."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, ORQUESTRA_HOME=self.tmp.name, ORQUESTRA_DB=os.path.join(self.tmp.name, "orq.db"))
        env.start()
        self.addCleanup(env.stop)

    def test_consulta_real_no_banco(self):
        self.assertFalse(ocioso._tarefa_viva(895))
        db.tarefa_nova("Ajuste do PR #895", executor="codex")
        self.assertTrue(ocioso._tarefa_viva(895))
        self.assertFalse(ocioso._tarefa_viva(89))

    def test_lancamento_pendente_ou_recente_segura_ajuste(self):
        tid = db.tarefa_nova("ajuste", executor="codex")
        with db.conectar() as con:
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,pr) VALUES (?,?,?)", (tid, time.time(), 949))
        self.assertTrue(ocioso._tarefa_viva(949))
        with db.conectar() as con:
            con.execute("UPDATE lancamentos SET finalizado_em=? WHERE tarefa_id=?", (time.time() - 180, tid))
        self.assertTrue(ocioso._tarefa_viva(949))
        with db.conectar() as con:
            con.execute("UPDATE lancamentos SET finalizado_em=? WHERE tarefa_id=?", (time.time() - 1200, tid))
        self.assertFalse(ocioso._tarefa_viva(949))
