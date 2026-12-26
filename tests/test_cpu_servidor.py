"""Brief 149 (18/12): cortar o CPU do servidor. Cache respeitado, arquivo sem mudança pulado, uma conexão só, vigia não recalcula antes de 5 min."""
import os
import time
import unittest
from unittest import mock

from orquestra import aovivo, calibrar_nivel, db, executores, orcamento, teto, transcritos
from tests.base import Base
from tests.test_executores import asst, user


class TestAoVivo(Base):
    def test_amostra_so_le_tarefas_ativas(self):
        db.tarefa_nova("antiga feita")
        db.tarefa_nova("viva")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='feita' WHERE titulo='antiga feita'")
        with mock.patch.object(db, "tarefas", side_effect=AssertionError("leu a tabela inteira")):
            aovivo.AMOSTRADOR.amostrar(ps_txt="", buscar_energia=False)
        self.assertEqual([t["titulo"] for t in db.tarefas_em(("pega", "nova", "aguardando"))], ["viva"])

    def test_duracao_media_cacheada_por_10_min(self):
        db._DURACAO_CACHE.clear()
        with mock.patch.object(db, "_duracao_media", return_value=42.0) as m:
            self.assertEqual(db.duracao_media(2, "x"), 42.0)
            self.assertEqual(db.duracao_media(2, "x"), 42.0)
            self.assertEqual(m.call_count, 1)
            db.duracao_media(2, "y")
            self.assertEqual(m.call_count, 2)
            db._DURACAO_CACHE[(2, "x")] = (time.time() - 601, 42.0)
            db.duracao_media(2, "x")
            self.assertEqual(m.call_count, 3)

    def test_laco_ocioso_amostra_a_cada_30_s(self):
        aovivo._visto["quando"] = 0
        self.assertGreaterEqual(aovivo.intervalo_do_laco(), 30)


class TestSincronizar(Base):
    def sub(self):
        base = "claude/projects/-proj/mae00000-1111/subagents/agent-a1"
        p = self.escreve(base + ".jsonl", "\n".join([user("faca", 900), asst("pronto\nok", mid="a", seg=600)]) + "\n")
        self.escreve(base + ".meta.json", '{"description": "tarefa", "finished": true}')
        return p

    def setUp(self):
        super().setUp()
        executores._VISTOS.clear()

    def test_arquivo_sem_mudanca_e_pulado(self):
        self.sub()
        self.assertEqual(executores.sincronizar()["subagentes"], 1)
        with mock.patch.object(executores, "tarefa_de_subagente", side_effect=AssertionError("releu")):
            self.assertEqual(executores.sincronizar()["subagentes"], 0)

    def test_arquivo_que_cresceu_e_relido(self):
        p = self.sub()
        executores.sincronizar()
        with open(p, "a") as f:
            f.write(asst("mais", mid="b", seg=10) + "\n")
        self.assertEqual(executores.sincronizar()["subagentes"], 1)

    def test_uma_conexao_so_por_volta(self):
        for n in range(4):
            base = "claude/projects/-proj/mae00000-1111/subagents/agent-b%d" % n
            self.escreve(base + ".jsonl", "\n".join([user("faca", 900), asst("pronto", mid="a", seg=600)]) + "\n")
        orig, n = db.conectar, {"n": 0}

        def contado():
            n["n"] += 1
            return orig()
        with mock.patch.object(db, "conectar", contado):
            executores.sincronizar()
        self.assertLessEqual(n["n"], 1)

    def test_dados_arquivo_usa_a_conexao_passada(self):
        p = self.sub()
        with db.conectar() as con, mock.patch.object(db, "conectar", side_effect=AssertionError("abriu outra")):
            transcritos.dados_arquivo(p, "claude", con)


