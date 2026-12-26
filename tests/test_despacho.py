import io
import json
import subprocess
import time
from unittest import mock

from orquestra import cli, db, despacho, lancar
from tests.base import Base


class TestDespacho(Base):
    def tarefa(self, executor='Codex', brief='Faça', tipo='codigo'):
        return db.tarefa_nova('Teste', executor=executor, brief=brief, tipo=tipo)

    def preparar(self, tid, urgente=False):
        with db.conectar() as con:
            con.execute('UPDATE tarefas SET despacho=? WHERE id=?', (json.dumps(dict(pasta=self.tmp, peso='leve', modelo='gpt-6-luna', projeto='', pr=None,
                pr_novo=False, branch=None, resultado=None, urgente=urgente)), tid))

    def test_pronta_usa_sol_atual_com_ou_sem_alias(self):
        subprocess.run(["git", "init", "-q", self.tmp], check=True)
        for args in ([], ["--modelo", "gpt-6-sol"]):
            with self.subTest(args=args):
                tid = self.tarefa()
                err = io.StringIO()
                with mock.patch("sys.stderr", err):
                    rc = cli.main(["tarefa", "pronta", str(tid), "--dir", self.tmp, "--peso", "pesado", *args],
                                  io.StringIO())
                self.assertEqual(rc, 0)
                self.assertEqual(json.loads(db.tarefa(tid)["despacho"])["modelo"], "gpt-6.2-sol")
                self.assertEqual(err.getvalue(), "gpt-6-sol é legado; usando gpt-6.2-sol\n" if args else "")

    def test_fila_antiga_despacha_sol_atual(self):
        tid = self.tarefa(executor="Codex gpt-6-sol")
        db.tarefa_vincular(tid, modelo="gpt-6-sol")
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,pasta,criado,sandbox) VALUES (?,?,?,?,?)",
                        (tid, "pesado", self.tmp, time.time(), "read-only"))
        with mock.patch.object(lancar.subprocess, "Popen") as popen:
            popen.return_value.pid = 12345
            resposta = lancar._despachar(tid)
        argv = popen.call_args.args[0]
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.2-sol")
        self.assertEqual(resposta["modelo"], "gpt-6.2-sol")
        self.assertEqual(db.tarefa(tid)["modelo"], "gpt-6.2-sol")
        self.assertEqual(db.tarefa(tid)["executor"], "Codex gpt-6.2-sol")

    def test_cabeca_sem_esperador_recriada_e_lancada(self):
        tid = self.tarefa()
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,pasta,criado) VALUES (?,?,?,?)",
                        (tid, 'leve', self.tmp, time.time() - 120))
        with mock.patch('orquestra.lancar.subprocess.Popen') as popen:
            popen.return_value.pid = 12345
            despacho._ultimo = 0
            despacho.vigiar()
        with db.conectar() as con:
            self.assertEqual(con.execute('SELECT esperador_pid FROM fila_codex WHERE tarefa_id=?', (tid,)).fetchone()[0], 12345)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM eventos WHERE tipo='fila-esperador-recriado'").fetchone()[0], 1)
        with mock.patch.object(lancar, '_despachar', return_value={'tarefa': tid}) as launch:
            lancar.esperar_vaga(tid)
            launch.assert_called_once_with(tid)

    def test_cabeca_com_esperador_vivo_nao_recriada(self):
        tid = self.tarefa()
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,pasta,criado,esperador_pid) VALUES (?,?,?,?,?)",
                        (tid, 'leve', self.tmp, time.time() - 120, 12345))
        vivo = mock.Mock(returncode=0, stdout='S python -m orquestra.cli _esperar-vaga %d' % tid, stderr='')
        with mock.patch('orquestra.lancar.subprocess.run', return_value=vivo), mock.patch('orquestra.lancar.subprocess.Popen') as popen:
            lancar.recriar_esperadores()
            popen.assert_not_called()

    def test_esperador_zumbi_recriado(self):
        tid = self.tarefa()
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,pasta,criado,esperador_pid) VALUES (?,?,?,?,?)",
                        (tid, 'leve', self.tmp, time.time() - 120, 12345))
        zumbi = mock.Mock(returncode=0, stdout='Z python -m orquestra.cli _esperar-vaga %d' % tid, stderr='')
        with mock.patch('orquestra.lancar.subprocess.run', return_value=zumbi), mock.patch('orquestra.lancar.subprocess.Popen') as popen:
            popen.return_value.pid = 54321
            lancar.recriar_esperadores()
            popen.assert_called_once()
        with db.conectar() as con:
            self.assertEqual(con.execute('SELECT esperador_pid FROM fila_codex WHERE tarefa_id=?', (tid,)).fetchone()[0], 54321)

    def test_fila_honesta(self):
        a = self.tarefa(); self.preparar(a)
        self.tarefa(tipo='decisao'); self.tarefa(brief=''); self.tarefa(executor='claude-sonnet')
        e = self.tarefa(); self.preparar(e)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET espera='dono' WHERE id=?", (e,))
        self.assertEqual(despacho.contagem(), dict(fila=1, esperando=0, prontas=1, quadro=1, sem_brief=1))

    def test_lanca_um_e_respeita_decisao_e_espera(self):
        a = self.tarefa(); b = self.tarefa(); self.preparar(a); self.preparar(b)
        despacho._ultimo = 0
        with mock.patch('orquestra.despacho.coletores.codex_processos', return_value=[]), mock.patch('orquestra.despacho.processos.pesados_fora', return_value=[]), \
             mock.patch('orquestra.despacho.executor.decidir', return_value=({'decisao':'codex', 'motivo':''}, '')), \
             mock.patch('orquestra.despacho.lancar.lancar', return_value={'tarefa': 99}) as launch:
            self.assertEqual(despacho.vigiar()['tarefa'], 99)
            self.assertEqual(launch.call_args.kwargs['substitui'], a)
            self.assertIsNone(despacho.vigiar())
        despacho._ultimo = 0
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,pasta,criado) VALUES (?,?,?,?)", (a, 'leve', self.tmp, time.time()))
        with mock.patch('orquestra.despacho.lancar.lancar') as launch:
            self.assertIsNone(despacho.vigiar())
            launch.assert_not_called()

    def test_aviso_seis_horas(self):
        a = self.tarefa()
        with mock.patch('orquestra.despacho.coletores.codex_processos', return_value=[]), mock.patch('orquestra.despacho.processos.pesados_fora', return_value=[]):
            despacho._ultimo = 0; despacho.vigiar()
            despacho._ultimo = 0; despacho.vigiar()
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM mensagens WHERE texto LIKE 'vaga de Codex livre; #% sem despacho%' ").fetchone()[0], 1)

    def test_decisao_claude_so_urgente(self):
        a = self.tarefa(); self.preparar(a)
        despacho._ultimo = 0
        with mock.patch('orquestra.despacho.coletores.codex_processos', return_value=[]), mock.patch('orquestra.despacho.processos.pesados_fora', return_value=[]), \
             mock.patch('orquestra.despacho.executor.decidir', return_value=({'decisao':'claude', 'motivo':''}, '')), \
             mock.patch('orquestra.despacho.lancar.lancar') as launch:
            self.assertIsNone(despacho.vigiar())
            launch.assert_not_called()
        self.preparar(a, urgente=True)
        despacho._ultimo = 0
        with mock.patch('orquestra.despacho.coletores.codex_processos', return_value=[]), mock.patch('orquestra.despacho.processos.pesados_fora', return_value=[]), \
             mock.patch('orquestra.despacho.executor.decidir', return_value=({'decisao':'claude', 'motivo':''}, '')), \
             mock.patch('orquestra.despacho.lancar.lancar', return_value={'tarefa': 99}) as launch:
            despacho.vigiar()
            launch.assert_called_once()

    def test_falha_ao_lancar_tira_despacho(self):
        a = self.tarefa(); self.preparar(a)
        despacho._ultimo = 0
        with mock.patch('orquestra.despacho.coletores.codex_processos', return_value=[]), mock.patch('orquestra.despacho.processos.pesados_fora', return_value=[]), \
             mock.patch('orquestra.despacho.executor.decidir', return_value=({'decisao':'codex', 'motivo':''}, '')), \
             mock.patch('orquestra.despacho.lancar.lancar', side_effect=ValueError('pasta sumiu')):
            self.assertIsNone(despacho.vigiar())
        self.assertEqual(db.tarefa(a)['despacho'], '')
        with db.conectar() as con:
            self.assertIn('falhou (pasta sumiu); despacho removido', con.execute('SELECT texto FROM mensagens').fetchone()[0])

    def _verificar_recusa_de_cota(self, ativos, cota, cota_seguinte, mensagem):
        a = self.tarefa()
        b = self.tarefa()
        self.preparar(a)
        self.preparar(b)
        dados = json.loads(db.tarefa(a)['despacho'])
        dados.update(pr_novo=True, branch='executor/teste-cota')
        with db.conectar() as con:
            con.execute('UPDATE tarefas SET despacho=? WHERE id=?', (json.dumps(dados), a))
        originais = [db.tarefa(tid)['despacho'] for tid in (a, b)]
        codex = self.escreve('codex-teste', '')
        cotas = [cota, cota_seguinte, dict(usado_pct=55, restante=45)]
        with mock.patch.object(despacho, '_ultimo', 0), \
             mock.patch.object(despacho.processos, 'pesados_fora', return_value=[]), \
             mock.patch.object(despacho.executor, 'decidir', return_value=({'decisao': 'codex', 'motivo': ''}, '')), \
             mock.patch.object(lancar.coletores, 'codex_processos', return_value=[None] * ativos), \
             mock.patch.object(lancar, 'codex_bin', return_value=codex), \
             mock.patch.object(lancar, '_limites_executor', return_value=dict(despacho.executor.PADRAO, luna_para_sol=False, ritmo_folga=0)), \
             mock.patch.object(lancar, '_cota_codex', side_effect=cotas), \
             mock.patch.object(lancar, '_pasta_trabalho', return_value=(self.tmp, dados['branch'])) as pasta, \
             mock.patch.object(lancar, '_despachar', side_effect=lambda tid: {'tarefa': tid}) as iniciar:
            self.assertIsNone(despacho.vigiar(agora=60))
            self.assertIsNone(despacho.vigiar(agora=120))
            self.assertEqual([db.tarefa(tid)['despacho'] for tid in (a, b)], originais)
            pasta.assert_not_called()
            iniciar.assert_not_called()
            with db.conectar() as con:
                self.assertEqual([tuple(t) for t in con.execute('SELECT id, estado FROM tarefas ORDER BY id')],
                                 [(a, 'nova'), (b, 'nova')])
                for tabela in ('mensagens', 'fila_codex', 'lancamentos'):
                    self.assertEqual(con.execute('SELECT COUNT(*) FROM ' + tabela).fetchone()[0], 0)
                eventos = con.execute("SELECT texto FROM eventos WHERE tipo='despacho'").fetchall()
                self.assertEqual(len(eventos), 1)
                self.assertTrue(eventos[0]['texto'].startswith('#%d aguardando cota ' % a))
                self.assertIn(mensagem, eventos[0]['texto'])
            novo = despacho.vigiar(agora=180)['tarefa']
            pasta.assert_called_once()
            iniciar.assert_called_once_with(novo)
            self.assertEqual(db.tarefa(a)['substituida_por'], novo)
            self.assertEqual(db.tarefa(b)['despacho'], originais[1])

    def test_cota_baixa_mantem_pronta_ate_recuperar(self):
        self._verificar_recusa_de_cota(1, dict(usado_pct=76, restante=24), dict(usado_pct=75, restante=25),
                                     'já há 1 Codex ativo(s) e a cota está em 24%')

    def test_teto_de_cota_mantem_pronta_ate_recuperar(self):
        self._verificar_recusa_de_cota(0, dict(usado_pct=98, restante=2), dict(usado_pct=97, restante=3),
                                     'Codex 98% usado agora (teto 95)')

    def test_cota_bloqueada_mantem_pronta_ate_recuperar(self):
        self._verificar_recusa_de_cota(0, dict(usado_pct=50, restante=50, bloqueado=True),
                                     dict(usado_pct=51, restante=49, bloqueado=True), 'uso bloqueado pela conta')


