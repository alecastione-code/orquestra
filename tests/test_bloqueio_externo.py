import io
import os
from unittest import mock

from orquestra import cli, db
from tests.base import Base


def orq(*args, env=None):
    out = io.StringIO()
    with mock.patch.dict(os.environ, env or {}):
        code = cli.main(list(args), out)
    return code, out.getvalue()


class TestBloqueioExterno(Base):
    def setUp(self):
        super().setUp()
        for k in ("ORQ_TAREFA", "ORQ_AGENTE"):
            os.environ.pop(k, None)

    def pega(self):
        t = db.tarefa_nova("X", 2, "p")
        db.tarefa_pegar(t, "codex-1", forcar=True)
        return t

    def test_executor_sem_tipo_rc3_e_estado_igual(self):
        t = self.pega()
        code, _ = orq("tarefa", "bloqueada", str(t), "--motivo", "testes falham", env={"ORQ_TAREFA": str(t)})
        self.assertEqual(code, 3)
        self.assertEqual(db.tarefa(t)["estado"], "pega")
        code, _ = orq("tarefa", "bloqueada", str(t), "--motivo", "x", "--agente", "codex-1", "--tipo", "incompleto")
        self.assertEqual(code, 3)
        self.assertEqual(db.tarefa(t)["estado"], "pega")

    def test_executor_tipo_dono_bloqueia_com_prefixo(self):
        t = self.pega()
        code, _ = orq("tarefa", "bloqueada", str(t), "--motivo", "preciso decisão", "--tipo", "dono", env={"ORQ_TAREFA": str(t)})
        self.assertEqual(code, 0)
        self.assertEqual(db.tarefa(t)["estado"], "bloqueada")
        self.assertIn("[dono] preciso decisão", str(db.tarefa(t)))

    def test_humano_sem_tipo_bloqueia_como_antes(self):
        t = self.pega()
        code, _ = orq("tarefa", "bloqueada", str(t), "--motivo", "aguarda")
        self.assertEqual(code, 0)
        self.assertEqual(db.tarefa(t)["estado"], "bloqueada")

    def test_textos_dizem_nao_e_bloqueio(self):
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for f in ("lancar.py", "brief.py"):
            with open(os.path.join(base, "orquestra", f), encoding="utf-8") as fh:
                self.assertIn("NÃO é bloqueio", fh.read())


class TestBloqueioResultado(Base):
    """114: BLOQUEADO na 1ª linha do RESULTADO só vale com [tipo] externo; senão relança 1x."""

    def _finalizar(self, texto, brief="Pasta: %s; branch: atual; PR: nenhum\n"):
        import time
        from orquestra import lancar
        criado = time.time()
        caminho = self.escreve("res-%d.md" % int(criado * 1e6), texto)
        tid = db.tarefa_nova("Tarefa", nivel=3, brief=brief % self.tmp if "%s" in brief else brief)
        db.tarefa_pegar(tid, "codex-O%d" % tid, forcar=True)
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)",
                        (tid, "leve", 0, self.tmp, criado, caminho, "", "read-only"))
        with mock.patch.object(lancar, "lancar", return_value={"tarefa": 999}) as l:
            lancar.finalizar(tid, 0)
        return tid, l

    def test_tipo_bloqueio(self):
        from orquestra import lancar
        for linha in ("BLOQUEADO: [dono] x", "bloqueado [Cota]: x", "BLOQUEADO: [dependência] x"):
            self.assertIsNotNone(lancar._tipo_bloqueio(linha), linha)
        for linha in ("BLOQUEADO: x", "BLOQUEADO: [incompleto] x", "Pronto"):
            self.assertIsNone(lancar._tipo_bloqueio(linha), linha)

    def test_com_tipo_externo_bloqueia_sem_relancar(self):
        tid, l = self._finalizar("BLOQUEADO: [dono] falta decisão\n")
        self.assertEqual(db.tarefa(tid)["estado"], "bloqueada")
        self.assertIn("BLOQUEADO: [dono] falta decisão", db.tarefa(tid)["resultado"])
        l.assert_not_called()

    def test_sem_tipo_relanca_uma_vez_com_continuacao(self):
        tid, l = self._finalizar("BLOQUEADO: 15 de 28 testes falham\n")
        t = db.tarefa(tid)
        self.assertEqual(t["estado"], "bloqueada")
        self.assertIn("[incompleto] executor parou sem motivo externo: BLOQUEADO: 15 de 28", t["resultado"])
        l.assert_called_once()
        self.assertEqual(l.call_args.kwargs["substitui"], tid)
        self.assertTrue(l.call_args.kwargs["reusar_pasta"])
        with open(l.call_args.args[0], encoding="utf-8") as f:
            self.assertTrue(f.read().startswith("CONTINUAÇÃO da O%d" % tid))

    def test_acesso_relanca_uma_vez_e_avisa(self):
        tid, l = self._finalizar("BLOQUEADO: [acesso] falta permissão\n")
        self.assertEqual(l.call_args.kwargs["substitui"], tid)
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM mensagens WHERE texto LIKE ?", ("tarefa #%d terminou%%" % tid,)).fetchone()[0], 1)
        tid, l = self._finalizar("BLOQUEADO: [acesso] falta permissão\n", brief="CONTINUAÇÃO da O1: x\n")
        l.assert_not_called()

    def test_sem_vaga_nao_relanca(self):
        from orquestra import lancar
        with mock.patch.object(lancar, '_cabe', return_value=False):
            tid, l = self._finalizar("BLOQUEADO: [acesso] falta permissão\n")
        self.assertEqual(db.tarefa(tid)['estado'], 'bloqueada')
        l.assert_not_called()

    def test_prompt_pede_entrega_parcial(self):
        from orquestra import lancar
        with open(lancar.__file__, encoding='utf-8') as f:
            self.assertIn('Entregue o máximo que der; bloqueie só o passo', f.read())

    def test_continuacao_nao_relanca_de_novo(self):
        tid, l = self._finalizar("BLOQUEADO: 15 de 28 testes falham\n",
                                 brief="Pasta: %s; branch: atual; PR: nenhum\n\nCONTINUAÇÃO da O1: x\n")
        self.assertEqual(db.tarefa(tid)["estado"], "bloqueada")
        self.assertIn("2ª vez", db.tarefa(tid)["resultado"])
        l.assert_not_called()

    def test_bloqueado_da_prova_da_orquestra_segue_igual(self):
        import json
        with open(os.environ["ORQUESTRA_PROJETOS"], "w", encoding="utf-8") as f:
            json.dump({"projetos": [{"nome": "loja-exemplo", "prova_pr": {"rodar": ["sh", "-c", "echo '# fail 7'; exit 1"]}}]}, f)
        import time
        from orquestra import lancar
        criado = time.time()
        caminho = self.escreve("prova.md", "Pronto\n")
        tid = db.tarefa_nova("PR", nivel=3, projeto="loja-exemplo", brief="Pasta: %s; branch: atual; PR: novo\n" % self.tmp)
        db.tarefa_pegar(tid, "codex-O%d" % tid, forcar=True)
        with db.conectar() as con:
            con.execute("INSERT INTO fila_codex(tarefa_id,peso,urgente,pasta,criado,resultado_arquivo,avisar,sandbox) VALUES (?,?,?,?,?,?,?,?)",
                        (tid, "leve", 0, self.tmp, criado, caminho, "", "read-only"))
        with mock.patch.object(lancar, "lancar") as l:
            lancar.finalizar(tid, 0)
        self.assertIn("prova do projeto falhou", db.tarefa(tid)["resultado"])
        l.assert_not_called()
