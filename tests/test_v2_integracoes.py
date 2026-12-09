import json
import os
import time
import unittest
from unittest import mock

from orquestra import aovivo, config, db, gate, projeto, timeline, vigia
from tests.base import Base

PR_OK = {"number": 1, "title": "ok", "headRefName": "qa/t1", "isDraft": False, "url": "u",
         "statusCheckRollup": [{"name": "a", "status": "COMPLETED", "conclusion": "SUCCESS"}, {"name": "b", "status": "COMPLETED", "conclusion": "SKIPPED"}]}
PR_FALHA = {"number": 2, "title": "ruim", "headRefName": "fix/x", "statusCheckRollup": [{"name": "Release tests 1/2", "status": "COMPLETED", "conclusion": "FAILURE"}]}
PR_RODANDO = {"number": 3, "title": "andando", "headRefName": "t466c-pub", "statusCheckRollup": [{"name": "a", "status": "IN_PROGRESS", "conclusion": ""}]}
PR_OUTRO = {"number": 4, "title": "dependabot", "headRefName": "dependabot/npm/x", "statusCheckRollup": []}
CANCELADO = {"number": 5, "title": "cancelado", "headRefName": "jarvis/y", "statusCheckRollup": [{"name": "a", "status": "COMPLETED", "conclusion": "CANCELLED"}]}


class TestProjeto(Base):
    def test_gate_e_filtro_de_ramos(self):
        r = {p["numero"]: p for p in projeto.resumir_prs([PR_OK, PR_FALHA, PR_RODANDO, PR_OUTRO, CANCELADO])}
        self.assertEqual(set(r), {1, 2, 3, 5})  # dependabot fora
        self.assertEqual((r[1]["gate"], r[2]["gate"], r[3]["gate"], r[5]["gate"]), ("ok", "falhou", "pendente", "ok"))
        self.assertEqual(r[2]["falhos"], ["Release tests 1/2"])

    def test_alerta_so_na_virada_para_falhou(self):
        antes = {1: "ok", 2: "pendente"}
        prs = projeto.resumir_prs([PR_OK, PR_FALHA])
        self.assertEqual([p["numero"] for p in projeto.alertas(prs, antes)], [2])
        self.assertEqual(projeto.alertas(prs, {1: "ok", 2: "falhou"}), [])
        self.assertEqual(projeto.alertas(prs, {}), [])  # primeira leitura não alerta

    def test_atualizar_com_gh_simulado_alerta_e_le_fila_unica(self):
        os.environ["ORQUESTRA_SEM_NOTIFICAR"] = "1"
        self.escreve("logs/fila.out", "17:43 #269 MERGED\n19:45 fim\n")
        pendente = dict(PR_FALHA, statusCheckRollup=[{"name": "t", "status": "IN_PROGRESS"}])
        projeto._gates.clear()
        with mock.patch("orquestra.projeto._rodar", side_effect=[[pendente], [], [PR_FALHA], []]):
            projeto.atualizar(); d = projeto.atualizar()
        self.assertEqual(d["gates_falhos"], 1)
        self.assertEqual(d["fila_unica"][-1], "19:45 fim")
        self.assertTrue([m for m in db.msgs("orquestrador") if "GATE FALHOU no PR #2" in m["texto"]])
        os.environ.pop("ORQUESTRA_SEM_NOTIFICAR")

    LOG = ("Release tests 2/2\tUNKNOWN STEP\t2026-12-01T03:39:43.8815710Z \u2716 suite pai (9.1ms)\n"
           "Release tests 2/2\tUNKNOWN STEP\t2026-12-01T03:39:43.8815710Z \u2716 meta/itens soma apelido antigo (2.385083ms)\n"
           "Release tests 2/2\tUNKNOWN STEP\t2026-12-01T03:44:14.2183850Z \u2716 failing tests:\n"
           "Release tests 2/2\tUNKNOWN STEP\t2026-12-01T03:44:14.2184100Z test at tests/x.test.js:285:1\n"
           "Release tests 2/2\tUNKNOWN STEP\t2026-12-01T03:44:14.2184520Z \u2716 meta/itens soma apelido antigo (2.385083ms)\n"
           "Release tests 2/2\tUNKNOWN STEP\t2026-12-01T03:44:14.2184940Z   AssertionError: 0 !== 13\n")

    def test_nome_do_teste_que_falhou_vem_do_log(self):
        self.assertEqual(projeto.testes_falhos(self.LOG), ["meta/itens soma apelido antigo"])  # só o resumo: sem "suite pai"
        sem_resumo = "\n".join(l for l in self.LOG.splitlines() if "failing tests" not in l and "x.test" not in l)
        self.assertEqual(projeto.testes_falhos(sem_resumo.split("\n", 1)[1]), ["meta/itens soma apelido antigo"])
        self.assertEqual(projeto.testes_falhos(""), [])
        rollup = [{"name": "Release tests 2/2", "conclusion": "FAILURE",
                   "detailsUrl": "https://github.com/o/r/actions/runs/46566126171/job/142374555653"},
                  {"name": "ok", "conclusion": "SUCCESS", "detailsUrl": "https://github.com/o/r/actions/runs/1/job/2"}]
        self.assertEqual(projeto.jobs_falhos(rollup), [("Release tests 2/2", "142374555653")])

    def test_alerta_traz_o_teste_e_gh_falho_nao_trava(self):
        os.environ["ORQUESTRA_SEM_NOTIFICAR"] = "1"
        url = "https://github.com/o/r/actions/runs/46566126171/job/142374555653"
        falha = dict(PR_FALHA, statusCheckRollup=[dict(PR_FALHA["statusCheckRollup"][0], detailsUrl=url)])
        pendente = dict(PR_FALHA, statusCheckRollup=[{"name": "t", "status": "IN_PROGRESS"}])
        projeto._gates.clear()
        with mock.patch("orquestra.projeto._em_2o_plano", side_effect=lambda f: f()), \
                mock.patch("orquestra.projeto._rodar", side_effect=[[pendente], [], [falha], [], self.LOG]) as r:
            projeto.atualizar(); projeto.atualizar()
        self.assertIn("142374555653", r.call_args_list[-1][0][0])
        self.assertTrue([m for m in db.msgs("orquestrador") if m["texto"].endswith("Release tests 1/2 · teste: meta/itens soma apelido antigo")])
        projeto._gates.clear()
        with mock.patch("orquestra.projeto._em_2o_plano", side_effect=lambda f: f()), \
                mock.patch("orquestra.projeto._rodar", side_effect=[[dict(pendente, number=7)], [], [dict(falha, number=7)], [], RuntimeError("timeout")]):
            projeto.atualizar(); projeto.atualizar()
        self.assertTrue([m for m in db.msgs("orquestrador") if m["texto"].startswith("GATE FALHOU no PR #7") and m["texto"].endswith("Release tests 1/2")])
        os.environ.pop("ORQUESTRA_SEM_NOTIFICAR")

    def test_gh_indisponivel_nao_quebra(self):
        with mock.patch("orquestra.projeto._rodar", side_effect=RuntimeError("sem rede")):
            self.assertEqual(projeto.atualizar()["erro"], "sem rede")


