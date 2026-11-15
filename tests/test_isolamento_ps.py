"""15/11: com ORQUESTRA_PS definido (testes), o amostrador nunca lê o `ps` real. Antes, um CI do Seller Turbo rodando
no Mac virava tarefa 'Gate do CI' no banco do teste e o painel_dom falhava só quando havia CI no ar."""
from unittest import mock

from orquestra import aovivo, db
from tests.base import Base

CI = " 4242     1 50.0 1000 01:00 R    node /Users/x/actions-runner-seller-turbo-2/_work/a/node_modules/.bin/node --test --test-shard=1/2\n"


class TestIsolamentoPs(Base):
    def test_amostrar_sem_ps_nao_le_processos_reais(self):
        with mock.patch.object(aovivo, "ps_arvore", return_value=CI) as real:
            aovivo.AMOSTRADOR.amostrar(None, sessoes=[], buscar_energia=False)
        real.assert_not_called()
        self.assertEqual([t for t in db.tarefas() if t["projeto"] == "gate"], [])
