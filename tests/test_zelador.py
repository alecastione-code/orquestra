"""01/12: o zelador baixava o JSON do Ao vivo e escrevia Python para filtrar a cada 10 min; `orq zelador` faz a triagem."""
import os
import time

from orquestra import painel
from tests.base import Base

AGORA = 1796150000.0


def item(nome, estado, app=None, proc=0, pid=None, mov=0, **k):
    return dict(nome=nome, estado=estado, app_id=app, processos=proc, pid=pid, ultimo_movimento_s=mov, id="claude:" + nome[:8], motivo="m", log="/x/" + nome, **k)


class TestTriagemZelador(Base):
    def test_fantasmas_e_decisao(self):
        itens = [
            item("fantasma app", "travada", app="local_a", mov=4000),
            item("fantasma sem janela", "falhou", mov=2000),
            item("travada viva", "travada", app="local_b", proc=3, pid=9, mov=4000),
            item("falhou agora", "falhou", mov=60),
            item("espera dono", "esperando_dono", app="local_c", mov=120),
            item("espera sem janela", "esperando_dono", mov=120),
            item("ativa", "ativa", app="local_d", proc=2, pid=1),
            item("fixada", "travada", app="local_f", mov=9000),
            item("ORQUESTRADOR Meu App (fale aqui)", "esperando_dono", app="local_o", mov=100),
            item("rodada do zelador", "travada", app="local_z", mov=9000),
        ]
        r = painel.triagem_zelador(itens, fixadas=["local_f"], agora=AGORA)
        self.assertEqual([(f["nome"], f["acao"]) for f in r["fantasmas"]], [("fantasma app", "arquivar"), ("fantasma sem janela", "mover_log")])
        self.assertEqual([d["nome"] for d in r["decisao"]], ["travada viva", "falhou agora", "espera dono"])
        self.assertTrue(r["mensagem"].startswith("Zelador "))
        self.assertIn("3 item(ns)", r["mensagem"])
        self.assertEqual([d["aviso_id"] for d in r["decisao"]], ["local_b", "claude:falhou a", "local_c"])   # sem app_id: id do Ao vivo

    def test_ja_avisado_ha_menos_de_2h_sai_e_vazio_sem_mensagem(self):
        arq = os.path.join(self.tmp, "avisados")
        with open(arq, "w") as f:
            f.write("local_c %d\nlocal_b %d\n" % (AGORA - 600, AGORA - 3 * 3600))
        itens = [item("espera dono", "esperando_dono", app="local_c", mov=120)]
        self.assertEqual(painel.triagem_zelador(itens, avisados_arq=arq, agora=AGORA), {"fantasmas": [], "decisao": [], "mensagem": "", "paradas": {}})
        itens = [item("travada viva", "travada", app="local_b", proc=1, pid=2)]
        self.assertEqual(len(painel.triagem_zelador(itens, avisados_arq=arq, agora=AGORA)["decisao"]), 1)   # aviso de 3 h atrás vence
