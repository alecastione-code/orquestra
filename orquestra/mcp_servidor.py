"""MCP stdio local (JSON-RPC 2.0, uma mensagem JSON por linha)."""
import json
import os
import sys

from . import assistente

FERRAMENTAS = {
    "listar_melhorias": ("melhorias", "GET"),
    "metricas": ("metricas", "GET"),
    "serie_metrica": ("metricas", "GET"),
    "custos": ("custo", "GET"),
    "cotas": ("cotas", "GET"),
    "saude": ("saude", "GET"),
    "qualidade": ("qualidade", "GET"),
    "tarefas": ("tarefas", "GET"),
    "eventos": ("eventos", "GET"),
    "criar_tarefa": ("tarefas", "POST"),
    "comentar": ("comentar", "POST"),
    "pedir_reteste": ("reteste", "POST"),
    "pedir_decisao": ("pedido", "POST"),
}


def responder(req):
    rid, metodo = req.get("id"), req.get("method")
    if rid is None:
        return None
    try:
        if metodo == "initialize":
            resultado = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "orquestra", "version": "1"}}
        elif metodo == "ping":
            resultado = {}
        elif metodo == "tools/list":
            resultado = {"tools": [{"name": nome, "description": "%s %s" % (met, rota),
                                     "inputSchema": {"type": "object", "additionalProperties": True}}
                                    for nome, (rota, met) in FERRAMENTAS.items()]}
        elif metodo == "tools/call":
            p = req.get("params") or {}
            nome = p.get("name")
            if nome not in FERRAMENTAS:
                raise assistente.Falha(404, "ferramenta inexistente")
            rota, met = FERRAMENTAS[nome]
            dados, _ = assistente.chamar(os.environ.get("ORQ_CHAVE", ""), rota, met, p.get("arguments") or {})
            resultado = {"content": [{"type": "text", "text": json.dumps(dados, ensure_ascii=False)}]}
        else:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "método inexistente"}}
        return {"jsonrpc": "2.0", "id": rid, "result": resultado}
    except assistente.Falha as e:
        return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": e.mensagem}], "isError": True}}
    except (ValueError, TypeError) as e:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": str(e)}}
    except Exception:
        return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "erro interno"}], "isError": True}}


def main():
    for linha in sys.stdin:
        try:
            resposta = responder(json.loads(linha))
        except (ValueError, TypeError):
            resposta = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON inválido"}}
        if resposta is not None:
            print(json.dumps(resposta, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
