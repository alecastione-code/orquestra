import io
import json
import os
from types import SimpleNamespace
from unittest import mock

from orquestra import cli, db, esquecidos, familia_pos_deploy as fp
from tests.base import Base


SHA = "a" * 40


def pr(n):
    return {"number": n, "mergedAt": "2099-12-13T10:00:00Z", "mergeCommit": {"oid": SHA}}


class TestFamiliaPosDeploy(Base):
    def setUp(self):
        super().setUp()
        qa = self.escreve("qa/20261212-0300/invariantes.json", json.dumps({"regras": [{"id": "N01", "n": 2, "amostra": [{"sku": "A", "conta_id": 1, "comprador": "oculto"}]}]}))
        os.utime(qa, (1797000000, 1797000000))
        cfg = self.escreve("familia_pos_deploy.json", json.dumps({
            "janela_min_h": 6, "janela_medicao_h": 6, "timeout_s": 120, "projeto_railway": "p1", "servico_railway": "s1",
            "comandos": {"N": ["railway", "ssh", "-p", "{projeto_railway}", "-s", "{servico_railway}", "node", "-"],
                         "S": ["railway", "logs", "-p", "{projeto_railway}", "-s", "{servico_railway}", "--json", "--since", "{janela_medicao_h}h"],
                         "S13": ["railway", "logs", "-p", "{projeto_railway}", "-s", "{servico_railway}", "--http", "--json", "--since", "{janela_medicao_h}h"]}}))
        patcher = mock.patch.dict(os.environ, {"ORQUESTRA_FAMILIA_POS_DEPLOY_CONFIG": cfg})
        patcher.start()
        self.addCleanup(patcher.stop)

    def registrar(self, titulo="Conserto caça-bugs N01 PR #100"):
        tid = db.tarefa_nova(titulo, projeto="meu-app", brief="família N01")
        with mock.patch.object(esquecidos, "_gh_prs", return_value=[pr(100)]):
            esquecidos.fechar_tarefas_de_prs_mesclados()
            esquecidos.fechar_tarefas_de_prs_mesclados()
        return tid

    def conferir(self, tid, medida, agora=1800000000):
        with mock.patch.object(fp, "_publicado", return_value=True), mock.patch.object(fp, "_medir", side_effect=medida) as m:
            fp.conferir(agora)
            fp.conferir(agora + 6 * 3600)
            return m

    def test_zera_e_idempotencia(self):
        tid = self.registrar()
        self.assertEqual(db.tarefa(tid)["estado"], "aguardando")
        self.assertEqual(fp.listar()[0]["base_n"], 2)
        self.assertNotIn("comprador", fp.listar()[0]["base_amostra"])
        m = self.conferir(tid, [(0, [])])
        fp.conferir(1800000000 + 7 * 3600)
        self.assertEqual(m.call_count, 1)
        self.assertEqual(db.tarefa(tid)["estado"], "feita")
        self.assertIn("2 → 0", db.tarefa(tid)["etapa"])

    def test_amostra_antiga_sumiu(self):
        tid = self.registrar()
        self.conferir(tid, [(3, [{"sku": "B", "conta_id": 1}])])
        self.assertEqual(db.tarefa(tid)["estado"], "feita")

    def test_persiste_devolve_e_segunda_bloqueia(self):
        tid = self.registrar()
        self.conferir(tid, [(2, [{"sku": "A", "conta_id": 1}])])
        self.assertEqual(db.tarefa(tid)["estado"], "pega")
        self.assertEqual(db.tarefa(tid)["voltas"], 1)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET ref='PR #101' WHERE id=?", (tid,))
        with mock.patch.object(esquecidos, "_gh_prs", return_value=[pr(101), pr(100)]):
            esquecidos.fechar_tarefas_de_prs_mesclados()
        self.assertEqual(db.tarefa(tid)["estado"], "aguardando")
        self.conferir(tid, [(2, [{"sku": "A", "conta_id": 1}])], 1800100000)
        self.assertEqual(db.tarefa(tid)["estado"], "bloqueada")
        self.assertEqual(db.tarefa(tid)["espera"], "dono")
        self.assertEqual(len(db.msgs("orquestrador-meu-app")), 1)

    def test_falha_tres_vezes_um_aviso(self):
        tid = self.registrar()
        with mock.patch.object(fp, "_publicado", return_value=True), mock.patch.object(fp, "_medir", side_effect=RuntimeError("ssh caiu")):
            fp.conferir(1800000000)
            for i in range(5):
                fp.conferir(1800000000 + 6 * 3600 + i * 1800)
        self.assertEqual(db.tarefa(tid)["estado"], "aguardando")
        self.assertEqual(fp.listar()[0]["falhas"], 5)
        self.assertEqual(len(db.msgs("orquestrador-meu-app")), 1)

    def test_sem_familia_fecha_e_cli_lista(self):
        tid = db.tarefa_nova("Revisão PR #100")
        with mock.patch.object(esquecidos, "_gh_prs", return_value=[pr(100)]):
            esquecidos.fechar_tarefas_de_prs_mesclados()
        self.assertEqual(db.tarefa(tid)["estado"], "feita")
        fam = self.registrar()
        out = io.StringIO()
        cli.main(["familias-pos-deploy", "--json"], out)
        self.assertEqual(json.loads(out.getvalue())[0]["tarefa_id"], fam)

    def test_comandos_railway_e_git_sao_so_leitura(self):
        arq = self.escreve("claude/skills/caca-bugs/scripts/invariantes.js", "#!/usr/bin/env node\nconsole.log('{}')\n")
        respostas = [SimpleNamespace(returncode=0, stdout=json.dumps({"regras": [{"id": "N01", "n": 1, "amostra": [{"sku": "A", "comprador": "oculto"}]}], "avisos": []}), stderr="")]
        with mock.patch.object(fp.subprocess, "run", side_effect=respostas) as run:
            n, amostra = fp._medir({}, "N01", fp.configuracao())
        self.assertEqual((n, amostra), (1, [{"sku": "A"}]))
        self.assertEqual(run.call_args.args[0][-2:], ["node", "-"])
        self.assertIn(";(function(){", run.call_args.kwargs["input"])
        with mock.patch.dict(os.environ, {"ORQUESTRA_FAMILIA_CHECKOUT": self.tmp}), mock.patch.object(fp.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertTrue(fp._publicado({}, SHA))
        self.assertEqual(run.call_args.args[0][-3:], ["--is-ancestor", SHA, "origin/producao"])
        self.assertIn("--http", fp._comando("S13", fp.configuracao()))

    def test_s02_conta_source_timeout_mesmo_sem_alerta_da_sonda(self):
        self.escreve("claude/skills/caca-bugs/scripts/sondas/s02-conversas-timeout.js", "module.exports=()=>null")
        log = json.dumps({"timestamp": "2026-12-15T18:00:00Z", "message": "source_timeout conta=7"})
        respostas = [SimpleNamespace(returncode=0, stdout=log, stderr=""), SimpleNamespace(returncode=0, stdout="null", stderr="")]
        with mock.patch.object(fp.subprocess, "run", side_effect=respostas), mock.patch.object(fp.time, "time", return_value=db.parse_instante("2026-12-15T18:30:00Z")):
            self.assertEqual(fp._medir({}, "S02", fp.configuracao()), (1, []))

    def test_linha_base_c_de_servidor(self):
        arq = self.escreve("qa/20261212-0400/parte-C1c.json", json.dumps({"grupos": {"S02": {"liquido": 3}}}))
        os.utime(arq, (1797001000, 1797001000))
        self.assertEqual(fp.linha_base({"projeto": "meu-app"}, "S02", 1797100000), (3, []))

    def test_vigia_uma_vez_por_rodada(self):
        with mock.patch.object(fp, "conferir") as conferir:
            fp.vigiar(1800000000)
            fp.vigiar(1800000001)
            fp.vigiar(1800001800)
        self.assertEqual(conferir.call_count, 2)
