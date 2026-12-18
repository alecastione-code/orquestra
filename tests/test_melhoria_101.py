import os
import time
import unittest
from pathlib import Path
from unittest import mock

from orquestra import db, efeito, melhorias
from tests.base import Base


class TestMedidaDesdeNascimento(Base):
    def cartao(self, chave, problema):
        return melhorias._s(chave, problema, "evidência", "resolver", "ganho", "baixo", "Sonnet", "alto", 5)

    def test_heuristicas_gravam_base_dos_tres_dias(self):
        casos = [
            ("repetido-cmd:python3 verificar.py", "Comando rodado 67×", "cmd:python3 verificar.py"),
            ("voltou2:meu-app", "PR voltou duas vezes", "pr_retornos:meu-app"),
            ("repetido-tarefa:conferir fila", "Tarefa repetida", "tarefa_qualquer:conferir fila"),
            ("custo:geral", "Reduzir custo diário", "custo_dia"),
            ("custo:rodada", "Reduzir custo da rodada", "custo_rodada_dia"),
            ("tokens:contexto", "Reduzir contexto Opus por turno", "contexto_opus_turno"),
            ("tokens:piso", "Reduzir piso do primeiro turno", "piso_primeiro_turno"),
            ("gate:ci", "Gate falhou", "gate_1a"),
            ("travamentos", "Evitar alerta TRAVADA", "travadas_dia"),
            ("perguntas-dono", "Reduzir perguntas do dono", "perguntas"),
        ]
        with mock.patch.object(efeito, "valor", return_value=12.0) as leitura:
            for chave, problema, metrica in casos:
                with self.subTest(chave=chave):
                    mid = melhorias.registrar(self.cartao(chave, problema), autoaprovar=False)
                    m = melhorias._get(mid)
                    self.assertEqual((m["metrica"], m["linha_base"], m["efeito"]), (metrica, 12.0, "aguardando"))
                    self.assertAlmostEqual(m["linha_base_em"], m["criado"], delta=2)
                    self.assertEqual(leitura.call_args.args, (metrica, efeito.dias_antes(m["criado"])))

    def test_sem_regra_tem_motivo_e_fonte_falha_e_retentada(self):
        mid = melhorias.registrar(self.cartao("manual:x", "Mudar texto da interface"), autoaprovar=False)
        self.assertEqual((melhorias._get(mid)["efeito"], melhorias._get(mid)["efeito_nota"]), ("nao_mensuravel", "mudança de texto/UI"))
        with mock.patch.object(efeito, "valor", side_effect=[None, 10.0]):
            mid = melhorias.registrar(self.cartao("custo:x", "Reduzir custo"), autoaprovar=False)
            self.assertEqual(melhorias._get(mid)["efeito"], "nao_mensuravel")
            melhorias._iniciar(mid)
        self.assertEqual((melhorias._get(mid)["linha_base"], melhorias._get(mid)["efeito"]), (10.0, "aguardando"))

    def test_migracao_idempotente_e_medir_ex_sem_medida(self):
        ts = time.time() - 6 * 86400
        with db.conectar() as con:
            con.execute("INSERT INTO melhorias(chave,problema,estado,efeito,criado,atualizado,aplicado_em,evidencia_aplicacao) VALUES ('custo:antigo','Reduzir custo','aplicada','sem_medida',?,?,?,'uso')", (ts, ts, ts))
            con.execute("INSERT INTO melhorias(chave,problema,estado,efeito,criado,atualizado) VALUES ('manual:antigo','Regra de processo','feita','nao_mensuravel',?,?)", (ts, ts))
        with mock.patch.object(efeito, "valor", return_value=100.0):
            self.assertEqual(melhorias.migrar_medidas(), {"aguardando": 1, "nao_mensuravel": 1})
            retrato = [(m["id"], m["efeito"], m["linha_base"], m["efeito_nota"]) for m in melhorias.lista()]
            self.assertEqual(melhorias.migrar_medidas(), {"aguardando": 0, "nao_mensuravel": 0})
            self.assertEqual(retrato, [(m["id"], m["efeito"], m["linha_base"], m["efeito_nota"]) for m in melhorias.lista()])
        with mock.patch.object(efeito, "valor", return_value=50.0):
            medidos = melhorias.medir(dias=2)
        self.assertEqual(len(medidos), 1)
        self.assertEqual(medidos[0]["efeito"], "funcionou")

    def test_painel_nao_exibe_aguardando_para_nao_mensuravel(self):
        js = Path(__file__).resolve().parents[1].joinpath("web/app.js").read_text()
        self.assertIn('["aguardando", "funcionou", "nao_funcionou"].includes(m.efeito)', js)
        self.assertIn('m.efeito === "nao_mensuravel" ? campo("Motivo", m.efeito_nota)', js)

    def test_comando_zero_so_quando_ha_transcript_na_janela(self):
        hoje = time.strftime("%Y-%m-%d")
        self.assertIsNone(efeito.valor("cmd:python3 verificar.py", [hoje]))
        arq = self.escreve("claude/projects/p/s.jsonl", '{"timestamp":"' + hoje + 'T12:00:00","message":{"content":[{"type":"tool_use","name":"Bash","input":{"command":"python3 outro_comando.py --verificar agora"}}]}}\n')
        melhorias.contar_cmd_dias.cache = {}
        self.assertEqual(efeito.valor("cmd:python3 verificar.py", [hoje]), 0.0)

    def test_travadas_e_retornos_leem_dias_e_projeto(self):
        ontem = efeito.dias_antes(time.time(), 1)[0]
        ts = time.time() - 86400
        tid = db.tarefa_nova("x", projeto="meu-app")
        with db.conectar() as con:
            con.execute("INSERT INTO pr_retornos(pr,origem,motivo,dia,tarefa_id,quando) VALUES (1,'revisao','x',?,?,?)", (ontem, tid, ts))
            con.execute("INSERT INTO eventos(quando,tipo,texto) VALUES (?,'alerta','TRAVADA codex')", (ts,))
        self.assertEqual(efeito.valor("pr_retornos:meu-app", [ontem]), 7.0)
        self.assertEqual(efeito.valor("pr_retornos:outro", [ontem]), 0.0)
        self.assertEqual(efeito.valor("travadas_dia", [ontem]), 1.0)


if __name__ == "__main__":
    unittest.main()
