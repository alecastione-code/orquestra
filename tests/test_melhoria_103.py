import json
import time
from unittest import mock

from orquestra import db, melhorias, efeito
from tests.base import Base

DIA = 86400


class TestFechamento(Base):
    def cartao(self, estado="aplicada", efeito="funcionou", tarefa=None, dias=10, instalado=None):
        agora = time.time()
        with db.conectar() as con:
            cur = con.execute("INSERT INTO melhorias(chave,problema,estado,efeito,tarefa_id,criado,atualizado,aplicado_em,evidencia_aplicacao,instalado,metrica,linha_base,efeito_em) "
                              "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", ("teste:%s" % agora, "teste", estado, efeito, tarefa,
                              agora - dias * DIA, agora - dias * DIA, agora - dias * DIA, "artefato: x.py; uso: teste",
                              json.dumps(instalado or {"arquivos": ["x.py"], "rastro": "informado"}), "travadas_dia", 10, agora - 4 * DIA))
            return cur.lastrowid

    def test_julgada_fecha_uma_vez_e_sugere_revisao(self):
        tid = db.tarefa_nova("aplicar", 1)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='feita' WHERE id=?", (tid,))
        mid = self.cartao(efeito="nao_funcionou", tarefa=tid)
        melhorias.fechar_pendentes(); melhorias.fechar_pendentes()
        self.assertEqual(melhorias._get(mid)["estado"], "feita")
        self.assertEqual(len([m for m in melhorias.lista() if m["chave"] == "rever:%d" % mid]), 1)
        self.assertEqual(len([e for e in db.eventos(50) if "melhoria-fechada #%d" % mid in e["texto"]]), 1)

    def test_sem_metrica_fecha_e_agrupa(self):
        ids = [self.cartao(efeito="nao_mensuravel") for _ in range(2)]
        with db.conectar() as con:
            con.execute("UPDATE melhorias SET metrica='', linha_base=NULL WHERE id IN (?,?)", ids)
        melhorias.fechar_pendentes(); melhorias.fechar_pendentes()
        self.assertTrue(all(melhorias._get(i)["estado"] == "feita" for i in ids))
        self.assertEqual(len([m for m in melhorias.lista() if m["chave"] == "criar-metricas-pendentes"]), 1)

    def test_sugestao_recusada_nao_volta(self):
        mid = self.cartao(efeito="nao_mensuravel")
        with db.conectar() as con:
            con.execute("UPDATE melhorias SET metrica='', linha_base=NULL WHERE id=?", (mid,))
        melhorias.fechar_pendentes()
        sug = [m for m in melhorias.lista() if m["chave"] == "criar-metricas-pendentes"]
        self.assertEqual(len(sug), 1)
        melhorias.recusar(sug[0]["id"], "família recusada")
        melhorias.fechar_pendentes(); melhorias.fechar_pendentes()
        self.assertEqual([m["estado"] for m in melhorias.lista() if m["chave"] == "criar-metricas-pendentes"], ["recusada"])
        outro = self.cartao(efeito="nao_mensuravel")      # lista nova (outro cartão) volta a sugerir
        with db.conectar() as con:
            con.execute("UPDATE melhorias SET metrica='', linha_base=NULL WHERE id=?", (outro,))
        melhorias.fechar_pendentes()
        self.assertEqual(len([m for m in melhorias.lista() if m["chave"] == "criar-metricas-pendentes" and m["estado"] == "sugerida"]), 1)

    def test_aguardando_sete_dias_fecha_sem_inventar(self):
        mid = self.cartao(efeito="aguardando")
        melhorias.fechar_pendentes()
        m = melhorias._get(mid)
        self.assertEqual((m["estado"], m["efeito_nota"]), ("feita", "sem leitura em 7 dias"))
        self.assertEqual(m["efeito"], "aguardando")

    def test_aprovada_bloqueada_decisao_e_cancelada_recusa(self):
        tid = db.tarefa_nova("aplicar", 1)
        mid = self.cartao(estado="aprovada", efeito="", tarefa=tid)
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='bloqueada', pausa='sem permissão', atualizado=? WHERE id=?", (time.time() - 4 * DIA, tid))
        melhorias.sincronizar()
        self.assertIn("sem permissão", melhorias._get(mid)["decisao_dono"])
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='cancelada' WHERE id=?", (tid,))
        melhorias.sincronizar()
        self.assertEqual(melhorias._get(mid)["estado"], "recusada")

    def test_duas_medicoes_desinstalam_so_com_rastro_e_sem_desligamento(self):
        mid = self.cartao(efeito="nao_funcionou")
        with mock.patch.object(melhorias, "_leitura", return_value=10), mock.patch.object(melhorias.efeito, "inicio_depois", return_value=time.time()-5*DIA):
            melhorias.medir(forcar=True)
        m = melhorias._get(mid)
        self.assertIsNotNone(m["desinstalar_tarefa_id"])
        self.assertIn("Desinstalar melhoria", db.tarefa(m["desinstalar_tarefa_id"])["titulo"])
        with db.conectar() as con:
            con.execute("UPDATE tarefas SET estado='feita' WHERE id=?", (m["desinstalar_tarefa_id"],))
        melhorias.sincronizar(); melhorias.sincronizar()
        self.assertEqual(melhorias._get(mid)["estado"], "desinstalada")
        self.assertEqual(len([e for e in db.eventos(50) if e["tipo"] == "melhoria-desinstalada"]), 1)

    def test_desligou_algo_exige_decisao(self):
        mid = self.cartao(efeito="nao_funcionou")
        with db.conectar() as con:
            con.execute("UPDATE melhorias SET proposta='desligar skills de vídeo' WHERE id=?", (mid,))
        melhorias._desinstalacao(mid, time.time())
        m = melhorias._get(mid)
        self.assertIsNone(m["desinstalar_tarefa_id"])
        self.assertIn("religar", m["decisao_dono"])

    def test_contador_status_fixadas_e_migracao(self):
        hoje = time.strftime("%Y-%m-%d")
        with mock.patch.object(efeito.glob, "glob", return_value=["sessao.jsonl"]), \
             mock.patch.object(melhorias, "_bash_do_transcript", return_value=[("orq status --json --fixadas local_abc", hoje), ("orq tarefas lista --json", hoje)]):
            self.assertEqual(efeito.valor("status_fixadas_dia", [hoje]), 1.0)
        mid = self.cartao(efeito="nao_mensuravel")
        with db.conectar() as con:
            con.execute("UPDATE melhorias SET chave='repetido-cmd:orq status --json --fixadas local_abc', metrica='cmd:orq status --json --fixadas local_abc' WHERE id=?", (mid,))
        melhorias._preparar_medida(mid)
        self.assertEqual(melhorias._get(mid)["metrica"], "status_fixadas_dia")

