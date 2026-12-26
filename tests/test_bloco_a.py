import io
import json
import os
import re
import stat
import subprocess
import sys
import time
import unittest
from unittest import mock

from orquestra import brief, cli, db, esperar, hook, lancar
from tests.base import Base


def orq(*a):
    out = io.StringIO()
    return cli.main(list(a), out), out.getvalue()


class TestEsperar(Base):
    def test_exige_condicao(self):
        with self.assertRaises(ValueError):
            esperar.esperar()

    def test_feita_ja_pronta_retorna_na_hora(self):
        t = db.tarefa_nova("x", nivel=0); db.tarefa_pegar(t, "a"); db.tarefa_feita(t, "tudo certo")
        cod, linha = esperar.esperar(feita=t, timeout=5, dormir=lambda s: None)
        self.assertEqual(cod, 0)
        self.assertIn("FEITA #%d" % t, linha)

    def test_acorda_na_falha_e_na_travada_e_ignora_antigas(self):
        with db.conectar() as con:
            db.evento(con, "alerta", "FALHOU antigo")
        passos = []

        def dormir(s):
            passos.append(s)
            if len(passos) == 1:
                with db.conectar() as con:
                    db.evento(con, "alerta", "TRAVADA codex:1 — x")
                    db.evento(con, "alerta", "FALHOU codex:2 — y")
        cod, linha = esperar.esperar(falha=True, timeout=60, dormir=dormir)
        self.assertEqual((cod, linha), (0, "FALHOU codex:2 — y"))  # --falha não acorda por TRAVADA
        passos.clear()
        cod, linha = esperar.esperar(travada=True, timeout=60, dormir=dormir)
        self.assertEqual(cod, 0)
        self.assertIn("TRAVADA", linha)

    def test_merge_pela_fila_unica(self):
        self.escreve("logs/fila.out", "17:43 #269 MERGED\n")
        def dormir(s):
            with open(os.path.join(self.tmp, "logs/fila.out"), "a") as f:
                f.write("19:45 #271 MERGED b5f9322\n")
        cod, linha = esperar.esperar(merge=True, timeout=60, dormir=dormir)
        self.assertEqual(cod, 0)
        self.assertIn("#271 MERGED", linha)

    def test_timeout_devolve_codigo_2(self):
        relogio = [1000.0]
        def agora(): return relogio[0]
        def dormir(s): relogio[0] += 1000
        cod, linha = esperar.esperar(falha=True, timeout=1500, dormir=dormir, agora=agora)
        self.assertEqual(cod, 2)
        self.assertIn("TIMEOUT", linha)

    def test_parse_timeout(self):
        self.assertEqual(esperar.parse_timeout("55m"), 3300)
        self.assertEqual(esperar.parse_timeout("2h"), 7200)
        self.assertEqual(esperar.parse_timeout("10"), 600)

    def test_pr_ignora_ruido_e_outro_pr(self):
        fila = self.escreve("logs/fila.out", "09:00 #865 FALHOU antigo\n")
        def dormir(_):
            with open(fila, "a") as f:
                f.write("09:01 #865 gate falhou, rerun\n09:02 #865 refila\n"
                        "From origin\nHEAD is now abc\n* branch main\n"
                        "09:03 #865 failed to get runs\n09:04 #8650 MERGED\n"
                        "09:05 #866 MERGED\n09:06 #865 FALHOU 2x\n")
        self.assertEqual(esperar.esperar(prs=[865], dormir=dormir, timeout=5),
                         (0, "PR #865: 09:06 #865 FALHOU 2x"))

    def test_pr_eventos_decisivos(self):
        fila = self.escreve("logs/fila.out", "")
        for evento in ("MERGED", "BLOQUEADO", "REVISAR", "revisado por Ana", "fim rc=1"):
            def dormir(_):
                with open(fila, "a") as f:
                    f.write("#865 " + evento + "\n")
            self.assertEqual(esperar.esperar(prs=[865], dormir=dormir, timeout=5)[1],
                             "PR #865: #865 " + evento)

    def test_varias_feitas_primeira_concluida_e_cli(self):
        a = db.tarefa_nova("a", nivel=0)
        b = db.tarefa_nova("b", nivel=0)
        db.tarefa_pegar(b, "agente")
        db.tarefa_feita(b, "pronta")
        for args in (("--feita", str(a), "--feita", str(b)),
                     ("--feita", "%s,%s" % (a, b))):
            cod, linha = orq("esperar", *args, "--timeout", "2h")
            self.assertEqual(cod, 0)
            self.assertIn("FEITA #%d" % b, linha)

    def test_arquivo_ignora_vaga_e_combina_condicoes(self):
        log = self.escreve("cruzada.out", "APROVADO antigo\n")
        outro = self.escreve("outro.out", "")
        fila = self.escreve("logs/fila.out", "")
        def dormir(_):
            with open(log, "a") as f:
                f.write("SEM-VAGA APROVADO\nrc=3 APROVADO\nVAGA LIVRE APROVADO\n")
            with open(outro, "a") as f:
                f.write("APROVADO cruzada\n")
            with open(fila, "a") as f:
                f.write("#865 gate falhou, rerun\n")
        cod, linha = esperar.esperar(prs=[865], arquivos=[(log, "APROVADO"), (outro, "APROVADO")],
                                    dormir=dormir, timeout=5)
        self.assertEqual((cod, linha), (0, "LOG outro.out: APROVADO cruzada"))
        cod, linha = orq("esperar", "--arquivo", log, "--padrao", "APROVADO",
                          "--arquivo", outro, "--padrao", "APROVADO", "--timeout", "0s")
        self.assertEqual(cod, 2)
        self.assertEqual(len(linha.splitlines()), 1)


