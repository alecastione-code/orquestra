import os
import re
import time
from unittest import mock

from orquestra import db, lancar, processos
from tests.test_vagas_codex import TestVagasCodex

PS = ("24138 1 10:00 /bin/bash ./release-local.sh 723\n"
      "24227 24138 10:00 /bin/bash ./release-local.sh 723\n"
      "24300 24227 09:00 node /x/node_modules/.bin/playwright test\n")
PS_ESPERA = ("24138 1 10:00 /bin/bash ./release-local.sh 723\n"
             "24227 24138 10:00 /bin/bash ./release-local.sh 723\n"
             "24300 24227 10:00 sleep 30\n")
PS_RUNNERS = "".join("%d 1 10:00 /x/Runner.Worker spawnclient\n" % pid for pid in range(300, 303))
LIVRE = dict(getloadavg=(1, 1, 1), cpu_count=10)


class TestPesadosFora(TestVagasCodex):
    def cenario(self, n_codex, ps, carga=(1, 1, 1)):
        os.environ['ORQUESTRA_PS_PP'] = ps
        return [mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(n_codex)),
                mock.patch('orquestra.lancar.os.getloadavg', return_value=carga),
                mock.patch('orquestra.lancar.os.cpu_count', return_value=10),
                mock.patch('orquestra.lancar.subprocess.run', return_value=mock.Mock(stdout='System-wide memory free percentage: 80%'))]

    def rodar(self, patches, *args, **kw):
        for p in patches:
            p.start()
        try:
            return lancar.lancar(self.brief, *args, self.dir, **kw)
        finally:
            for p in patches:
                p.stop()

    def test_release_local_pai_e_filho_conta_um_e_pesado_espera_mas_leve_entra(self):
        self.assertEqual(processos.pesados_fora(), [])
        os.environ['ORQUESTRA_PS_PP'] = PS
        self.assertEqual(processos.pesados_fora(), ['release-local #723'])
        self.assertIn('pid', self.rodar(self.cenario(1, PS), 'gpt-6-sol', peso='pesado'))
        self.assertIn('pid', self.rodar(self.cenario(1, PS), 'gpt-6-luna'))

    def test_release_local_so_esperando_a_trava_nao_conta_pesado(self):
        os.environ['ORQUESTRA_PS_PP'] = PS_ESPERA
        self.assertEqual(processos.pesados_fora(), [])
        self.assertIn('pid', self.rodar(self.cenario(2, PS_ESPERA), 'gpt-6-sol'))

    def test_sem_pesados_de_fora_com_dois_e_carga_folgada_pesado_entra(self):
        self.assertIn('pid', self.rodar(self.cenario(2, ''), 'gpt-6-sol'))

    def test_com_tres_runners_e_carga_folgada_pesado_entra_sem_dois_codex(self):
        r = self.rodar(self.cenario(0, PS_RUNNERS), 'gpt-6-sol', peso='pesado')
        self.assertIn('pid', r)
        self.assertIn('pesado com CI rodando', db.eventos(1)[0]['texto'])

    def test_com_tres_runners_e_carga_apertada_pesado_espera(self):
        patches = self.cenario(0, PS_RUNNERS, (9, 9, 9))
        for p in patches: p.start()
        try:
            self.assertEqual(processos.pesados_fora(), ['Runner.Worker ×3'])
        finally:
            for p in patches: p.stop()
        self.assertTrue(self.rodar(self.cenario(0, PS_RUNNERS, (9, 9, 9)), 'gpt-6-sol', peso='pesado')['fila'])

    def test_com_runners_e_dois_codex_pesado_espera_mesmo_com_carga_folgada(self):
        self.assertTrue(self.rodar(self.cenario(2, PS_RUNNERS), 'gpt-6-sol', peso='pesado')['fila'])

    def test_pesado_de_fora_bloqueia_terceira_vaga_pesada_mas_nao_urgente(self):
        self.assertTrue(self.rodar(self.cenario(2, PS), 'gpt-6-sol')['fila'])
        self.assertIn('pid', self.rodar(self.cenario(2, PS), 'gpt-6-sol', urgente=True))

    def test_vagas_mostra_fora_do_codex_e_motivo(self):
        os.environ['ORQUESTRA_PS_PP'] = PS + "30 1 05:00 /x/Runner.Worker spawnclient\n31 1 05:00 /x/Runner.Worker spawnclient\n"
        with mock.patch('orquestra.lancar.os.getloadavg', return_value=(1, 1, 1)), mock.patch('orquestra.lancar.os.cpu_count', return_value=10):
            v = lancar.vagas()
        self.assertEqual(v['fora_do_codex'], ['release-local #723', 'Runner.Worker ×2'])
        self.assertIn('pesado liberado com release-local #723, Runner.Worker ×2 rodando: carga 1,0 < 7,0', v['vagas'][2])