class TestVigias(Base):
    def test_teto_nao_recalcula_antes_de_5_min(self):
        teto._vigia["quando"] = 0
        with mock.patch.object(teto, "_dados", side_effect=RuntimeError("recalculou")) as m:
            with self.assertRaises(RuntimeError):
                teto.verificar(min_intervalo=300)
            n = m.call_count
            self.assertEqual(teto.verificar(min_intervalo=300), [])      # dentro dos 5 min: nem chama
            self.assertEqual(m.call_count, n)
            teto._vigia["quando"] = time.time() - 301
            with self.assertRaises(RuntimeError):
                teto.verificar(min_intervalo=300)

    def test_orcamento_nao_recalcula_antes_de_5_min(self):
        orcamento._vigia["quando"] = 0
        with mock.patch.object(orcamento, "fila", return_value=[]) as m:
            orcamento.verificar(min_intervalo=300)
            orcamento.verificar(min_intervalo=300)
            self.assertEqual(m.call_count, 1)
            orcamento._vigia["quando"] = time.time() - 301
            orcamento.verificar(min_intervalo=300)
            self.assertEqual(m.call_count, 2)

    def test_rotular_ignora_tarefa_sem_rotulo_com_mais_de_60_dias(self):
        agora = time.time()
        for titulo, idade in (("velha", 70), ("recente", 10)):
            t = db.tarefa_nova(titulo)
            tid = t if isinstance(t, int) else t["id"]
            with db.conectar() as con:
                con.execute("UPDATE tarefas SET estado='feita', concluido=?, atualizado=? WHERE id=?", (agora - idade * 86400, agora - idade * 86400, tid))
        self.assertEqual(calibrar_nivel.rotular(agora), 1)

    def test_rotular_ajuste_escolhe_primeira_tarefa_do_pr(self):
        primeiro = db.tarefa_nova("entrega #77")
        segundo = db.tarefa_nova("outra entrega #77")
        db.tarefa_nova("Ajuste do PR #77")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='feita', entrega='primeira', concluido=?, atualizado=? WHERE id IN (?,?)",
                        (time.time() - 9 * 86400, time.time() - 9 * 86400, primeiro, segundo))
        calibrar_nivel.rotular()
        with db.conectar() as con:
            rotulos = {r["tarefa_id"]: r["rotulo"] for r in con.execute("SELECT tarefa_id,rotulo FROM decisoes_nivel")}
        self.assertEqual(rotulos[primeiro], "baixo")
        self.assertEqual(rotulos[segundo], "certo")

    def test_busca_em_lote_preserva_vinculos_do_pr(self):
        primeiro = db.tarefa_nova("entrega #77")
        db.tarefa_nova("outra entrega #77")
        forte = db.tarefa_nova("entrega sem numero")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET brief='Revisar PR #78' WHERE id=?", (forte,))
            lote = db._originais_prs(con, {77, 78, 79})
            self.assertEqual({pr: t["id"] for pr, t in lote.items()}, {77: primeiro, 78: forte})
            self.assertEqual(lote[77]["id"], db._original_pr(con, 77)["id"])
            self.assertEqual(lote[78]["id"], db._original_pr(con, 78)["id"])


class TestTranscritosVarredura(Base):
    def setUp(self):
        super().setUp()
        transcritos._lista["chave"] = None

    def test_glob_completo_no_maximo_a_cada_intervalo(self):
        self.escreve("claude/projects/-p/s1.jsonl", user("oi", 10) + "\n")
        with mock.patch.object(transcritos.glob, "glob", wraps=transcritos.glob.glob) as g:
            transcritos.atualizar(intervalo_varredura=300)
            n = g.call_count
            transcritos.atualizar(intervalo_varredura=300)
            self.assertEqual(g.call_count, n)
            transcritos._lista["quando"] -= 301
            transcritos.atualizar(intervalo_varredura=300)
            self.assertGreater(g.call_count, n)

    def test_arquivo_que_cresce_entre_varreduras_e_reanalisado(self):
        p = self.escreve("claude/projects/-p/s1.jsonl", user("oi", 10) + "\n")
        self.assertEqual(transcritos.atualizar(intervalo_varredura=300)["analisados"], 1)
        with open(p, "a") as f:
            f.write(asst("resp", seg=5) + "\n")
        self.assertEqual(transcritos.atualizar(intervalo_varredura=300)["analisados"], 1)


if __name__ == "__main__":
    unittest.main()
