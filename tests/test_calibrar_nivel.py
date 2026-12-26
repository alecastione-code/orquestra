import io
import json
from unittest import mock

from orquestra import calibrar_nivel, cerebro, cli, db
from tests.base import Base


class TestCalibrarNivel(Base):
    def _feita(self, titulo, nivel=1, tipo="leitura", modelo="claude-haiku-5-5"):
        tid = db.tarefa_nova(titulo, nivel=nivel, tipo=tipo)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='feita', entrega='primeira', modelo=?, concluido=?, atualizado=? WHERE id=?",
                        (modelo, db.agora() - 9 * 86400, db.agora() - 9 * 86400, tid))
        return tid

    def test_confianca_e_conflito(self):
        unico = cerebro.recomendar("consertar bug")
        misto = cerebro.recomendar("consertar bug e ler logs")
        vazio = cerebro.recomendar("assunto sem pista")
        self.assertGreater(unico["confianca"], 0.7)
        self.assertIn("leitura", misto["conflitos"])
        self.assertLess(misto["confianca"], unico["confianca"])
        self.assertLess(vazio["confianca"], 0.7)

    def test_tarefa_nova_falha_da_sugestao(self):
        tid = db.tarefa_nova("consertar bug", nivel=2)
        with db.conectar() as con:
            d = con.execute("SELECT * FROM decisoes_nivel WHERE tarefa_id=?", (tid,)).fetchone()
        self.assertEqual((d["nivel_sugerido"], d["nivel_usado"]), (2, 2))
        with mock.patch.object(cerebro, "recomendar", side_effect=RuntimeError("erro")):
            outro = db.tarefa_nova("tarefa qualquer")
        self.assertIsNotNone(db.tarefa(outro))

    @mock.patch.object(db, "agora", return_value=db.parse_instante("2026-12-15T00:00:00Z"))
    def test_rotulos_e_janela(self, _agora):
        certo = self._feita("varrer logs")
        alto = self._feita("varrer logs com modelo forte", nivel=3, modelo="claude-opus-5-5")
        ajuste = self._feita("conferir PR #41", nivel=2)
        db.tarefa_nova("Ajuste do PR #41")
        aberto = self._feita("conferir PR #42", nivel=2)
        cancelado = self._feita("varrer inventario")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='cancelada' WHERE id=?", (cancelado,))
            con.execute("INSERT INTO pos_merge(repo,pr,tarefa_id,mesclado_em,janela_fechada,conferido_em) VALUES (?,?,?,?,?,?)",
                        ("dono/meu-app", 41, ajuste, "2026-12-01T00:00:00Z", 1, 0))
            con.execute("INSERT INTO pos_merge(repo,pr,tarefa_id,mesclado_em,janela_fechada,conferido_em) VALUES (?,?,?,?,?,?)",
                        ("dono/meu-app", 42, aberto, "2026-12-10T00:00:00Z", 0, 0))
        calibrar_nivel.rotular()
        with db.conectar() as con:
            rotulos = {r["tarefa_id"]: r["rotulo"] for r in con.execute("SELECT tarefa_id,rotulo FROM decisoes_nivel")}
        self.assertEqual(rotulos[certo], "certo")
        self.assertEqual(rotulos[alto], "talvez_alto")
        self.assertEqual(rotulos[ajuste], "baixo")
        self.assertIsNone(rotulos[aberto])
        self.assertIsNone(rotulos[cancelado])

    def test_rotula_os_dois_modelos_sol_em_leitura(self):
        ids = [self._feita("varrer logs", modelo=modelo) for modelo in ("gpt-6-sol", "gpt-6.2-sol")]
        calibrar_nivel.rotular()
        with db.conectar() as con:
            for tid in ids:
                self.assertEqual(con.execute("SELECT rotulo FROM decisoes_nivel WHERE tarefa_id=?", (tid,)).fetchone()[0],
                                 "talvez_alto")

    def test_json_e_corte(self):
        for n in range(5):
            tid = self._feita("varrer logs %d" % n)
            if n < 3:
                with db.conectar() as con:
                    con.execute("UPDATE tarefas SET gate_falhou=1 WHERE id=?", (tid,))
        self._feita("conferir inventario")
        calibrar_nivel.rotular()
        out = io.StringIO()
        self.assertEqual(cli.main(["calibrar-nivel", "--json"], out=out), 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["por_palavra"]["leitura:varrer"]["n"], 5)
        self.assertIn("leitura:varrer", data["candidatas_subir"])
        self.assertNotIn("leitura:inventario", data["candidatas_subir"])

    def test_reconstruir_aceita_feita_sem_concluido(self):
        tid = self._feita("varrer logs antigos")
        with db.conectar() as con:
            con.execute("DELETE FROM decisoes_nivel WHERE tarefa_id=?", (tid,))
            con.execute("UPDATE tarefas SET concluido=NULL WHERE id=?", (tid,))
        self.assertEqual(calibrar_nivel.reconstruir(), 1)
        with db.conectar() as con:
            self.assertIsNotNone(con.execute("SELECT 1 FROM decisoes_nivel WHERE tarefa_id=?", (tid,)).fetchone())
