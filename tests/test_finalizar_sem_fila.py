import os
import time
from unittest import mock

from orquestra import db, lancar
from tests.base import Base


class TestFinalizarSemFila(Base):
    """Brief 72: finalizar não depende da linha de fila_codex (reserva de vaga)."""

    def setUp(self):
        super().setUp()
        self.codex = self.escreve('bin/codex', '#!/bin/sh\n')
        os.chmod(self.codex, 0o755)
        os.environ['ORQUESTRA_CODEX_BIN'] = self.codex
        self.brief = self.escreve('brief.md', '# Tarefa\nFazer.\n')
        self.res = os.path.join(self.tmp, 'RES.md')

    def tearDown(self):
        os.environ.pop('ORQUESTRA_CODEX_BIN', None)
        super().tearDown()

    def lanca(self, resultado=True, avisar='chat', pr_novo=False):
        destino = (resultado if isinstance(resultado, str) else self.res) if resultado else None
        kw = dict(resultado=destino, avisar=avisar)
        if pr_novo:
            kw.update(pr_novo=True, branch='fix/x', projeto='meu-app')
        with mock.patch.object(lancar, '_pasta_trabalho', return_value=(self.tmp, 'fix/x')), \
             mock.patch.object(lancar, '_despachar', side_effect=lambda tid: {'tarefa': tid}):
            tid = lancar.lancar(self.brief, 'gpt-6-luna', self.tmp, **kw)['tarefa']
        db.tarefa_pegar(tid, 'codex-O%d' % tid, forcar=True)
        db.tarefa_vincular(tid, pid=99999999, log='')
        return tid

    def test_resultado_sem_extensao_recebe_md(self):
        caminho = os.path.join(self.tmp, 'entrega')
        with mock.patch.object(lancar, '_despachar', return_value={'tarefa': 0}):
            lancar.lancar(self.brief, 'gpt-6-luna', self.tmp, resultado=caminho)
        self.assertIn('Grave o resultado em: %s.md' % caminho, db.tarefas()[-1]['brief'])

    def test_pasta_existente_recebe_resultado_md(self):
        pasta = os.path.join(self.tmp, 'saida')
        os.makedirs(pasta)
        with mock.patch.object(lancar, '_despachar', return_value={'tarefa': 0}):
            lancar.lancar(self.brief, 'gpt-6-luna', self.tmp, resultado=pasta)
        self.assertIn('Grave o resultado em: %s' % os.path.join(pasta, 'RESULTADO.md'), db.tarefas()[-1]['brief'])

    def _finaliza_com_arquivo_encontrado(self, destino, encontrado, texto='Encontrado\n'):
        tid = self.lanca(resultado=destino, avisar='')
        self.escreve(os.path.relpath(encontrado, self.tmp), texto)
        lancar.finalizar(tid, 0)
        return db.tarefa(tid)

    def test_busca_resultado_dentro_de_pasta_sem_md(self):
        destino = os.path.join(self.tmp, 'brief-ci-timeout-aj1.md')
        pasta = os.path.join(self.tmp, 'brief-ci-timeout-aj1')
        tarefa = self._finaliza_com_arquivo_encontrado(destino, os.path.join(pasta, 'RESULTADO.md'))
        self.assertIn('Encontrado', tarefa['resultado'])
        self.assertEqual(tarefa['etapa'], 'resultado achado em %s' % os.path.join(pasta, 'RESULTADO.md'))

    def _vizinho(self, texto_log):
        destino = os.path.join(self.tmp, 'brief-RESULTADO.md')
        tid = self.lanca(resultado=destino, avisar='')
        db.tarefa_vincular(tid, log=self.escreve('logs/O%d.log' % tid, texto_log))
        self.escreve('brief-ci-timeout-por-arquivo-RESULTADO.md', 'Encontrado\n')
        lancar.finalizar(tid, 0)
        return db.tarefa(tid)

    def test_busca_resultado_nomeado_em_pasta_vizinha(self):
        tarefa = self._vizinho('tokens used\nRegistrei em [brief-ci-timeout-por-arquivo-RESULTADO.md](x)\n')
        self.assertIn('Encontrado', tarefa['resultado'])

    def test_vizinho_nao_citado_no_log_e_de_outro_codex(self):
        tarefa = self._vizinho('tokens used\nResposta final sem citar arquivo\n')
        self.assertNotIn('Encontrado', tarefa['resultado'] or '')
        self.assertIn('RESULTADO DO LOG', tarefa['resultado'])

    def test_log_rc_zero_gera_resultado_e_finaliza(self):
        tid = self.lanca(avisar='')
        log = self.escreve('logs/O%d.log' % tid, 'tokens used\nResposta final completa\n')
        db.tarefa_vincular(tid, log=log)
        lancar.finalizar(tid, 0)
        with open(self.res, encoding='utf-8') as f:
            texto = f.read()
        self.assertTrue(texto.startswith('RESULTADO DO LOG (arquivo não gravado pelo Codex)\n'))
        self.assertIn('Resposta final completa', texto)
        self.assertIn(db.tarefa(tid)['estado'], ('feita', 'aguardando'))

    def test_log_rc_zero_sem_prova_pr_bloqueia_por_prova(self):
        tid = self.lanca(avisar='', pr_novo=True)
        log = self.escreve('logs/O%d.log' % tid, 'tokens used\nResposta final\n')
        db.tarefa_vincular(tid, log=log)
        lancar.finalizar(tid, 0)
        self.assertEqual(db.tarefa(tid)['estado'], 'bloqueada')
        self.assertIn('sem saída verde', db.tarefa(tid)['resultado'])

    def test_rc_um_sem_resultado_mantem_mensagem_atual(self):
        tid = self.lanca(avisar='')
        self.assertEqual(lancar.finalizar(tid, 1), 'sem resultado (rc 1)')
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM mensagens WHERE texto LIKE ?", ("tarefa #%d terminou%%" % tid,)).fetchone()[0], 1)
        lancar.finalizar(tid, 1)
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM mensagens WHERE texto LIKE ?", ("tarefa #%d terminou%%" % tid,)).fetchone()[0], 1)

    def test_rc_um_pr_bloqueia_sem_entrar_na_vaga_ocupada(self):
        tid = self.lanca(pr_novo=True)
        db.tarefa_feita(tid, 'resumo do codex', 'codex-O%d' % tid)
        texto = 'Pronto\n'
        self.escreve_res(texto)
        projeto = {'prova_pr': {'rodar': ['node', 'prova.js']}}
        dados = os.path.dirname(self.env['ORQUESTRA_DB'])
        with mock.patch.object(lancar, '_provas_simultaneas', return_value=1), lancar._vaga_prova(dados, mock.Mock()):
            with mock.patch.object(lancar.config, 'projeto', return_value=projeto), \
                 mock.patch.object(lancar, '_vaga_prova', side_effect=AssertionError('tentou ocupar a vaga')) as vaga, \
                 mock.patch.object(lancar, '_rodar_prova') as prova, \
                 mock.patch.object(lancar.commit, 'git', return_value=mock.Mock(stdout=' M ajuste.py\n')):
                lancar.finalizar(tid, 1)
            vaga.assert_not_called()
            prova.assert_not_called()
        tarefa = db.tarefa(tid)
        self.assertEqual(tarefa['estado'], 'bloqueada')
        self.assertIn('Codex terminou com rc 1; prova oficial não rodou', tarefa['resultado'])
        with open(self.res, encoding='utf-8') as f:
            self.assertEqual(f.read(), texto)
        self.assertTrue(any('terminou (bloqueada)' in m['texto'] for m in db.msgs()))
        self.assertTrue(any(e['tipo'] == 'sem-commit' for e in db.eventos()))

    def test_rc_um_pr_sem_resultado_informa_prova_nao_rodada(self):
        tid = self.lanca(pr_novo=True)
        with mock.patch.object(lancar.config, 'projeto', return_value={'prova_pr': {'rodar': ['true']}}):
            lancar.finalizar(tid, 1)
        self.assertEqual(db.tarefa(tid)['estado'], 'bloqueada')
        self.assertIn('Codex terminou com rc 1; prova oficial não rodou', db.tarefa(tid)['resultado'])

    def test_rc_um_pr_preserva_bloqueio_externo(self):
        tid = self.lanca(pr_novo=True)
        self.escreve_res('BLOQUEADO: [dono] falta decisão\n')
        with mock.patch.object(lancar.config, 'projeto', return_value={'prova_pr': {'rodar': ['true']}}):
            lancar.finalizar(tid, 1)
        self.assertEqual(db.tarefa(tid)['estado'], 'bloqueada')
        self.assertIn('[dono] falta decisão', db.tarefa(tid)['resultado'])

    def test_resultado_antigo_e_ignorado(self):
        tid = self.lanca(avisar='')
        self.escreve_res('Velho\n')
        os.utime(self.res, (time.time() - 60, time.time() - 60))
        self.assertEqual(lancar.finalizar(tid, 1), 'sem resultado (rc 1)')

    def escreve_res(self, texto):
        with open(self.res, 'w') as f:
            f.write(texto)

    def apaga_fila(self):
        with db.conectar() as con:
            con.execute('DELETE FROM fila_codex')

    def test_1_linha_da_fila_apagada_finalizar_acha_dados_e_avisa(self):
        tid = self.lanca()
        with db.conectar() as con:
            con.execute("UPDATE fila_codex SET estado='iniciando', criado=?", (time.time() - 6,))
        self.apaga_fila()      # o despacho seguinte apagou a reserva velha
        self.escreve_res('Pronto\nok\n')
        with mock.patch.object(db, 'msg') as msg:
            lancar.finalizar(tid, 0)
        self.assertIn(db.tarefa(tid)['estado'], ('feita', 'aguardando'))
        self.assertIn('Pronto', db.tarefa(tid)['resultado'])
        msg.assert_called_once()
        self.assertEqual(msg.call_args.args[1], 'orquestrador-meu-app')

    def test_2_codex_ja_marcou_aguardando(self):
        tid = self.lanca()
        db.tarefa_feita(tid, 'resumo do codex', 'codex-O%d' % tid)
        estado = db.tarefa(tid)['estado']
        self.apaga_fila()
        self.escreve_res('Pronto\nok\n')
        with mock.patch.object(db, 'msg') as msg:
            lancar.finalizar(tid, 0)
        self.assertEqual(db.tarefa(tid)['estado'], estado)
        self.assertEqual(db.tarefa(tid)['resultado'], 'resumo do codex')
        msg.assert_called_once()

    def test_2_marcada_mas_resultado_bloqueado(self):
        tid = self.lanca()
        db.tarefa_feita(tid, 'x', 'codex-O%d' % tid)
        self.apaga_fila()
        self.escreve_res('BLOQUEADO: faltou acesso\n')
        lancar.finalizar(tid, 0)
        self.assertEqual(db.tarefa(tid)['estado'], 'cancelada')

    def test_2_marcada_mas_pr_sem_prova_verde(self):
        tid = self.lanca(pr_novo=True)
        db.tarefa_feita(tid, 'x', 'codex-O%d' % tid)
        self.apaga_fila()
        self.escreve_res('Pronto\nsem prova\n')
        lancar.finalizar(tid, 0)
        t = db.tarefa(tid)
        self.assertEqual(t['estado'], 'bloqueada')
        self.assertIn('sem saída verde da prova', t['resultado'])

    def test_3_codex_morto_sem_linha_na_fila_vira_bloqueada_apos_600s(self):
        tid = self.lanca()
        self.apaga_fila()
        with mock.patch.object(lancar, '_pid_ativo', return_value=False):
            self.assertEqual(lancar.limpar_esperas(agora=1000, processos=''), 0)
            self.assertEqual(db.tarefa(tid)['estado'], 'pega')
            self.assertEqual(lancar.limpar_esperas(agora=1599, processos=''), 0)
            self.assertEqual(lancar.limpar_esperas(agora=1601, processos=''), 1)
        t = db.tarefa(tid)
        self.assertEqual(t['estado'], 'bloqueada')
        self.assertIn('sem resultado', t['resultado'])

    def _orfao_sem_pasta(self):
        tid = self.lanca()
        pasta = os.path.join(self.tmp, 'worktree-ausente')
        with db.conectar() as con:
            con.execute("UPDATE lancamentos SET pasta=?, pid_morto_desde=1 WHERE tarefa_id=?", (pasta, tid))
        return tid, pasta

    def test_orfao_sem_pasta_para_na_terceira_falha(self):
        tid, pasta = self._orfao_sem_pasta()
        self.apaga_fila()
        with mock.patch.object(lancar, '_pid_ativo', return_value=False) as pid_ativo:
            for agora in (602, 632):
                self.assertEqual(lancar._finalizar_orfaos(agora), 0)
                self.assertEqual(db.tarefa(tid)['estado'], 'pega')
                self.assertFalse(any(e['tipo'] == 'alerta' for e in db.eventos()))
            self.assertEqual(lancar._finalizar_orfaos(662), 1)
            self.assertEqual(lancar._finalizar_orfaos(692), 0)
            self.assertEqual(pid_ativo.call_count, 3)
        self.assertEqual(db.tarefa(tid)['estado'], 'bloqueada')
        self.assertIn(pasta, db.tarefa(tid)['resultado'])
        alertas = [e['texto'] for e in db.eventos() if e['tipo'] == 'alerta']
        self.assertEqual(len(alertas), 1)
        self.assertIn(pasta, alertas[0])
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT finalizado_em FROM lancamentos WHERE tarefa_id=?", (tid,)).fetchone()[0], 662)

    def test_falhas_do_orfao_persistem_em_nova_conexao(self):
        tid, _ = self._orfao_sem_pasta()
        self.apaga_fila()
        with mock.patch.object(lancar, '_pid_ativo', return_value=False):
            lancar._finalizar_orfaos(602)
            with db.conectar() as con:
                self.assertEqual(con.execute("SELECT falhas_orfao FROM lancamentos WHERE tarefa_id=?", (tid,)).fetchone()[0], 1)
            lancar._finalizar_orfaos(632)
            with db.conectar() as con:
                self.assertEqual(con.execute("SELECT falhas_orfao FROM lancamentos WHERE tarefa_id=?", (tid,)).fetchone()[0], 2)

    def test_falha_do_primeiro_orfao_nao_impede_o_segundo(self):
        primeiro, _ = self._orfao_sem_pasta()
        segundo = self.lanca()
        self.apaga_fila()
        with db.conectar() as con:
            con.execute("UPDATE lancamentos SET pid_morto_desde=1 WHERE tarefa_id=?", (segundo,))
        with mock.patch.object(lancar, '_pid_ativo', return_value=False):
            self.assertEqual(lancar._finalizar_orfaos(602), 1)
        self.assertEqual(db.tarefa(primeiro)['estado'], 'pega')
        self.assertEqual(db.tarefa(segundo)['estado'], 'bloqueada')
        self.assertIn('sem resultado (rc 1)', db.tarefa(segundo)['resultado'])

    def test_4_finalizar_duas_vezes_um_aviso(self):
        tid = self.lanca()
        db.tarefa_feita(tid, 'x', 'codex-O%d' % tid)
        self.escreve_res('Pronto\nok\n')
        with mock.patch.object(db, 'msg') as msg:
            lancar.finalizar(tid, 0)
            estado = db.tarefa(tid)['estado']
            lancar.finalizar(tid, 0)
        self.assertEqual(msg.call_count, 1)
        self.assertEqual(db.tarefa(tid)['estado'], estado)

    def test_linha_antiga_so_na_fila_ainda_funciona(self):
        tid = db.tarefa_nova('Antiga', brief='')
        db.tarefa_pegar(tid, 'x', forcar=True)
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar) VALUES (?,?,?,?,?,?,?)",
                        (tid, 'leve', 0, self.tmp, time.time() - 5, self.res, 'chat'))
        self.escreve_res('Pronto\n')
        with mock.patch.object(db, 'msg') as msg:
            lancar.finalizar(tid, 0)
        msg.assert_called_once()
