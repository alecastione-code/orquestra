import io
import os
import sqlite3
import subprocess
import time
from unittest import mock

from orquestra import cli, db, lancar, painel, processos
from tests.base import Base

DIA = 86400


def orq(*args):
    out = io.StringIO()
    code = cli.main(list(args), out)
    return code, out.getvalue()


def ajusta(tid, **campos):
    with db.conectar() as con:
        con.execute("UPDATE tarefas SET " + ",".join("%s=?" % k for k in campos) + " WHERE id=?", list(campos.values()) + [tid])


class TestBloqueadaEspera(Base):
    def bloqueada(self, titulo="X", espera="", projeto="p"):
        tid = db.tarefa_nova(titulo, 2, projeto)
        db.tarefa_bloqueada(tid, "motivo velho", "ag", espera)
        return tid

    def test_cancelar_aceita_nova_bloqueada_e_pega(self):
        n, b, p = db.tarefa_nova("n"), self.bloqueada(), db.tarefa_nova("p")
        db.tarefa_pegar(p, "ag", forcar=True)
        db.tarefa_cancelar([n, b], "obsoleta")
        self.assertEqual([db.tarefa(i)["estado"] for i in (n, b)], ["cancelada", "cancelada"])
        db.tarefa_cancelar([p], "x")
        self.assertEqual(db.tarefa(p)["estado"], "cancelada")

    def test_cancelar_pega_termina_grupo_e_finalizador_nao_commita(self):
        proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        tid = db.tarefa_nova("rodando")
        db.tarefa_pegar(tid, "teste", forcar=True)
        db.tarefa_vincular(tid, pid=proc.pid)
        with db.conectar() as con:
            con.execute("INSERT INTO lancamentos(tarefa_id,criado,sandbox,head_inicial) VALUES (?,?,?,?)",
                        (tid, time.time(), "workspace-write", "head"))
        db.tarefa_cancelar([tid], "interrompida")
        self.assertIsNotNone(proc.wait(timeout=5))
        with mock.patch.object(lancar.commit, "finalizar") as commit:
            lancar.finalizar(tid, 0)
        commit.assert_not_called()
        self.assertEqual((db.tarefa(tid)["estado"], db.tarefa(tid)["resultado"]), ("cancelada", "interrompida"))

    def test_bloqueada_sem_espera_continua_igual_e_cli_aceita_espera(self):
        a = self.bloqueada()
        self.assertEqual((db.tarefa(a)["estado"], db.tarefa(a)["espera"]), ("bloqueada", ""))
        c = db.tarefa_nova("c")
        self.assertEqual(orq("tarefa", "bloqueada", str(c), "--motivo", "m", "--espera", "dono")[0], 0)
        self.assertEqual(db.tarefa(c)["espera"], "dono")
        for ruim in ("data:ontem", "tarefa:x", "tarefa:99999", "talvez"):
            with self.assertRaises((ValueError, KeyError)):
                db.tarefa_bloqueada(c, "m", espera=ruim)

    def test_espera_tarefa_volta_para_nova_quando_m_termina_ou_cancela(self):
        m1, m2, m3 = db.tarefa_nova("m1", 0), db.tarefa_nova("m2"), db.tarefa_nova("m3")
        b1, b2, b3 = (self.bloqueada(espera="tarefa:%d" % m) for m in (m1, m2, m3))
        db.tarefa_pegar(m1, "ag", forcar=True)
        db.tarefa_feita(m1, "ok")                                   # nível 0 fecha direto
        db.tarefa_cancelar([m2], "x")
        self.assertEqual(sorted(db.varrer_bloqueadas()), sorted([b1, b2]))
        for b, m in ((b1, m1), (b2, m2)):
            t = db.tarefa(b)
            self.assertEqual((t["estado"], t["espera"]), ("nova", ""))
            self.assertTrue(t["resultado"].startswith("[%d terminou em " % m) and t["resultado"].endswith("] BLOQUEADA: motivo velho"), t["resultado"])
        self.assertEqual(db.tarefa(b3)["estado"], "bloqueada")      # M ainda nova: continua esperando
        with db.conectar() as con:
            self.assertTrue(con.execute("SELECT 1 FROM eventos WHERE tipo='tarefa' AND texto LIKE ?", ("#%d → nova%%" % b1,)).fetchone())

    def test_espera_data_vence_e_nunca_fecha_nem_cancela(self):
        b = self.bloqueada(espera="data:2099-12-10")
        dono, livre = self.bloqueada(espera="dono"), self.bloqueada()
        antes = time.mktime((2099, 12, 9, 12, 0, 0, 0, 0, -1))
        self.assertEqual(db.varrer_bloqueadas(antes), [])
        self.assertEqual(db.varrer_bloqueadas(antes + DIA), [b])
        self.assertTrue(db.tarefa(b)["resultado"].startswith("[data chegou] BLOQUEADA"))
        self.assertEqual(db.tarefa(b)["estado"], "nova")
        self.assertEqual([db.tarefa(i)["estado"] for i in (dono, livre)], ["bloqueada", "bloqueada"])
        self.assertEqual(db.varrer_bloqueadas(antes + 400 * DIA), [])   # dono e indefinida nunca são tocadas

    def test_data_vence_as_9h_e_aceita_hora_exata(self):
        d, h = self.bloqueada(espera="data:2099-12-10"), self.bloqueada(espera="data:2099-12-10T14:30")
        t = lambda *a: time.mktime(a + (0, 0, -1))
        self.assertEqual(db.varrer_bloqueadas(t(2099, 12, 10, 0, 13, 0)), [])        # meia-noite não vence
        self.assertEqual(db.varrer_bloqueadas(t(2099, 12, 10, 8, 59, 0)), [])
        self.assertEqual(db.varrer_bloqueadas(t(2099, 12, 10, 9, 0, 0)), [d])
        self.assertEqual(db.varrer_bloqueadas(t(2099, 12, 10, 14, 29, 0)), [])
        self.assertEqual(db.varrer_bloqueadas(t(2099, 12, 10, 14, 30, 0)), [h])
        with self.assertRaises(ValueError):
            db.tarefa_bloqueada(d, "m", espera="data:2099-12-10T25:00")

    def test_pausar_e_outros_estados_zeram_a_espera(self):
        b = self.bloqueada(espera="data:2099-12-10")
        db.tarefa_pausar(b, "parei")
        self.assertEqual(db.tarefa(b)["espera"], "")
        c = self.bloqueada(espera="dono")
        db.tarefa_pegar(c, "ag", forcar=True)
        self.assertEqual(db.tarefa(c)["espera"], "")
        db.tarefa_bloqueada(c, "m")
        self.assertEqual(db.tarefa(c)["espera"], "")

    def test_bloqueada_com_data_vencida_e_recusada(self):
        t = db.tarefa_nova("v")
        for ruim in ("data:2000-01-01", "data:2000-01-01T10:00"):
            with self.assertRaisesRegex(ValueError, "data já passou"):
                db.tarefa_bloqueada(t, "m", espera=ruim)
        self.assertEqual(db.tarefa(t)["estado"], "nova")
        self.assertNotEqual(orq("tarefa", "bloqueada", str(t), "--motivo", "m", "--espera", "data:2000-01-01")[0], 0)

    def test_substitui_feita_fecha_a_antiga_e_cancelada_ou_bloqueada_devolve(self):
        a1, a2, a3 = self.bloqueada(), self.bloqueada(), self.bloqueada()
        n1, n2, n3 = (db.tarefa_nova("nova%d" % i, 0) for i in range(3))
        for a, n in ((a1, n1), (a2, n2), (a3, n3)):
            db.tarefa_substituir(a, n)
        self.assertEqual(db.varrer_bloqueadas(), [])
        db.tarefa_pegar(n1, "ag", forcar=True)
        db.tarefa_feita(n1, "ok")
        db.tarefa_cancelar([n2], "x")
        db.tarefa_pegar(n3, "ag", forcar=True)
        db.tarefa_bloqueada(n3, "preso")
        self.assertEqual(db.varrer_bloqueadas(), [])
        self.assertEqual([db.tarefa(a)["estado"] for a in (a1, a2, a3)], ["cancelada"] * 3)
        self.assertEqual(db.tarefa(a2)["resultado"], "[substituída por #%d]" % n2)
        with self.assertRaises(ValueError):
            db.tarefa_substituir(n1, n2)                            # feita não é substituível

    def test_varredura_fecha_substituicao_antiga_pendente(self):
        antiga = self.bloqueada()
        nova = db.tarefa_nova("Substituta", 2)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET substituida_por=? WHERE id=?", (nova, antiga))
        self.assertEqual(db.varrer_bloqueadas(), [antiga])
        self.assertEqual(db.tarefa(antiga)["estado"], "cancelada")
        db.tarefa_pegar(nova, "ag", forcar=True)
        db.tarefa_bloqueada(nova, "falhou")
        self.assertEqual(db.varrer_bloqueadas(), [])
        self.assertEqual(db.tarefa(antiga)["estado"], "cancelada")

    def test_lancar_substitui_aponta_a_antiga_para_a_nova(self):
        a = self.bloqueada()
        brief = self.escreve("b.md", "# B\n")
        with mock.patch("orquestra.lancar.codex_bin", return_value=brief), mock.patch("orquestra.lancar.checar_cota"), \
                mock.patch("orquestra.lancar._despachar", return_value={"tarefa": 0}):
            lancar.lancar(brief, "gpt-6-luna", self.tmp, substitui=a)
        self.assertEqual(db.tarefa(a)["substituida_por"], max(t["id"] for t in db.tarefas()))
        feita = db.tarefa_nova("f", 0)
        db.tarefa_pegar(feita, "ag", forcar=True)
        db.tarefa_feita(feita, "ok")
        with mock.patch("orquestra.lancar.codex_bin", return_value=brief), self.assertRaisesRegex(ValueError, "substitui"):
            lancar.lancar(brief, "gpt-6-luna", self.tmp, substitui=feita)

    def test_paradas_por_projeto_com_limite_e_sem_mudar_estado(self):
        agora = time.time()
        dono = self.bloqueada("só o dono", "dono")
        velha = self.bloqueada("velha")
        recente = self.bloqueada("recente")
        com_data = self.bloqueada("com data", "data:2099-01-01")
        nova_velha, nova_recente = db.tarefa_nova("nova velha", 2, "p"), db.tarefa_nova("nova recente", 2, "p")
        ajusta(velha, atualizado=agora - 4 * DIA)
        ajusta(com_data, atualizado=agora - 40 * DIA)
        ajusta(nova_velha, criado=agora - 8 * DIA)
        pa = db.paradas(agora)
        self.assertEqual(list(pa), ["p"])
        self.assertEqual({(x["id"], x["tipo"]) for x in pa["p"]["itens"]},
                         {(dono, "dono"), (velha, "indefinida"), (nova_velha, "nova_sem_agente")})
        self.assertEqual(pa["p"]["itens"][0]["id"], nova_velha)     # mais velha primeiro
        self.assertNotIn(recente, {x["id"] for x in pa["p"]["itens"]})
        self.assertEqual(db.tarefa(velha)["estado"], "bloqueada")
        for i in range(17):
            ajusta(self.bloqueada("d%d" % i, "dono", "q"), atualizado=agora - i)
        q = db.paradas(agora)["q"]
        self.assertEqual((len(q["itens"]), q["mais"]), (15, 2))

    def test_esperando_e_zelador_mostram_paradas(self):
        dono = self.bloqueada("destrava com o dono", "dono")
        _, txt = orq("esperando")
        self.assertIn("p — paradas:", txt)
        self.assertIn("#%d [dono]" % dono, txt)
        self.assertNotIn("ninguém esperando você", txt)
        self.assertEqual(painel.triagem_zelador([])["paradas"]["p"]["itens"][0]["id"], dono)

    def test_laco_do_encerrador_varre_bloqueadas_e_excecao_nao_derruba(self):
        b = self.bloqueada()
        ajusta(b, espera="data:2000-01-01")

        class Para(Exception):
            pass
        with mock.patch("orquestra.processos.encerrar_vencidos"), mock.patch("orquestra.processos.time.sleep", side_effect=Para):
            with self.assertRaises(Para):
                processos.encerrar_em_loop()
        self.assertEqual(db.tarefa(b)["estado"], "nova")
        with mock.patch("orquestra.processos.db.varrer_bloqueadas", side_effect=RuntimeError("x")), \
                mock.patch("orquestra.processos.encerrar_vencidos") as enc, mock.patch("orquestra.processos.time.sleep", side_effect=Para):
            with self.assertRaises(Para):
                processos.encerrar_em_loop()
        enc.assert_called_once()

    def test_banco_antigo_sem_as_colunas_ganha_e_mantem_a_tarefa(self):
        b = self.bloqueada(espera="dono")
        raw = sqlite3.connect(os.environ["ORQUESTRA_DB"])
        raw.execute("ALTER TABLE tarefas DROP COLUMN espera")
        raw.execute("ALTER TABLE tarefas DROP COLUMN substituida_por")
        raw.commit()
        raw.close()
        t = db.tarefa(b)                                            # conectar() migra
        self.assertEqual((t["titulo"], t["espera"], t["substituida_por"]), ("X", "", None))
        db.conectar().close()                                       # idempotente
        db.tarefa_bloqueada(b, "m", espera="dono")
        self.assertEqual(db.tarefa(b)["espera"], "dono")
