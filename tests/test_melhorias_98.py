import io
import json
import time
from unittest import mock

from orquestra import cli, db, melhorias
from tests.base import Base


class TestMelhorias98(Base):
    def test_codex_sem_cota_nao_espera_o_dono(self):
        from orquestra import lancar
        m = {"id": 1, "chave": "x", "problema": "p", "evidencia": "e", "proposta": "f", "ganho": "g", "custo": "baixo",
             "risco": "baixo", "executor": "orquestrador", "projeto": "orquestra"}
        for erro, esperado in ((lancar.CotaRecusada("teto ou bloqueio", "recusado: Codex 100% usado"), ("nova", "")),
                               (ValueError("sem checkout"), ("bloqueada", "dono"))):
            with mock.patch.object(melhorias, "_lancar_melhoria", side_effect=erro):
                tid = melhorias._criar_tarefa(m)
            with db.conectar() as con:
                r = con.execute("SELECT estado, espera FROM tarefas WHERE id=?", (tid,)).fetchone()
            self.assertEqual((r["estado"], r["espera"] or ""), esperado)

    def test_voltou2_chave_estavel_e_evidencia_atualizada(self):
        ids = [db.tarefa_nova("revisão %d" % n, nivel=1) for n in range(2)]
        with db.conectar() as con:
            for tid in ids:
                for n in range(2):
                    con.execute("INSERT INTO pr_retornos(pr,origem,motivo,dia,tarefa_id,quando) VALUES (?,?,?,?,?,?)",
                                (tid, "ajuste", "motivo %d" % n, "hoje", tid, time.time()))
        with mock.patch("orquestra.melhorias.time.strftime", return_value="2026-12-15"):
            a = melhorias.h_barata_voltou(time.time() - 86400, 1)[0]
        with mock.patch("orquestra.melhorias.time.strftime", return_value="2026-12-16"):
            b = melhorias.h_barata_voltou(time.time() - 86400, 1)[0]
        self.assertEqual(a["chave"], b["chave"])
        self.assertEqual(a["chave"], "voltou2:")
        self.assertIn("motivo 0", a["evidencia"])
        mid = melhorias.registrar(a, autoaprovar=False)
        b["evidencia"] += "; novo motivo"
        self.assertIsNone(melhorias.registrar(b, autoaprovar=False))
        self.assertIn("novo motivo", melhorias._get(mid)["evidencia"])

    def test_normalizacao_de_data_hora_epoch_tail_ano_e_porta(self):
        a = "curl http://localhost:8080/api 2026-12-15 13:06 1765818360 2>&1 | tail -20"
        b = "curl http://localhost:9090/api 2026-12-16 14:07 1765904760 | head -5"
        self.assertEqual(melhorias.normalizar_comando(a), melhorias.normalizar_comando(b))
        self.assertEqual(melhorias.normalizar_comando("python3 /repo/2026/scripts/check.py --port 8080"),
                         "python3 /repo/2026/scripts/check.py --port <porta>")

    def test_comando_precisa_de_dez_ocorrencias_e_dois_dias_ou_sessoes(self):
        cmd = "curl -s https://exemplo.com/relatorio"
        p = self.escreve("claude/projects/p/um.jsonl", "".join(json.dumps({"timestamp": "2026-12-%02dT12:00:00" % (15 if n < 5 else 16),
            "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": cmd}}]}}) + "\n" for n in range(10)))
        with mock.patch("orquestra.coletores.claude_sessoes", return_value=[{"arquivo": p, "id_completo": "um"}]):
            self.assertEqual(len([s for s in melhorias.h_trabalho_repetido(time.time() - 86400, 1) if s["chave"].startswith("repetido-cmd:")]), 1)
        self.escreve("claude/projects/p/um.jsonl", "".join(json.dumps({"timestamp": "2026-12-15T12:00:00", "message": {
            "content": [{"type": "tool_use", "name": "Bash", "input": {"command": cmd}}]}}) + "\n" for _ in range(10)))
        with mock.patch("orquestra.coletores.claude_sessoes", return_value=[{"arquivo": p, "id_completo": "um"}]):
            self.assertFalse([s for s in melhorias.h_trabalho_repetido(time.time() - 86400, 1) if s["chave"].startswith("repetido-cmd:")])

    def test_comandos_prescritos_ignorados(self):
        for cmd in ("encerrar-fundo self", "orq tarefa lista", "date +%F; date +%H:%M", "cat /tmp/PASSAGEM.md"):
            self.assertIsNone(melhorias.normalizar_comando(cmd), cmd)

    def test_repetido_cmd_nunca_auto_aprovada(self):
        s = melhorias._s("repetido-cmd:curl x", "Script curl", "e", "Criar script", "tempo", "baixo", "Haiku", "baixo", 3)
        self.assertEqual(melhorias.decidir(s), "sugerida")
        mid = melhorias.registrar(s)
        self.assertEqual((melhorias._get(mid)["estado"], melhorias._get(mid)["tarefa_id"]), ("sugerida", None))
        with self.assertRaises(ValueError):
            melhorias._aplicar(mid)
        with mock.patch.object(melhorias, "_lancar_melhoria") as lancar:
            self.assertFalse(melhorias._lancavel(melhorias._get(mid)))
            self.assertEqual(melhorias.relancar(), [])
            lancar.assert_not_called()

    def test_aplicada_sem_base_fica_feita_e_aprovacao_tem_autor(self):
        s = melhorias._s("manual:sem-medida", "Melhoria", "e", "Criar script", "tempo", "baixo", "Haiku", "baixo", 3)
        mid = melhorias.registrar(s, autoaprovar=False)
        m = melhorias.aplicada(mid, "script", "2026-12-15: usado")
        self.assertEqual((m["estado"], m["efeito"]), ("feita", "nao_mensuravel"))
        self.assertEqual(sum(x["estado"] == "aplicada" for x in melhorias.lista()), 0)
        m = melhorias.definir_metrica(mid, "custo_dia", linha_base=10)
        self.assertEqual((m["estado"], m["efeito"]), ("aplicada", "aguardando"))
        with mock.patch.object(melhorias, "_criar_tarefa", return_value=db.tarefa_nova("x")):
            outro = melhorias.registrar(dict(s, chave="manual:dono"), autoaprovar=False)
            melhorias.aprovar(outro)
            auto = melhorias.registrar(dict(s, chave="manual:auto"))
        out = io.StringIO()
        cli.main(["melhorias", "lista"], out)
        self.assertIn("1 aprovadas pelo dono · 1 auto (tarefa criada)", out.getvalue())
        self.assertEqual((melhorias._get(outro)["aprovada_por"], melhorias._get(auto)["aprovada_por"]), ("dono", "auto"))

    def test_migracao_idempotente_funde_na_mais_antiga(self):
        with db.conectar() as con:
            for n in range(2):
                con.execute("INSERT INTO melhorias(chave,problema,evidencia,estado,projeto,criado,atualizado) VALUES (?,?,?,?,?,?,?)",
                            ("voltou2:2026-12-%02d" % (14 + n), "x", "prova %d" % n, "sugerida", "orquestra", n + 1, n + 1))
            con.execute("INSERT INTO melhorias(chave,problema,estado,criado,atualizado) VALUES ('x','x','aplicada',1,1)")
        out = io.StringIO()
        cli.main(["melhorias", "lista"], out)
        self.assertIn("1 aplicadas", out.getvalue())
        self.assertEqual(melhorias.migrar_legado()["voltou2_fundidas"], 1)
        self.assertEqual(melhorias.migrar_legado()["voltou2_fundidas"], 0)
        self.assertEqual([m["estado"] for m in melhorias.lista() if m["chave"] == "voltou2:"].count("sugerida"), 1)
        self.assertIn("prova 1", next(m for m in melhorias.lista() if m["chave"] == "voltou2:" and m["estado"] == "sugerida")["evidencia"])
        self.assertEqual(next(m for m in melhorias.lista() if m["chave"] == "x")["estado"], "feita")
