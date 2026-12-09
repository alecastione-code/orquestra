import io
import os
import time

from tests.base import Base
from orquestra import cli, db, retrabalho


class RetrabalhoTest(Base):
    def test_placar_inclui_entrega_vazia_com_retorno_e_ignora_sem_retorno(self):
        voltou = db.tarefa_nova("Entrega vazia PR #74", nivel=0, executor="Codex", tipo="codigo")
        db.tarefa_feita(voltou, modelo="gpt-6-sol")
        sem_retorno = db.tarefa_nova("Entrega vazia sem retorno", nivel=0, executor="Codex", tipo="codigo")
        db.tarefa_feita(sem_retorno, modelo="gpt-6-sol")
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET entrega='' WHERE id IN (?, ?)", (voltou, sem_retorno))

        self.assertEqual(db.placar(), [])
        self.assertEqual(db.pr_voltou(74, "falhou revisão", "bloquear"), voltou)

        placar = db.placar()
        self.assertEqual(len(placar), 1)
        self.assertEqual((placar[0]["modelo"], placar[0]["total"], placar[0]["voltou"]), ("gpt-6-sol", 1, 1))

    def test_original_sem_reabrir_idempotente_e_placar(self):
        original = db.tarefa_nova("Entregar PR #73", nivel=3, executor="Codex", tipo="codigo")
        db.tarefa_feita(original, modelo="gpt-6-sol")
        ajuste = db.tarefa_nova("Ajuste 1 do PR #73")
        self.assertEqual(db.tarefa(ajuste)["voltas"], 0)
        self.assertEqual(db.tarefa(original)["voltas"], 1)
        db.pr_voltou(73, "tente outra vez", "bloquear")
        db.pr_voltou(73, "tente outra vez", "bloquear")
        t = db.tarefa(original)
        self.assertEqual((t["estado"], t["voltas"]), ("feita", 2))
        self.assertIsNotNone(t["concluido"])
        self.assertEqual(db.placar()[0]["voltou"], 1)
        r = db.retrabalho()
        self.assertEqual(r["modelo"][0]["voltaram"], 1)
        self.assertEqual(r["tipo"][0]["percentual"], 100)

    def test_nao_confunde_tarefa_ou_melhoria_com_pr(self):
        db.tarefa_nova("Melhoria #73: outra coisa")
        db.tarefa_nova("Conserto qualquer", brief="ver tarefa #73 no quadro")
        certo = db.tarefa_nova("Conserto do bot", brief="abrir PR; resultado em PR #73")
        self.assertEqual(db.pr_voltou(73, "falhou", "bloquear"), certo)

    def test_orfao_e_cli(self):
        out = io.StringIO()
        cli.main(["tarefa", "voltou-pr", "999", "--motivo", "falha", "--origem", "bloquear"], out)
        self.assertEqual(db.pr_orfaos(), 1)
        out = io.StringIO()
        cli.main(["placar"], out)
        self.assertIn("órfãos: 1 PRs", out.getvalue())

    def test_reconstruir_arquivos_falsos(self):
        fila = self.escreve("lote/fila.out", "10:00 #73 BLOQUEADO por fixo (falhou)\n")
        script = self.escreve("lote/lanca-73-ajuste1.sh", "# Ajuste 1 do PR #73\n")
        db.tarefa_nova("PR #73", executor="Codex")
        r = retrabalho.reconstruir(7, pasta=os.path.dirname(fila))
        self.assertEqual(r["total"], 2)
        self.assertEqual(r["por_executor"], {"Codex": 2})
        self.assertIn("último segmento", r["nota"])
        self.assertEqual(db.tarefa(1)["voltas"], 0)
        retrabalho.reconstruir(7, aplicar=True, pasta=os.path.dirname(fila))
        self.assertEqual(db.tarefa(1)["voltas"], 2)