class TestVigia(Base):
    def rows(self, vivo):
        txt = "  900     1  1.0 100 00:05 S    /bin/bash /x/vigia/vigia-faturamento.sh\n" if vivo else "  901 1 0.0 10 00:01 S  zsh\n"
        return aovivo.parse_ps(txt)

    def test_rodada_vira_tarefa_nivel_0_com_duracao_e_status(self):
        self.escreve("logs/vigia/ultimo.json", json.dumps({"medido_em": "2026-11-07T22:00:00Z", "contas": [{"p": {"status": "ok"}}]}))
        vigia.verificar(self.rows(True))
        t = db.tarefas("pega")[0]
        self.assertEqual((t["projeto"], t["nivel"], t["pid"], t["tipo"]), ("vigia", 0, 900, "vigia"))
        time.sleep(0.05)
        vigia.verificar(self.rows(False))
        t = db.tarefas("feita")[0]  # nível 0 fecha direto, sem revisão
        self.assertIn("ok", t["resultado"])
        self.assertGreaterEqual(vigia.rodadas()[0]["duracao"], 0)

    def test_status_de_atencao_quando_alguma_conta_nao_esta_ok(self):
        self.escreve("logs/vigia/ultimo.json", json.dumps({"medido_em": "x", "contas": [{"a": {"status": "ok"}}, {"b": {"status": "queda"}}]}))
        vigia.verificar(self.rows(True)); vigia.verificar(self.rows(False))
        self.assertIn("atenção: queda", db.tarefas("feita")[0]["resultado"])

    def test_teste_do_painel_com_nome_parecido_nao_vira_rodada(self):
        """09/11: o gate do CI (node --test ... tests/operations/vigia-faturamento-servidor.test.js) virava 2 cards de vigia."""
        txt = "  950 1 60.0 1000 12:00 S  node --test --test-shard=1/2 tests/operations/vigia-faturamento-servidor.test.js\n"
        self.assertEqual(vigia.verificar(aovivo.parse_ps(txt)), 0)
        self.assertEqual(db.tarefas(), [])

    def test_nao_duplica_enquanto_roda(self):
        vigia.verificar(self.rows(True)); vigia.verificar(self.rows(True))
        self.assertEqual(len(db.tarefas()), 1)