class TestLancar(Base):
    def setUp(self):
        super().setUp()
        self.codex = self.escreve("bin/codex", "#!/bin/sh\necho \"args: $@\" | head -c 1000\nexit 3\n")
        os.chmod(self.codex, 0o755)
        os.environ["ORQUESTRA_CODEX_BIN"] = self.codex
        self.brief = self.escreve("brief.md", "# T900 — Fazer a coisa\n\nCorpo do brief.\n")
        os.makedirs(os.path.join(self.tmp, "wt"))

    def tearDown(self):
        os.environ.pop("ORQUESTRA_CODEX_BIN", None)
        super().tearDown()

    def test_pedido_sol_legado_lanca_sol_atual_e_avisa(self):
        err, out = io.StringIO(), io.StringIO()
        with mock.patch("sys.stderr", err):
            rc = cli.main(["lancar", "codex", "--brief", self.brief, "--dir", os.path.join(self.tmp, "wt"),
                           "--modelo", "gpt-6-sol"], out)
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn("gpt-6-sol é legado; usando gpt-6.2-sol", err.getvalue())
        t = db.tarefas()[0]
        self.assertEqual((t["estado"], t["nivel"], t["modelo"]), ("pega", 2, "gpt-6.2-sol"))
        self.assertGreater(t["pid"], 0)
        self.assertIn("pid %d" % t["pid"], out.getvalue())
        for _ in range(40):
            time.sleep(0.1)
            with open(t["log"]) as f:
                log = f.read()
            if "exit 3" in log:
                break
        self.assertIn("exec -m gpt-6.2-sol --sandbox workspace-write -c sandbox_workspace_write.network_access=true --add-dir", log)
        self.assertIn("# T900 — Fazer a coisa", log)
        self.assertIn("exit 3", log)  # rodapé que o ao-vivo lê como código de saída

    def test_luna_desligada_usa_nivel_2_e_peso_leve(self):
        with mock.patch.object(lancar, "_limites_executor", return_value=dict(lancar._limites_executor(), luna_para_sol=True)):
            r = lancar.lancar(self.brief, "gpt-6-luna", os.path.join(self.tmp, "wt"))
        self.assertEqual(db.tarefa(r["tarefa"])["nivel"], 2)
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT peso FROM fila_codex WHERE tarefa_id=?", (r["tarefa"],)).fetchone()["peso"], "leve")

    def test_sol_nunca_vira_luna_sozinho_com_cota_alta(self):
        cota = {"agente": "codex", "estoura": True, "ritmo_atual": 17.1, "usado_pct": 86.0,
                "ritmo_permitido": 13.8, "previsao_fim_pct": 120, "restante": 14.0}
        with mock.patch("orquestra.lancar.db.cotas", return_value=[cota]), \
             mock.patch.object(lancar, "_limites_executor", return_value=dict(lancar._limites_executor(), luna_para_sol=False)):
            r = lancar.lancar(self.brief, "gpt-6.2-sol", os.path.join(self.tmp, "wt"))
        self.assertEqual(r["modelo"], "gpt-6.2-sol")
        self.assertEqual(db.tarefa(r["tarefa"])["modelo"], "gpt-6.2-sol")
        self.assertEqual(r["aviso"], "Codex 86% usado agora (teto do sol 85)")

    def test_sol_mantido_quando_urgente_ou_forcar(self):
        cota = {"agente": "codex", "estoura": True, "ritmo_atual": 17.1, "usado_pct": 86.0,
                "ritmo_permitido": 13.8, "previsao_fim_pct": 120, "restante": 14.0}
        with mock.patch("orquestra.lancar.db.cotas", return_value=[cota]):
            for flags in ({"urgente": True}, {"forcar": True}):
                r = lancar.lancar(self.brief, "gpt-6.2-sol", os.path.join(self.tmp, "wt"), **flags)
                self.assertEqual(r["modelo"], "gpt-6.2-sol")
                self.assertIsNone(r["aviso"])

    def test_sol_no_ritmo_e_luna_sem_cota_deixam_modelo(self):
        em_dia = {"agente": "codex", "estoura": True, "ritmo_atual": 40.0, "usado_pct": 14.0,
                  "ritmo_permitido": 13.8, "previsao_fim_pct": 120, "restante": 86.0}
        with mock.patch("orquestra.lancar.db.cotas", return_value=[em_dia]):
            r = lancar.lancar(self.brief, "gpt-6.2-sol", os.path.join(self.tmp, "wt"))
        self.assertEqual((r["modelo"], r["aviso"]), ("gpt-6.2-sol", None))
        with mock.patch("orquestra.lancar.db.cotas", return_value=[]), \
             mock.patch.object(lancar, "_limites_executor", return_value=dict(lancar._limites_executor(), luna_para_sol=False)):
            r = lancar.lancar(self.brief, "gpt-6-luna", os.path.join(self.tmp, "wt"))
        self.assertEqual((r["modelo"], r["aviso"]), ("gpt-6-luna", None))

    def test_cli_avisa_troca_de_sol(self):
        cota = {"agente": "codex", "estoura": True, "ritmo_atual": 17.1, "usado_pct": 86.0,
                "ritmo_permitido": 13.8, "previsao_fim_pct": 120, "restante": 14.0}
        err = io.StringIO()
        with mock.patch("orquestra.lancar.db.cotas", return_value=[cota]), mock.patch("sys.stderr", err):
            cli.main(["lancar", "codex", "--brief", self.brief, "--dir", os.path.join(self.tmp, "wt")], io.StringIO())
        self.assertIn("Codex 86% usado agora (teto do sol 85)", err.getvalue())

    def test_tarefa_nova_aviso_somente_execucao_claude(self):
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            cli.main(["tarefa", "nova", "Executar brief 9", "--executor", "Claude Sonnet"], io.StringIO())
        self.assertIn("aviso: execução no Claude", err.getvalue())
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            cli.main(["tarefa", "nova", "Revisão", "--executor", "Sonnet", "--tipo", "revisao"], io.StringIO())
        self.assertEqual(err.getvalue(), "")
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            cli.main(["tarefa", "nova", "Executar brief 10", "--executor", "Codex", "--tipo", "script"], io.StringIO())
        self.assertEqual(err.getvalue(), "")

    def test_recusa_com_codex_ativo_e_cota_baixa_exceto_forcar(self):
        db.cota_registrar("codex", 70, time.time() + 86400 * 3)  # sobra 30%
        with mock.patch("orquestra.lancar.coletores.codex_processos", return_value=[{"pid": 1}]):
            with self.assertRaises(ValueError) as e:
                lancar.lancar(self.brief, "gpt-6.2-sol", os.path.join(self.tmp, "wt"))
            self.assertIn("< 40%", str(e.exception))
            self.assertEqual(db.tarefas(), [])  # nada foi criado
            lancar.lancar(self.brief, "gpt-6.2-sol", os.path.join(self.tmp, "wt"), forcar=True)
        with mock.patch("orquestra.lancar.coletores.codex_processos", return_value=[]):
            lancar.lancar(self.brief, "gpt-6.2-sol", os.path.join(self.tmp, "wt"))  # nenhum ativo: passa

    def test_modelo_e_pasta_invalidos(self):
        with self.assertRaises(ValueError):
            lancar.lancar(self.brief, "gpt-9", os.path.join(self.tmp, "wt"))
        with self.assertRaises(ValueError):
            lancar.lancar(self.brief, "gpt-6.2-sol", "/nao/existe")


