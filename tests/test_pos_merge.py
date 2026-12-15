import json
from datetime import datetime, timezone
from unittest import mock

from orquestra import cerebro, db, pos_merge
from tests.base import Base


class TestPosMerge(Base):
    def test_coleta_janela_e_forca(self):
        agora = datetime(2026, 12, 14, tzinfo=timezone.utc)
        def pr(n, dia, titulo="Feature", body=""):
            return {"number": n, "mergedAt": "2026-12-%02dT12:00:00Z" % dia, "title": titulo,
                    "body": body, "mergeCommit": {"oid": "%040x" % n}, "url": "https://github.com/dono/meu-app/pull/%d" % n}
        prs = [pr(1, 1), pr(2, 1), pr(3, 1), pr(4, 1), pr(5, 1), pr(6, 11), pr(7, 1), pr(8, 1),
               pr(10, 4, "Corrige X (#2)"), pr(11, 4, "Fix parser"), pr(12, 10, "Fix #5"),
               pr(13, 4, "feat: nova tela", "fix relacionado ao #7"),
               pr(14, 4, "URGENTE: chat parado", "acompanha #8")]
        commits = [{"sha": "a" * 40, "html_url": "https://github.com/commit/revert", "commit": {
            "message": "This reverts commit %040x." % 1, "committer": {"date": "2026-12-04T12:00:00Z"}}}]
        issues = [{"title": "[bug] #4 broke", "body": "", "labels": [{"name": "bug"}],
                   "created_at": "2026-12-04T12:00:00Z", "html_url": "https://github.com/issue/1"}]
        files = {1: ["one.py"], 2: ["two.py"], 3: ["parser.py"], 4: ["four.py"], 5: ["five.py"],
                 7: ["seven.py"], 8: ["eight.py"],
                 6: ["six.py"], 10: ["two.py"], 11: ["parser.py"], 12: ["five.py"],
                 13: ["thirteen.py"], 14: ["fourteen.py"]}
        def gh(args, **kwargs):
            if args[:2] == ["pr", "list"]:
                return prs
            if "/issues?" in args[1]:
                return issues
            if "/commits?" in args[1]:
                return commits
            if "/files?" in args[1]:
                n = int(args[1].split("/pulls/")[1].split("/")[0])
                return [{"filename": f} for f in files[n]]
            if "/commits?" in args[1]:
                return []
            raise AssertionError(args)
        t = db.tarefa_nova("PR #3 parser", projeto="meu-app", nivel=2)
        with mock.patch.object(pos_merge.projeto, "_rodar", side_effect=gh):
            pos_merge.coletar(agora)
        with db.conectar() as con:
            rows = {r["pr"]: dict(r) for r in con.execute("SELECT * FROM pos_merge")}
        self.assertEqual(rows[1]["revert"], 1)
        self.assertEqual(rows[2]["hotfix_forca"], "explicito")
        self.assertEqual(rows[7]["hotfix_forca"], "")
        self.assertEqual(rows[8]["hotfix_forca"], "explicito")
        self.assertEqual(rows[3]["hotfix_forca"], "provavel")
        self.assertEqual(rows[3]["tarefa_id"], t)
        self.assertEqual(rows[4]["bug"], 1)
        self.assertEqual((rows[5]["hotfix"], rows[5]["bug"]), (0, 0))
        self.assertEqual(rows[6]["janela_fechada"], 0)

    def test_gh_falhou_nao_grava(self):
        with mock.patch.object(pos_merge.projeto, "_rodar", side_effect=RuntimeError("gh falhou")):
            with self.assertRaisesRegex(RuntimeError, "gh falhou"):
                pos_merge.coletar(datetime(2026, 12, 14, tzinfo=timezone.utc))
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM pos_merge").fetchone()[0], 0)

    def test_limite_retoma_arquivos_sem_perder_o_pr(self):
        prs = [{"number": n, "mergedAt": "2026-12-%02dT12:00:00Z" % dia, "title": titulo,
                "body": "", "mergeCommit": {"oid": "%040x" % n}, "url": "url/%d" % n}
               for n, dia, titulo in ((1, 1, "Feature"), (2, 2, "Fix A"), (3, 3, "Fix B"))]
        def gh(args, **kwargs):
            if args[:2] == ["pr", "list"]:
                return prs
            if "/files?" in args[1]:
                return [{"filename": "other.py" if "/pulls/2/" in args[1] else "same.py"}]
            return []
        with mock.patch.object(pos_merge.projeto, "_rodar", side_effect=gh), mock.patch.object(pos_merge, "MAX_GH", 5):
            pos_merge.coletar(datetime(2026, 12, 14, tzinfo=timezone.utc))
            self.assertTrue(pos_merge._ler()["arquivos"])
            pos_merge.coletar(datetime(2026, 12, 14, tzinfo=timezone.utc))
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT hotfix_forca FROM pos_merge WHERE pr=1").fetchone()[0], "provavel")

    def test_nota_pesa_defeito_e_exclui_observacao(self):
        base = {"nivel": 2, "tipo": "codigo", "total": 10, "primeira": 9,
                "total_nota": 10, "primeira_nota": 9, "defeito_7d": 3}
        self.assertEqual(cerebro.recomendar("consertar bug", [], [base])["nivel"], 3)
        self.assertEqual(cerebro.recomendar("consertar bug", [], [dict(base, defeito_7d=0)]).get("placar"), "ok")
        self.assertEqual(cerebro._taxa([dict(base, total_nota=9, primeira_nota=8, defeito_7d=0)], 2)[1], 9)

    def test_placar_conta_so_janela_fechada(self):
        ids = []
        for n in (1, 2):
            t = db.tarefa_nova("PR #%d" % n, projeto="meu-app", nivel=2, tipo="codigo")
            db.tarefa_pegar(t, "executor")
            db.tarefa_feita(t, "ok", modelo="modelo")
            db.tarefa_revisada(t)
            ids.append(t)
        with db.conectar() as con:
            for n, t in enumerate(ids, 1):
                con.execute("INSERT INTO pos_merge (repo,pr,tarefa_id,mesclado_em,hotfix,hotfix_forca,janela_fechada,conferido_em) "
                            "VALUES (?,?,?,?,?,?,?,?)", ("dono/meu-app", n, t, "2026-12-01T00:00:00Z", 1, "provavel", n - 1, 0))
        r = db.placar()[0]
        self.assertEqual((r["total"], r["total_nota"], r["em_observacao"], r["janela_fechada"], r["defeito_7d"], r["hotfix_provavel_7d"]),
                         (2, 1, 1, 1, 0, 1))

    def test_sem_repo_mostra_traco(self):
        t = db.tarefa_nova("PR #1", projeto="meu-app", nivel=2)
        db.tarefa_pegar(t, "executor")
        db.tarefa_feita(t, "ok")
        db.tarefa_revisada(t)
        with mock.patch("orquestra.config.projetos", return_value=[{"nome": "meu-app"}]):
            self.assertIsNone(db.placar()[0]["defeito_7d"])
