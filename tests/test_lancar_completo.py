import io
import json
import os
import subprocess
import sys
import time
from unittest import mock

from orquestra import cli, db, lancar
from tests.base import Base


class TestLancarCompleto(Base):
    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.tmp, 'repo')
        self.remote = os.path.join(self.tmp, 'remote.git')
        subprocess.run(['git', 'init', '--bare', self.remote], check=True, capture_output=True)
        subprocess.run(['git', 'init', '-b', 'main', self.repo], check=True, capture_output=True)
        self.git('config', 'user.email', 'test@example.com')
        self.git('config', 'user.name', 'Test')
        self.escreve('repo/README.md', 'ok\n')
        self.git('add', '.')
        self.git('commit', '-m', 'initial')
        self.git('remote', 'add', 'origin', self.remote)
        self.git('push', '-u', 'origin', 'main')
        self.brief = self.escreve('brief.md', '# Corrigir pedido\nFazer trabalho.\n')
        self.codex = self.escreve('bin/codex', '#!' + sys.executable + '\n'
            'import os, sys, time\n'
            'time.sleep(float(os.environ.get("FAKE_DELAY", "0")))\n'
            'path = os.environ.get("FAKE_RESULT")\n'
            'if path:\n'
            '    with open(path, "w") as f: f.write(os.environ.get("FAKE_TEXT", "Pronto\\nTeste OK\\nPendente nada\\nExtra\\n"))\n')
        os.chmod(self.codex, 0o755)
        os.environ['ORQUESTRA_CODEX_BIN'] = self.codex
        self.gh = self.escreve('bin/gh', '#!/bin/sh\nprintf \'{"headRefName":"fix/existente"}\'\n')
        os.chmod(self.gh, 0o755)
        self.old_path = os.environ.get('PATH', '')
        os.environ['PATH'] = os.path.join(self.tmp, 'bin') + os.pathsep + self.old_path

    def tearDown(self):
        for k in ('ORQUESTRA_CODEX_BIN', 'FAKE_RESULT', 'FAKE_TEXT', 'FAKE_DELAY'):
            os.environ.pop(k, None)
        os.environ['PATH'] = self.old_path
        super().tearDown()

    def git(self, *args):
        return subprocess.run(['git', '-C', self.repo, *args], check=True, capture_output=True, text=True).stdout.strip()

    def orq(self, *args):
        out = io.StringIO()
        rc = cli.main(['lancar', 'codex', '--brief', self.brief, '--dir', self.repo, *args], out)
        self.assertEqual(rc, 0, out.getvalue())
        return out.getvalue()

    def test_pr_novo_cria_branch_e_worktree(self):
        self.orq('--pr-novo', '--branch', 'fix/novo')
        wt = os.path.join(self.tmp, 'wt-fix-novo')
        self.assertEqual(subprocess.run(['git', '-C', wt, 'branch', '--show-current'], capture_output=True, text=True).stdout.strip(), 'fix/novo')
        self.assertIn('Pasta: ' + os.path.realpath(wt), db.tarefas()[0]['brief'])
        with self.assertRaisesRegex(ValueError, 'branch já existe'):
            lancar.lancar(self.brief, 'gpt-6-sol', self.repo, pr_novo=True, branch='fix/novo')

    def test_pr_reaproveita_worktree_e_titulo(self):
        self.git('branch', 'fix/existente')
        wt = os.path.join(self.tmp, 'ja-existe')
        self.git('worktree', 'add', wt, 'fix/existente')
        self.orq('--pr', '42')
        t = db.tarefas()[0]
        self.assertEqual(t['titulo'], 'Ajuste do PR #42: Corrigir pedido')
        self.assertIn('Pasta: ' + os.path.realpath(wt), t['brief'])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'wt-fix-existente')))

    def test_pr_cria_worktree_quando_falta(self):
        self.git('branch', 'fix/existente')
        self.git('push', 'origin', 'fix/existente')
        self.orq('--pr', '43')
        self.assertEqual(subprocess.run(['git', '-C', os.path.join(self.tmp, 'wt-fix-existente'), 'branch', '--show-current'], capture_output=True, text=True).stdout.strip(), 'fix/existente')

    def test_leitura_nao_cria_worktree_e_peso_leve(self):
        self.orq('--leitura')
        with db.conectar() as con:
            item = con.execute('SELECT * FROM fila_codex').fetchone()
        self.assertEqual((item['pasta'], item['peso']), (self.repo, 'leve'))
        self.assertEqual(len(self.git('worktree', 'list').splitlines()), 1)

    def test_codex_com_82_pct_disponivel_mantem_sol(self):
        db.cota_registrar('codex', 18, time.time() + 136 * 3600, 'teste')
        with mock.patch.object(db, '_ritmo_externo', return_value=16.8):
            saida = self.orq()
        self.assertEqual(db.tarefas()[0]['modelo'], 'gpt-6-sol')
        self.assertNotIn('sol trocado por luna', saida)

    def test_codex_com_40_pct_disponivel_e_previsao_alta_troca_para_luna(self):
        db.cota_registrar('codex', 60, time.time() + 48 * 3600, 'teste')
        with mock.patch.object(db, '_ritmo_externo', return_value=50.0):
            self.orq()
        self.assertEqual(db.tarefas()[0]['modelo'], 'gpt-6-luna')

    def test_resultados_e_aviso(self):
        for texto, estado, primeira in [('BLOQUEADO: sem acesso\n', 'bloqueada', 'BLOQUEADO: sem acesso'),
                                        (None, 'bloqueada', 'sem resultado (rc 0)'),
                                        ('Pronto\nTeste OK\nPendente nada\nExtra\n', 'aguardando', 'Pronto')]:
            path = os.path.join(self.tmp, 'res-%s.md' % len(db.tarefas()))
            if texto is None:
                os.environ.pop('FAKE_RESULT', None)
            else:
                os.environ['FAKE_RESULT'] = path
                os.environ['FAKE_TEXT'] = texto
            self.orq('--leitura', '--resultado', path, '--avisar', 'claude', '--esperar')
            t = db.tarefas()[0]
            self.assertEqual(t['estado'], estado)
            self.assertIn(primeira, db.msgs('claude')[0]['texto'])
            if estado == 'aguardando':
                self.assertEqual(t['resultado'], 'Pronto\nTeste OK\nPendente nada')

    def test_pr_bloqueia_sem_saida_verde_de_afetados_no_head(self):
        path = os.path.join(self.tmp, 'pr.md')
        os.environ['FAKE_RESULT'] = path
        os.environ['FAKE_TEXT'] = 'Pronto\n'
        self.orq('--pr-novo', '--branch', 'fix/novo', '--resultado', path, '--esperar')
        self.assertEqual(db.tarefas()[0]['estado'], 'bloqueada')
        self.assertIn('sem saída verde', db.tarefas()[0]['resultado'])

    def test_pr_aceita_saida_verde_de_afetados_no_head(self):
        path = os.path.join(self.tmp, 'pr.md')
        os.environ['FAKE_RESULT'] = path
        os.environ['FAKE_TEXT'] = ('Pronto\nnode scripts/ci-afetados.cjs origin/main HEAD\n'
                                   '# tests 3\n# pass 3\n# fail 0\nExit code: 0\n')
        self.orq('--pr-novo', '--branch', 'fix/novo', '--resultado', path, '--esperar')
        self.assertEqual(db.tarefas()[0]['estado'], 'aguardando')

    def test_esperar_bloqueia_ate_codex_terminar(self):
        path = os.path.join(self.tmp, 'done.md')
        os.environ['FAKE_RESULT'] = path
        os.environ['FAKE_DELAY'] = '0.25'
        start = time.monotonic()
        out = self.orq('--leitura', '--resultado', path, '--esperar', '--sandbox', 'read-only')
        self.assertGreaterEqual(time.monotonic() - start, 0.2)
        self.assertIn('AGUARDANDO', out)
        self.assertIn(path, out)

    def test_resultado_antigo_nao_conclui_tarefa_nova(self):
        path = self.escreve('antigo.md', 'Entrega de ontem\n')
        os.utime(path, (time.time() - 60, time.time() - 60))
        self.orq('--leitura', '--resultado', path, '--esperar')
        self.assertEqual(db.tarefas()[0]['estado'], 'bloqueada')

    def test_uso_antigo_sem_resultado_nao_bloqueia(self):
        self.orq()
        t = db.tarefas()[0]
        self.assertIn('Corrigir pedido', t['titulo'])
        self.assertNotIn('Grave o resultado em:', t['brief'])
        limite = time.monotonic() + 3
        while t['etapa'] != 'terminou (rc 0)' and time.monotonic() < limite:
            time.sleep(0.02)
            t = db.tarefa(t['id'])
        self.assertEqual(t['estado'], 'pega')
        self.assertEqual(t['etapa'], 'terminou (rc 0)')

    def test_uso_antigo_esperar_nao_trava(self):
        tid = db.tarefa_nova('Teste', brief='')
        db.tarefa_etapa(tid, 'terminou (rc 0)')
        self.assertEqual(lancar.esperar_resultado(tid), 'TERMINOU #%d: terminou (rc 0)' % tid)

    def test_esperar_retorna_e_registra_erro_se_finalizar_falhar(self):
        tid = db.tarefa_nova('Teste', brief='')
        log = self.escreve('logs/O%d.log' % tid, '')
        db.tarefa_pegar(tid, 'teste', forcar=True)
        db.tarefa_vincular(tid, pid=99999999, log=log)
        with mock.patch.object(lancar, '_pid_ativo', return_value=False), \
             mock.patch.object(lancar, 'finalizar', side_effect=RuntimeError('falha simulada')):
            saida = lancar.esperar_resultado(tid)
        self.assertEqual(saida, 'TERMINOU #%d: finalização falhou; erro registrado no log' % tid)
        with open(log, encoding='utf-8') as f:
            self.assertIn('erro em finalizar #%d' % tid, f.read())

    def test_esperar_reconcilia_marcador_exit_no_log(self):
        tid = db.tarefa_nova('Teste', brief='')
        log = self.escreve('logs/O%d.log' % tid, 'O%d exit 7\n' % tid)
        db.tarefa_pegar(tid, 'teste', forcar=True)
        db.tarefa_vincular(tid, pid=99999999, log=log)
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)",
                        (tid, 'leve', 0, self.repo, time.time(), None, '', 'read-only'))
        saida = lancar.esperar_resultado(tid)
        self.assertEqual(saida, 'TERMINOU #%d: terminou (rc 7)' % tid)
        self.assertEqual(db.tarefa(tid)['etapa'], 'terminou (rc 7)')

    def test_esperar_sem_pid_vinculado_nao_finaliza_e_consulta_a_cada_2s(self):
        tid = db.tarefa_nova('Teste', brief='')
        instantes = iter([0, 1, 2, 2])
        with mock.patch.object(lancar, 'finalizar') as finaliza, \
             mock.patch.object(lancar.db, 'tarefa', side_effect=[
                 {'estado': 'pega', 'etapa': '', 'pid': None, 'log': '', 'resultado': ''},
                 {'estado': 'feita', 'etapa': '', 'pid': None, 'log': '', 'resultado': 'ok'}]), \
             mock.patch.object(lancar.time, 'monotonic', side_effect=lambda: next(instantes)):
            saida = lancar.esperar_resultado(tid, dormir=lambda n: self.assertEqual(n, 2), timeout=10)
        finaliza.assert_not_called()
        self.assertIn('FEITA', saida)

    def test_espera_expira_registra_log_diario_e_timeout_configuravel(self):
        tid = db.tarefa_nova('Teste', brief='')
        log = self.escreve('logs/O%d.log' % tid, '')
        db.tarefa_pegar(tid, 'teste', forcar=True)
        db.tarefa_vincular(tid, pid=99999999, log=log)
        with mock.patch.object(lancar, '_pid_ativo', return_value=True), \
             mock.patch.object(lancar.custo, 'carregar_config', return_value={'timeout_horas': 0}), \
             mock.patch.object(lancar, 'finalizar') as finaliza, \
             mock.patch('orquestra.brief.diario') as diario:
            with self.assertRaisesRegex(ValueError, 'TIMEOUT.*tarefa #%d' % tid):
                lancar.esperar_resultado(tid, dormir=lambda _: None, relogio=iter([0, 1]).__next__)
        with open(log, encoding='utf-8') as f:
            self.assertIn('TIMEOUT', f.read())
        diario.assert_called_once()
        finaliza.assert_not_called()

    def test_lancar_recusado_sai_com_rc_1_sem_esperar(self):
        out = io.StringIO()
        with mock.patch.object(lancar, 'lancar', side_effect=ValueError('recusado: cota insuficiente')), \
             mock.patch.object(lancar, 'esperar_resultado') as esperar:
            rc = cli.main(['lancar', 'codex', '--brief', self.brief, '--dir', self.repo, '--esperar'], out)
        self.assertEqual(rc, 1)
        esperar.assert_not_called()

    def test_zelador_encerra_espera_de_tarefa_terminal_incluindo_vaga(self):
        tid = db.tarefa_nova('Teste', brief='')
        db.tarefa_bloqueada(tid, 'bloqueada')
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,esperador_pid,lancador_pid) VALUES (?,?,?,?,?,?,?)",
                        (tid, 'leve', 0, self.repo, time.time(), 111, 222))
        ps = '111 00:20 python -m orquestra.cli _esperar-vaga %d\n222 00:20 python -m orquestra.cli lancar codex --esperar' % tid
        with mock.patch.object(lancar, 'limpar_esperas', wraps=lancar.limpar_esperas), \
             mock.patch.object(lancar.os, 'kill') as matar, \
             mock.patch.object(lancar, '_pid_ativo', return_value=True):
            total = lancar.limpar_esperas(processos=ps)
        self.assertEqual(total, 1)
        self.assertEqual({c.args[0] for c in matar.call_args_list}, {111, 222})
        self.assertEqual(db.eventos(1)[0]['tipo'], 'alerta')

    def test_zelador_nao_alerta_por_tarefa_terminada_sem_esperador_vivo(self):
        tid = db.tarefa_nova('Teste', brief='')
        db.tarefa_bloqueada(tid, 'bloqueada')
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,lancador_pid) VALUES (?,?,?,?,?,?)",
                        (tid, 'leve', 0, self.repo, time.time(), 987))
        self.assertEqual(lancar.limpar_esperas(processos=''), 0)
        self.assertFalse([e for e in db.eventos(10) if e['tipo'] == 'alerta'])

    def test_esperador_de_vaga_nao_despacha_tarefa_cancelada(self):
        tid = db.tarefa_nova('Teste', brief='')
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado) VALUES (?,?,?,?,?)",
                        (tid, 'leve', 0, self.repo, time.time()))
        db.tarefa_cancelar([tid], 'cancelada pelo teste')
        with mock.patch.object(lancar, '_despachar') as despachar:
            lancar.esperar_vaga(tid)
        despachar.assert_not_called()

    def test_zelador_finaliza_codex_morto_observado_ha_10_min(self):
        tid = db.tarefa_nova('Teste', brief='')
        db.tarefa_pegar(tid, 'teste', forcar=True)
        db.tarefa_vincular(tid, pid=333, log='')
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,lancador_pid,pid_morto_desde) VALUES (?,?,?,?,?,?,?)",
                        (tid, 'leve', 0, self.repo, time.time(), 444, 1000))
        ps = '444 00:20 python -m orquestra.cli lancar codex --esperar'
        with mock.patch.object(lancar, '_pid_ativo', return_value=False), \
             mock.patch.object(lancar, 'finalizar') as finalizar, \
             mock.patch.object(lancar.os, 'kill') as matar:
            self.assertEqual(lancar.limpar_esperas(agora=1600, processos=ps), 1)
        finalizar.assert_called_once_with(tid, 1)
        matar.assert_called_once_with(444, 15)

    def test_finalizar_nao_espera_vinculo_indefinidamente(self):
        tid = db.tarefa_nova('Teste', brief='')
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)",
                        (tid, 'leve', 0, self.repo, time.time(), os.path.join(self.tmp, 'ausente.md'), '', 'read-only'))
        db.tarefa_atualizar(tid)
        db.tarefa_pegar(tid, 'teste', forcar=True)
        with mock.patch.object(db, 'tarefa', return_value={'estado': 'nova'}), \
             mock.patch.object(lancar.time, 'monotonic', side_effect=[0, 30, 30]), \
             mock.patch.object(lancar.time, 'sleep') as dormir:
            lancar.finalizar(tid, 0)
        dormir.assert_not_called()
