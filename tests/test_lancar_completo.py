import io
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from pathlib import Path
from threading import Event
from unittest import mock

from orquestra import aovivo, app_codex, cli, commit, custo, db, esperar, lancar
from tests.base import Base


class TestLancarCompleto(Base):
    def test_open_falha_registra_evento_e_lanca(self):
        with mock.patch.object(app_codex, 'garantir_aberto', return_value='open falhou'):
            self.orq()
        self.assertIsNotNone(db.tarefas()[0]['pid'])
        self.assertTrue(any(e['tipo'] == 'app-chatgpt' and 'open falhou' in e['texto']
                            for e in db.eventos()))

    def test_config_desligada_nao_aciona_app(self):
        original = custo.carregar_config
        def config(nome, padrao):
            return {'abrir_app_chatgpt': False} if nome == 'vagas.json' else original(nome, padrao)
        with mock.patch.object(custo, 'carregar_config', side_effect=config), \
             mock.patch.object(app_codex, 'garantir_aberto') as abrir:
            self.orq()
        abrir.assert_not_called()

    def setUp(self):
        super().setUp()
        # 15/12: o codex falso grava em ORQ_COMMIT_MSG; herdado do Codex real, sobrescrevia a mensagem dele
        self._commit_msg_antigo = os.environ.pop('ORQ_COMMIT_MSG', None)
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
            'if os.environ.get("FAKE_PROMPT_PATH") and "exec" in sys.argv and sys.argv[-1].startswith("# O"):\n'
            '    with open(os.environ["FAKE_PROMPT_PATH"], "w") as f: f.write(sys.argv[-1])\n'
            'if os.environ.get("FAKE_TOUCH_DATA"):\n'
            '    dados = os.path.dirname(os.environ["ORQUESTRA_DB"])\n'
            '    os.makedirs(os.path.join(dados, "alertas"), exist_ok=True)\n'
            '    for nome in ("alertas/novo.json", os.path.basename(os.environ["ORQUESTRA_DB"]) + ".vagas.lock", "status.json"):\n'
            '        with open(os.path.join(dados, nome), "w") as f: f.write("{}")\n'
            'if os.environ.get("FAKE_WRITE_EXTERNAL"):\n'
            '    for i in range(5):\n'
            '        with open(os.environ["FAKE_WRITE_EXTERNAL"], "w") as f: f.write("writer tick %d\\n" % i)\n'
            '        time.sleep(0.2)\n'
            'change = os.environ.get("FAKE_CHANGE")\n'
            'if change:\n'
            '    with open(change, "w") as f: f.write(os.environ.get("FAKE_CONTENT", "hello\\n"))\n'
            '    if os.environ.get("ORQ_COMMIT_MSG"):\n'
            '        with open(os.environ["ORQ_COMMIT_MSG"], "w") as f: f.write("Título do teste\\n\\nCorpo do teste\\n")\n'
            'path = os.environ.get("FAKE_RESULT")\n'
            'if os.environ.get("FAKE_USE_PROMPT"):\n'
            '    for linha in sys.argv[-1].splitlines():\n'
            '        if linha.startswith("Grave o resultado em: "): path = linha.split(": ", 1)[1]\n'
            'if path:\n'
            '    with open(path, "w") as f: f.write(os.environ.get("FAKE_TEXT", "Pronto\\nTeste OK\\nPendente nada\\nExtra\\n"))\n')
        os.chmod(self.codex, 0o755)
        os.environ['ORQUESTRA_CODEX_BIN'] = self.codex
        self.gh = self.escreve('bin/gh', '#!/bin/sh\nprintf \'{"headRefName":"fix/existente"}\'\n')
        os.chmod(self.gh, 0o755)
        self.old_path = os.environ.get('PATH', '')
        os.environ['PATH'] = os.path.join(self.tmp, 'bin') + os.pathsep + self.old_path

    def tearDown(self):
        if self._commit_msg_antigo is not None:
            os.environ['ORQ_COMMIT_MSG'] = self._commit_msg_antigo
        for k in ('ORQUESTRA_CODEX_BIN', 'FAKE_RESULT', 'FAKE_TEXT', 'FAKE_DELAY', 'FAKE_CHANGE', 'FAKE_CONTENT', 'FAKE_USE_PROMPT', 'FAKE_TOUCH_DATA', 'FAKE_WRITE_EXTERNAL', 'FAKE_PROMPT_PATH'):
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

    def test_prompt_inclui_progresso_e_limite_de_espera(self):
        caminho = os.path.join(self.tmp, 'prompt.txt')
        os.environ['FAKE_PROMPT_PATH'] = caminho
        self.orq()
        for _ in range(100):
            if os.path.exists(caminho):
                break
            time.sleep(0.05)
        with open(caminho) as f:
            prompt = f.read()
        self.assertIn('Fazer trabalho.', prompt)
        self.assertIn('orq tarefa etapa 1', prompt)
        self.assertIn('orq pulso', prompt)

    def test_pr_reaproveita_worktree_e_titulo(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote}]}))
        self.git('branch', 'fix/existente')
        wt = os.path.join(self.tmp, 'ja-existe')
        self.git('worktree', 'add', wt, 'fix/existente')
        self.orq('--projeto', 'meu-app', '--pr', '42')
        t = db.tarefas()[0]
        self.assertEqual(t['titulo'], 'Ajuste do PR #42: Corrigir pedido')
        self.assertIn('Pasta: ' + os.path.realpath(wt), t['brief'])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'wt-fix-existente')))

    def test_pr_cria_worktree_quando_falta(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote}]}))
        self.git('branch', 'fix/existente')
        self.git('push', 'origin', 'fix/existente')
        self.orq('--projeto', 'meu-app', '--pr', '43')
        self.assertEqual(subprocess.run(['git', '-C', os.path.join(self.tmp, 'wt-fix-existente'), 'branch', '--show-current'], capture_output=True, text=True).stdout.strip(), 'fix/existente')

    def _projeto_base_local(self):
        arq = self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'orq', 'base_git': 'main', 'commit_pelo_orquestra': False}]}))
        os.environ['ORQUESTRA_PROJETOS'] = arq
        self.addCleanup(os.environ.pop, 'ORQUESTRA_PROJETOS', None)

    def test_base_git_local_parte_do_main_local_sem_fetch(self):
        self._projeto_base_local()
        self.git('remote', 'set-url', 'origin', os.path.join(self.tmp, 'nao-existe.git'))  # fetch falharia
        self.escreve('repo/local.txt', 'so local\n')
        self.git('add', '.')
        self.git('commit', '-m', 'so local')
        lancar.lancar(self.brief, 'gpt-6-sol', self.repo, pr_novo=True, branch='executor/novo-local', projeto='orq')
        wt = os.path.join(self.tmp, 'wt-executor-novo-local')
        self.assertTrue(os.path.exists(os.path.join(wt, 'local.txt')))

    def test_padrao_continua_origin_main(self):
        self.escreve('repo/local.txt', 'so local\n')
        self.git('add', '.')
        self.git('commit', '-m', 'so local')
        self.orq('--pr-novo', '--branch', 'fix/padrao')
        self.assertTrue(os.path.exists(os.path.join(self.tmp, 'wt-fix-padrao', 'local.txt')))

    def test_base_git_local_pr_usa_ramo_local_sem_origin(self):
        self._projeto_base_local()
        self.git('branch', 'fix/existente')
        with self.assertRaisesRegex(ValueError, 'PR exige projeto com repo configurado'):
            lancar.lancar(self.brief, 'gpt-6-sol', self.repo, pr=44, projeto='orq')
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'wt-fix-existente')))

    def test_leitura_nao_cria_worktree_e_peso_leve(self):
        self.orq('--leitura')
        with db.conectar() as con:
            item = con.execute('SELECT * FROM fila_codex').fetchone()
        self.assertEqual((item['pasta'], item['peso']), (self.repo, 'leve'))
        self.assertEqual(item['sandbox'], 'read-only')
        self.assertEqual(len(self.git('worktree', 'list').splitlines()), 1)

    def test_sandbox_padrao_de_codigo_e_pr_novo(self):
        self.orq()
        self.orq('--pr-novo', '--branch', 'fix/seguro')
        with db.conectar() as con:
            self.assertEqual([r['sandbox'] for r in con.execute('SELECT sandbox FROM lancamentos ORDER BY tarefa_id')],
                             ['workspace-write', 'workspace-write'])

    def test_resultado_padrao_de_codigo_fica_ao_lado_do_brief_externo(self):
        os.environ['FAKE_USE_PROMPT'] = '1'
        os.environ['FAKE_CHANGE'] = os.path.join(self.repo, 'codigo.py')
        self.orq('--esperar')
        destino = os.path.join(self.tmp, 'brief-RESULTADO.md')
        self.assertTrue(os.path.isfile(destino))
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'brief-RESULTADO.md')))
        self.assertEqual(self.git('show', '--pretty=', '--name-only', 'HEAD'), 'codigo.py')

    def test_acesso_total_exige_motivo_e_registra_evento(self):
        out = io.StringIO()
        with mock.patch.object(sys, 'stderr', out):
            rc = cli.main(['lancar', 'codex', '--brief', self.brief, '--dir', self.repo,
                           '--sandbox', 'danger-full-access'], io.StringIO())
        self.assertEqual(rc, 2)
        self.assertIn('--motivo-acesso', out.getvalue())
        self.assertEqual(db.tarefas(), [])
        self.orq('--sandbox', 'danger-full-access', '--motivo-acesso', 'Precisa alterar arquivo externo')
        self.assertIn('Acesso total: Precisa alterar arquivo externo', db.tarefas()[0]['brief'])
        self.assertTrue(any(e['tipo'] == 'acesso-total' and 'Precisa alterar arquivo externo' in e['texto']
                            for e in db.eventos()))

    def test_comando_workspace_write_libera_git_common_resultado_isolado_e_dirs_extra(self):
        extra = os.path.join(self.tmp, 'extra')
        os.makedirs(extra)
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'dirs_escrita': [extra]}]}))
        resultado = os.path.join(self.tmp, 'fora', 'RESULTADO.md')
        popen_real = subprocess.Popen
        comandos = []
        def iniciar(comando, *args, **kwargs):
            if comando[0] != '/bin/sh':
                return popen_real(comando, *args, **kwargs)
            comandos.append(comando)
            return mock.Mock(pid=456)
        with mock.patch.object(lancar.subprocess, 'Popen', side_effect=iniciar):
            self.orq('--pr-novo', '--branch', 'fix/dirs', '--projeto', 'meu-app', '--resultado', resultado)
        comando = comandos[0]
        comum = os.path.realpath(os.path.join(self.repo, '.git'))
        self.assertIn(['--sandbox', 'workspace-write'], [comando[i:i+2] for i in range(len(comando))])
        self.assertIn(['-c', 'sandbox_workspace_write.network_access=true'], [comando[i:i+2] for i in range(len(comando))])
        dirs = [comando[i+1] for i, arg in enumerate(comando[:-1]) if arg == '--add-dir']
        resultado_isolado = os.path.join(os.path.dirname(os.environ['ORQUESTRA_DB']), 'resultados', 'O1')
        self.assertEqual(set(dirs), {comum, resultado_isolado, extra, os.path.dirname(os.environ['ORQUESTRA_DB'])})
        self.assertNotIn(os.path.dirname(resultado), dirs)

    def test_leitura_com_resultado_externo_usa_diretorio_isolado(self):
        resultado = os.path.join(self.tmp, 'leitura', 'RESULTADO.md')
        os.makedirs(os.path.dirname(resultado))
        popen_real = subprocess.Popen
        comandos = []
        def iniciar(comando, *args, **kwargs):
            if comando[0] != '/bin/sh':
                return popen_real(comando, *args, **kwargs)
            comandos.append(comando)
            return mock.Mock(pid=456)
        with mock.patch.object(lancar.subprocess, 'Popen', side_effect=iniciar):
            self.orq('--leitura', '--resultado', resultado)
        comando = comandos[0]
        self.assertIn(['--sandbox', 'workspace-write'], [comando[i:i+2] for i in range(len(comando))])
        pasta_isolada = os.path.join(os.path.dirname(os.environ['ORQUESTRA_DB']), 'resultados', 'O1')
        self.assertIn(['-C', pasta_isolada], [comando[i:i+2] for i in range(len(comando))])
        self.assertNotIn(self.repo, comando)
        self.assertNotIn(os.path.dirname(resultado), [comando[i+1] for i, arg in enumerate(comando[:-1]) if arg == '--add-dir'])
        self.assertIn('Grave o resultado em: ' + os.path.join(pasta_isolada, 'RESULTADO.md'), db.tarefas()[0]['brief'])
        with db.conectar() as con:
            self.assertEqual(con.execute('SELECT sandbox FROM fila_codex').fetchone()['sandbox'], 'read-only')

    def test_regras_brief_do_projeto_entram_no_texto_da_tarefa(self):
        regras = ['Registrar todo teste novo em scripts/release-check.cjs.', 'Rodar o censo.']
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'regras_brief': regras}]}))
        with mock.patch.object(lancar, 'checar_cota'), mock.patch.object(lancar, '_despachar', return_value={'iniciado': True}):
            lancar.lancar(self.brief, 'gpt-6-sol', self.repo, projeto='meu-app')
        texto = db.tarefas()[0]['brief']
        self.assertIn('Regras fixas do projeto meu-app:\n- Registrar todo teste novo em scripts/release-check.cjs.\n- Rodar o censo.\n', texto)

    def test_projeto_sem_regras_brief_preserva_texto_e_inclui_resultado_padrao(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app'}]}))
        with mock.patch.object(lancar, 'checar_cota'), mock.patch.object(lancar, '_despachar', return_value={'iniciado': True}):
            lancar.lancar(self.brief, 'gpt-6-sol', self.repo, projeto='meu-app')
        texto = db.tarefas()[0]['brief']
        self.assertIn('Pasta: %s; branch: atual; PR: nenhum\n' % self.repo, texto)
        self.assertIn('Grave o resultado em: %s\n' % os.path.join(
            os.path.dirname(os.environ['ORQUESTRA_DB']), 'resultados', 'O1', 'RESULTADO.md'), texto)
        self.assertTrue(texto.endswith('# Corrigir pedido\nFazer trabalho.\n'))

    def test_codex_com_82_pct_disponivel_mantem_sol(self):
        db.cota_registrar('codex', 18, time.time() + 136 * 3600, 'teste')
        with mock.patch.object(db, '_ritmo_externo', return_value=16.8):
            saida = self.orq()
        self.assertEqual(db.tarefas()[0]['modelo'], 'gpt-6.2-sol')
        self.assertNotIn('sol trocado por luna', saida)

    def test_codex_previsao_alta_mas_usado_baixo_mantem_sol(self):
        db.cota_registrar('codex', 60, time.time() + 48 * 3600, 'teste')
        with mock.patch.object(db, '_ritmo_externo', return_value=50.0):
            self.orq()
        self.assertEqual(db.tarefas()[0]['modelo'], 'gpt-6.2-sol')

    def test_luna_desligado_mantem_sol_e_peso_leve_com_cota_alta(self):
        db.cota_registrar('codex', 85, time.time() + 48 * 3600, 'teste')
        with mock.patch.object(lancar, '_limites_executor', return_value=dict(lancar._limites_executor(), luna_para_sol=True)), \
             mock.patch.object(lancar, 'checar_cota'), mock.patch.object(lancar, '_despachar', return_value={'iniciado': True}):
            resposta = lancar.lancar(self.brief, 'gpt-6-luna', self.repo)
        self.assertEqual(db.tarefas()[0]['modelo'], 'gpt-6.2-sol')
        with db.conectar() as con:
            self.assertEqual(con.execute('SELECT peso FROM fila_codex').fetchone()['peso'], 'leve')
        self.assertIn('luna desligado', resposta['aviso'])
        self.assertIn('85%', resposta['aviso'])

    def test_sol_com_cota_alta_nao_vira_luna(self):
        db.cota_registrar('codex', 85, time.time() + 48 * 3600, 'teste')
        with mock.patch.object(lancar, 'checar_cota'), mock.patch.object(lancar, '_despachar', return_value={'iniciado': True}):
            resposta = lancar.lancar(self.brief, 'gpt-6.2-sol', self.repo)
        self.assertEqual(db.tarefas()[0]['modelo'], 'gpt-6.2-sol')
        self.assertIn('85%', resposta['aviso'])

    def test_luna_ligado_pela_config_mantem_modelo_antigo(self):
        with mock.patch.object(lancar, '_limites_executor', return_value=dict(lancar._limites_executor(), luna_para_sol=False)), \
             mock.patch.object(lancar, 'checar_cota'), mock.patch.object(lancar, '_despachar', return_value={'iniciado': True}):
            lancar.lancar(self.brief, 'gpt-6-luna', self.repo)
        self.assertEqual(db.tarefas()[0]['modelo'], 'gpt-6-luna')

    def test_codex_bloqueado_recusa_lancamento(self):
        db.cota_registrar('codex', 14, time.time() + 48 * 3600, 'codex:ao-vivo:bloqueado')
        with self.assertRaises(ValueError):
            lancar.checar_cota()

    def test_resultados_e_aviso(self):
        for texto, estado, primeira in [('BLOQUEADO: sem acesso\n', 'bloqueada', 'BLOQUEADO: sem acesso'),
                                        (None, 'aguardando', 'RESULTADO DO LOG (arquivo não gravado pelo Codex)'),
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
            self.assertTrue(any(primeira in m['texto'] for m in db.msgs()), (primeira, db.msgs()))
            if estado == 'aguardando' and texto is not None:
                self.assertEqual(t['resultado'], 'Pronto\nTeste OK\nPendente nada')

    def _finalizar_log_118(self, texto, brief=None):
        tid = db.tarefa_nova('Log', brief=brief or '# Trabalho\nFazer tudo.\n')
        db.tarefa_pegar(tid, 'codex-O%d' % tid, forcar=True)
        caminho = os.path.join(self.tmp, 'resultado-%d.md' % tid)
        log = self.escreve('logs/O%d.log' % tid, 'tokens used\n' + texto + '\n')
        db.tarefa_vincular(tid, pid=123, log=log)
        with db.conectar() as con:
            con.execute('UPDATE tarefas SET modelo=? WHERE id=?', ('gpt-6-sol', tid))
            con.execute('INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)',
                        (tid, 'leve', 0, self.repo, time.time() - 5, caminho, '', 'read-only'))
        with mock.patch.object(lancar, '_despachar', return_value=None):
            lancar.finalizar(tid, 0)
        return tid

    def test_log_incompleto_relanca_uma_vez_com_continuacao(self):
        tid = self._finalizar_log_118('A implementação ficou incompleta. Faltam testes.')
        self.assertEqual(db.tarefa(tid)['estado'], 'cancelada')
        self.assertIn('substituída por', db.tarefa(tid)['resultado'])
        nova = max(db.tarefas(), key=lambda t: t['id'])
        self.assertIn('CONTINUAÇÃO da O%d' % tid, nova['brief'])
        self.assertIn('A implementação ficou incompleta.', nova['brief'])
        segunda = self._finalizar_log_118('Não concluí a tarefa.', brief=nova['brief'])
        self.assertEqual(db.tarefa(segunda)['estado'], 'bloqueada')
        self.assertIn('2ª vez', db.tarefa(segunda)['resultado'])
        self.assertEqual(len(db.tarefas()), 3)

    def test_log_concluido_nao_relanca(self):
        tid = self._finalizar_log_118('Concluí os seis passos.')
        self.assertEqual(db.tarefa(tid)['estado'], 'aguardando')
        self.assertEqual(len(db.tarefas()), 1)

    def test_log_nao_consegui_concluir_e_incompleto(self):
        tid = self._finalizar_log_118('Não consegui concluir o levantamento.')
        antiga = db.tarefa(tid)
        self.assertEqual(antiga['estado'], 'cancelada')
        self.assertIn('Não consegui concluir o levantamento.', db.tarefa(antiga['substituida_por'])['brief'])

    def test_log_sobre_cliente_nao_e_admissao(self):
        tid = self._finalizar_log_118('Analisei por que o cliente não conseguiu concluir a compra.')
        self.assertEqual(db.tarefa(tid)['estado'], 'aguardando')
        self.assertEqual(len(db.tarefas()), 1)

    def test_pr_bloqueia_sem_saida_verde_de_afetados_no_head(self):
        path = os.path.join(self.tmp, 'pr.md')
        os.environ['FAKE_RESULT'] = path
        os.environ['FAKE_TEXT'] = 'Pronto\n'
        self.orq('--pr-novo', '--branch', 'fix/novo', '--projeto', 'meu-app', '--resultado', path, '--esperar')
        self.assertEqual(db.tarefas()[0]['estado'], 'bloqueada')
        self.assertIn('sem saída verde', db.tarefas()[0]['resultado'])

    def test_pr_aceita_saida_verde_de_afetados_no_head(self):
        path = os.path.join(self.tmp, 'pr.md')
        os.environ['FAKE_RESULT'] = path
        os.environ['FAKE_TEXT'] = ('Pronto\nnode scripts/ci-afetados.cjs origin/main HEAD\n'
                                   '# tests 3\n# pass 3\n# fail 0\nExit code: 0\n')
        self.orq('--pr-novo', '--branch', 'fix/novo', '--projeto', 'meu-app', '--resultado', path, '--esperar')
        self.assertEqual(db.tarefas()[0]['estado'], 'aguardando')

    def test_pr_exige_prova_do_projeto_da_tarefa(self):
        projetos = {'projetos': [
            {'nome': 'loja-exemplo', 'prova_pr': {'comando': r'node scripts/ci-afetados\.cjs\s+\S+\s+HEAD', 'saida': r'# fail 0\b'}},
            {'nome': 'orquestra'},
        ]}
        with open(os.environ['ORQUESTRA_PROJETOS'], 'w', encoding='utf-8') as f:
            json.dump(projetos, f)

        for projeto, estado in [('loja-exemplo', 'bloqueada'), ('orquestra', 'feita'), ('', 'bloqueada')]:  # 112: PR sem projeto usa o projeto padrão (O5704)
            with self.subTest(projeto=projeto or '(sem projeto)'):
                criado = time.time()
                caminho = self.escreve('resultado-%s.md' % (projeto or 'sem-projeto'), 'Pronto\n')
                tid = db.tarefa_nova('Ajuste PR', nivel=3, projeto=projeto,
                                     brief='Pasta: %s; branch: atual; PR: novo\n' % self.repo)
                db.tarefa_pegar(tid, 'codex-O%d' % tid, forcar=True)
                with db.conectar() as con:
                    con.execute('INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)',
                                (tid, 'leve', 0, self.repo, criado, caminho, '', 'read-only'))
                lancar.finalizar(tid, 0)
                self.assertEqual(db.tarefa(tid)['estado'], estado)

    def test_pr_prova_loja_exemplo_aceita_exit_code_0_ou_ausente(self):
        projetos = {'projetos': [
            {'nome': 'loja-exemplo', 'prova_pr': {
                'comando': r'node scripts/ci-afetados\.cjs\s+\S+\s+HEAD',
                'saida': r'(?:#|ℹ) fail 0\b'}},
        ]}
        with open(os.environ['ORQUESTRA_PROJETOS'], 'w', encoding='utf-8') as f:
            json.dump(projetos, f)

        casos = [
            ('ℹ fail 0\nnode scripts/ci-afetados.cjs origin/main HEAD\nexit code 0\n', 'feita'),
            ('ℹ fail 0\nnode scripts/ci-afetados.cjs origin/main HEAD; echo "exit code $?"\n', 'feita'),
            ('ℹ fail 0\nnode scripts/ci-afetados.cjs origin/main HEAD\nexit code 1\n', 'bloqueada'),
            ('node scripts/ci-afetados.cjs origin/main HEAD\nexit code 0\n', 'bloqueada'),
            ('node scripts/ci-afetados.cjs origin/main HEAD\nexit code 1\nℹ fail 0\nexit code 0\n', 'feita'),
            ('ℹ fail 0\nnode scripts/ci-afetados.cjs origin/main HEAD\nexit code 0\nexit code 1\n', 'bloqueada'),
        ]
        for i, (texto, estado) in enumerate(casos):
            with self.subTest(texto=texto):
                criado = time.time()
                caminho = self.escreve('prova-seller-%d.md' % i, texto)
                tid = db.tarefa_nova('Ajuste PR', nivel=3, projeto='loja-exemplo',
                                     brief='Pasta: %s; branch: atual; PR: novo\n' % self.repo)
                db.tarefa_pegar(tid, 'codex-O%d' % tid, forcar=True)
                with db.conectar() as con:
                    con.execute('INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)',
                                (tid, 'leve', 0, self.repo, criado, caminho, '', 'read-only'))
                lancar.finalizar(tid, 0)
                self.assertEqual(db.tarefa(tid)['estado'], estado)

    def _finalizar_prova(self, texto, prova=None):
        with open(os.environ['ORQUESTRA_PROJETOS'], 'w', encoding='utf-8') as f:
            json.dump({'projetos': [{'nome': 'loja-exemplo', **({'prova_pr': prova} if prova else {})}]}, f)
        criado = time.time()
        caminho = self.escreve('prova-%d.md' % int(criado * 1000000), texto)
        tid = db.tarefa_nova('Ajuste PR', nivel=3, projeto='loja-exemplo',
                             brief='Pasta: %s; branch: atual; PR: novo\n' % self.repo)
        db.tarefa_pegar(tid, 'codex-O%d' % tid, forcar=True)
        with db.conectar() as con:
            con.execute('INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)',
                        (tid, 'leve', 0, self.repo, criado, caminho, '', 'read-only'))
        lancar.finalizar(tid, 0)
        with open(caminho, encoding='utf-8') as f:
            return db.tarefa(tid), f.read()

    def test_pr_roda_prova_e_aceita_resultado_resumido(self):
        tarefa, resultado = self._finalizar_prova('Pronto\n199 pass, 0 fail\n', {
            'comando': r'node scripts/ci-afetados\.cjs', 'saida': r'# fail 0',
            'rodar': ['sh', '-c', 'echo "# fail 0"; exit 0']})
        self.assertEqual(tarefa['estado'], 'feita')
        self.assertIn('## Prova rodada pela Orquestra', resultado)
        self.assertIn('Exit code: 0', resultado)
        self.assertIn('# fail 0', resultado)

    def test_pr_prova_falha_mesmo_com_resultado_verde(self):
        self.escreve('repo/x.txt', 'ajuste\n')
        head = self.git('rev-parse', 'HEAD')
        status = self.git('status', '--porcelain', '--untracked-files=all')
        with mock.patch.object(lancar, '_rodar_prova', wraps=lancar._rodar_prova) as rodar:
            tarefa, resultado = self._finalizar_prova('Pronto\n# fail 0\n', {
                'rodar': ['sh', '-c', 'echo "# fail 7"; exit 1']})
        self.assertEqual(rodar.call_count, 1)
        self.assertEqual(tarefa['estado'], 'bloqueada')
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.git('status', '--porcelain', '--untracked-files=all'), status)
        self.assertIn('exit 1', tarefa['resultado'])
        self.assertIn('# fail 7', tarefa['resultado'])
        self.assertIn('Exit code: 1', resultado)

    def test_prova_temporaria_ve_diff_e_restaura_head_indice_e_nao_rastreados(self):
        with db.conectar():
            pass
        self.escreve('repo/x.txt', 'antigo\n')
        self.git('add', 'x.txt')
        self.git('commit', '-m', 'x antigo')
        self.escreve('repo/x.txt', 'novo\n')
        self.git('add', 'x.txt')
        self.escreve('repo/brief-teste.md', 'brief\n')
        self.escreve('repo/RESULTADO-teste.md', 'resultado\n')
        antes = self.git('status', '--porcelain', '--untracked-files=all')
        head = self.git('rev-parse', 'HEAD')
        prova = {'rodar': ['sh', '-c', 'test "$(git show HEAD:x.txt)" = novo']}
        (codigo, _, _), sem_diff = lancar._rodar_prova_com_diff(self.repo, prova)
        self.assertEqual(codigo, 0)
        self.assertFalse(sem_diff)
        self.assertEqual(self.git('status', '--porcelain', '--untracked-files=all'), antes)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)

        git_real = commit.git
        def falha_commit(pasta, *args, **kwargs):
            if 'commit' in args:
                raise ValueError('commit indisponível')
            return git_real(pasta, *args, **kwargs)
        with mock.patch.object(commit, 'git', side_effect=falha_commit):
            (codigo, _, _), sem_diff = lancar._rodar_prova_com_diff(self.repo, prova)
        self.assertEqual(codigo, 1)
        self.assertTrue(sem_diff)
        self.assertEqual(self.git('status', '--porcelain', '--untracked-files=all'), antes)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)

        (codigo, _, _), sem_diff = lancar._rodar_prova_com_diff(self.repo, {'rodar': ['sh', '-c', 'exit 1']})
        self.assertEqual(codigo, 1)
        self.assertFalse(sem_diff)
        self.assertEqual(self.git('status', '--porcelain', '--untracked-files=all'), antes)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)

    def test_prova_temporaria_preserva_merge_com_indice_uu(self):
        with db.conectar():
            pass
        self.escreve('repo/conflito.txt', 'base\n')
        self.git('add', '-A')
        self.git('commit', '-m', 'base')
        self.git('branch', 'outro')
        self.escreve('repo/conflito.txt', 'ramo\n')
        self.git('add', '-A')
        self.git('commit', '-m', 'ramo')
        head = self.git('rev-parse', 'HEAD')
        self.git('checkout', 'outro')
        self.escreve('repo/conflito.txt', 'outro\n')
        self.git('add', '-A')
        self.git('commit', '-m', 'outro')
        self.git('checkout', 'main')
        subprocess.run(['git', '-C', self.repo, 'merge', 'outro'], capture_output=True, check=False)
        self.escreve('repo/conflito.txt', 'resolvido\n')
        indice = os.path.join(self.repo, self.git('rev-parse', '--git-path', 'index'))
        with open(indice, 'rb') as f:
            antes = f.read()
        arquivos = {}
        for nome in ('MERGE_HEAD', 'MERGE_MSG', 'MERGE_MODE'):
            caminho = os.path.join(self.repo, self.git('rev-parse', '--git-path', nome))
            if os.path.exists(caminho):
                with open(caminho, 'rb') as f:
                    arquivos[caminho] = f.read()
        (codigo, _, _), sem_diff = lancar._rodar_prova_com_diff(
            self.repo, {'rodar': ['sh', '-c', 'test "$(git show HEAD:conflito.txt)" = resolvido && git rev-parse -q --verify HEAD^2']})
        self.assertEqual(codigo, 0)
        self.assertFalse(sem_diff)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        with open(indice, 'rb') as f:
            self.assertEqual(f.read(), antes)
        self.assertIn('UU conflito.txt', self.git('status', '--short'))
        for caminho, conteudo in arquivos.items():
            with open(caminho, 'rb') as f:
                self.assertEqual(f.read(), conteudo)
        mensagem = self.escreve('mensagem.txt', 'Merge resolvido\n')
        commit.finalizar(1, self.repo, head, 'main', None, False, mensagem, None, 'teste', remoto=False)
        self.assertEqual(self.git('rev-parse', 'HEAD^1'), head)
        self.assertEqual(self.git('rev-parse', 'HEAD^2'), self.git('rev-parse', 'outro'))

        self.escreve('repo/conflito.txt', 'mais uma mudança\n')
        merge_head = os.path.join(self.repo, self.git('rev-parse', '--git-path', 'MERGE_HEAD'))
        with open(merge_head, 'w') as f:
            f.write(self.git('rev-parse', 'outro') + '\n')
        head = self.git('rev-parse', 'HEAD')
        git_real = commit.git
        def sem_segundo_pai(pasta, *args, **kwargs):
            if args == ('rev-parse', '-q', '--verify', 'HEAD^2'):
                return subprocess.CompletedProcess(args, 1)
            if args and args[0] == 'push':
                self.fail('push antes de conferir o segundo pai')
            return git_real(pasta, *args, **kwargs)
        with mock.patch.object(commit, 'git', side_effect=sem_segundo_pai):
            with self.assertRaisesRegex(ValueError, 'merge perdeu o 2º pai'):
                commit.finalizar(1, self.repo, head, 'main', None, False, mensagem, None, 'teste')

    def test_pr_bloqueado_do_executor_vale_e_nao_roda_prova(self):
        tarefa, resultado = self._finalizar_prova('BLOQUEADO: falta acesso ao banco\n', {
            'rodar': ['sh', '-c', 'echo "# fail 0"; exit 0']})
        self.assertEqual(tarefa['estado'], 'bloqueada')
        self.assertIn('falta acesso ao banco', tarefa['resultado'])
        self.assertNotIn('## Prova rodada pela Orquestra', resultado)

    def test_pr_prova_timeout_bloqueia(self):
        with mock.patch.object(lancar, '_rodar_prova', wraps=lancar._rodar_prova) as rodar:
            tarefa, resultado = self._finalizar_prova('Pronto\n', {
                'rodar': ['sh', '-c', 'sleep 2'], 'timeout_s': 0.1})
        self.assertEqual(rodar.call_count, 2)
        self.assertEqual(tarefa['estado'], 'bloqueada')
        self.assertIn('prova do projeto estourou 0.1s em cada uma das 2 tentativas', tarefa['resultado'])
        self.assertIn('2ª tentativa', resultado)
        self.assertIn('## Prova rodada pela Orquestra', resultado)

    def test_pr_prova_timeout_e_depois_verde(self):
        marcador = os.path.join(self.tmp, 'primeira-tentativa')
        with mock.patch.object(lancar, '_rodar_prova', wraps=lancar._rodar_prova) as rodar, \
             mock.patch.object(db, 'tarefa_etapa', wraps=db.tarefa_etapa) as etapa:
            tarefa, resultado = self._finalizar_prova('Pronto\n', {
                'rodar': ['sh', '-c', 'if [ ! -e "$1" ]; then : > "$1"; sleep 2; fi', 'sh', marcador],
                'timeout_s': 0.1})
        self.assertEqual(rodar.call_count, 2)
        self.assertEqual(tarefa['estado'], 'feita')
        self.assertIn('2ª tentativa', resultado)
        self.assertIn('Exit code: 0', resultado)
        self.assertEqual([chamada.args[1] for chamada in etapa.call_args_list],
                         ['rodando prova oficial', 'rodando prova oficial (2ª tentativa)'])

    def test_espera_preserva_arvore_lancamento_e_timeout(self):
        rastreado = Path(self.escreve('repo/README.md', 'staged\n'))
        self.git('add', 'README.md')
        rastreado.write_text('unstaged\n')
        novo = Path(self.escreve('repo/novo.txt', 'untracked\n'))
        head = self.git('rev-parse', 'HEAD')
        indice = Path(self.repo, '.git', 'index')
        original = indice.read_bytes()
        agente = 'codex-teste'
        tid = db.tarefa_nova('Prova em espera', nivel=2)
        db.tarefa_pegar(tid, agente, forcar=True)
        db.tarefa_vincular(tid, pid=9100)
        db.pulso(agente)
        dados = os.path.dirname(self.env['ORQUESTRA_DB'])
        with db.conectar() as con:
            con.execute('INSERT INTO lancamentos(tarefa_id,pasta,pr,criado) VALUES (?,?,?,?)',
                        (tid, self.repo, 42, time.time()))
            con.execute('UPDATE pulsos SET quando=? WHERE agente=?', (time.time() - 700, agente))

        esperando = Event()
        etapas = []
        def etapa(texto):
            etapas.append(texto)
            db.tarefa_etapa(tid, texto)
            if texto == lancar.ESPERANDO_VAGA_PROVA:
                esperando.set()

        ps = '9100 1 0.0 1024 20:00 S /usr/bin/python3 -m orquestra.cli _finalizar-lancamento O%d 0' % tid
        amostrador = aovivo.Amostrador()
        def item(amostra):
            return next(i for i in amostrador.amostrar(amostra, sessoes=[], buscar_energia=False)['itens']
                        if i['tarefa_id'] == tid)

        with mock.patch.object(custo, "_pastas", return_value=[self.tmp]), ThreadPoolExecutor(1) as executor:
            with lancar._vaga_prova(dados, self.fail):
                futuro = executor.submit(lancar._rodar_prova_com_diff, self.repo,
                                         {'rodar': ['sh', '-c', 'exit 0'], 'timeout_s': 0.1}, etapa)
                self.assertTrue(esperando.wait(3))
                time.sleep(0.2)
                self.assertFalse(futuro.done())
                self.assertEqual(self.git('rev-parse', 'HEAD'), head)
                self.assertEqual(indice.read_bytes(), original)
                self.assertEqual(rastreado.read_text(), 'unstaged\n')
                self.assertEqual(novo.read_text(), 'untracked\n')
                tarefa = db.tarefa(tid)
                self.assertEqual(tarefa['estado'], 'pega')
                self.assertEqual(tarefa['etapa'], 'esperando vaga de prova')
                with db.conectar() as con:
                    self.assertTrue(lancar.lancamento_em_curso(con, pr=42, pasta=self.repo))
                self.assertEqual(item(ps)['estado'], 'quieta')
                self.assertEqual(item(ps.replace('_finalizar-lancamento', 'outro'))['estado'], 'travada')
            self.assertEqual(futuro.result(3), ((0, '', False), False))
        self.assertEqual(etapas, ['esperando vaga de prova', 'rodando prova oficial'])

    def test_pr_resumo_verde_sem_rodar_usa_fallback(self):
        tarefa, resultado = self._finalizar_prova(
            'Pronto\nnode scripts/ci-afetados.cjs origin/main HEAD\n199 pass, 0 fail\n',
            {'comando': r'node scripts/ci-afetados\.cjs', 'saida': r'# fail 0'})
        self.assertEqual(tarefa['estado'], 'feita')
        self.assertNotIn('Prova rodada pela Orquestra', resultado)

    def test_pr_sem_prova_pr_preserva_comportamento(self):
        tarefa, resultado = self._finalizar_prova('Pronto\n')
        self.assertEqual(tarefa['estado'], 'feita')
        self.assertEqual(resultado, 'Pronto\n')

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
        self.assertEqual(db.tarefas()[0]['estado'], 'aguardando')
        self.assertIn('RESULTADO DO LOG (arquivo não gravado pelo Codex)', db.tarefas()[0]['resultado'])

    def test_uso_antigo_sem_resultado_explicito_usa_destino_padrao(self):
        self.orq()
        t = db.tarefas()[0]
        self.assertIn('Corrigir pedido', t['titulo'])
        self.assertIn('Grave o resultado em:', t['brief'])
        limite = time.monotonic() + 3
        while t['etapa'] != 'terminou (rc 0)' and time.monotonic() < limite:
            time.sleep(0.02)
            t = db.tarefa(t['id'])
        self.assertEqual(t['estado'], 'aguardando')
        self.assertEqual(t['etapa'], 'sem alterações')

    def test_uso_antigo_esperar_nao_trava(self):
        tid = db.tarefa_nova('Teste', brief='')
        db.tarefa_etapa(tid, 'terminou (rc 0)')
        self.assertEqual(lancar.esperar_resultado(tid), 'TERMINOU #%d: terminou (rc 0)' % tid)

    def test_esperar_feita_aguarda_finalizar_lancamento_workspace_write(self):
        tid = db.tarefa_nova('Teste', brief='')
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='aguardando', resultado='feito' WHERE id=?", (tid,))
        with db.conectar() as con:
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,sandbox,head_inicial) VALUES (?, ?, 'workspace-write', 'abc')", (tid, time.time()))
        passos = iter([0, 1, 2, 3])
        def dormir(_):
            if next(passos) == 1:
                with db.conectar() as con:
                    con.execute('UPDATE lancamentos SET finalizado_em=1 WHERE tarefa_id=?', (tid,))
        self.assertEqual(esperar.esperar(feita=tid, timeout=10, intervalo=1, dormir=dormir,
                                         agora=iter([0, 0, 1, 1, 1, 1]).__next__)[0], 0)

    def test_esperar_feita_ignora_lancamento_sem_workspace_ou_head_e_sem_linha(self):
        tid = db.tarefa_nova('Teste', brief='')
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='aguardando', resultado='feito' WHERE id=?", (tid,))
        self.assertEqual(esperar.esperar(feita=tid, dormir=lambda _: None, agora=lambda: 0)[0], 0)
        with db.conectar() as con:
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,sandbox,head_inicial) VALUES (?, ?, 'read-only', 'abc')", (tid, time.time()))
        self.assertEqual(esperar.esperar(feita=tid, dormir=lambda _: None, agora=lambda: 0)[0], 0)
        with db.conectar() as con:
            con.execute("UPDATE lancamentos SET sandbox='workspace-write',head_inicial='' WHERE tarefa_id=?", (tid,))
        self.assertEqual(esperar.esperar(feita=tid, dormir=lambda _: None, agora=lambda: 0)[0], 0)

    def test_esperar_feita_timeout_avisa_pid_ainda_rodando(self):
        tid = db.tarefa_nova('Teste', brief='')
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='aguardando',resultado='feito',pid=123 WHERE id=?", (tid,))
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,sandbox,head_inicial) VALUES (?, ?, 'workspace-write', 'abc')", (tid, time.time()))
        rc, linha = esperar.esperar(feita=tid, timeout=1, dormir=lambda _: None, agora=iter([0, 2]).__next__)
        self.assertEqual(rc, 2)
        self.assertEqual(linha, 'FEITA mas Codex ainda rodando (pid 123); não mexa no worktree')

    def test_finalizar_orfao_aguardando_com_pid_morto(self):
        tid = db.tarefa_nova('Teste', brief='')
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='aguardando', resultado='feito' WHERE id=?", (tid,))
        with db.conectar() as con:
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,sandbox,head_inicial,pid_morto_desde) VALUES (?, ?, 'workspace-write', 'abc', 1)", (tid, time.time()))
            con.execute('UPDATE tarefas SET pid=99999999 WHERE id=?', (tid,))
        with mock.patch.object(lancar, '_pid_ativo', return_value=False), mock.patch.object(lancar, 'finalizar') as finalizar:
            self.assertEqual(lancar._finalizar_orfaos(602), 1)
        finalizar.assert_called_once_with(tid, 1)

    def test_commit_mensagem_push_e_resultado_externo(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote}]}))
        os.environ['FAKE_CHANGE'] = os.path.join(self.repo, 'hello.txt')
        os.environ['FAKE_USE_PROMPT'] = '1'
        resultado = os.path.join(self.tmp, 'resultado.md')
        os.environ['FAKE_RESULT'] = resultado
        self.orq('--projeto', 'meu-app', '--resultado', resultado, '--esperar')
        t = db.tarefas()[0]
        self.assertEqual(t['estado'], 'aguardando')
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'Título do teste')
        self.assertEqual(self.git('log', '-1', '--format=%b'), 'Corpo do teste')
        self.assertEqual(self.git('rev-parse', 'HEAD'), subprocess.run(
            ['git', '--git-dir', self.remote, 'rev-parse', 'refs/heads/main'], capture_output=True, text=True, check=True).stdout.strip())
        self.assertIn('commit ', t['etapa'])
        self.assertTrue(os.path.isfile(resultado))
        with open(resultado, encoding='utf-8') as f:
            self.assertIn('Pronto', f.read())

    def test_alteracoes_na_pasta_de_dados_nao_bloqueiam(self):
        os.environ['FAKE_TOUCH_DATA'] = '1'
        os.environ['FAKE_CHANGE'] = os.path.join(self.repo, 'hello.txt')
        self.orq('--resultado', os.path.join(self.tmp, 'resultado.md'), '--esperar')
        self.assertEqual(db.tarefas()[0]['estado'], 'aguardando')
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'Título do teste')

    def test_alteracao_concorrente_na_pasta_pedida_nao_bloqueia(self):
        resultado = os.path.join(self.tmp, 'outputs', 'RESULTADO.md')
        os.makedirs(os.path.dirname(resultado))
        externo = os.path.join(os.path.dirname(resultado), 'fila-unica.out')
        os.environ['FAKE_CHANGE'] = os.path.join(self.repo, 'hello.txt')
        os.environ['FAKE_RESULT'] = resultado
        os.environ['FAKE_USE_PROMPT'] = '1'
        os.environ['FAKE_WRITE_EXTERNAL'] = externo
        self.orq('--resultado', resultado, '--esperar')
        self.assertEqual(db.tarefas()[0]['estado'], 'aguardando')
        self.assertTrue(os.path.isfile(resultado))
        with open(externo) as f:
            self.assertIn('writer tick', f.read())

    def test_leitura_resultado_externo_copia_sem_mudar_repo(self):
        resultado = os.path.join(self.tmp, 'leitura-externa', 'RESULTADO.md')
        os.environ['FAKE_USE_PROMPT'] = '1'
        self.orq('--leitura', '--resultado', resultado, '--esperar')
        self.assertTrue(os.path.isfile(resultado))
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_pr_novo_faz_push_e_cria_pr(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote}]}))
        wt = os.path.join(self.tmp, 'wt-fix-novo')
        os.environ['FAKE_CHANGE'] = os.path.join(wt, 'hello.txt')
        self.orq('--projeto', 'meu-app', '--pr-novo', '--branch', 'fix/novo', '--esperar')
        remoto = subprocess.run(['git', '--git-dir', self.remote, 'rev-parse', 'refs/heads/fix/novo'],
                                capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(remoto, subprocess.run(['git', '-C', wt, 'rev-parse', 'HEAD'],
                                                capture_output=True, text=True, check=True).stdout.strip())
        t = db.tarefa(1)
        self.assertIn('PR ', t['etapa'], (t['estado'], t['resultado']))

    def test_sem_projeto_commita_sem_fetch_ou_push(self):
        os.environ['FAKE_CHANGE'] = os.path.join(self.repo, 'local.txt')
        git_real = commit.git
        comandos = []
        def registrar(pasta, *args, **kwargs):
            comandos.append(args)
            return git_real(pasta, *args, **kwargs)
        with mock.patch.object(commit, 'git', side_effect=registrar):
            self.orq('--esperar')
        self.assertFalse(any(args[0] in ('fetch', 'push') for args in comandos))
        self.assertIn('commit local; push desligado (sem repo configurado)', db.tarefa(1)['etapa'])
        self.assertEqual(self.git('rev-list', '--count', 'HEAD'), '2')

    def test_sem_projeto_mas_origin_de_projeto_configurado_publica(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote}]}))
        os.environ['FAKE_CHANGE'] = os.path.join(self.repo, 'local.txt')
        git_real = commit.git
        comandos = []
        def registrar(pasta, *args, **kwargs):
            comandos.append(args)
            return git_real(pasta, *args, **kwargs)
        with mock.patch.object(commit, 'git', side_effect=registrar):
            self.orq('--esperar')
        self.assertTrue(any(args[0] == 'fetch' for args in comandos), comandos)
        self.assertIn('push concluído', db.tarefa(1)['etapa'])

    def test_repo_configurado_com_origin_diferente_nao_publica(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': 'dono/outro'}]}))
        os.environ['FAKE_CHANGE'] = os.path.join(self.repo, 'local.txt')
        git_real = commit.git
        comandos = []
        def registrar(pasta, *args, **kwargs):
            comandos.append(args)
            return git_real(pasta, *args, **kwargs)
        with mock.patch.object(commit, 'git', side_effect=registrar):
            self.orq('--projeto', 'meu-app', '--esperar')
        self.assertFalse(any(args[0] in ('fetch', 'push') for args in comandos))
        self.assertIn('push desligado (sem repo configurado)', db.tarefa(1)['etapa'])

    def test_publicar_remoto_false_nao_publica(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote, 'publicar_remoto': False}]}))
        os.environ['FAKE_CHANGE'] = os.path.join(self.repo, 'local.txt')
        git_real = commit.git
        comandos = []
        def registrar(pasta, *args, **kwargs):
            comandos.append(args)
            return git_real(pasta, *args, **kwargs)
        with mock.patch.object(commit, 'git', side_effect=registrar):
            self.orq('--projeto', 'meu-app', '--esperar')
        self.assertFalse(any(args[0] in ('fetch', 'push') for args in comandos))
        self.assertIn('push desligado (sem repo configurado)', db.tarefa(1)['etapa'])

    def test_env_novo_bloqueia_e_notifica(self):
        os.environ['FAKE_CHANGE'] = os.path.join(self.repo, '.env')
        self.orq('--esperar')
        t = db.tarefas()[0]
        self.assertEqual(t['estado'], 'bloqueada')
        self.assertIn('arquivo sensível', t['resultado'])
        self.assertEqual(self.git('rev-list', '--count', 'HEAD'), '1')
        self.assertTrue(any(e['tipo'] == 'commit-barrado' for e in db.eventos()))
        self.assertTrue(db.msgs())

    def test_commit_barrado_chama_notificacao(self):
        with mock.patch.object(lancar, '_despachar', return_value={'tarefa': 1}):
            lancar.lancar(self.brief, 'gpt-6-luna', self.repo)
        tid = db.tarefas()[0]['id']
        db.tarefa_pegar(tid, 'codex-O%d' % tid, forcar=True)
        with db.conectar() as con:
            con.execute('UPDATE lancamentos SET head_inicial=?, retrato_extra=? WHERE tarefa_id=?',
                        (self.git('rev-parse', 'HEAD'), '{}', tid))
        self.escreve('repo/.env', 'TESTE=1\n')
        with mock.patch.object(lancar.notificar, 'enviar') as avisar:
            lancar.finalizar(tid, 0)
        avisar.assert_called_once()

    def test_token_em_arquivo_comum_bloqueia(self):
        os.environ['FAKE_CHANGE'] = os.path.join(self.repo, 'normal.txt')
        os.environ['FAKE_CONTENT'] = 'ghp_' + 'A' * 30
        self.orq('--esperar')
        self.assertEqual(db.tarefas()[0]['estado'], 'bloqueada')
        self.assertIn('segredo no conteúdo', db.tarefas()[0]['resultado'])

    def test_arquivo_novo_em_extra_bloqueia(self):
        extra = os.path.join(self.tmp, 'extra')
        os.makedirs(extra)
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'extra', 'dirs_escrita': [extra]}]}))
        os.environ['FAKE_CHANGE'] = os.path.join(extra, 'intruso.txt')
        self.orq('--projeto', 'extra', '--esperar')
        self.assertEqual(db.tarefas()[0]['estado'], 'bloqueada')
        self.assertIn('alteração fora da pasta', db.tarefas()[0]['resultado'])

    def test_sem_alteracoes_nao_commita(self):
        self.orq('--esperar')
        self.assertEqual(self.git('rev-list', '--count', 'HEAD'), '1')
        self.assertTrue(any(e['tipo'] == 'commit' and 'sem alterações' in e['texto'] for e in db.eventos()))

    def _finalizar_com_arquivos_novos(self, arquivos, alterado=None):
        head = self.git('rev-parse', 'HEAD')
        for nome, conteudo in arquivos.items():
            self.escreve('repo/' + nome, conteudo)
        if alterado:
            self.escreve('repo/' + alterado, 'código alterado\n')
        mensagem = self.escreve('mensagem.txt', 'Commit do teste\n')
        detalhe = commit.finalizar(5508, self.repo, head, 'executor/teste', None, False,
                                   mensagem, None, 'teste', remoto=False)
        return detalhe

    def test_finalizar_tira_resultados_briefs_novos_e_residuo_do_indice(self):
        self.escreve('repo/brief-y-RESULTADO.md', 'resíduo anterior\n')
        detalhe = self._finalizar_com_arquivos_novos({
            'O5508-RESULTADO.md': 'resultado\n',
            'brief-x.md': 'brief novo\n',
            'codigo.py': 'código\n',
        })
        nomes_commit = self.git('show', '--pretty=', '--name-only', 'HEAD').splitlines()
        self.assertEqual(nomes_commit, ['codigo.py'])
        self.assertIn('fora do commit:', detalhe)
        for nome in ('O5508-RESULTADO.md', 'brief-x.md', 'brief-y-RESULTADO.md'):
            self.assertIn(nome, detalhe)
            self.assertTrue(os.path.isfile(os.path.join(self.repo, nome)))

    def test_finalizar_so_resultado_novo_retorna_sem_alteracoes(self):
        detalhe = self._finalizar_com_arquivos_novos({'tarefa-RESULTADO.txt': 'resultado\n'})
        self.assertIn('sem alterações', detalhe)
        self.assertIn('tarefa-RESULTADO.txt', detalhe)
        self.assertEqual(self.git('rev-list', '--count', 'HEAD'), '1')

    def test_finalizar_mantem_resultado_rastreado_modificado_no_commit(self):
        self.escreve('repo/RESULTADO.md', 'rastreado\n')
        self.git('add', '.')
        self.git('commit', '-m', 'adiciona resultado rastreado')
        detalhe = self._finalizar_com_arquivos_novos({}, alterado='RESULTADO.md')
        self.assertIn('commit ', detalhe)
        self.assertEqual(self.git('show', '--pretty=', '--name-only', 'HEAD'), 'RESULTADO.md')

    def test_acesso_total_nao_commita(self):
        os.environ['FAKE_CHANGE'] = os.path.join(self.repo, 'hello.txt')
        self.orq('--sandbox', 'danger-full-access', '--motivo-acesso', 'teste', '--esperar')
        self.assertEqual(self.git('rev-list', '--count', 'HEAD'), '1')

    def test_commit_pelo_orquestra_false_usa_fluxo_antigo(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'antigo', 'commit_pelo_orquestra': False}]}))
        self.orq('--projeto', 'antigo', '--esperar')
        with db.conectar() as con:
            self.assertEqual(con.execute('SELECT sandbox FROM lancamentos').fetchone()[0], 'danger-full-access')
        self.assertTrue(any(e['tipo'] == 'acesso-total' for e in db.eventos()))

    def test_merge_resolvido_commita_e_marcador_bloqueia(self):
        self.git('branch', 'fix/existente')
        self.git('checkout', 'fix/existente')
        self.escreve('repo/conflito.txt', 'ramo\n')
        self.git('add', '-A')
        self.git('commit', '-m', 'ramo')
        self.git('checkout', 'main')
        self.escreve('repo/conflito.txt', 'base\n')
        self.git('add', '-A')
        self.git('commit', '-m', 'base')
        self.git('push', 'origin', 'main')
        self.git('checkout', 'fix/existente')
        head, _, conflitos = commit.preparar(self.repo, True)
        self.assertEqual(conflitos, ['conflito.txt'])
        with self.assertRaisesRegex(ValueError, 'conflito não resolvido'):
            commit.conferir(self.repo, head)
        self.escreve('repo/conflito.txt', 'resolvido\n')
        mensagem = self.escreve('mensagem.txt', 'Merge resolvido\n')
        detalhe = commit.finalizar(1, self.repo, head, 'fix/existente', None, False, mensagem, None, 'teste')
        self.assertIn('commit ', detalhe)
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'Merge resolvido')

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
        with mock.patch.object(lancar, '_pid_ativo', return_value=False):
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
        with db.conectar() as con:
            self.assertIsNone(con.execute("SELECT 1 FROM fila_codex WHERE tarefa_id=?", (tid,)).fetchone())

    def test_zelador_remove_tarefa_terminada_sem_esperador_vivo(self):
        tid = db.tarefa_nova('Teste', brief='')
        db.tarefa_bloqueada(tid, 'bloqueada')
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,lancador_pid) VALUES (?,?,?,?,?,?)",
                        (tid, 'leve', 0, self.repo, time.time(), 987))
        self.assertEqual(lancar.limpar_esperas(processos=''), 0)
        self.assertIn('fila: #%d saiu da fila (tarefa bloqueada, sem esperador)' % tid,
                      [e['texto'] for e in db.eventos(10) if e['tipo'] == 'alerta'])
        with db.conectar() as con:
            self.assertIsNone(con.execute("SELECT 1 FROM fila_codex WHERE tarefa_id=?", (tid,)).fetchone())

    def test_esperador_de_vaga_nao_despacha_tarefa_cancelada(self):
        tid = db.tarefa_nova('Teste', brief='')
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado) VALUES (?,?,?,?,?)",
                        (tid, 'leve', 0, self.repo, time.time()))
        db.tarefa_cancelar([tid], 'cancelada pelo teste')
        with db.conectar() as con:
            self.assertIsNone(con.execute("SELECT 1 FROM fila_codex WHERE tarefa_id=?", (tid,)).fetchone())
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
        caminho = self.escreve('res-finalizar.md', 'Pronto\n')
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)",
                        (tid, 'leve', 0, self.repo, time.time(), caminho, '', 'read-only'))
        db.tarefa_atualizar(tid)
        db.tarefa_pegar(tid, 'teste', forcar=True)
        with mock.patch.object(db, 'tarefa', return_value={'estado': 'nova'}), \
             mock.patch.object(db, 'tarefa_feita'), \
             mock.patch.object(lancar.time, 'monotonic', side_effect=[0, 30, 30]), \
             mock.patch.object(lancar.time, 'sleep') as dormir:
            lancar.finalizar(tid, 0)
        dormir.assert_not_called()

    # Brief 112: prova do PR (O5704), falha declarada pelo executor e node_modules no worktree

    def test_pr_sem_projeto_grava_projeto_padrao_na_tarefa(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote}]}))
        os.environ['ORQUESTRA_PROJETOS'] = os.path.join(self.tmp, 'projetos.json')
        self.addCleanup(os.environ.pop, 'ORQUESTRA_PROJETOS', None)
        self.orq('--pr-novo', '--branch', 'fix/sem-projeto')
        self.assertEqual(db.tarefas()[0]['projeto'], 'meu-app')

    def test_falha_declarada_dois_lados(self):
        bloqueia = ['node scripts/ci-afetados.cjs origin/main HEAD: falhou; 23, 1 e 4 falhas',
                    'Suíte completa: 841 testes, 819 passaram, 22 falharam', 'ℹ fail 3', '# fail 2',
                    '5 failed', 'o gate falhou no teste X', 'ci-afetados falhou']
        self.assertIsNone(lancar._falha_declarada(['tinha 22 falhas, corrigi', '# fail 0']))
        self.assertIsNone(lancar._falha_declarada(['ci-afetados falhou', '3 testes, 0 falhas']))
        self.assertTrue(lancar._falha_declarada(['# fail 0', 'depois: 4 falhas']))
        passa = ['ℹ fail 0', '# fail 0', '3 testes, 3 passaram, 0 falharam', '0 falhas', 'corrigi o teste que falhava',
                 'o teste falhou antes; corrigi e agora passa', 'sem falhas', 'Exit code: 0']
        for l in bloqueia:
            self.assertTrue(lancar._falha_declarada(['Pronto', l]), l)
        for l in passa:
            self.assertIsNone(lancar._falha_declarada(['Pronto', l]), l)

    def test_finalizar_bloqueia_resultado_que_diz_falhou_sem_rodar_prova(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote}]}))
        os.environ['ORQUESTRA_PROJETOS'] = os.path.join(self.tmp, 'projetos.json')
        self.addCleanup(os.environ.pop, 'ORQUESTRA_PROJETOS', None)
        caminho = self.escreve('r112.md', 'Pronto\nnode scripts/ci-afetados.cjs origin/main HEAD: falhou; 23 falhas\n')
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote}]}))   # sem prova executável
        tid = db.tarefa_nova('Ajuste PR', nivel=3, projeto='',
                             brief='Pasta: %s; branch: x; PR: 870\n' % self.repo)
        db.tarefa_pegar(tid, 'codex-O%d' % tid, forcar=True)
        with db.conectar() as con:
            con.execute('INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)',
                        (tid, 'leve', 0, self.repo, time.time() - 5, caminho, '', 'read-only'))
        lancar.finalizar(tid, 0)
        t = db.tarefa(tid)
        self.assertEqual(t['estado'], 'bloqueada')
        self.assertIn('executor declarou falha', t['resultado'])
        self.assertIn('23 falhas', t['resultado'])

    def test_projeto_vazio_com_prova_roda_prova_padrao(self):
        # a causa da O5704: tarefa de PR sem projeto pulava a prova e era commitada
        os.makedirs(os.path.join(self.repo, 'scripts'))
        self.escreve('repo/scripts/prova.sh', '#!/bin/sh\necho "fail 4"\nexit 1\n')
        os.chmod(os.path.join(self.repo, 'scripts/prova.sh'), 0o755)
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote,
            'prova_pr': {'comando': 'x', 'saida': 'y', 'rodar': ['sh', 'scripts/prova.sh']}}]}))
        os.environ['ORQUESTRA_PROJETOS'] = os.path.join(self.tmp, 'projetos.json')
        self.addCleanup(os.environ.pop, 'ORQUESTRA_PROJETOS', None)
        caminho = self.escreve('r112b.md', 'Pronto\n')
        tid = db.tarefa_nova('Ajuste PR', nivel=3, projeto='', brief='Pasta: %s; branch: x; PR: 870\n' % self.repo)
        db.tarefa_pegar(tid, 'codex-O%d' % tid, forcar=True)
        with db.conectar() as con:
            con.execute('INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)',
                        (tid, 'leve', 0, self.repo, time.time() - 5, caminho, '', 'read-only'))
        lancar.finalizar(tid, 0)
        self.assertEqual(db.tarefa(tid)['estado'], 'bloqueada')
        with open(caminho, encoding='utf-8') as f:
            self.assertIn('## Prova rodada pela Orquestra', f.read())

    def test_worktree_novo_ganha_symlink_de_node_modules_sem_sujar_git(self):
        os.makedirs(os.path.join(self.repo, 'node_modules', 'x'))
        self.orq('--pr-novo', '--branch', 'fix/nm')
        wt = os.path.join(self.tmp, 'wt-fix-nm')
        self.assertTrue(os.path.islink(os.path.join(wt, 'node_modules')))
        self.assertEqual(os.path.realpath(os.path.join(wt, 'node_modules')), os.path.realpath(os.path.join(self.repo, 'node_modules')))
        st = subprocess.run(['git', '-C', wt, 'status', '--porcelain'], capture_output=True, text=True).stdout
        self.assertNotIn('node_modules', st)

    def test_worktree_existente_ganha_symlink_e_sem_node_modules_nao_cria(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote}]}))
        self.git('branch', 'fix/existente')
        wt = os.path.join(self.tmp, 'ja-existe')
        self.git('worktree', 'add', wt, 'fix/existente')
        self.orq('--projeto', 'meu-app', '--pr', '42')
        self.assertFalse(os.path.lexists(os.path.join(wt, 'node_modules')))      # principal sem node_modules
        os.makedirs(os.path.join(self.repo, 'node_modules'))
        lancar._linkar_node_modules(wt)
        self.assertTrue(os.path.islink(os.path.join(wt, 'node_modules')))
        lancar._linkar_node_modules(wt)                                          # idempotente

    def _prova_configurada(self, saida_sh, texto):
        self.escreve('repo/scripts/prova.sh', '#!/bin/sh\n' + saida_sh)
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote,
            'prova_pr': {'comando': 'x', 'saida': 'y', 'rodar': ['sh', 'scripts/prova.sh']}}]}))
        os.environ['ORQUESTRA_PROJETOS'] = os.path.join(self.tmp, 'projetos.json')
        self.addCleanup(os.environ.pop, 'ORQUESTRA_PROJETOS', None)
        caminho = self.escreve('r112c.md', texto)
        tid = db.tarefa_nova('Ajuste PR', nivel=3, projeto='meu-app', brief='Pasta: %s; branch: x; PR: 870\n' % self.repo)
        db.tarefa_pegar(tid, 'codex-O%d' % tid, forcar=True)
        with db.conectar() as con:
            con.execute('INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)',
                        (tid, 'leve', 0, self.repo, time.time() - 5, caminho, '', 'read-only'))
        lancar.finalizar(tid, 0)
        return db.tarefa(tid)

    def _lancamento_pr_para_aviso(self, prova='exit 1', pr=True):
        self.escreve('repo/prova.sh', '#!/bin/sh\n' + prova + '\n')
        self.git('add', 'prova.sh')
        self.git('commit', '-m', 'prova')
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote,
            'tarefa_orquestrador': 'orq-projeto', 'prova_pr': {'rodar': ['sh', 'prova.sh']}}]}))
        os.environ['ORQUESTRA_PROJETOS'] = os.path.join(self.tmp, 'projetos.json')
        self.addCleanup(os.environ.pop, 'ORQUESTRA_PROJETOS', None)
        resultado = self.escreve('aviso.md', 'Pronto\n')
        tid = db.tarefa_nova('Ajuste PR', projeto='meu-app', brief='Pasta: %s; branch: main; PR: 870\n' % self.repo)
        db.tarefa_pegar(tid, 'codex-O%d' % tid, forcar=True)
        with db.conectar() as con:
            con.execute('INSERT INTO lancamentos(tarefa_id,criado,pasta,resultado_arquivo,sandbox,head_inicial,branch,pr) '
                        'VALUES (?,?,?,?,?,?,?,?)', (tid, time.time() - 5, self.repo, resultado,
                        'workspace-write', self.git('rev-parse', 'HEAD'), 'main', '870' if pr else None))
        os.makedirs(os.path.join(self.tmp, 'db', 'commits'), exist_ok=True)
        return tid

    def test_head_trocado_na_prova_preserva_head_indice_e_barra_commit_push(self):
        tid = self._lancamento_pr_para_aviso()
        self.escreve('repo/diff.txt', 'ajuste')
        head_externo = self.git('rev-parse', 'HEAD~1')
        remoto = self.git('rev-parse', 'origin/main')
        indice = os.path.join(self.repo, self.git('rev-parse', '--git-path', 'index'))
        def rodar(pasta, prova):
            self.assertEqual(self.git('log', '-1', '--format=%s'), 'orq: prova temporária')
            self.git('reset', '--hard', head_externo)
            self.escreve('repo/externo.txt', 'externo')
            self.git('add', 'externo.txt')
            with open(indice, 'rb') as f:
                self.indice_externo = f.read()
            return (0, '', False)
        with mock.patch.object(lancar, '_rodar_prova', side_effect=rodar), \
             mock.patch.object(commit, 'finalizar') as finalizar:
            self.assertIn('HEAD mudou durante a prova', lancar.finalizar(tid, 0))
        finalizar.assert_not_called()
        self.assertEqual(self.git('rev-parse', 'HEAD'), head_externo)
        self.assertEqual(self.git('rev-parse', 'origin/main'), remoto)
        with open(indice, 'rb') as f:
            self.assertEqual(f.read(), self.indice_externo)
        self.assertEqual(db.tarefa(tid)['estado'], 'bloqueada')
        self.assertFalse(lancar.lancamento_pendente(tid))
        self.assertTrue(any(e['tipo'] == 'commit-barrado' and 'HEAD mudou' in e['texto'] for e in db.eventos()))
        self.assertIn('HEAD mudou', db.msgs('orq-projeto')[0]['texto'])

    def test_commit_sem_push_avisa_orquestrador_e_prompt(self):
        anterior = self._lancamento_pr_para_aviso()
        self.escreve('repo/local.txt', 'ajuste')
        self.git('add', 'local.txt')
        self.git('commit', '-m', 'Ajuste local guardado')
        head_local = self.git('rev-parse', 'HEAD')
        tid = db.tarefa_nova('Ajuste seguinte', projeto='meu-app', brief='Faça o ajuste')
        with db.conectar() as con:
            con.execute('UPDATE lancamentos SET finalizado_em=? WHERE tarefa_id=?', (time.time() + 1, anterior))
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,pasta,criado,pr,branch) VALUES (?,?,?,?,?,?)",
                        (tid, 'leve', self.repo, 1001, 870, 'main'))
        real = subprocess.Popen
        with mock.patch.object(lancar.subprocess, 'Popen', wraps=real) as popen, \
             mock.patch.object(lancar.coletores, 'codex_processos', return_value=[]), \
             mock.patch.object(lancar.processos, 'pesados_fora', return_value=[]):
            # Git usa o Popen real. Só o executor é simulado.
            def iniciar(args, **kwargs):
                if args[:2] == ['/bin/sh', '-c']:
                    return mock.Mock(pid=123)
                return real(args, **kwargs)
            popen.side_effect = iniciar
            self.assertEqual(lancar._despachar(tid)['tarefa'], tid)
            prompt = popen.call_args.args[0][-1]
        ref = self.git('for-each-ref', '--format=%(refname)', 'refs/orquestra/sem-push')
        self.assertTrue(ref.startswith('refs/orquestra/sem-push/'))
        self.assertEqual(self.git('rev-parse', ref), head_local)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.git('rev-parse', 'origin/main'))
        mensagem = db.msgs('orq-projeto')[0]['texto']
        for trecho in (ref, 'Ajuste local guardado', 'prova'):
            self.assertIn(trecho, mensagem)
            self.assertIn(trecho, prompt)
        self.assertIn('PR #870', mensagem)
        self.assertIn('Avalie se vale aproveitar', prompt)

    def test_revisada_espera_finalizacao_ou_forcar(self):
        tid = self._lancamento_pr_para_aviso()
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='aguardando' WHERE id=?", (tid,))
        erro = io.StringIO()
        with redirect_stderr(erro):
            self.assertNotEqual(cli.main(['tarefa', 'revisada', str(tid)], io.StringIO()), 0)
        self.assertIn('ainda finalizando: prova/commit', erro.getvalue())
        self.assertEqual(db.tarefa(tid)['estado'], 'aguardando')
        self.assertEqual(cli.main(['tarefa', 'revisada', str(tid), '--forcar'], io.StringIO()), 0)
        self.assertEqual(db.tarefa(tid)['estado'], 'feita')

    def test_prova_falha_avisa_arquivos_sem_commit(self):
        tid = self._lancamento_pr_para_aviso()
        self.escreve('repo/um.txt', 'um')
        self.escreve('repo/dois.txt', 'dois')
        lancar.finalizar(tid, 0)
        mensagens = db.msgs('orq-projeto')
        self.assertEqual(len(mensagens), 2)
        self.assertTrue(any('2 arquivos:' in m['texto'] and 'um.txt' in m['texto'] and 'dois.txt' in m['texto'] for m in mensagens))
        self.assertTrue(any(e['tipo'] == 'sem-commit' for e in db.eventos()))

    def test_commit_verde_nao_avisa_sem_commit(self):
        tid = self._lancamento_pr_para_aviso('exit 0')
        self.escreve('repo/um.txt', 'um')
        lancar.finalizar(tid, 0)
        self.assertTrue(db.msgs('orq-projeto'))
        self.assertFalse(any(e['tipo'] == 'sem-commit' for e in db.eventos()))

    def test_ja_revisada_avisa_atencao(self):
        tid = self._lancamento_pr_para_aviso()
        self.escreve('repo/um.txt', 'um')
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='feita' WHERE id=?", (tid,))
        lancar.finalizar(tid, 0)
        self.assertTrue(any('ATENÇÃO: #%d foi revisada, mas não tem commit' % tid in m['texto'] for m in db.msgs('orq-projeto')))

    def test_sem_pr_nao_avisa_sem_commit(self):
        tid = self._lancamento_pr_para_aviso(pr=False)
        self.escreve('repo/um.txt', 'um')
        lancar.finalizar(tid, 0)
        self.assertTrue(db.msgs('orq-projeto'))
        self.assertFalse(any(e['tipo'] == 'sem-commit' for e in db.eventos()))

    def test_prova_real_verde_vence_falhou_do_executor(self):
        t = self._prova_configurada('echo "# fail 0"\nexit 0\n', 'Pronto\nci-afetados falhou; 22 falhas\n')
        self.assertIn(t['estado'], ('feita', 'aguardando'))

    def test_prova_real_vermelha_bloqueia(self):
        t = self._prova_configurada('echo "# fail 2"\nexit 1\n', 'Pronto\n# fail 0\n')
        self.assertEqual(t['estado'], 'bloqueada')
        self.assertIn('prova do projeto falhou', t['resultado'])

    def test_sem_prova_fail_3_bloqueia(self):
        self.escreve('projetos.json', json.dumps({'projetos': [{'nome': 'meu-app', 'repo': self.remote}]}))
        os.environ['ORQUESTRA_PROJETOS'] = os.path.join(self.tmp, 'projetos.json')
        self.addCleanup(os.environ.pop, 'ORQUESTRA_PROJETOS', None)
        caminho = self.escreve('r112d.md', 'Pronto\n# fail 3\n')
        tid = db.tarefa_nova('Ajuste PR', nivel=3, projeto='meu-app', brief='Pasta: %s; branch: x; PR: 870\n' % self.repo)
        db.tarefa_pegar(tid, 'codex-O%d' % tid, forcar=True)
        with db.conectar() as con:
            con.execute('INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)',
                        (tid, 'leve', 0, self.repo, time.time() - 5, caminho, '', 'read-only'))
        lancar.finalizar(tid, 0)
        self.assertEqual(db.tarefa(tid)['estado'], 'bloqueada')
