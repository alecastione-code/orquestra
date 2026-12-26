import io
import os
import time
from unittest import mock

from orquestra import cli, db, esquecidos, lancar
from tests.base import Base


def _gh(merged=(), aberto=(), todos=()):
    def f(estado, campos, limite=100):
        return {"merged": list(merged), "open": list(aberto), "all": list(todos)}[estado]
    return f


def _m(n):
    return {"number": n, "mergedAt": "2099-12-13T10:00:00Z", "mergeCommit": {"oid": "abcdef1234567"}}


class TestMescladoFechaTarefa(Base):
    def test_titulos_reais(self):
        casos = {"Revisão cruzada gpt-6-sol do PR 839": True, "827 rodada 4 (fix/x)": True, "Ajuste do PR #752: algo": True,
                 "caça-bugs 09/12: LACO-PARADO persiste após #736": False, "#825 bot dose pela bula": False}
        ids = {t: db.tarefa_nova(t) for t in casos}
        with mock.patch.object(esquecidos, "_gh_prs", _gh(merged=[_m(839), _m(827), _m(752), _m(736), _m(825)])):
            esquecidos.fechar_tarefas_de_prs_mesclados()
            esquecidos.fechar_tarefas_de_prs_mesclados()      # idempotente
        for t, fecha in casos.items():
            r = db.tarefa(ids[t])
            self.assertEqual(r["estado"], "feita" if fecha else "nova", t)
            if fecha:
                self.assertEqual(r["resultado"].count("fechada auto: PR #"), 1)
                self.assertIn("MERGED abcdef1", r["resultado"])

    def test_pega_com_pid_vivo_nao_fecha(self):
        tid = db.tarefa_nova("Ajuste do PR #752: x")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='pega', pid=? WHERE id=?", (os.getpid(), tid))
        with mock.patch.object(esquecidos, "_gh_prs", _gh(merged=[_m(752)])):
            esquecidos.fechar_tarefas_de_prs_mesclados()
        self.assertEqual(db.tarefa(tid)["estado"], "pega")


    def test_aguardando_com_finalizador_na_vaga_nao_fecha(self):
        tid = db.tarefa_nova("Ajuste do PR #752: x")
        db.tarefa_feita(tid, "Pronto para revisão")
        db.tarefa_vincular(tid, pid=9100)
        db.tarefa_etapa(tid, lancar.ESPERANDO_VAGA_PROVA)
        with mock.patch.object(esquecidos, "_gh_prs", _gh(merged=[_m(752)])), \
             mock.patch.object(lancar, "_pid_do_lancamento", return_value=True) as vivo:
            esquecidos.fechar_tarefas_de_prs_mesclados()
            vivo.assert_called_once_with(9100, tid)
            self.assertEqual(db.tarefa(tid)["estado"], "aguardando")
            vivo.return_value = False
            esquecidos.fechar_tarefas_de_prs_mesclados()
            self.assertEqual(db.tarefa(tid)["estado"], "feita")


class TestPrParado(Base):
    def _pasta(self):
        return self.env["ORQUESTRA_LOGS_CODEX"]

    def test_parado_por_tempo_e_aviso_a_cada_6h(self):
        L = self._pasta()
        log = self.escreve("logs/vigia-rev-10.log", "RESULT BLOQUEAR\n")
        agora = time.time()
        os.utime(log, (agora - 4 * 3600, agora - 4 * 3600))
        self.escreve("logs/vigia-rev-11.log", "RESULT BLOQUEAR\n")        # recente: anda
        with mock.patch.object(esquecidos, "_gh_prs", _gh(aberto=[{"number": 10}, {"number": 11}, {"number": 12, "isDraft": True}])):
            self.assertEqual(esquecidos.avisar_prs_parados(agora), [10])
            self.assertEqual(esquecidos.avisar_prs_parados(agora + 3600), [])
            self.assertEqual(esquecidos.avisar_prs_parados(agora + 6 * 3600 + 5), [10, 11])
        m = db.msgs("orquestrador-meu-app")
        self.assertEqual(len(m), 3)
        self.assertIn("PR #10 parado há 4h: sem atividade", m[-1]["texto"])

    def test_aprovado_fora_da_fila(self):
        self.escreve("logs/vigia-rev-20.log", "x\nRESULT APROVADO release-local verde\n")
        self.escreve("logs/vigia-rev-21.log", "RESULT APROVADO\n")
        self.escreve("logs/vigia-rev-22.log", "RESULT APROVADO release-local verde\n15:38 relançada (head b4e4)\n15:38 inicio #22 --sol\n")
        self.escreve("logs/fila-unica.ok", "21\n")
        r = esquecidos.prs_parados
        with mock.patch.object(esquecidos, "_gh_prs", _gh(aberto=[{"number": 20}, {"number": 21}, {"number": 22}])):
            res = r()
        self.assertEqual([(x["pr"], x["motivo"]) for x in res], [(20, "revisão APROVADO fora da fila")])