class TestJobs(TestVagasCodex):
    def test_solto_e_vencido(self):
        pasta = os.path.join(self.tmp, 'lote')
        os.makedirs(pasta)
        agora = time.time()
        for nome, idade in (('vigia-rev-1.out', 3 * 3600), ('cadeia-b.log', 600), ('release-local.out', 3 * 3600)):
            f = os.path.join(pasta, nome)
            open(f, 'w').close()
            os.utime(f, (agora - idade, agora - idade))
        os.environ['ORQUESTRA_PS_PP'] = (
            "100 1 03:00:00 /bin/bash ./vigia-rev-1.sh 723 --sol\n"
            "101 100 03:00:00 /bin/bash ./release-local.sh 723\n"      # filho: não solto, log velho
            "102 1 00:20:00 /bin/bash ./cadeia-b.sh\n"                  # solto, log recente
            "103 1 00:20:00 /bin/bash ./cadeia-sem-log.sh\n"            # solto, sem log
            "104 1 00:20:00 /usr/bin/vim x\n")
        abertos = {100: 'vigia-rev-1.out', 101: 'release-local.out', 102: 'cadeia-b.log'}
        with mock.patch('orquestra.processos._cwd', return_value=pasta), mock.patch(
                'orquestra.processos._abertos', side_effect=lambda pids: [('1', os.path.join(pasta, abertos[pids[0]]))] if pids[0] in abertos else []):
            js = {j['pid']: j for j in processos.jobs(agora)}
        self.assertEqual(sorted(js), [100, 101, 102, 103])
        self.assertEqual((js[100]['solto'], js[100]['vencido']), (True, True))
        self.assertEqual((js[101]['solto'], js[101]['vencido']), (False, False))
        self.assertEqual((js[102]['solto'], js[102]['vencido']), (True, False))
        self.assertEqual((js[103]['solto'], js[103]['vencido'], js[103]['log']), (True, False, None))
        self.assertTrue(js[100]['log'].endswith('vigia-rev-1.out'))
        self.assertEqual(js[100]['idade_s'], 3 * 3600)


