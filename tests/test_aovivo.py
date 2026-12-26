import json
import os
import time
import unittest

from orquestra import aovivo, db
from tests.base import Base

PS = "  500     1  0.0 1000  00:20:00 S    /home/x/.local/bin/codex exec -m gpt-6-sol --sandbox s -C /a/b/t9 # T9 — Brief do nove\\012resto\n" \
     "  501   500 %s 2048  00:19:00 S    node worker\n" \
     "  502   501  0.0  512  00:19:00 S    zsh\n"


class TestClassificacao(unittest.TestCase):
    def test_ativa_por_cpu(self):
        self.assertEqual(aovivo.classificar(True, 35.0, 3000)[0], "ativa")

    def test_ativa_por_log_recente_mesmo_sem_cpu(self):
        self.assertEqual(aovivo.classificar(True, 0.0, 60)[0], "ativa")

    def test_travada_cpu_zero_e_log_parado_mais_de_10_min(self):
        e, m = aovivo.classificar(True, 0.0, 11 * 60)
        self.assertEqual(e, "travada")
        self.assertIn("11 min", m)

    def test_quieta_dentro_dos_10_min(self):
        self.assertEqual(aovivo.classificar(True, 0.0, 5 * 60)[0], "quieta")

    def test_pausada_por_stat_t_ou_pelo_agente(self):
        self.assertEqual(aovivo.classificar(True, 0, 9999, "TN")[0], "pausada")
        e, m = aovivo.classificar(True, 50, 1, "S", "esperando decisão do dono")
        self.assertEqual(e, "pausada")
        self.assertIn("esperando decisão", m)

    def test_esperando_o_dono(self):
        self.assertEqual(aovivo.classificar(True, None, 300, aguardando_dono=True)[0], "esperando_dono")

    def test_terminou_e_falhou(self):
        self.assertEqual(aovivo.classificar(False, codigo=0)[0], "terminou")
        e, m = aovivo.classificar(False, codigo=2)
        self.assertEqual(e, "falhou")
        self.assertIn("2", m)

    def test_nao_usa_privilegio_de_administrador(self):
        with open(aovivo.__file__, encoding="utf-8") as f:
            codigo = f.read()
        self.assertNotIn('"sudo"', codigo)
        self.assertNotIn("powermetrics", codigo.replace("Sem privilégio", ""))


