import json
import time
from unittest import mock

from orquestra import db, despacho
from tests.base import Base


class TestDespacho(Base):
    def tarefa(self, executor='Codex', brief='Faça', tipo='codigo'):
        return db.tarefa_nova('Teste', executor=executor, brief=brief, tipo=tipo)

    def preparar(self, tid, urgente=False):
        with db.conectar() as con:
            con.execute('UPDATE tarefas SET despacho=? WHERE id=?', (json.dumps(dict(pasta=self.tmp, peso='leve', modelo='gpt-6-luna', projeto='', pr=None,
                pr_novo=False, branch=None, resultado=None, urgente=urgente)), tid))

    def test_fila_honesta(self):
        a = self.tarefa(); self.preparar(a)
        self.tarefa(tipo='decisao'); self.tarefa(brief=''); self.tarefa(executor='claude-sonnet')
        e = self.tarefa(); self.preparar(e)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET espera='dono' WHERE id=?", (e,))
        self.assertEqual(despacho.contagem(), dict(fila=1, esperando=0, prontas=1, quadro=3))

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