class TestHook(Base):
    def test_registra_pulso_com_projeto_modelo_ferramenta(self):
        tr = self.escreve("t.jsonl", json.dumps({"message": {"model": "claude-sonnet-5-5"}}) + "\n")
        hook.processar(json.dumps({"session_id": "abcdef123456", "cwd": "/x/meu-projeto", "tool_name": "Bash", "transcript_path": tr}))
        p = db.pulsos_recentes()[0]
        self.assertEqual(p["agente"], "claude:abcdef12")
        self.assertEqual(p["nota"], "meu-projeto · claude-sonnet-5-5 · Bash")

    def test_script_e_silencioso_e_sempre_sai_com_zero(self):
        script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "hook-pulso.sh")
        for entrada in ("lixo que não é json", "", json.dumps({"session_id": "s1", "cwd": "/a/b", "hook_event_name": "Stop"})):
            r = subprocess.run([script], input=entrada, capture_output=True, text=True, env=dict(os.environ))
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(db.pulsos_recentes()[0]["agente"], "claude:s1")

    def test_sai_zero_mesmo_com_banco_inacessivel(self):
        script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "hook-pulso.sh")
        env = dict(os.environ, ORQUESTRA_DB="/proc/nao/pode/o.db")
        r = subprocess.run([script], input='{"session_id":"s"}', capture_output=True, text=True, env=env)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))