class TestAjustes116b(Base):
    def test_reconserto_criado_depois_do_merge_nao_fecha(self):
        from orquestra import esquecidos
        tid = db.tarefa_nova('caça-bugs: reconserto do PR #843', executor='codex', brief='antes era PR #843')
        velho = {"number": 843, "mergedAt": "2026-12-01T00:00:00Z"}
        self.assertEqual(esquecidos.tarefas_de_pr_mesclado([velho]), [])
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET criado=? WHERE id=?", (time.time() - 400 * 86400, tid))
        self.assertEqual([t["id"] for t, _ in esquecidos.tarefas_de_pr_mesclado([velho])], [tid])

    def test_na_fila_do_codex_nao_fecha(self):
        from orquestra import esquecidos
        tid = db.tarefa_nova('conserto do PR #843', executor='codex', brief='x')
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET criado=0 WHERE id=?", (tid,))
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,pasta,criado) VALUES (?,?,?,?)", (tid, 'leve', self.tmp, time.time()))
        self.assertEqual(esquecidos.tarefas_de_pr_mesclado([{"number": 843, "mergedAt": "2026-12-01T00:00:00Z"}]), [])

    def test_pronta_troca_brief_e_substituida_fora_do_quadro(self):
        import subprocess
        subprocess.run(["git", "init", "-q", self.tmp])
        a = db.tarefa_nova('Velha', executor='codex', brief='antigo')
        despacho.preparar(a, self.tmp, 'leve', brief='novo')
        self.assertEqual(db.tarefa(a)['brief'], 'novo')
        b = db.tarefa_nova('Outra', executor='codex', brief='x')
        c = db.tarefa_nova('Nova', executor='codex', brief='y')
        db.tarefa_substituir(b, c)
        self.assertEqual(despacho.contagem()['quadro'], 1)
        self.assertIn('segue #%d' % c, db.tarefa(b)['etapa'])
        self.assertEqual(db.tarefa(b)['estado'], 'cancelada')
