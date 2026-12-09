import json
import os
import time
import unittest

from orquestra import db, executores, metricas, passos, transcritos
from tests.base import Base
from tests.test_executores import asst, iso, user


def uso(i, nome, **inp):
    return {"type": "tool_use", "id": "t%s" % i, "name": nome, "input": inp}


def msg_claude(mid, blocos, seg=0):
    return json.dumps({"type": "assistant", "timestamp": iso(seg), "message": {"id": mid, "role": "assistant", "model": "claude-sonnet-5-5", "content": blocos,
                       "usage": {"input_tokens": 10, "output_tokens": 10, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 0}}})


def exec_js(js, seg=0):
    return json.dumps({"timestamp": iso(seg), "type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "c", "input": js}})


class TestClassificacao(unittest.TestCase):
    def test_bash_de_leitura_x_de_acao(self):
        for c in ("cat a.py", "sed -n 1,20p a.py", "grep -rn 'a|b' orquestra", "git log --oneline | head -3", "cd x && ls -la; wc -l a",
                  "rg foo 2>&1 | head", "find . -name '*.py'", "git diff HEAD~1"):
            self.assertTrue(passos.bash_explora(c), c)
        for c in ("python3 -m unittest discover -s tests", "git commit -m 'x'", "npm install", "sed -i '' s/a/b/ f", "echo oi > f.txt",
                  "cat <<EOF\nx\nEOF", "cd x && python3 -m unittest", "git push", "git add -A"):
            self.assertFalse(passos.bash_explora(c), c)

    def test_ferramentas_do_claude(self):
        k = passos.classificar_claude
        self.assertEqual([k("Read"), k("Grep"), k("Glob"), k("WebFetch"), k("mcp__x__search_docs")], ["explorar"] * 5)
        self.assertEqual([k("Edit"), k("Write"), k("NotebookEdit"), k("mcp__railway__redeploy"), k("Skill")], ["agir"] * 5)
        self.assertEqual(k("Bash", {"command": "ls"}), "explorar")
        self.assertEqual(k("Bash", {"command": "python3 -m unittest"}), "agir")

    def test_codex_conta_cada_chamada_aninhada(self):
        js = ('text(await tools.exec_command({cmd:"cat a.py",max_output_tokens:100}));\n'
              'const r=await Promise.all([tools.exec_command({cmd:"rg -n foo ."}),tools.exec_command({cmd:"python3 -m unittest"})]);\n'
              'await tools.apply_patch("*** Begin Patch");')
        self.assertEqual(passos.classificar_codex(js), ["explorar", "explorar", "agir", "agir"])

    def test_alerta(self):
        self.assertTrue(passos.procurou_demais(41, 0))
        self.assertTrue(passos.procurou_demais(10, 8))
        self.assertFalse(passos.procurou_demais(10, 7))
        self.assertFalse(passos.procurou_demais(3, 3))          # tarefa curta e só de leitura é normal


class Corpo(Base):
    def sub(self, nome, blocos_por_msg, description="Tarefa", idade=0):
        base = "claude/projects/-proj/mae00000-1111-2222-3333-444444444444/subagents/agent-%s" % nome
        linhas = [user("faça", 900)] + [msg_claude("m%d" % n, b, 600 - n) for n, b in enumerate(blocos_por_msg)]
        p = self.escreve(base + ".jsonl", "\n".join(linhas) + "\n")
        self.escreve(base + ".meta.json", json.dumps({"description": description, "finished": True, "model": "sonnet"}))
        t = time.time() - idade
        os.utime(p, (t, t))
        return p


class TestParser(Corpo):
    def test_subagente_claude_conta_e_ignora_repeticao_do_streaming(self):
        self.sub("a1", [[uso(1, "Read", file_path="/a")], [uso(1, "Read", file_path="/a")],            # mesma chamada repetida: 1 só
                        [uso(2, "Grep", pattern="x"), uso(3, "Bash", command="ls")],
                        [uso(4, "Edit", file_path="/a"), uso(5, "Bash", command="python3 -m unittest")]])
        executores.sincronizar()
        (t,) = db.tarefas()
        self.assertEqual((t["passos"], t["passos_explorar"], t["passos_agir"]), (5, 3, 2))

    def test_rollout_codex(self):
        from tests.test_codex_painel import rollout
        txt = rollout("s1") + exec_js('text(await tools.exec_command({cmd:"cat a.py"}));') + "\n" + exec_js(
            'await tools.exec_command({cmd:"git commit -am x"}); await tools.apply_patch("p");') + "\n" + json.dumps(
            {"type": "response_item", "payload": {"type": "function_call", "name": "sleep", "arguments": "{}"}}) + "\n"
        self.escreve("codex/sessions/2026/11/07/rollout-2026-11-07T10-00-00-aaaa0001.jsonl", txt)
        executores.sincronizar()
        (t,) = db.tarefas()
        self.assertEqual((t["passos"], t["passos_explorar"], t["passos_agir"]), (3, 1, 2))       # sleep não é passo


class TestMetrica(Corpo):
    def test_media_semanal_por_executor_e_alerta(self):
        self.sub("curta", [[uso(1, "Read", file_path="/a")], [uso(2, "Edit", file_path="/a")]], description="Curta")
        self.sub("procurona", [[uso(i, "Grep", pattern="x")] for i in range(9)] + [[uso(99, "Edit", file_path="/a")]], description="Procurou token=SEGREDO9")
        executores.sincronizar()
        cs, extra = metricas.cartoes()
        c = {c["id"]: c for c in cs}["passos"]
        self.assertEqual(c["serie"][-1], 6.0)                                   # (2 + 10) / 2
        self.assertEqual(c["melhor_se"], "menor")
        self.assertIn("10 explorando / 2 agindo", c["meta"])                     # curta 1+1, procurona 9+1
        self.assertIn("arquivo:linha", c["dica"])
        (ex,) = extra["passos_por_executor"]
        self.assertEqual((ex["tarefas"], ex["media_passos"], ex["pct_explorar"]), (2, 6.0, 83))
        (a,) = extra["procurou_demais"]
        self.assertEqual((a["passos"], a["pct_explorar"], a["titulo"]), (10, 90, "Procurou [oculto]"))
