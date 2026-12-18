import json
import os
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from orquestra import assistente, db, servidor
from tests.base import Base


class TestAssistente(Base):
    def test_chave_escopo_auditoria_e_escrita(self):
        token = assistente.criar_chave("muse", ["read:melhorias", "write:tarefas"])
        self.assertTrue(token.startswith("orq_"))
        with db.conectar() as con:
            self.assertNotIn(token, str(dict(con.execute("SELECT * FROM assistente_chaves").fetchone())))
        self.assertEqual(assistente.chamar(token, "melhorias")[1], 200)
        with self.assertRaises(assistente.Falha) as e:
            assistente.chamar(token + "x", "melhorias")
        self.assertEqual(e.exception.status, 401)
        with self.assertRaises(assistente.Falha) as e:
            assistente.chamar(token, "tarefas")
        self.assertEqual(e.exception.status, 403)
        with self.assertRaises(assistente.Falha) as e:
            assistente.chamar(token, "tarefas", "POST", {"titulo": "nova"})
        self.assertEqual(e.exception.status, 400)
        resposta, status = assistente.chamar(token, "tarefas", "POST", {"titulo": "nova", "pedido_por": "Alex via Muse"})
        self.assertEqual((status, resposta["estado"]), (201, "nova"))
        with db.conectar() as con:
            rows = con.execute("SELECT metodo,status,pedido_por FROM assistente_auditoria ORDER BY id").fetchall()
        self.assertEqual([r["status"] for r in rows], [200, 401, 403, 400, 201])
        self.assertEqual(rows[-1]["pedido_por"], "Alex via Muse")

    def test_expirada_revogada_e_limite(self):
        antiga = assistente.criar_chave("antiga", expira="2020-01-01")
        with self.assertRaises(assistente.Falha) as e:
            assistente.chamar(antiga, "melhorias")
        self.assertEqual(e.exception.status, 401)
        token = assistente.criar_chave("muse")
        chave = assistente.chave_por_token(token)
        with db.conectar() as con:
            con.execute("UPDATE assistente_chaves SET revogada=1 WHERE id=?", (chave["id"],))
        with self.assertRaises(assistente.Falha) as e:
            assistente.chamar(token, "melhorias")
        self.assertEqual(e.exception.status, 401)
        token = assistente.criar_chave("muse2")
        chave = assistente.chave_por_token(token)
        with db.conectar() as con:
            con.executemany("INSERT INTO assistente_auditoria(chave_id,quando,rota,metodo,status) VALUES(?,?,?,?,?)",
                            [(chave["id"], db.agora(), "eventos", "GET", 200)] * 60)
        with self.assertRaises(assistente.Falha) as e:
            assistente.chamar(token, "eventos")
        self.assertEqual(e.exception.status, 429)

    def test_mcp_stdio(self):
        token = assistente.criar_chave("claude")
        reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "listar_melhorias", "arguments": {}}}]
        with patch.dict(os.environ, {"ORQ_CHAVE": token}):
            p = subprocess.run([sys.executable, "-m", "orquestra.mcp_servidor"],
                               input="\n".join(json.dumps(x) for x in reqs) + "\n", text=True, capture_output=True, timeout=10)
        self.assertEqual(p.returncode, 0, p.stderr)
        msgs = [json.loads(x) for x in p.stdout.splitlines()]
        self.assertEqual([x["id"] for x in msgs], [1, 2, 3])
        self.assertEqual(msgs[0]["result"]["serverInfo"]["name"], "orquestra")
        self.assertTrue(msgs[1]["result"]["tools"])
        self.assertFalse(msgs[2]["result"].get("isError"))

    def test_http_pedido_pendente(self):
        token = assistente.criar_chave("muse", ["write:tarefas", "read:melhorias"])
        srv = servidor.criar(porta=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = "http://127.0.0.1:%d/api/assistente/v1/" % srv.server_address[1]
            req = urllib.request.Request(url + "melhorias", headers={"Authorization": "Bearer " + token})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 200)
            req = urllib.request.Request(url + "pedido", data=json.dumps({"acao": "pausar", "alvo": "1", "motivo": "revisar", "pedido_por": "Alex via Muse"}).encode(),
                                         headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 202)
                pedido = json.load(r)
            with db.conectar() as con:
                self.assertEqual(con.execute("SELECT estado FROM assistente_pedidos WHERE id=?", (pedido["id"],)).fetchone()[0], "pendente")
        finally:
            srv.shutdown(); srv.server_close()

    def test_texto_livre_nao_sai_da_api(self):
        token = assistente.criar_chave("muse", ["read:tarefas"])
        db.tarefa_nova("Pedido cliente Ana12345 123.456.789-09 ana@exemplo.com")
        dados, _ = assistente.chamar(token, "tarefas")
        saida = json.dumps(dados)
        self.assertNotIn("Ana", saida)
        self.assertNotIn("123.456.789-09", saida)
        self.assertNotIn("ana@exemplo.com", saida)
        self.assertEqual(dados["itens"][0]["titulo"], assistente.chamar(token, "tarefas")[0]["itens"][0]["titulo"])

    def test_mascarar_preserva_contexto_e_oculta_dados(self):
        texto = "contato ana@exemplo.com CPF 123.456.789-09 telefone (11) 98765-4321 sk-abcdefghijklmnop responder cliente123"
        saida = assistente.mascarar(texto)
        for original in ("ana@exemplo.com", "123.456.789-09", "98765-4321", "sk-abcdefghijklmnop", "cliente123"):
            self.assertNotIn(original, saida)
        self.assertIn("contato", saida)
        self.assertIn("[comprador:", saida)
        self.assertEqual(saida, assistente.mascarar(texto))

    def test_melhorias_legiveis_e_tarefa_atendimento_oculta(self):
        with db.conectar() as con:
            con.execute("INSERT INTO melhorias(chave,problema,proposta,evidencia,efeito_nota,criado,atualizado) VALUES(?,?,?,?,?,?,?)",
                        ("legivel", "Investigar queda de conversão", "Ajustar etapa", "Métrica semanal", "Subiu após ajuste", db.agora(), db.agora()))
        token = assistente.criar_chave("leitura", ["read:melhorias", "read:tarefas"])
        melhorias, _ = assistente.chamar(token, "melhorias")
        self.assertEqual(melhorias["itens"][0]["problema"], "Investigar queda de conversão")
        self.assertEqual(melhorias["itens"][0]["proposta"], "Ajustar etapa")
        import tempfile
        arq = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump({"projetos": [{"nome": "loja"}]}, arq)
        arq.close()
        self.addCleanup(os.unlink, arq.name)
        with patch.dict(os.environ, {"ORQUESTRA_PROJETOS": arq.name}):
            tid = db.tarefa_nova("URGENTE responder cliente123 loja", projeto="loja")
            tarefas, _ = assistente.chamar(token, "tarefas")
        item = next(x for x in tarefas["itens"] if x["id"] == tid)
        self.assertEqual(item["titulo"], "[tarefa de atendimento]")
        self.assertNotIn("cliente123", json.dumps(item))
