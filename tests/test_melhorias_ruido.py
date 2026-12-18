import io
import os
import time
from unittest import mock

from orquestra import cli, db, melhorias, retrabalho
from tests.base import Base


class TestMelhoriasSemRuido(Base):
    def test_dezoito_tarefas_viram_um_cartao(self):
        ids = [db.tarefa_nova("Caso %s" % chr(65 + n), nivel=1) for n in range(18)]
        with db.conectar() as con:
            for i, tid in enumerate(ids):
                for volta in range(i + 2 if i < 17 else 21):
                    con.execute("INSERT INTO pr_retornos(pr,origem,motivo,dia,tarefa_id,quando) VALUES (?,?,?,?,?,?)",
                                (tid, "ajuste", "volta %d" % volta, "hoje", tid, time.time()))
        cartoes = melhorias.h_barata_voltou(time.time() - 86400, 1)
        self.assertEqual(len(cartoes), 1)
        self.assertIn("#%d (21×): volta 0" % ids[-1], cartoes[0]["evidencia"])
        self.assertEqual(cartoes[0]["evidencia"].count("#"), 5)
        self.assertEqual(len(melhorias.analisar()), 1)
        self.assertEqual(len(melhorias.analisar()), 0)
        self.assertEqual(melhorias.lista()[0]["estado"], "sugerida")

    def test_reconstrucao_historica_nao_parece_retorno_novo(self):
        tid = db.tarefa_nova("PR #73", nivel=1)
        antes = db.tarefa(tid)["atualizado"]
        fila = self.escreve("lote/fila.out", "10:00 #73 BLOQUEADO por fixo (falhou)\n")
        retrabalho.reconstruir(aplicar=True, pasta=os.path.dirname(fila))
        self.assertEqual(db.tarefa(tid)["atualizado"], antes)
        with db.conectar() as con:
            r = con.execute("SELECT historico, quando FROM pr_retornos").fetchone()
            for n in range(5):
                con.execute("INSERT INTO pr_retornos(pr,origem,motivo,dia,tarefa_id,quando,historico) VALUES (?,?,?,?,?,?,?)",
                            (73, "ajuste", "histórico %d" % n, "antigo", tid, time.time() - 10 * 86400, 1))
        self.assertEqual(r["historico"], 1)
        self.assertEqual(melhorias.h_barata_voltou(time.time() - 86400, 1), [])

    def test_ajustes_automaticos_nao_contam_como_repeticao(self):
        for n in range(5):
            db.tarefa_nova("Ajuste do PR #12 aba %d" % n)
            db.tarefa_nova("Ajuste aba %d do PR #12" % n)
        self.assertFalse([s for s in melhorias.h_trabalho_repetido(time.time() - 86400, 1) if s["chave"].startswith("repetido-tarefa:")])

    def test_skill_cara_so_pelo_custo_de_carregar(self):
        base = dict(skill="x", acao="otimizar", usos=4, brl_carregar=0.04, brl_guiado=47.6,
                    brl_total=47.64, pct_gasto=12, porque="cara", tamanho_md=100,
                    repetidos=0, abandonadas=0)
        with mock.patch("orquestra.skillcusto.relatorio", return_value={"skills": [base]}):
            self.assertEqual(melhorias.h_skills_custo(0, 7), [])
            base["brl_carregar"] = 5.01
            self.assertEqual(len(melhorias.h_skills_custo(0, 7)), 1)

    def test_teto_de_cartoes_e_aprovacoes(self):
        candidatos = [melhorias._s("caso:%d" % i, "Script caso %d" % i, "evidência", "Criar script", "tempo", "baixo", "Sonnet", "baixo", 10 - i)
                      for i in range(10)]
        with mock.patch.object(melhorias, "HEURISTICAS", [lambda ini, dias: candidatos]), \
                mock.patch.object(melhorias, "_lancar_melhoria", lambda m, b, n: db.tarefa_nova("M%d" % m["id"], n, "orquestra")):
            novos = melhorias.analisar()
        self.assertEqual(len(novos), 5)
        self.assertEqual([m["estado"] for m in novos], ["aprovada"] * 3 + ["sugerida"] * 2)
        self.assertEqual(len(db.tarefas("nova")), 3)
        self.assertEqual(len(melhorias.lista()), 5)

    def test_cancelar_some_de_novas_e_placar(self):
        ids = [db.tarefa_nova("Sem executor %d" % i) for i in range(2)]
        out = io.StringIO()
        self.assertEqual(cli.main(["tarefa", "cancelar", *map(str, ids), "--motivo", "lote recusado"], out), 0)
        self.assertEqual(db.tarefas("nova"), [])
        self.assertEqual(len(db.tarefas("cancelada")), 2)
        self.assertEqual(db.placar(), [])
        out = io.StringIO()
        cli.main(["tarefa", "lista", "--estado", "nova"], out)
        self.assertEqual(out.getvalue(), "")