class TestEncerrarVencidos(TestVagasCodex):
    def cenario(self, parado_h=7, cmd="./cadeia-x.sh", ppid=1, com_log=True, visto_min=40, pid=200):
        from orquestra import db
        self.pasta = os.path.join(self.tmp, 'lote')
        os.makedirs(self.pasta, exist_ok=True)
        self.agora = time.time()
        base = re.sub(r"\.sh$", "", os.path.basename(cmd.split()[0]))
        self.log = None
        if com_log:
            f = self.log = os.path.join(self.pasta, base + '.out')
            open(f, 'w').close()
            os.utime(f, (self.agora - parado_h * 3600, self.agora - parado_h * 3600))
        os.environ['ORQUESTRA_PS_PP'] = "%d %d 08:00:00 /bin/bash %s\n%d %d 08:00:00 /bin/sleep 9\n" % (pid, ppid, cmd, pid + 1, pid)
        self.comando = "/bin/bash " + cmd
        p = mock.patch('orquestra.processos._abertos', side_effect=lambda pids: [('1', self.log)] if self.log and pids[0] == pid else [])
        p.start()
        self.addCleanup(p.stop)
        if visto_min is not None:
            with db.conectar() as con:
                con.execute("INSERT OR REPLACE INTO jobs_vistos VALUES (?,?,?)", (pid, self.comando, self.agora - visto_min * 60))

    def rodar(self, seco=False, pgid=lambda p: 1):
        self.sinais = []
        with mock.patch('orquestra.processos._cwd', return_value=self.pasta):
            return processos.encerrar_vencidos(
                self.agora, seco=seco, sinalizar=lambda p, s: self.sinais.append(('pid', p, s)),
                sinalizar_grupo=lambda p, s: self.sinais.append(('grupo', p, s)),
                pgid=pgid, vivo=lambda p: True, dormir=lambda s: None)

    def test_encerra_visto_ha_40_min_com_log_parado_7h(self):
        from orquestra import db
        self.cenario()
        r = self.rodar()
        self.assertTrue(r[0]['encerrar'])
        import signal
        self.assertEqual(self.sinais, [('pid', 200, signal.SIGTERM), ('pid', 201, signal.SIGTERM),
                                        ('pid', 200, signal.SIGKILL), ('pid', 201, signal.SIGKILL)])
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM jobs_encerrados").fetchone()[0], 1)
            self.assertEqual(con.execute("SELECT count(*) FROM jobs_vistos").fetchone()[0], 0)
        self.assertIn('encerrei job vencido', db.msgs()[0]['texto'])

    def test_fixture_server_orfao_ha_mais_de_30_min_e_encerrado(self):
        import signal
        from orquestra import db
        os.environ['ORQUESTRA_PS_PP'] = (
            "300 1 00:45:00 node /w/tests/ui/fixture-server.js\n"      # órfão velho: encerra
            "301 1 00:10:00 node /w/tests/ui/fixture-server.js\n"      # órfão novo: não
            "302 77 02:00:00 node /w/tests/ui/fixture-server.js\n"     # tem pai: não
            "303 1 02:00:00 node /w/outro-server.js\n")                # outro comando: não
        self.sinais = []
        args = dict(sinalizar=lambda p, s: self.sinais.append(('pid', p, s)), sinalizar_grupo=lambda p, s: self.sinais.append(('grupo', p, s)),
                    pgid=lambda p: 1, vivo=lambda p: True, dormir=lambda s: None)
        with mock.patch('orquestra.processos._cwd', return_value=None):
            r = processos.encerrar_vencidos(time.time(), seco=True, **args)
            self.assertEqual([x['pid'] for x in r], [300])
            self.assertEqual(self.sinais, [])
            r = processos.encerrar_vencidos(time.time(), **args)
        self.assertEqual([x['pid'] for x in r], [300])
        self.assertEqual(self.sinais, [('pid', 300, signal.SIGTERM), ('pid', 300, signal.SIGKILL)])
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT pid FROM jobs_encerrados").fetchall()[0][0], 300)
        self.assertIn('fixture-server', db.msgs()[0]['texto'])

    def test_lider_de_grupo_recebe_sinal_no_grupo(self):
        import signal
        self.cenario()
        self.rodar(pgid=lambda p: p)
        self.assertEqual(self.sinais, [('grupo', 200, signal.SIGTERM), ('grupo', 200, signal.SIGKILL)])

    def test_visto_ha_10_min_nao_encerra(self):
        self.cenario(visto_min=10)
        self.assertFalse(self.rodar()[0]['encerrar'])
        self.assertEqual(self.sinais, [])

    def test_primeira_rodada_so_marca(self):
        from orquestra import db
        self.cenario(visto_min=None)
        self.assertFalse(self.rodar()[0]['encerrar'])
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM jobs_vistos").fetchone()[0], 1)

    def test_pid_reaproveitado_com_outro_comando_zera_marca(self):
        from orquestra import db
        self.cenario()
        with db.conectar() as con:
            con.execute("UPDATE jobs_vistos SET comando='outro'")
        self.assertFalse(self.rodar()[0]['encerrar'])

    def test_log_parado_3h_nao_encerra(self):
        self.cenario(parado_h=3)
        self.assertFalse(self.rodar()[0]['encerrar'])
        self.assertEqual(self.sinais, [])

    def test_sem_log_nao(self):
        self.cenario(com_log=False)
        self.assertEqual(self.rodar(), [])
        self.assertEqual(self.sinais, [])

    def test_fila_unica_nunca(self):
        self.cenario(cmd="./fila.sh")
        self.assertFalse(self.rodar()[0]['encerrar'])
        self.assertEqual(self.sinais, [])

    def test_ppid_diferente_de_1_nao(self):
        self.cenario(ppid=77)
        self.assertEqual(self.rodar(), [])
        self.assertEqual(self.sinais, [])

    def test_seco_nao_manda_sinal_nem_grava(self):
        from orquestra import db
        self.cenario()
        r = self.rodar(seco=True)
        self.assertTrue(r[0]['encerrar'])
        self.assertEqual(self.sinais, [])
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM jobs_encerrados").fetchone()[0], 0)

    def test_arquivo_off_desliga_rodada_automatica(self):
        self.cenario()
        casa = os.path.join(self.tmp, 'casa')
        os.makedirs(casa)
        open(os.path.join(casa, 'jobs-encerrar.off'), 'w').close()

        class Para(Exception):
            pass
        with mock.patch.dict(os.environ, {'ORQUESTRA_HOME': casa}), mock.patch('orquestra.processos.encerrar_vencidos') as enc, \
                mock.patch('orquestra.processos.time.sleep', side_effect=Para):
            with self.assertRaises(Para):
                processos.encerrar_em_loop()
        enc.assert_not_called()

    def test_loop_sem_off_roda_e_excecao_nao_derruba(self):
        class Para(Exception):
            pass
        with mock.patch.dict(os.environ, {'ORQUESTRA_HOME': os.path.join(self.tmp, 'casa')}), \
                mock.patch('orquestra.processos.encerrar_vencidos', side_effect=RuntimeError('x')) as enc, \
                mock.patch('orquestra.processos.time.sleep', side_effect=Para):
            with self.assertRaises(Para):
                processos.encerrar_em_loop()
        enc.assert_called_once()

    def test_sinal_real_e_bloqueado_nos_testes(self):
        with self.assertRaises(RuntimeError):
            processos._sinalizar(999999, 15)
        with self.assertRaises(RuntimeError):
            processos._grupo(999999, 15)

    def test_listagem_marca_encerra_em(self):
        self.cenario(parado_h=3)
        with mock.patch('orquestra.processos._cwd', return_value=self.pasta):
            j = processos.jobs(self.agora)[0]
        self.assertAlmostEqual(j['encerra_em_s'], 3 * 3600, delta=5)

    # Caso 95085 -> 5263 (brief 43): cadeia solta e velha, mas o release-local filho está vivo esperando a trava.
    def ps(self, idade_filho):
        os.environ['ORQUESTRA_PS_PP'] = (
            "200 1 04:16:00 /bin/bash ./cadeia-746.sh\n"
            "201 200 %s /bin/bash ./release-local.sh 746\n" % idade_filho)

    def test_filho_release_local_vivo_e_recente_poupa_o_job(self):
        self.cenario(parado_h=7, cmd="./cadeia-746.sh")
        self.ps("01:00:00")
        r = self.rodar()[0]
        self.assertFalse(r['encerrar'])
        self.assertIn('espera filho 201', r['motivo'])
        self.assertEqual(self.sinais, [])
        with mock.patch('orquestra.processos._cwd', return_value=self.pasta):
            j = processos.jobs(self.agora)[0]
        self.assertIn('201', j['espera_filho'])
        self.assertIsNone(j['encerra_em_s'])

    def test_filho_velho_demais_nao_poupa(self):
        self.cenario(parado_h=7, cmd="./cadeia-746.sh")
        self.ps("07:00:00")
        self.assertTrue(self.rodar(seco=True)[0]['encerrar'])


