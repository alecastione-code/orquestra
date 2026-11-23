import importlib.util
import io
import json
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from orquestra import cli, db, efeito, melhorias
from tests.base import Base
from tests.test_melhorias import bash


class TestAuditoria(Base):
    def nova(self, problema, evidencia, causa=None):
        argv = ["melhoria", "nova", "--problema", problema, "--evidencia", evidencia, "--proposta", "registrar", "--risco", "alto"]
        if causa:
            argv += ["--causa", causa]
        self.assertEqual(cli.main(argv, io.StringIO()), 0)

    def test_ids_variaveis_nao_criam_cartao(self):
        cmd = "orq status --json --fixadas local_%s-5830-4444-aaaa-bbbbbbbbbbbb"
        self.escreve("claude/projects/p/s.jsonl", "".join(bash(cmd % ("e05a55ec" + str(i))) for i in range(3)))
        self.assertFalse([m for m in melhorias.analisar() if m["chave"].startswith("repetido-cmd:")])

    def test_comando_com_pid_tres_sessoes_uma_causa(self):
        for i in range(3):
            self.escreve("claude/projects/p/s%d.jsonl" % i, bash("python3 verificar.py --pid %d" % (12345 + i)))
        ms = [m for m in melhorias.analisar() if m["chave"].startswith("repetido-cmd:")]
        self.assertEqual(len(ms), 1)
        self.assertIn("<id>", ms[0]["chave"])

    def test_login_tres_noites_uma_causa_tres_evidencias(self):
        for i in range(3):
            with patch.object(db, "agora", return_value=time.time() + i * 86400):
                self.nova("%dª noite deslogada" % (i + 6), "noite %d" % i, "painel-deslogado")
        m = melhorias.lista()[0]
        self.assertEqual(len(m["evidencia"].splitlines()), 3)
        self.assertEqual(len(melhorias.lista()), 1)
        self.assertEqual(len(db.tarefas()), 0)

    def test_cota_chave_sem_data(self):
        with patch.object(db, "cotas", return_value=[dict(agente="codex", acima_ritmo=True, texto_ritmo="alto", restante=10, dias_ate_renovar=2)]):
            a = melhorias.h_cota_fora_do_ritmo(0, 1)[0]
            self.assertEqual(a["chave"], "cota-ritmo:codex")
            melhorias.registrar(a)
            with patch.object(db, "agora", return_value=time.time() + 86400):
                melhorias.registrar(a)
        self.assertEqual(len(melhorias.lista()), 1)

    def test_aplicada_exige_evidencia_e_tarefa_feita(self):
        out = io.StringIO()
        self.assertEqual(cli.main(["melhoria", "nova", "--problema", "Criar avisador", "--aplicada"], out), 1)
        self.assertEqual(melhorias.lista(), [])
        self.nova("Corrigir vigia", "falhou", "vigia")
        m = melhorias.lista()[0]
        self.assertEqual(cli.main(["melhoria", "aplicada", str(m["id"]), "--artefato", "a.py", "--uso", "2026-11-22: produção"], io.StringIO()), 0)
        self.assertEqual(melhorias._get(m["id"])["estado"], "aplicada")
        self.assertIn("a.py", melhorias._get(m["id"])["evidencia_aplicacao"])

    def test_script_idempotente_e_nao_mensuravel_fora_do_medir(self):
        self.nova("Caso antigo", "sem medição", "antigo")
        m = melhorias.lista()[0]
        with db.conectar() as con:
            con.execute("UPDATE melhorias SET estado='feita', criado=?, efeito='sem_medida' WHERE id=?", (time.time() - 10 * 86400, m["id"]))
        self.nova("Caso rebaixado", "aplicada sem tarefa", "rebaixado")
        r = [x for x in melhorias.lista() if x["id"] != m["id"]][0]
        with db.conectar() as con:
            con.execute("UPDATE melhorias SET estado='aplicada', tarefa_id=NULL, criado=?, efeito='sem_medida' WHERE id=?", (time.time() - 10 * 86400, r["id"]))
        script = os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts", "auditoria-20261122.py")
        a = subprocess.run([sys.executable, script, "--aplicar"], capture_output=True, text=True, env=os.environ.copy())
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertIn("nao_mensuravel=1", a.stdout)
        b = subprocess.run([sys.executable, script, "--aplicar"], capture_output=True, text=True, env=os.environ.copy())
        self.assertIn("nao_mensuravel=0", b.stdout)
        self.assertEqual(melhorias._get(m["id"])["efeito"], "nao_mensuravel")
        self.assertEqual(melhorias._get(r["id"])["estado"], "aprovada")        # rebaixada ainda será medida: não congela
        self.assertEqual(melhorias._get(r["id"])["efeito"], "sem_medida")
        self.assertEqual(melhorias.medir(0, forcar=True), [])

    def test_causa_sem_fonte_none(self):
        self.assertIsNone(efeito.valor("causa:502-deploy", ["2026-11-22"]))

    def test_causa_lida_do_baseline_sem_inventar_ausencias(self):
        self.escreve("qa/20261122-0336/baseline.json", json.dumps({"data": "2026-11-22", "peso_medido_pct": 19,
            "bugs": [{"chave": "S13", "evidencia": "26 502 de boot em 11 deploys"}]}))
        self.assertEqual(efeito.valor("causa:502-deploy", ["2026-11-22"]), 26)
        self.assertEqual(efeito.valor("causa:peso-medido-cacabugs", ["2026-11-22"]), 19)
        self.assertIsNone(efeito.valor("causa:timeout-shopee", ["2026-11-22"]))

    def test_recusado_mesmo_dia_e_evidencia_repetida_nao_reabrem(self):
        self.nova("Login caiu", "sem sessão", "painel-deslogado")
        m = melhorias.lista()[0]
        melhorias.recusar(m["id"])
        self.nova("Login caiu", "outra observação", "painel-deslogado")
        self.assertEqual(len(melhorias.lista()), 1)
        with patch.object(db, "agora", return_value=time.time() + 86400):
            self.nova("Login caiu", "sem sessão", "painel-deslogado")
        self.assertEqual(len(melhorias.lista()), 1)
        with patch.object(db, "agora", return_value=time.time() + 86400):
            self.nova("Login caiu", "nova falha", "painel-deslogado")
        self.assertEqual(len(melhorias.lista()), 2)