class TestLinhaDoTempo(Base):
    def test_dia_e_markdown(self):
        t = db.tarefa_nova("Consertar X", nivel=2)
        db.tarefa_pegar(t, "sonnet-1")
        db.tarefa_feita(t, "feito em 3 linhas", modelo="claude-sonnet-5-5", tokens_in=1000, tokens_out=500)
        db.tarefa_revisada(t)
        with db.conectar() as con:
            db.evento(con, "alerta", "TRAVADA codex:1")
        md = timeline.markdown()
        self.assertIn("# Linha do tempo", md)
        self.assertIn("sonnet-1", md)
        self.assertIn("Consertar X", md)
        self.assertIn("feito em 3 linhas", md)
        self.assertIn("TRAVADA codex:1", md)
        self.assertIn("estimativa", md)
        self.assertEqual(timeline.dia("1999-01-01")["itens"], [])


if __name__ == "__main__":
    unittest.main()


class TestGateCI(Base):
    """09/11: o gate do CI (suíte em 2 metades nos actions-runner locais) aparece no Ao vivo com o PR da vez."""
    CMD = ("/home/x/actions-runner-meu-app-2/_work.noindex/_tool/node/24/bin/node --test --test-concurrency=1 "
           "--test-shard=1/2 tests/operations/vigia-faturamento-servidor.test.js")

    def rows(self, *linhas):
        return aovivo.parse_ps("".join("  %d 1 60.0 1000 12:00 S  %s\n" % (pid, cmd) for pid, cmd in linhas))

    def test_metade_da_suite_vira_card_com_pr_maquina_e_tentativa(self):
        self.escreve("logs/fila.out", "14:20 #318 REVISAR (backend)\n14:47 #318 gate falhou, rerun\n")
        self.assertEqual(gate.verificar(self.rows((960, self.CMD))), 1)
        t = db.tarefas("pega")[0]
        self.assertEqual((t["titulo"], t["projeto"], t["nivel"], t["pid"]), ("Gate #318 · testes 1/2 · máquina 2 · 2ª tentativa", "gate", 0, 960))
        self.assertEqual(vigia.verificar(self.rows((960, self.CMD))), 0, "o teste com nome do vigia não vira rodada do vigia")
        gate.verificar(self.rows((960, self.CMD)))
        self.assertEqual(len(db.tarefas("pega")), 1, "não duplica enquanto roda")
        gate.verificar(self.rows())
        self.assertEqual(db.tarefas("pega"), [])
        self.assertIn("terminaram", db.tarefas("feita")[0]["resultado"])

    def test_pr_da_vez_vem_do_retrato_e_runner_sem_numero_e_maquina_1(self):
        projeto._cache.update(dados={"prs": [{"numero": 319, "gate": "pendente", "vez": True}, {"numero": 315, "gate": "pendente", "vez": False}]})
        try:
            gate.verificar(self.rows((961, self.CMD.replace("meu-app-2", "meu-app").replace("1/2", "2/2"))))
            self.assertEqual(db.tarefas("pega")[0]["titulo"], "Gate #319 · testes 2/2 · máquina 1")
        finally:
            projeto._cache.update(dados=None)

    def test_filho_com_a_mesma_linha_nao_duplica_o_card(self):
        txt = "  970 1 60.0 1000 12:00 S  %s\n  971 970 50.0 900 11:00 S  %s --heap-prof\n" % (self.CMD, self.CMD)
        self.assertEqual(gate.verificar(aovivo.parse_ps(txt)), 1)
        self.assertEqual([t["pid"] for t in db.tarefas("pega")], [970])

    def test_vez_no_resumo_dos_prs(self):
        pr = dict(PR_RODANDO, labels=[{"name": "fila:vez"}])
        self.assertTrue(projeto.resumir_prs([pr])[0]["vez"])
        self.assertFalse(projeto.resumir_prs([PR_RODANDO])[0]["vez"])


class TestProjetoConfig(Base):
    def test_sem_projetos_json_nada_quebra(self):
        os.environ["ORQUESTRA_PROJETOS"] = os.path.join(self.tmp, "nao-existe.json")
        self.assertEqual(config.projetos(), [])
        self.assertEqual(config.projeto(), {})
        self.assertIn("nenhum projeto", projeto.atualizar()["erro"])
        self.assertEqual(len(projeto.resumir_prs([PR_OK])), 1)       # sem prefixos_ramo: todo ramo conta
        self.assertTrue(projeto.gate_de_verdade(["x"], set()))

    def test_projeto_por_nome_e_repo(self):
        self.assertEqual(config.projeto("meu-app")["repo"], "dono/meu-app")
        self.assertEqual(config.repo_projeto("nao-existe"), "")