class TestTarefaSemAtualizacao(Base):
    def test_avisa_uma_vez_por_periodo_e_ignora_fila(self):
        agora = time.time()
        parada = db.tarefa_nova("Execução parada", projeto="meu-app")
        fila = db.tarefa_nova("Na fila", projeto="meu-app")
        recente = db.tarefa_nova("Recente", projeto="meu-app")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='pega', atualizado=?, etapa='testando' WHERE id=?", (agora - 3 * 3600, parada))
            con.execute("UPDATE tarefas SET estado='pega', atualizado=?, etapa='esperando vaga' WHERE id=?", (agora - 3 * 3600, fila))
            con.execute("UPDATE tarefas SET estado='pega', atualizado=? WHERE id=?", (agora - 3600, recente))
        self.assertEqual(esquecidos.avisar_tarefas_sem_atualizacao(agora), [parada])
        self.assertEqual(esquecidos.avisar_tarefas_sem_atualizacao(agora + 60), [])
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET atualizado=? WHERE id=?", (agora - 2 * 3600 - 1, parada))
        self.assertEqual(esquecidos.avisar_tarefas_sem_atualizacao(agora), [parada])
        mensagens = [m["texto"] for m in db.msgs("orquestrador-meu-app")]
        self.assertEqual(len(mensagens), 2)
        self.assertIn("conferir estado e avisar o dono", mensagens[0])


class TestPendentes(Base):
    def test_conferir_e_aplicar(self):
        db.tarefa_nova("t")
        with db.conectar() as con:
            con.execute("INSERT INTO tarefas(id,titulo,nivel,estado,criado,atualizado) VALUES (5380,'a',2,'bloqueada',1,1)")
            con.execute("INSERT INTO tarefas(id,titulo,nivel,estado,criado,atualizado) VALUES (5381,'b',2,'feita',1,1)")
        arq = self.escreve("PASSAGEM.md", "# P\n## Pronto\n- x #200\n## Pendente\n1. Mesclar PR #200 na fila\n   continua\n"
                           "2. Esperar tarefa 5380\n3. PR 201 ainda\n4. Pensar no resto (#50)\n5. Tarefa 5381 ok\n"
                           "6. 696: (1) ler chamados ACME (2) NF Fornecedor. FEITO #200 NO AR\n"
                           "7. Só FEITO #200 no ar, falta conferir\n8. (1) PR #200 (2) tarefa 5381\n## Diário\n- fim #200\n")
        todos = [{"number": 200, "state": "MERGED", "mergedAt": "2026-12-13T1", "closedAt": None},
                 {"number": 201, "state": "OPEN", "mergedAt": None, "closedAt": None}]
        with mock.patch.object(esquecidos, "_gh_prs", _gh(todos=todos)):
            itens = esquecidos.conferir_pendentes(arq)
            self.assertEqual([i[0] for i in itens], ["RESOLVIDO", "ABERTO", "ABERTO", "SEM-REF", "RESOLVIDO", "SEM-REF", "SEM-REF", "RESOLVIDO"])
            self.assertIn("PR #200 MERGED 2026-12-13", itens[0][2])
            antes = open(arq).read()
            out = io.StringIO()
            cli.main(["pendentes-conferir", arq], out)
            self.assertEqual(open(arq).read(), antes)
            self.assertIn("RESOLVIDO", out.getvalue())
            self.assertEqual(esquecidos.aplicar_pendentes(arq, itens), 3)
        novo = open(arq).read()
        self.assertNotIn("Mesclar PR #200", novo)
        self.assertNotIn("continua", novo)
        self.assertNotIn("5381", novo)
        self.assertIn("tarefa 5380", novo)
        self.assertIn("NF Fornecedor", novo)
        self.assertIn("falta conferir", novo)
        self.assertIn("- fim #200", novo)
        self.assertEqual(len([f for f in os.listdir(self.tmp) if f.startswith("PASSAGEM.md.bak-")]), 1)
