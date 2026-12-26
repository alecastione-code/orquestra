import io
import json
import os
import time
import unittest
from datetime import datetime

from orquestra import cli, db, melhorias
from tests.base import Base


def orq(*a):
    out = io.StringIO()
    return cli.main(list(a), out), out.getvalue()


def bash(cmd, i=[0]):
    i[0] += 1
    return json.dumps({"message": {"role": "assistant", "content": [{"type": "tool_use", "id": "b%d" % i[0], "name": "Bash", "input": {"command": cmd}}]}}) + "\n"


class TestFecharLimpaDecisao(Base):
    def test_feita_e_recusar_tiram_o_cartao_de_precisa_de_voce(self):
        for i, (fechar, estado) in enumerate(((melhorias.feita, "feita"), (melhorias.recusar, "recusada"))):
            with db.conectar() as con:
                melhorias._sugestao_unica(con, "teste:%d" % i, "p", "q")
                mid = con.execute("SELECT id FROM melhorias WHERE chave=?", ("teste:%d" % i,)).fetchone()["id"]
                con.execute("UPDATE melhorias SET estado='aprovada', decisao_dono='tarefa aguardando revisão' WHERE id=?", (mid,))
            fechar(mid)
            m = melhorias._get(mid)
            self.assertEqual((m["estado"], m["decisao_dono"]), (estado, ""))


