import os
import threading
import unittest
from unittest import mock

from orquestra import db, lancar, servidor
from tests.base import Base


class TestVagasCodex(Base):
    def setUp(self):
        super().setUp()
        self.codex = self.escreve('bin/codex', '#!/bin/sh\nexit 0\n')
        os.chmod(self.codex, 0o755)
        os.environ['ORQUESTRA_CODEX_BIN'] = self.codex
        self.brief = self.escreve('brief.md', '# Fazer ajuste\n')
        self.dir = self.tmp
        self.popen = mock.patch('orquestra.lancar.subprocess.Popen')
        self.proc = self.popen.start()
        self.proc.return_value.pid = 90001

    def tearDown(self):
        self.popen.stop()
        os.environ.pop('ORQUESTRA_CODEX_BIN', None)
        super().tearDown()

    def processos(self, n):
        return [{'pid': i, 'modelo': 'gpt-6-sol', 'tarefa': None, 'titulo': 'fora', 'ha_segundos': 10} for i in range(n)]

    def test_pesado_espera_com_dois(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(2)), \
             mock.patch('orquestra.lancar.os.getloadavg', return_value=(9, 9, 10)), \
             mock.patch('orquestra.lancar.os.cpu_count', return_value=10), \
             mock.patch('orquestra.lancar.subprocess.run', return_value=mock.Mock(
                 stdout='System-wide memory free percentage: 40%')):
            r = lancar.lancar(self.brief, 'gpt-6-sol', self.dir)
        self.assertTrue(r['fila'])
        self.assertEqual((r['posicao'], db.tarefa(r['tarefa'])['etapa']), (1, 'esperando vaga'))

    def test_pesado_espera_com_memoria_baixa(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(2)), \
             mock.patch('orquestra.lancar.os.getloadavg', return_value=(5, 5, 6)), \
             mock.patch('orquestra.lancar.os.cpu_count', return_value=10), \
             mock.patch('orquestra.lancar.subprocess.run', return_value=mock.Mock(
                 stdout='System-wide memory free percentage: 15%')):
            r = lancar.lancar(self.brief, 'gpt-6-sol', self.dir)
        self.assertTrue(r['fila'])

    def test_pesado_entra_com_dois_carga_baixa(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(2)), \
             mock.patch('orquestra.lancar.os.getloadavg', return_value=(5, 5, 6)), \
             mock.patch('orquestra.lancar.os.cpu_count', return_value=10), \
             mock.patch('orquestra.lancar.subprocess.run', return_value=mock.Mock(
                 stdout='System-wide memory free percentage: 40%')):
            r = lancar.lancar(self.brief, 'gpt-6-sol', self.dir)
        self.assertIn('pid', r)
        self.assertIn('3ª vaga pesada', db.eventos(1)[0]['texto'])

    def test_leve_entra_com_dois(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(2)):
            r = lancar.lancar(self.brief, 'gpt-6-luna', self.dir)
        self.assertIn('pid', r)

    def test_leve_espera_com_tres(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(3)):
            r = lancar.lancar(self.brief, 'gpt-6-luna', self.dir)
        self.assertTrue(r['fila'])

    def test_pesado_espera_com_tres_mesmo_com_carga_baixa(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(3)), \
             mock.patch('orquestra.lancar.os.getloadavg', return_value=(1, 1, 1)), \
             mock.patch('orquestra.lancar.os.cpu_count', return_value=10), \
             mock.patch('orquestra.lancar.subprocess.run', return_value=mock.Mock(
                 stdout='System-wide memory free percentage: 80%')):
            r = lancar.lancar(self.brief, 'gpt-6-sol', self.dir)
        self.assertTrue(r['fila'])

    def test_peso_explicito_prevalece_sobre_modelo(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(2)), \
             mock.patch('orquestra.lancar.os.getloadavg', return_value=(9, 9, 10)), \
             mock.patch('orquestra.lancar.os.cpu_count', return_value=10), \
             mock.patch('orquestra.lancar.subprocess.run', return_value=mock.Mock(
                 stdout='System-wide memory free percentage: 40%')):
            pesado = lancar.lancar(self.brief, 'gpt-6-luna', self.dir, peso='pesado')
            leve = lancar.lancar(self.brief, 'gpt-6-sol', self.dir, peso='leve')
        self.assertTrue(pesado['fila'])
        self.assertIn('pid', leve)

    def test_urgente_fura_pesado_com_dois(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(2)), \
             mock.patch('orquestra.lancar.os.getloadavg', return_value=(9, 9, 10)), \
             mock.patch('orquestra.lancar.os.cpu_count', return_value=10), \
             mock.patch('orquestra.lancar.subprocess.run', return_value=mock.Mock(
                 stdout='System-wide memory free percentage: 40%')):
            pesado = lancar.lancar(self.brief, 'gpt-6-sol', self.dir)
            urgente = lancar.lancar(self.brief, 'gpt-6-sol', self.dir, urgente=True)
        self.assertTrue(pesado['fila'])
        self.assertIn('pid', urgente)

    def test_ordem_urgente_leve_pesado(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(3)):
            p = lancar.lancar(self.brief, 'gpt-6-sol', self.dir)
            l = lancar.lancar(self.brief, 'gpt-6-luna', self.dir)
            u = lancar.lancar(self.brief, 'gpt-6-sol', self.dir, urgente=True)
            fila = lancar.vagas()['fila']
        self.assertEqual([x['tarefa'] for x in fila], [u['tarefa'], l['tarefa'], p['tarefa']])

    def test_tarefa_aguardando_na_cabeca_nao_bloqueia_proxima(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(3)):
            primeira = lancar.lancar(self.brief, 'gpt-6-luna', self.dir)
            proxima = lancar.lancar(self.brief, 'gpt-6-luna', self.dir)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='aguardando' WHERE id=?", (primeira['tarefa'],))
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(2)):
            iniciado = lancar._despachar(proxima['tarefa'])
        self.assertEqual(iniciado['tarefa'], proxima['tarefa'])

    def test_bloquear_tarefa_remove_da_fila(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(3)):
            r = lancar.lancar(self.brief, 'gpt-6-luna', self.dir)
        db.tarefa_bloqueada(r['tarefa'], 'bloqueada')
        self.assertEqual(lancar.vagas()['fila'], [])

    def test_dois_esperadores_nao_pegam_mesma_vaga(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(3)):
            a = lancar.lancar(self.brief, 'gpt-6-luna', self.dir)
            b = lancar.lancar(self.brief, 'gpt-6-luna', self.dir)
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(2)):
            threads = [threading.Thread(target=lambda tid=tid: lancar.esperar_vaga(tid, dormir=lambda _: None)) for tid in (a['tarefa'], b['tarefa'])]
            # The second waiter may keep polling; stop it after the first launch.
            threads[0].start(); threads[0].join(2)
            self.assertEqual(db.tarefa(a['tarefa'])['estado'], 'pega')
            with lancar._lock():
                self.assertIsNone(lancar._despachar(b['tarefa']))
            self.assertEqual(db.tarefa(b['tarefa'])['estado'], 'nova')

    def test_codex_externo_ocupa_vaga(self):
        os.environ['ORQUESTRA_PS'] = '123 00:10 /home/x/.local/bin/codex exec -m gpt-6-sol -C /tmp prompt externo\n'
        # carga e memória congeladas: as duas leituras têm de bater
        with mock.patch('orquestra.lancar._carga', return_value=lancar._carga()):
            v = lancar.vagas()
            self.assertEqual(servidor.api_get('/api/vagas', {}), v)
        self.assertEqual((v['rodando'][0]['pid'], v['rodando'][0]['chat']), (123, 'fora do orq'))

    def test_codex_ocupa_vagas_sem_projetos(self):
        os.environ['ORQUESTRA_PROJETOS'] = os.path.join(self.tmp, 'ausente.json')
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(2)):
            v = lancar.vagas()
        self.assertEqual(len(v['rodando']), 2)
        self.assertEqual(v['fora_do_codex'], [])

    def test_cancelar_fila_tira_espera_e_sinaliza_so_esperador(self):
        with mock.patch('orquestra.lancar.coletores.codex_processos', return_value=self.processos(3)):
            r = lancar.lancar(self.brief, 'gpt-6-luna', self.dir)
        with mock.patch('orquestra.lancar.subprocess.run') as ps, mock.patch('orquestra.lancar.os.kill') as kill:
            ps.return_value.stdout = 'python -m orquestra.cli _esperar-vaga %d' % r['tarefa']
            lancar.cancelar_fila(r['tarefa'])
            kill.assert_called_once_with(90001, 15)
        self.assertEqual(lancar.vagas()['fila'], [])
        self.assertEqual(db.tarefa(r['tarefa'])['etapa'], 'fila cancelada')