class TestArvoreEEtapa(Base):
    def test_arvore_soma_cpu_e_filhos(self):
        rows = aovivo.parse_ps(PS % "40.5")
        arv = aovivo.arvore(rows, 500)
        self.assertEqual({r["pid"] for r in arv}, {500, 501, 502})
        self.assertAlmostEqual(sum(r["cpu"] for r in arv), 40.5)

    def test_etapa_codex_ultimo_exec_e_oculta_segredo(self):
        log = self.escreve("logs/T9.log", "OpenAI Codex\nexec\n/bin/zsh -lc 'curl -H \"Authorization: Bearer abc123\" x'\n succeeded in 3ms:\nmensagem final\n")
        e = aovivo.etapa_codex(log)
        self.assertTrue(e.startswith("exec:"))
        self.assertNotIn("abc123", e)

    def test_etapa_claude_tool_use_pendente(self):
        linhas = [json.dumps({"message": {"role": "assistant", "stop_reason": "tool_use", "content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"description": "rodar testes"}}]}})]
        arq = self.escreve("claude/projects/p/s.jsonl", "\n".join(linhas) + "\n")
        r = aovivo.etapa_claude(arq)
        self.assertEqual(r["etapa"], "Bash: rodar testes")
        self.assertTrue(r["pendente"])
        self.assertFalse(r["aguardando_dono"])

    def test_etapa_claude_aguardando_dono(self):
        arq = self.escreve("claude/projects/p/s.jsonl", json.dumps({"message": {"role": "assistant", "stop_reason": "end_turn", "content": [
            {"type": "text", "text": "Pronto. Quer que eu publique?"}]}}) + "\n")
        r = aovivo.etapa_claude(arq)
        self.assertTrue(r["aguardando_dono"])
        self.assertIn("publique", r["etapa"])


class TestAmostrador(Base):
    def setUp(self):
        super().setUp()
        os.environ["ORQUESTRA_SEM_NOTIFICAR"] = "1"

    def tearDown(self):
        os.environ.pop("ORQUESTRA_SEM_NOTIFICAR", None)
        super().tearDown()

    def test_ativa_depois_travada_gera_alerta_uma_vez(self):
        log = self.escreve("logs/T9.log", "exec\nls\n")
        am = aovivo.Amostrador()
        r = am.amostrar(PS % "30.0", sessoes=[], buscar_energia=False)
        it = r["itens"][0]
        self.assertEqual((it["estado"], it["cpu"], it["processos"]), ("ativa", 30.0, 3))
        self.assertEqual(it["energia"]["estimativa"], True)
        antigo = time.time() - 15 * 60
        os.utime(log, (antigo, antigo))
        r = am.amostrar(PS % "0.0", sessoes=[], buscar_energia=False)
        self.assertEqual(r["itens"][0]["estado"], "travada")
        am.amostrar(PS % "0.0", sessoes=[], buscar_energia=False)
        alertas = [m for m in db.msgs("orquestrador") if "TRAVADA" in m["texto"]]
        self.assertEqual(len(alertas), 1)
        self.assertIn('confira log e última etapa antes de relançar', alertas[0]['texto'])
        self.assertTrue([e for e in db.eventos() if e["tipo"] == "alerta"])
        self.assertEqual(am.ultima["resumo"]["travada"], 1)

    def test_processo_que_sai_com_codigo_vira_falhou(self):
        log = self.escreve("logs/T9.log", "exec\nls\nT9 exit 2\n")
        am = aovivo.Amostrador()
        am.amostrar(PS % "30.0", sessoes=[], buscar_energia=False)
        r = am.amostrar("", sessoes=[], buscar_energia=False)
        self.assertEqual(r["itens"][0]["estado"], "falhou")
        self.assertIn("2", r["itens"][0]["motivo"])
        self.assertTrue([m for m in db.msgs("orquestrador") if "FALHOU" in m["texto"]])

    def test_eta_pela_media_das_feitas_do_mesmo_nivel(self):
        for _ in range(2):
            t = db.tarefa_nova("x", nivel=2)
            db.tarefa_pegar(t, "a")
            with db.conectar() as con:
                con.execute("UPDATE tarefas SET iniciado=?, concluido=?, estado='feita' WHERE id=?", (time.time() - 1000, time.time() - 400, t))
        self.assertAlmostEqual(db.duracao_media(2), 600, delta=2)
        self.assertIsNone(db.duracao_media(1))
        t = db.tarefa_nova("em curso", nivel=2)
        db.tarefa_pegar(t, "T9")
        self.escreve("logs/T9.log", "exec\nls\n")
        r = aovivo.Amostrador().amostrar(PS % "10.0", sessoes=[], buscar_energia=False)
        self.assertTrue(r["itens"][0]["eta_texto"].startswith("em ~") or r["itens"][0]["eta_texto"] == "passou da média")
        self.assertEqual(r["itens"][0]["tarefa_id"], t)

    def test_tarefa_que_sumiu_do_banco_nao_derruba_a_coleta(self):
        am = aovivo.Amostrador()
        self.escreve("logs/T9.log", "exec\nls\n\nT9 exit 0\n")
        t = db.tarefa_nova("x"); db.tarefa_pegar(t, "T9")
        am.amostrar(PS % "30.0", sessoes=[], buscar_energia=False)
        with db.conectar() as con:
            con.execute("DELETE FROM tarefas")
        r = am.amostrar("", sessoes=[], buscar_energia=False)       # o processo sumiu e a tarefa também
        self.assertEqual(r["itens"][0]["estado"], "terminou")

    def test_tarefa_pausada_pelo_agente(self):
        t = db.tarefa_nova("x")
        db.tarefa_pegar(t, "T9")
        db.tarefa_pausar(t, "aguarda o dono")
        self.escreve("logs/T9.log", "exec\nls\n")
        r = aovivo.Amostrador().amostrar(PS % "50.0", sessoes=[], buscar_energia=False)
        self.assertEqual(r["itens"][0]["estado"], "pausada")


if __name__ == "__main__":
    unittest.main()


class TestSessaoArquivada(Base):
    """Sessão arquivada no app não vira cartão: a rodada do arquivador termina em archive_session("self") sem resultado
    e a Queima Neem parou numa ferramenta; ambas apareciam "Travada" por até 2 h (08/11)."""

    def _sessao(self, cli, app=None):
        linha = json.dumps({"message": {"role": "assistant", "stop_reason": "tool_use", "content": [
            {"type": "tool_use", "id": "t1", "name": "mcp__ccd_session_mgmt__archive_session", "input": {}}]}})
        arq = self.escreve("claude/projects/p/%s.jsonl" % cli, linha + "\n")
        antigo = time.time() - 30 * 60
        os.utime(arq, (antigo, antigo))
        if app is not None:
            self.escreve("app/a/b/local_%s.json" % cli[:6], json.dumps(dict(app, cliSessionId=cli)))
        return {"id": cli[:8], "titulo": cli, "projeto": "p", "arquivo": arq, "id_completo": cli, "modelo": "claude-opus-5-5", "nivel": 3}

    def test_arquivada_e_rodada_do_arquivador_ficam_fora_e_viva_continua(self):
        sessoes = [self._sessao("aaaaaaaa-arquivada", {"isArchived": True}),
                   self._sessao("bbbbbbbb-arquivador", {"isArchived": False, "scheduledTaskId": "orquestra-arquivador"}),
                   self._sessao("cccccccc-viva", {"isArchived": False}),
                   self._sessao("dddddddd-sem-app")]
        r = aovivo.Amostrador().amostrar("", sessoes=sessoes, buscar_energia=False)
        ids = sorted(i["id_completo"] for i in r["itens"] if i.get("id_completo"))
        self.assertEqual(ids, ["cccccccc-viva", "dddddddd-sem-app"])
        self.assertTrue(all(i["estado"] == "terminou" for i in r["itens"]))      # sem processo vivo não é travada (10/11)


class TestSessaoClaudeComProcesso(Base):
    """Cartão de sessão Claude mostrava CPU/memória/energia "—": a sessão entrava sem PID (08/11).
    O Claude Code grava ~/.claude/sessions/<pid>.json com o sessionId; dali sai o processo da sessão."""

    def test_cpu_e_memoria_do_processo_da_sessao_e_sem_processo_quando_parada(self):
        viva, parada = "11111111-viva", "22222222-parada"
        sessoes = []
        for cli in (viva, parada):
            arq = self.escreve("claude/projects/p/%s.jsonl" % cli, json.dumps({"message": {"role": "user", "content": "oi"}}) + "\n")
            sessoes.append({"id": cli[:8], "titulo": cli, "projeto": "p", "arquivo": arq, "id_completo": cli, "modelo": "claude-opus-5-5", "nivel": 3})
        self.escreve("claude/sessions/700.json", json.dumps({"pid": 700, "sessionId": viva}))
        self.escreve("claude/sessions/701.json", json.dumps({"pid": 701, "sessionId": parada}))   # processo 701 já saiu
        ps = "  700     1 12.5 204800  00:10:00 S    /x/claude.app/Contents/MacOS/claude --output-format stream-json\n" \
             "  710   700  2.5 102400  00:01:00 S    zsh -c npm test\n"
        am = aovivo.Amostrador()
        am.energia_ok, am.energia = True, {700: 4.0, 710: 1.5}          # o que o `top` mediria
        r = am.amostrar(ps, sessoes=sessoes, buscar_energia=False)
        it = {i["id_completo"]: i for i in r["itens"] if i.get("id_completo")}
        self.assertEqual((it[viva]["pid"], it[viva]["cpu"], it[viva]["rss_mb"], it[viva]["processos"]), (700, 15.0, 300, 2))
        self.assertEqual(it[viva]["energia"], {"valor": 5.5, "estimativa": False})
        self.assertIsNone(it[parada]["cpu"])
        self.assertTrue(it[parada]["sem_processo"])
        self.assertFalse(it[viva].get("sem_processo"))


class TestTarefaComPid(Base):
    """Tarefa "pega" com PID vinculado (ex.: rodada do vigia) mostrava CPU e memória "—" com o processo vivo (08/11)."""

    def test_cpu_e_memoria_da_arvore_do_pid_vinculado(self):
        t = db.tarefa_nova("rodada", nivel=0, projeto="script")
        db.tarefa_pegar(t, "script-x")
        db.tarefa_vincular(t, pid=800)
        ps = "  800     1  7.0 51200  00:02:00 S    node --test a.js\n" \
             "  801   800  3.0 51200  00:01:00 S    node filho\n"
        r = aovivo.Amostrador().amostrar(ps, sessoes=[], buscar_energia=False)
        it = next(i for i in r["itens"] if i["tarefa_id"] == t)
        self.assertEqual((it["pid"], it["cpu"], it["rss_mb"], it["processos"]), (800, 10.0, 100, 2))


class TestTurnoConcluidoNaoEsperaODono(Base):
    """Executor que terminou o turno com relatório ("completed") aparecia "Esperando o dono" (08/11). Só espera quem o app
    marca como bloqueado / com ação pendente; o resto é "Terminou"."""

    def _sessao(self, cli, resumo):
        linha = json.dumps({"message": {"role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "Rodei os briefs."}]}})
        arq = self.escreve("claude/projects/p/%s.jsonl" % cli, linha + "\n")
        antigo = time.time() - 30 * 60
        os.utime(arq, (antigo, antigo))
        self.escreve("app/a/b/local_%s.json" % cli[:6], json.dumps({"cliSessionId": cli, "isArchived": False, "postTurnSummary": resumo}))
        return {"id": cli[:8], "titulo": cli, "projeto": "p", "arquivo": arq, "id_completo": cli, "modelo": "claude-opus-5-5", "nivel": 3}

    def test_completed_termina_e_blocked_espera(self):
        sessoes = [self._sessao("aaaaaaaa-feito", {"status_category": "completed", "needs_action": ""}),
                   self._sessao("bbbbbbbb-pergunta", {"status_category": "blocked", "needs_action": "decidir X"})]
        r = aovivo.Amostrador().amostrar("", sessoes=sessoes, buscar_energia=False)
        est = {i["id_completo"]: i["estado"] for i in r["itens"] if i.get("id_completo")}
        self.assertEqual(est, {"aaaaaaaa-feito": "terminou", "bbbbbbbb-pergunta": "esperando_dono"})


class TestSegundoPlanoVivo(Base):
    """Executor de briefs terminou o turno mas deixou subagente rodando (09/11): é Ativa e nunca arquivável."""
    CLI = "cccccccc-executor"
    PS = "  900     1  0.0 90000  01:00:00 S    claude\n  901   900 80.0 90000  00:30:00 S    node subagente\n"

    def _monta(self):
        from orquestra import trabalhos
        self.escreve("claude/sessions/900.json", json.dumps({"sessionId": self.CLI, "pid": 900}))
        linha = json.dumps({"message": {"role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "Disparei."}]}})
        arq = self.escreve("claude/projects/p/%s.jsonl" % self.CLI, linha + "\n")
        os.utime(arq, (time.time() - 3600,) * 2)
        self.escreve("app/a/b/local_cccccc.json", json.dumps({
            "sessionId": "local_cccccc", "cliSessionId": self.CLI, "title": "Executor de briefs", "isArchived": False,
            "postTurnSummary": {"status_category": "completed", "needs_action": ""}}))
        antigos = (trabalhos.pr_info, trabalhos.deploys)
        trabalhos.pr_info, trabalhos.deploys = (lambda *a, **k: None), (lambda *a, **k: [])
        self.addCleanup(lambda: (setattr(trabalhos, "pr_info", antigos[0]), setattr(trabalhos, "deploys", antigos[1])))
        return {"id": "cccccccc", "titulo": "Executor de briefs", "projeto": "p", "arquivo": arq, "id_completo": self.CLI, "modelo": "m", "nivel": 1}

    def test_turno_encerrado_com_filho_vivo_e_ativa_e_nao_arquivavel(self):
        from orquestra import trabalhos
        s = self._monta()
        os.environ["ORQUESTRA_PS"] = self.PS
        it = next(i for i in aovivo.Amostrador().amostrar(self.PS, sessoes=[s], buscar_energia=False)["itens"] if i.get("id_completo") == self.CLI)
        self.assertEqual(it["estado"], "ativa")
        self.assertIn("segundo plano", it["motivo"])
        (t,) = [t for t in trabalhos.status()["trabalhos"] if t["cli"] == self.CLI]
        self.assertEqual(t["estado"], "rodando")
        self.assertFalse(t["arquivar"])

    def test_sem_filho_vivo_continua_terminou_e_arquivavel(self):
        from orquestra import trabalhos
        s = self._monta()
        ps = "  900     1  0.0 90000  01:00:00 S    claude\n"
        os.environ["ORQUESTRA_PS"] = ps
        it = next(i for i in aovivo.Amostrador().amostrar(ps, sessoes=[s], buscar_energia=False)["itens"] if i.get("id_completo") == self.CLI)
        self.assertEqual(it["estado"], "terminou")
        (t,) = [t for t in trabalhos.status()["trabalhos"] if t["cli"] == self.CLI]
        self.assertEqual(t["estado"], "terminado")


class TestTarefaAbandonada(Base):
    """Tarefa 'pega' sem pulso nem processo há horas (caça-bugs registrou e nunca fechou) saía como Quieta para sempre (09/11)."""

    def _pega(self, titulo, horas):
        t = db.tarefa_nova(titulo, nivel=2, projeto="p")
        db.tarefa_pegar(t, "caca-bugs")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET iniciado=?, atualizado=? WHERE id=?", (time.time() - horas * 3600, time.time() - horas * 3600, t))
        return t

    def test_antiga_sai_do_ao_vivo_e_vai_para_abandonadas_sem_apagar(self):
        velha, nova = self._pega("N18-anuncios-de-teste", 5), self._pega("N15-recente", 0.2)
        r = aovivo.Amostrador().amostrar("", sessoes=[], buscar_energia=False)
        ids = {i.get("tarefa_id") for i in r["itens"]}
        self.assertNotIn(velha, ids)
        self.assertIn(nova, ids)
        self.assertEqual([a["tarefa_id"] for a in r["abandonadas"]], [velha])
        self.assertEqual(db.tarefa(velha)["estado"], "pega")      # registro intacto


class TestSegundoPlanoPeloTranscript(Base):
    """Executor com Agent/Monitor/Bash em segundo plano sem notificação de conclusão segue Ativa, seja qual for a CPU (09/11)."""
    CLI = "dddddddd-executor"

    def _transcrito(self, *linhas):
        def uso(i, nome, inp):
            return {"message": {"role": "assistant", "content": [{"type": "tool_use", "id": i, "name": nome, "input": inp}]}}

        def res(i, txt):
            return {"message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": i, "content": [{"type": "text", "text": txt}]}]}}

        def notif(i):
            return {"type": "queue-operation", "operation": "enqueue", "content": "<task-notification>\n<task-id>x</task-id>\n<tool-use-id>%s</tool-use-id>\n<status>completed</status>\n</task-notification>" % i}
        fim = {"message": {"role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "Disparei."}]}}
        mapa = {"uso": uso, "res": res, "notif": notif}
        objs = [mapa[l[0]](*l[1:]) for l in linhas] + [fim]
        arq = self.escreve("claude/projects/p/%s.jsonl" % self.CLI, "\n".join(json.dumps(o) for o in objs) + "\n")
        os.utime(arq, (time.time() - 3600,) * 2)
        self.escreve("app/a/b/local_dddddd.json", json.dumps({"cliSessionId": self.CLI, "isArchived": False,
                                                              "postTurnSummary": {"status_category": "completed", "needs_action": ""}}))
        return arq

    def _estado(self, arq):
        s = {"id": "dddddddd", "titulo": "Executor", "projeto": "p", "arquivo": arq, "id_completo": self.CLI, "modelo": "m", "nivel": 1}
        return next(i for i in aovivo.Amostrador().amostrar("", sessoes=[s], buscar_energia=False)["itens"] if i.get("id_completo") == self.CLI)["estado"]

    def test_agent_assincrono_sem_notificacao_e_ativa(self):
        arq = self._transcrito(("uso", "T1", "Agent", {"description": "x"}), ("res", "T1", "Async agent launched successfully. agentId: a1"))
        self.assertEqual(self._estado(arq), "ativa")

    def test_notificacao_de_conclusao_encerra(self):
        arq = self._transcrito(("uso", "T1", "Agent", {}), ("res", "T1", "Async agent launched successfully."), ("notif", "T1"))
        self.assertEqual(self._estado(arq), "terminou")

    def test_monitor_e_bash_em_segundo_plano_sem_fim_sao_ativa(self):
        self.assertEqual(self._estado(self._transcrito(("uso", "M1", "Monitor", {"command": "tail"}))), "ativa")
        self.assertEqual(self._estado(self._transcrito(("uso", "B1", "Bash", {"command": "x", "run_in_background": True}))), "ativa")

    def test_agent_em_primeiro_plano_ja_resolvido_nao_conta(self):
        arq = self._transcrito(("uso", "T1", "Agent", {}), ("res", "T1", "relatório final"))
        self.assertEqual(self._estado(arq), "terminou")


class TestMortaNaoPedeAcao(Base):
    """10/11: sessão sem processo não é 'esperando dono' (sem janela de app) nem 'travada' (travada = processo vivo sem progresso)."""
    PS_VIVO = "  900     1  0.0 90000  01:00:00 S    claude\n"

    def _roda(self, cli, texto, com_app, vivo=False, extra=None, stop="end_turn", idade=3000):
        msg = {"role": "assistant", "stop_reason": stop, "content": [{"type": "text", "text": texto}]}
        linha = json.dumps(dict({"message": msg}, **(extra or {})))
        arq = self.escreve("claude/projects/p/%s.jsonl" % cli, linha + "\n")
        os.utime(arq, (time.time() - idade,) * 2)
        if com_app:
            self.escreve("app/a/b/local_x.json", json.dumps({"sessionId": "local_x", "cliSessionId": cli, "title": "Janela", "isArchived": False,
                                                             "postTurnSummary": {"status_category": "blocked", "needs_action": "decidir X"}}))
        if vivo:
            self.escreve("claude/sessions/900.json", json.dumps({"sessionId": cli, "pid": 900}))
        s = {"id": cli[:8], "titulo": cli, "projeto": "p", "arquivo": arq, "id_completo": cli, "modelo": "m", "nivel": 1}
        ps = self.PS_VIVO if vivo else ""
        return next(i for i in aovivo.Amostrador().amostrar(ps, sessoes=[s], buscar_energia=False)["itens"] if i.get("id_completo") == cli)

    def test_sem_janela_de_app_e_sem_processo_termina_em_vez_de_esperar_dono(self):
        it = self._roda("eeeeeeee-headless", "pronto", com_app=False)
        self.assertEqual(it["estado"], "terminou")

    def test_sessao_do_app_com_janela_que_terminou_o_turno_espera_o_dono(self):
        it = self._roda("ffffffff-janela", "posso seguir?", com_app=True)
        self.assertEqual(it["estado"], "esperando_dono")

    def test_morte_por_erro_de_api_sem_processo_vira_falhou(self):
        it = self._roda("99999999-rede", "API Error: Can't reach the API server (ENOTFOUND)", com_app=True, stop="stop_sequence",
                        extra={"isApiErrorMessage": True}, idade=42 * 60)
        self.assertEqual(it["estado"], "falhou")
        self.assertEqual(it["motivo"], "caiu por erro de rede; rodadas seguintes da mesma tarefa seguem")

    def test_processo_vivo_sem_progresso_continua_travada(self):
        it = self._roda("88888888-viva", "rodando", com_app=True, vivo=True, stop="tool_use", idade=42 * 60)
        self.assertEqual(it["estado"], "travada")

    def test_rodada_agendada_de_titulo_orquestrador_que_morreu_vira_arquivavel_no_status(self):
        from orquestra import trabalhos
        cli = "77777777-rodada"
        self._roda(cli, "API Error: Can't reach the API server (ENOTFOUND)", com_app=False, stop="stop_sequence",
                   extra={"isApiErrorMessage": True}, idade=42 * 60)
        self.escreve("app/a/b/local_77.json", json.dumps({"sessionId": "local_77", "cliSessionId": cli, "title": "Orquestrador Meu App (a cada 10 min)",
                                                          "isArchived": False, "scheduledTaskId": "orquestrador-meu-app"}))
        antigos = (trabalhos.pr_info, trabalhos.deploys)
        trabalhos.pr_info, trabalhos.deploys = (lambda *a, **k: None), (lambda *a, **k: [])
        self.addCleanup(lambda: (setattr(trabalhos, "pr_info", antigos[0]), setattr(trabalhos, "deploys", antigos[1])))
        self.addCleanup(setattr, trabalhos, "OCIOSO_SEM_PR_S", trabalhos.OCIOSO_SEM_PR_S)
        trabalhos.OCIOSO_SEM_PR_S = 0       # o teste é da regra "orquestrador morto", não da espera de 12 h sem PR
        (t,) = [t for t in trabalhos.status()["trabalhos"] if t["cli"] == cli]
        self.assertTrue(t["arquivar"], t["arquivar_motivo"])


class TestPermissaoNaoETravada(Base):
    """Consolidação semanal (22/11, 29/11) parou 49 min no pedido de permissão do 1º Bash e virou alerta TRAVADA."""

    def _rodar(self, ps_filho):
        cli = "33333333-permissao"
        arq = self.escreve("claude/projects/p/%s.jsonl" % cli, json.dumps({"message": {"role": "assistant", "stop_reason": "tool_use", "content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"description": "backup da memória"}}]}}) + "\n")
        antigo = time.time() - 40 * 60
        os.utime(arq, (antigo, antigo))
        self.escreve("claude/sessions/800.json", json.dumps({"pid": 800, "sessionId": cli}))
        ps = "  800     1  0.0 204800  02:00:00 S    /x/claude.app/Contents/MacOS/claude\n" \
             "  801   800  0.0 10240  02:00:00 S    node mcp-server\n" + ps_filho
        sess = [{"id": cli[:8], "titulo": cli, "projeto": "p", "arquivo": arq, "id_completo": cli, "modelo": "claude-opus-5-5", "nivel": 3}]
        r = aovivo.Amostrador().amostrar(ps, sessoes=sess, buscar_energia=False)
        return next(i for i in r["itens"] if i.get("id_completo") == cli)

    def test_bash_sem_processo_novo_espera_permissao(self):
        it = self._rodar("")
        self.assertEqual(it["estado"], "esperando_dono")
        self.assertIn("permissão", it["motivo"])

    def test_bash_com_processo_rodando_continua_travada(self):
        it = self._rodar("  802   800  0.0 1024  39:50 S    zsh -c sleep 9999\n")
        self.assertEqual(it["estado"], "travada")