class TestHooksMd(Base):
    """O comando do JSON de docs/HOOKS.md tem de funcionar de verdade com `sh -c`, mesmo com espaço no caminho."""

    def comandos(self):
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(raiz, "docs", "HOOKS.md"), encoding="utf-8") as f:
            texto = f.read()
        blocos = re.findall(r"```json\n(.*?)```", texto, re.S)
        cfg = json.loads(blocos[0])
        return raiz, [h["command"] for ev in cfg["hooks"].values() for g in ev for h in g["hooks"]]

    def test_comando_do_json_roda_com_sh_c_e_registra_pulso(self):
        raiz, cmds = self.comandos()
        self.assertEqual(len(cmds), 2)
        casa = os.path.join(self.tmp, "casa")
        runtime = os.path.join(casa, "Library", "Application Support", "Orquestra", "runtime", "scripts")
        os.makedirs(runtime)
        os.symlink(os.path.join(raiz, "scripts", "hook-pulso.sh"), os.path.join(runtime, "hook-pulso.sh"))
        for cmd in cmds:
            self.assertIn('\\"', json.dumps(cmd))  # aspas escapadas no JSON
            r = subprocess.run(["sh", "-c", cmd], input=json.dumps({"session_id": "zz112233aa", "cwd": "/x/proj", "tool_name": "Bash"}),
                               capture_output=True, text=True, env=dict(os.environ, HOME=casa))
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""), r.stderr)
        self.assertEqual(db.pulsos_recentes()[0]["agente"], "claude:zz112233")

    def test_sem_aspas_o_shell_quebraria_no_espaco(self):
        casa = os.path.join(self.tmp, "casa")
        cmd = "$HOME/Library/Application Support/Orquestra/runtime/scripts/hook-pulso.sh"
        r = subprocess.run(["sh", "-c", cmd], input="{}", capture_output=True, text=True, env=dict(os.environ, HOME=casa))
        self.assertNotEqual(r.returncode, 0)  # prova de que as aspas são necessárias


class TestBriefDiario(Base):
    def test_template_tem_todas_as_secoes_da_skill(self):
        t = brief.novo("Padronizar SKU", 2, "meu-app")
        v = brief.validar(t)
        self.assertEqual(v["secoes_ausentes"], [])
        self.assertGreater(v["por_preencher"], 3)
        self.assertFalse(v["ok"])
        self.assertIn("git grep", t)  # "todo teste que cita o que for mexido"
        self.assertIn("orq tarefa feita", t)

    def test_validar_brief_completo_e_comando(self):
        arq = self.escreve("b.md", brief.novo("x").replace("[PREENCHER", "pronto [x").replace("pronto [x:", "pronto:"))
        self.assertEqual(orq("brief", "validar", arq)[0], 0)
        self.assertEqual(orq("brief", "validar", self.escreve("ruim.md", "# só título\n"))[0], 1)
        saida = os.path.join(self.tmp, "novo.md")
        orq("brief", "novo", "--titulo", "Tarefa X", "--nivel", "1", "--saida", saida)
        self.assertIn("Tarefa X", open(saida).read())

    def test_diario_acrescenta_sem_apagar(self):
        arq = self.escreve("PASSAGEM-x.md", "# Passagem\n- antigo\n")
        orq("diario", "decidimos X", "--arquivo", arq)
        orq("diario", "feito Y", "--arquivo", arq)
        txt = open(arq).read()
        self.assertTrue(txt.startswith("# Passagem\n- antigo\n"))
        self.assertIn("decidimos X", txt)
        self.assertIn("feito Y", txt)
        self.assertEqual(len([e for e in db.eventos() if e["tipo"] == "diario"]), 2)


if __name__ == "__main__":
    unittest.main()
