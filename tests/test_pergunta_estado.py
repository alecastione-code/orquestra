import unittest

from orquestra import transcritos


class TestPerguntaEstado(unittest.TestCase):
    """#150: "Deixar como está" (botão) e "poe em andamento" contavam como o dono perguntando estado."""

    def test_pergunta_real_conta(self):
        for t in ("eai?", "como ta o suporte pras nfs?", "cade a planilha", "eai acabou os consertos?", "o duplicador ja terminou?"):
            self.assertTrue(transcritos.pergunta_estado(t), t)

    def test_resposta_de_botao_e_ordem_nao_contam(self):
        for t in ("Deixar como está", "Manter como está", "se n der n mexe em nd deixa como ta",
                  "ok, deixa como esta a resposta, mas conserta", "poe em andamento na lista as tarefas"):
            self.assertFalse(transcritos.pergunta_estado(t), t)