class TestHeuristicas(Base):
    def chaves(self, periodo="dia"):
        melhorias.analisar(periodo)
        return {m["chave"].split(":")[0] for m in melhorias.lista()}

    def test_comando_repetido_10x_em_duas_sessoes_e_segredo_redigido(self):
        cmd = 'curl -s -H "Authorization: Bearer SEGREDO123" https://x/api/pedidos'
        self.escreve("claude/projects/p/s.jsonl", bash(cmd) * 5 + bash("ls") * 5)
        self.escreve("claude/projects/p/t.jsonl", bash(cmd) * 5)
        melhorias.analisar()
        ms = melhorias.lista()
        rep = [m for m in ms if m["chave"].startswith("repetido-cmd")]
        self.assertEqual(len(rep), 1)
        self.assertNotIn("SEGREDO123", json.dumps(ms))  # nunca persiste segredo
        self.assertIn("10 vezes", rep[0]["evidencia"])

    def test_tarefa_repetida_3x(self):
        for i in range(3):
            db.tarefa_nova("Conferir fila %d no ar" % i, nivel=1)
        self.assertIn("repetido-tarefa", self.chaves())

    def test_tarefas_geradas_por_maquina_nao_sao_repeticao(self):
        for _ in range(3):
            db.tarefa_nova("Melhoria #1: X", nivel=1)
            db.tarefa_nova("Revisão cruzada gpt-6-luna do PR 9", nivel=1)
            db.tarefa_nova("Conferir fila no ar", nivel=1)
        repetidas = [m for m in melhorias.analisar() if m["chave"].startswith("repetido-tarefa:")]
        self.assertEqual(len(repetidas), 1)
        self.assertEqual(repetidas[0]["evidencia"], "título normalizado: “conferir fila no ar” (3 vezes no período)")

    def test_rodadas_numeradas_do_mesmo_trabalho_nao_sao_repeticao(self):
        for i in range(3):
            db.tarefa_nova("dose-reserva-%d" % i, nivel=1)
            db.tarefa_nova("dose-reserva-%d (#522)" % i, nivel=1)
        self.assertNotIn("repetido-tarefa", self.chaves())

    def test_gate_do_ci_nao_e_tarefa_criada_a_mao(self):
        for i in range(3):
            db.tarefa_nova("Gate #%d · testes 1/2 · máquina 2 · 2ª tentativa" % i, nivel=1, projeto="gate")
        self.assertNotIn("repetido-tarefa", self.chaves())

    def test_comando_apos_atribuicoes_e_contado(self):
        cmd = "curl -s https://x/api/pedidos?status=aberto"
        self.escreve("claude/projects/p/s.jsonl", bash("L=x; F=y && " + cmd) * 5)
        self.escreve("claude/projects/p/t.jsonl", bash("L=x; F=y && " + cmd) * 5)
        rep = [m for m in melhorias.analisar() if m["chave"].startswith("repetido-cmd:")]
        self.assertEqual([m["chave"] for m in rep], ["repetido-cmd:" + cmd])

    def test_comando_orq_nao_vira_sugestao_de_atalho(self):
        self.escreve("claude/projects/p/s.jsonl", bash("orq status --json --sem-fixadas") * 5 + bash("~/.local/bin/orq tarefa feita 12 --resultado ok") * 5)
        self.assertNotIn("repetido-cmd", self.chaves())

    def test_so_atribuicoes_nao_contam_como_comando(self):
        self.escreve("claude/projects/p/s.jsonl", bash("L=/caminho/bastante/longo/para/arquivo; F=/outro/caminho") * 3)
        self.assertNotIn("repetido-cmd", self.chaves())

    def test_espera_sem_vigia_quando_dono_pergunta_estado(self):
        db.msg("dono", "orquestrador", "como está o T477? já terminou?")
        self.assertIn("espera-sem-vigia", self.chaves())

    def test_tarefa_barata_que_voltou_2x(self):
        ids = [db.tarefa_nova("x%d" % i, nivel=1) for i in range(2)]
        with db.conectar() as con:
            for tid in ids:
                for n in range(2):
                    con.execute("INSERT INTO pr_retornos(pr,origem,motivo,dia,tarefa_id,quando) VALUES (?,?,?,?,?,?)",
                                (tid, "ajuste", "volta %d" % n, "hoje", tid, time.time()))
        ms = {m["chave"] for m in (melhorias.analisar() or [])}
        self.assertTrue(any(k.startswith("voltou2:") for k in ms))

    def test_tarefa_cara_bracal(self):
        db.tarefa_nova("varrer logs do mês", nivel=3, tipo="leitura")
        self.assertIn("caro-bracal", self.chaves())

    def test_skill_nunca_usada(self):
        for n in ("a", "b", "c", "d"):
            self.escreve("agents/%s/SKILL.md" % n, "---\nname: %s\ndescription: faz %s\n---\n" % (n, n))
            os.symlink(os.path.join(self.tmp, "agents", n), os.path.join(self.env["ORQUESTRA_SKILLS"], n))
        uso = json.dumps({"message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "a"}}]}}) + "\n"
        self.escreve("claude/projects/p/s.jsonl", uso)
        melhorias.analisar()
        m = [x for x in melhorias.lista() if x["chave"] == "skills-sem-uso"][0]
        self.assertIn("b, c, d", m["evidencia"])
        self.assertNotIn("a,", m["evidencia"])

    def test_cota_fora_do_ritmo(self):
        agora = time.time()
        with db.conectar() as con:
            con.execute("INSERT INTO cotas(agente,usado_pct,renova_em,fonte,lido_em) VALUES ('codex',50,?, 'x',?)", (agora + 3 * 86400, agora - 90000))
        db.cota_registrar("codex", 70, agora + 3 * 86400)
        self.assertIn("cota-ritmo", self.chaves())

    def test_travamento_e_gate_repetido(self):
        with db.conectar() as con:
            db.evento(con, "alerta", "TRAVADA codex:1 — x")
            db.evento(con, "alerta", "GATE FALHOU no PR #5 (qa/x): Release tests 1/2 · teste: soma apelido")
            db.evento(con, "alerta", "GATE FALHOU no PR #6 (fix/y): Release tests 1/2 · teste: soma apelido")
        ch = self.chaves()
        self.assertIn("travamentos", ch)
        self.assertIn("gate", ch)

    def test_gate_usa_projeto_da_tarefa_do_pr(self):
        db.tarefa_nova("Consertar PR #42", projeto="outro-projeto")
        with db.conectar() as con:
            for _ in range(2):
                db.evento(con, "alerta", "GATE FALHOU no PR #42 (fix/x): lint")
        gate = next(s for s in melhorias.h_travamentos_e_gates(*melhorias._janela("dia")) if s["chave"].startswith("gate:"))
        self.assertEqual(gate["projeto"], "outro-projeto")

    def test_suite_generica_sem_teste_nao_agrupa(self):  # #187: "mesmo motivo 3×" era só o nome do job
        with db.conectar() as con:
            for n in (5, 6, 7):
                db.evento(con, "alerta", "GATE FALHOU no PR #%d (qa/x): Release tests 2/2" % n)
            db.evento(con, "alerta", "GATE FALHOU no PR #8 (qa/x): lint")
            db.evento(con, "alerta", "GATE FALHOU no PR #9 (qa/x): lint")
        gates = [m for m in melhorias.analisar() if m["chave"].startswith("gate:")]
        self.assertEqual([m["chave"] for m in gates], ["gate:lint"])

    def test_correcao_do_dono_vira_sugestao_e_segredo_nao_vaza(self):
        self.escreve("claude/projects/p/memory/regra.md", "---\nname: regra-x\ndescription: sempre conferir token=ABC999 no ar\nmetadata:\n  type: feedback\n---\ncorpo\n")
        melhorias.analisar()
        ms = melhorias.lista()
        self.assertTrue([m for m in ms if m["chave"].startswith("feedback")])
        self.assertNotIn("ABC999", json.dumps(ms))

    def test_nao_duplica_na_segunda_analise(self):
        db.msg("dono", "orquestrador", "status?")
        self.assertIn("espera-sem-vigia", {m["chave"] for m in melhorias.analisar()})
        self.assertEqual(len(melhorias.analisar()), 0)


class TestCicloDaMelhoria(Base):
    def nova(self):
        orq("melhoria", "nova", "--problema", "Vigia sem aviso em produção", "--proposta", "criar avisador", "--executor", "Haiku", "--ganho", "tempo")
        return melhorias.lista()[0]

    def test_aprovar_cria_tarefa_no_nivel_do_executor(self):
        m = self.nova()
        _, saida = orq("melhoria", "aprovar", str(m["id"]))
        t = db.tarefa(melhorias._get(m["id"])["tarefa_id"])
        self.assertEqual((t["nivel"], t["estado"], t["projeto"]), (1, "bloqueada", "orquestra"))   # sem codex nos testes: não lançou, espera o dono
        self.assertEqual(t["espera"], "dono")
        self.assertIn("criar avisador", t["brief"])
        self.assertEqual(melhorias._get(m["id"])["estado"], "aprovada")
        self.assertEqual(orq("melhoria", "aprovar", str(m["id"]))[0], 1)  # não aprova duas vezes
        orq("melhoria", "feita", str(m["id"]))
        self.assertEqual(melhorias._get(m["id"])["estado"], "feita")

    def test_recusar_nao_cria_tarefa(self):
        m = self.nova()
        orq("melhoria", "recusar", str(m["id"]))
        self.assertEqual(melhorias._get(m["id"])["estado"], "recusada")
        self.assertEqual(db.tarefas(), [])

    def test_lista_cli_json(self):
        self.nova()
        self.assertEqual(json.loads(orq("melhorias", "lista", "--json")[1])[0]["estado"], "sugerida")


class TestRegraDeDecisao(Base):
    def test_feedback_de_outro_projeto_encaminha_sem_lancar(self):
        from unittest import mock
        from tests.base import PROJETO_TESTE
        pasta = os.path.join(self.tmp, "loja-exemplo")
        with open(self.env["ORQUESTRA_PROJETOS"], "w") as f:
            json.dump({"projetos": [dict(PROJETO_TESTE, nome="loja-exemplo", pasta=pasta,
                                         tarefa_orquestrador="orquestrador-loja-exemplo")]}, f)
        codificada = os.path.abspath(pasta).replace(os.sep, "-")
        self.escreve("claude/projects/%s/memory/regra.md" % codificada,
                     "---\nname: regra\ndescription: corrigir regra\nmetadata:\n  type: feedback\n---\n")
        with mock.patch("orquestra.lancar.lancar", side_effect=AssertionError("lançou no Orquestra")):
            melhorias.analisar()
            m = next(x for x in melhorias.lista() if x["chave"] == "feedback:regra")
            self.assertEqual(melhorias.relancar(), [])
        t = db.tarefa(m["tarefa_id"])
        self.assertEqual((m["projeto"], t["projeto"], t["estado"]), ("loja-exemplo", "loja-exemplo", "bloqueada"))
        self.assertIn("encaminhada ao orquestrador de loja-exemplo", t["pausa"])
        self.assertTrue(any("melhoria #%d encaminhada a loja-exemplo" % m["id"] in e["texto"] for e in db.eventos()))
        self.assertTrue(db.msgs("orquestrador-loja-exemplo"))

    def test_migracao_identifica_feedback_e_gate_abertos(self):
        import sqlite3
        from tests.base import PROJETO_TESTE
        pasta = os.path.join(self.tmp, "loja-exemplo")
        with open(self.env["ORQUESTRA_PROJETOS"], "w") as f:
            json.dump({"projetos": [dict(PROJETO_TESTE, nome="loja-exemplo", pasta=pasta)]}, f)
        codificada = os.path.abspath(pasta).replace(os.sep, "-")
        self.escreve("claude/projects/%s/memory/regra.md" % codificada, "---\nname: regra\nmetadata:\n  type: feedback\n---\n")
        db.conectar().close()
        raw = sqlite3.connect(self.env["ORQUESTRA_DB"])
        raw.execute("ALTER TABLE melhorias RENAME TO melhorias_antigas")
        raw.execute("CREATE TABLE melhorias AS SELECT id, chave, problema, evidencia, proposta, ganho, custo, executor, risco, prioridade, estado, tarefa_id, origem, criado, atualizado, metrica, linha_base, linha_base_em, meta, efeito, efeito_valor, efeito_em, aplicado_em, evidencia_aplicacao, efeito_nota FROM melhorias_antigas")
        for i, chave in enumerate(("feedback:regra", "gate:falha", "repetido-cmd:x"), 1):
            raw.execute("INSERT INTO melhorias(id,chave,problema,estado,prioridade,criado,atualizado) VALUES (?,?,?,'aprovada',0,1,1)", (i, chave, chave))
        raw.commit(); raw.close()
        self.assertEqual({m["chave"]: m["projeto"] for m in melhorias.lista()},
                         {"feedback:regra": "loja-exemplo", "gate:falha": "loja-exemplo", "repetido-cmd:x": "orquestra"})

    def test_risco_alto_vai_para_o_dono_e_baixo_e_aplicado(self):
        base = dict(chave="k", evidencia="", ganho="", custo="baixo", executor="Sonnet", prioridade=1)
        casos = {"alto": ["Ajustar o preço dos anúncios", "Mudar Ads da loja", "Corrigir em produção", "Dar permissão ao agente",
                          "Guardar o token no brief", "Apagar logs antigos", "Desativar skill X", "Mudar o jeito do dono trabalhar"],
                 "baixo": ["Criar avisador de gate", "Adicionar campo ao brief", "Script para trabalho repetido", "Ajustar o cérebro com evidência", "Atualizar docs"]}
        for esperado, textos in casos.items():
            for t in textos:
                s = dict(base, problema=t, proposta=t, risco="baixo")
                self.assertEqual(melhorias.classificar_risco(s), esperado, t)
                self.assertEqual(melhorias.decidir(s), "sugerida" if esperado == "alto" else "aprovada", t)
        self.assertEqual(melhorias.classificar_risco(dict(base, problema="x", proposta="y", risco="alto")), "alto")  # marcação explícita vence

    def test_baixo_risco_e_aplicado_na_hora_com_tarefa_aviso_e_mensagem(self):
        orq("melhoria", "nova", "--problema", "Criar avisador de gate", "--proposta", "script que avisa", "--executor", "Sonnet")
        m = melhorias.lista()[0]
        self.assertEqual((m["estado"], m["risco"]), ("aprovada", "baixo"))
        self.assertEqual(db.tarefa(m["tarefa_id"])["estado"], "bloqueada")      # codex ausente: cai em "esperando o dono", não fica muda
        self.assertTrue([e for e in db.eventos() if "aprovada automaticamente" in e["texto"]])
        self.assertTrue([x for x in db.msgs("orquestrador") if "aprovada automaticamente" in x["texto"]])

    def test_sem_fonte_ou_fora_de_git_nao_lanca_e_espera_o_dono(self):
        from unittest import mock
        with mock.patch("orquestra.lancar.lancar", side_effect=AssertionError("não devia lançar")):
            os.environ.pop("ORQUESTRA_FONTE", None)
            orq("melhoria", "nova", "--problema", "Avisador C", "--proposta", "script c", "--executor", "Sonnet")
            os.environ["ORQUESTRA_FONTE"] = self.tmp          # existe, mas não é repo git
            try:
                orq("melhoria", "nova", "--problema", "Avisador D", "--proposta", "script d", "--executor", "Sonnet")
            finally:
                os.environ.pop("ORQUESTRA_FONTE")
        ts = [db.tarefa(m["tarefa_id"]) for m in melhorias.lista()]
        self.assertEqual({(t["estado"], t["espera"]) for t in ts}, {("bloqueada", "dono")})
        self.assertTrue(any("ORQUESTRA_FONTE não configurada" in t["resultado"] for t in ts))
        self.assertTrue(any("não é um repositório git" in t["resultado"] for t in ts))

    def test_fonte_cai_na_chave_fonte_do_projeto_orquestra_sem_env(self):
        from orquestra import config
        os.environ.pop("ORQUESTRA_FONTE", None)
        arq = os.path.join(self.tmp, "p2.json")
        with open(arq, "w") as f:
            json.dump({"projetos": [{"nome": "orquestra", "fonte": "~/x/orq"}]}, f)
        antigo = os.environ.get("ORQUESTRA_PROJETOS")
        os.environ["ORQUESTRA_PROJETOS"] = arq
        try:
            self.assertEqual(config.fonte_orquestra(), os.path.expanduser("~/x/orq"))
            os.environ["ORQUESTRA_FONTE"] = "/env"
            self.assertEqual(config.fonte_orquestra(), "/env")
        finally:
            os.environ.pop("ORQUESTRA_FONTE", None)
            os.environ["ORQUESTRA_PROJETOS"] = antigo

    def test_baixo_risco_lanca_sozinho_luna_no_n1_e_sol_no_n2(self):
        from unittest import mock
        import subprocess
        subprocess.run(["git", "init", "-q", self.tmp], check=True)
        os.environ["ORQUESTRA_FONTE"] = self.tmp
        self.addCleanup(os.environ.pop, "ORQUESTRA_FONTE", None)
        chamadas = []

        def falso(brief, modelo, pasta, **kw):
            chamadas.append((modelo, os.path.isfile(brief), kw.get("projeto"), pasta == self.tmp, kw.get("branch")))
            return {"tarefa": db.tarefa_nova(kw["titulo"], 1, "orquestra")}
        with mock.patch("orquestra.lancar.lancar", falso):
            orq("melhoria", "nova", "--problema", "Avisador A", "--proposta", "script a", "--executor", "Haiku")
            orq("melhoria", "nova", "--problema", "Avisador B", "--proposta", "script b", "--executor", "Sonnet")
        ms = sorted(m["id"] for m in melhorias.lista())
        self.assertEqual(chamadas, [("gpt-6-luna", True, "orquestra", True, "executor/melhoria-%d" % ms[0]),
                                    ("gpt-6.2-sol", True, "orquestra", True, "executor/melhoria-%d" % ms[1])])
        for m in melhorias.lista():
            self.assertEqual((m["estado"], db.tarefa(m["tarefa_id"])["estado"]), ("aprovada", "nova"))

    def test_executor_dono_ou_aprovacao_de_risco_alto_espera_o_dono(self):
        from unittest import mock
        with mock.patch("orquestra.lancar.lancar", side_effect=AssertionError("não devia lançar")):
            orq("melhoria", "nova", "--problema", "Revisar regra de skills", "--proposta", "ajustar", "--executor", "dono")
            orq("melhoria", "nova", "--problema", "Mexer no preço do Fiprolex", "--proposta", "subir 1%", "--executor", "Sonnet")
            alto = next(m for m in melhorias.lista() if m["estado"] == "sugerida")
            melhorias.aprovar(alto["id"])
        for m in melhorias.lista():
            t = db.tarefa(m["tarefa_id"])
            self.assertEqual((t["estado"], t["espera"]), ("bloqueada", "dono"))
        self.assertEqual(len(db.paradas()["orquestra"]["itens"]), 2)

    def test_pega_sem_pid_e_sem_atualizar_ha_6h_aparece_nas_paradas(self):
        a, b, c = (db.tarefa_nova("T%d" % i, 2, "p") for i in range(3))
        for t in (a, b, c):
            db.tarefa_pegar(t, "executor-x", forcar=True)
        db.tarefa_vincular(c, pid=4242)
        agora = db.agora()
        self.assertEqual(db.paradas(agora + 5 * 3600), {})
        pa = db.paradas(agora + 7 * 3600)["p"]["itens"]
        self.assertEqual({(x["id"], x["tipo"]) for x in pa}, {(a, "pega_sem_processo"), (b, "pega_sem_processo")})

    def test_alto_risco_fica_sugerido_sem_tarefa(self):
        orq("melhoria", "nova", "--problema", "Mexer no preço do Fiprolex", "--proposta", "subir 1%")
        m = melhorias.lista()[0]
        self.assertEqual((m["estado"], m["risco"], m["tarefa_id"]), ("sugerida", "alto", None))
        self.assertEqual(db.tarefas(), [])

    def test_banco_antigo_ganha_o_estado_aplicada(self):
        import sqlite3
        db.conectar().close()
        raw = sqlite3.connect(os.environ["ORQUESTRA_DB"])
        raw.executescript("DROP TABLE melhorias; CREATE TABLE melhorias (id INTEGER PRIMARY KEY AUTOINCREMENT, chave TEXT NOT NULL, problema TEXT NOT NULL, "
                          "evidencia TEXT DEFAULT '', proposta TEXT DEFAULT '', ganho TEXT DEFAULT '', custo TEXT DEFAULT '', executor TEXT DEFAULT '', "
                          "risco TEXT DEFAULT '', prioridade REAL NOT NULL DEFAULT 0, estado TEXT NOT NULL DEFAULT 'sugerida' "
                          "CHECK(estado IN ('sugerida','aprovada','recusada','feita')), tarefa_id INTEGER, origem TEXT DEFAULT 'analise', "
                          "criado REAL NOT NULL, atualizado REAL NOT NULL); INSERT INTO melhorias(chave,problema,criado,atualizado) VALUES ('a','velha',1,1);")
        raw.commit(); raw.close()
        with db.conectar() as c:  # migra: preserva a linha e aceita 'aplicada'
            c.execute("UPDATE melhorias SET estado='aplicada'")
        self.assertEqual(melhorias.lista()[0]["problema"], "velha")


class TestMelhoriasParadas(Base):
    """Brief 67: estado acompanha a tarefa; relançar as paradas; orquestrador de risco baixo lança."""
    def setUp(self):
        super().setUp()
        import subprocess
        subprocess.run(["git", "init", "-q", self.tmp], check=True)
        os.environ["ORQUESTRA_FONTE"] = self.tmp
        self.addCleanup(os.environ.pop, "ORQUESTRA_FONTE", None)

    def parada(self, problema, executor="Sonnet"):
        """Melhoria aprovada de risco baixo cuja tarefa ficou bloqueada (lançamento falhou)."""
        from unittest import mock
        with mock.patch("orquestra.lancar.lancar", side_effect=RuntimeError("sem cota")):
            orq("melhoria", "nova", "--problema", problema, "--proposta", "x", "--executor", executor)
        m = next(m for m in melhorias.lista() if m["problema"] == problema)
        self.assertEqual(db.tarefa(m["tarefa_id"])["estado"], "bloqueada")
        return m

    def estado(self, mid):
        return melhorias._get(mid)["estado"]

    def test_sincronizar_feita_cancelada_e_sem_tarefa(self):
        feita, canc, sem = (self.parada("Avisador %s" % x) for x in "ABC")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='feita' WHERE id=?", (feita["tarefa_id"],))
            con.execute("UPDATE tarefas SET estado='cancelada' WHERE id=?", (canc["tarefa_id"],))
            con.execute("DELETE FROM tarefas WHERE id=?", (sem["tarefa_id"],))
        self.assertEqual(sorted(melhorias.sincronizar()), sorted([(feita["id"], "feita"), (canc["id"], "recusada"), (sem["id"], "sugerida")]))
        self.assertEqual((self.estado(feita["id"]), self.estado(canc["id"]), self.estado(sem["id"])), ("feita", "recusada", "sugerida"))
        self.assertIsNone(melhorias._get(sem["id"])["tarefa_id"])
        self.assertTrue([e for e in db.eventos(50) if "tarefa #%d cancelada" % canc["tarefa_id"] in e["texto"]])
        self.assertEqual(melhorias.sincronizar(), [])

    def test_sincronizar_deixa_tarefa_viva_e_segue_substituida(self):
        viva = self.parada("Avisador D")
        subst = self.parada("Avisador E")
        nova = db.tarefa_nova("nova E", 2, "orquestra")
        db.tarefa_substituir(subst["tarefa_id"], nova)
        self.assertEqual(melhorias.sincronizar(), [])
        self.assertEqual(melhorias._get(subst["id"])["tarefa_id"], nova)
        self.assertEqual(self.estado(viva["id"]), "aprovada")

    def test_relancar_sucesso_substitui_e_cancela_a_antiga(self):
        from unittest import mock
        m = self.parada("Avisador F")
        antiga = m["tarefa_id"]
        chamadas = []

        def falso(brief, modelo, pasta, **kw):
            chamadas.append((modelo, kw.get("substitui")))
            tid = db.tarefa_nova(kw["titulo"], 2, "orquestra")
            db.tarefa_substituir(kw["substitui"], tid)
            return {"tarefa": tid}
        with mock.patch("orquestra.lancar.lancar", falso):
            r = melhorias.relancar()
        nova = r[0][2]
        self.assertEqual(chamadas, [("gpt-6.2-sol", antiga)])
        t = db.tarefa(antiga)
        self.assertEqual((t["estado"], t["substituida_por"]), ("cancelada", nova))
        self.assertEqual(melhorias._get(m["id"])["tarefa_id"], nova)
        self.assertEqual(self.estado(m["id"]), "aprovada")
        self.assertEqual(melhorias.sincronizar(), [])      # a antiga cancelada não recusa a melhoria

    def test_relancar_falha_grava_pausa_e_alerta(self):
        from unittest import mock
        m = self.parada("Avisador G")
        with mock.patch("orquestra.lancar.lancar", side_effect=RuntimeError("cota do Codex esgotada")):
            r = melhorias.relancar()
        self.assertEqual(r, [(m["id"], m["tarefa_id"], None)])
        t = db.tarefa(m["tarefa_id"])
        self.assertIn("cota do Codex esgotada", t["pausa"])
        self.assertEqual((t["estado"], t["espera"]), ("bloqueada", "dono"))
        self.assertTrue([e for e in db.eventos(50) if e["tipo"] == "alerta" and "cota do Codex esgotada" in e["texto"]])

    def test_relancar_respeita_teto_fila_e_limite_de_tres(self):
        from unittest import mock
        ms = [self.parada("Avisador H%d" % i) for i in range(5)]
        with mock.patch("orquestra.lancar.lancar", side_effect=AssertionError("não devia lançar")):
            with mock.patch("orquestra.executor.decidir", return_value=({"decisao": "claude", "motivo": "x"}, "x")):
                self.assertEqual(melhorias.relancar(), [])
            with mock.patch("orquestra.executor.decidir", return_value=({"decisao": "codex", "motivo": "os dois no teto; só urgente"}, "x")):
                self.assertEqual(melhorias.relancar(), [])
        com_fila = ms[0]["tarefa_id"]
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,pasta,criado) VALUES (?,?,?,?)", (com_fila, "pesado", self.tmp, 1.0))
        with mock.patch("orquestra.lancar.lancar", side_effect=RuntimeError("x")):
            r = melhorias.relancar()
        self.assertEqual([x[1] for x in r], [m["tarefa_id"] for m in ms[1:4]])     # sem a que já está na fila; no máx. 3

    def test_orquestrador_de_risco_baixo_lanca_como_sonnet_e_alto_espera(self):
        from unittest import mock
        modelos = []

        def falso(brief, modelo, pasta, **kw):
            modelos.append(modelo)
            return {"tarefa": db.tarefa_nova(kw["titulo"], 2, "orquestra")}
        with mock.patch("orquestra.lancar.lancar", falso):
            orq("melhoria", "nova", "--problema", "Revisar regra de skills", "--proposta", "ajustar", "--executor", "orquestrador")
        self.assertEqual(modelos, ["gpt-6.2-sol"])
        m = melhorias.lista()[0]
        self.assertEqual(db.tarefa(m["tarefa_id"])["estado"], "nova")
        with mock.patch("orquestra.lancar.lancar", side_effect=AssertionError("não devia lançar")):
            orq("melhoria", "nova", "--problema", "Mexer no preço do Fiprolex", "--proposta", "subir 1%", "--executor", "orquestrador")
            alto = next(x for x in melhorias.lista() if x["estado"] == "sugerida")
            melhorias.aprovar(alto["id"])
        self.assertEqual(db.tarefa(melhorias._get(alto["id"])["tarefa_id"])["espera"], "dono")

    def test_cli_sincronizar_e_relancar(self):
        self.assertEqual(orq("melhorias", "sincronizar")[0], 0)
        self.assertEqual(orq("melhorias", "relancar")[0], 0)


class TestBriefSkills(Base):
    def test_brief_traz_skills_obrigatorias_e_esforco_pela_hierarquia(self):
        from orquestra import brief
        t2 = brief.novo("Consertar X", 2)
        self.assertIn("ponytail (full)", t2); self.assertIn("karpathy-guidelines", t2); self.assertIn("ponytail-review", t2)
        self.assertIn("**padrão**", t2)
        t1 = brief.novo("Varrer logs", 1)
        self.assertIn("ponytail (ultra", t1); self.assertIn("**low**", t1)
        self.assertIn("**alto**", brief.novo("Desenhar", 3))
        self.assertEqual(brief.validar(t2)["secoes_ausentes"], [])


class TestRodadaDasVinteEDuas(Base):
    def test_so_roda_depois_das_22_e_uma_vez_por_dia(self):
        d = datetime.now().replace(hour=21, minute=59)
        self.assertFalse(melhorias.deve_rodar(d))
        d22 = d.replace(hour=22, minute=0)
        self.assertTrue(melhorias.deve_rodar(d22))
        os.environ["ORQUESTRA_SEM_NOTIFICAR"] = "1"
        melhorias.rodada_diaria(d22)
        self.assertFalse(melhorias.deve_rodar(d22.replace(hour=23)))
        self.assertIsNone(melhorias.rodada_diaria(d22.replace(hour=23)))
        os.environ.pop("ORQUESTRA_SEM_NOTIFICAR")


if __name__ == "__main__":
    unittest.main()