class TestLogPeloArquivoAberto(TestVagasCodex):
    def test_release_local_vivo_usa_o_log_aberto_e_nao_o_velho_de_nome_parecido(self):
        pasta = os.path.join(self.tmp, 'lote')
        os.makedirs(pasta)
        agora = time.time()
        velho = os.path.join(pasta, 'release-local-715c.out')
        aberto = os.path.join(pasta, 'saida-730.txt')
        open(velho, 'w').close()
        open(aberto, 'w').close()
        os.utime(velho, (agora - 34 * 3600, agora - 34 * 3600))
        os.environ['ORQUESTRA_PS_PP'] = "61300 1 01:14:00 /bin/bash ./release-local.sh 730\n"
        lsof = "p61300\nf0\naR\nn/dev/null\nf1\naw\nn%s\nf3\nar\nn%s\n" % (aberto, velho)
        with mock.patch('orquestra.processos._cwd', return_value=pasta), mock.patch(
                'orquestra.processos.subprocess.run', return_value=mock.Mock(stdout=lsof)):
            j = processos.jobs(agora)[0]
        self.assertEqual(j['log'], aberto)
        self.assertFalse(j['vencido'])
        self.assertIsNone(j['encerra_em_s'])

    def test_descendente_com_log_aberto_conta_e_fd_1_ganha(self):
        pasta = os.path.join(self.tmp, 'lote')
        os.makedirs(pasta)
        a, b = os.path.join(pasta, 'a.txt'), os.path.join(pasta, 'b.txt')
        open(a, 'w').close()
        open(b, 'w').close()
        procs = [(10, 1, 5, 'x.sh'), (11, 10, 5, 'sleep')]
        chamadas = []

        def run(cmd, **kw):
            chamadas.append(cmd)
            return mock.Mock(stdout="p11\nf5\naw\nn%s\nf1\nau\nn%s\n" % (a, b))
        with mock.patch('orquestra.processos.subprocess.run', side_effect=run):
            self.assertEqual(processos._log(10, procs), b)
        self.assertIn('10,11', chamadas[0])

    def test_sem_arquivo_aberto_e_log_de_nome_parecido_na_pasta_da_sem_log(self):
        pasta = os.path.join(self.tmp, 'lote')
        os.makedirs(pasta)
        agora = time.time()
        velho = os.path.join(pasta, 'cadeia-x.out')
        open(velho, 'w').close()
        os.utime(velho, (agora - 10 * 3600, agora - 10 * 3600))
        os.environ['ORQUESTRA_PS_PP'] = "200 1 08:00:00 /bin/bash ./cadeia-x.sh\n"
        with mock.patch('orquestra.processos._cwd', return_value=pasta), mock.patch(
                'orquestra.processos.subprocess.run', return_value=mock.Mock(stdout="p200\nf0\naR\nn/dev/null\nf1\naw\nn/dev/null\n")):
            j = processos.jobs(agora)[0]
        self.assertIsNone(j['log'])
        self.assertFalse(j['vencido'])
        self.assertIsNone(j['encerra_em_s'])
