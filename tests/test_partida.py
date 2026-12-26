import threading
import unittest
from unittest import mock

from orquestra import servidor, transcritos
from tests.base import Base
from tests.test_executores import user


class Fim(Exception):
    pass


class TestPartida(Base):
    def test_primeira_coleta_libera_espera_mesmo_com_falha(self):
        pronto = threading.Event()
        with mock.patch.object(transcritos, "atualizar", side_effect=ValueError("falha")), \
             mock.patch.object(servidor.time, "sleep", side_effect=Fim):
            with self.assertRaises(Fim):
                servidor.coletar_em_loop(pronto)
        self.assertTrue(pronto.is_set())

    def test_aquecimento_pausa_entre_rotas(self):
        with mock.patch.object(servidor, "api_get_cache") as get, mock.patch.object(servidor.time, "sleep") as dormir:
            servidor.aquecer(("/api/status", "/api/visao"), pausa=2)
        self.assertEqual(dormir.call_count, 2)
        self.assertEqual(get.call_count, 2)

    def test_vigias_e_aquecimento_esperam_as_primeiras_voltas(self):
        coleta, status = threading.Event(), threading.Event()
        vigia, quente = threading.Event(), threading.Event()
        t1 = threading.Thread(target=servidor._apos, args=((coleta,), vigia.set))
        t2 = threading.Thread(target=servidor._apos, args=((coleta, status), quente.set))
        t1.start(); t2.start()
        self.assertFalse(vigia.is_set())
        coleta.set()
        t1.join(1)
        self.assertTrue(vigia.is_set())
        self.assertFalse(quente.is_set())
        status.set()
        t2.join(1)
        self.assertTrue(quente.is_set())

    def test_status_libera_aquecimento_mesmo_com_falha(self):
        pronto = threading.Event()
        with mock.patch.object(servidor.trabalhos, "gravar_json", side_effect=ValueError("falha")), \
             mock.patch.object(servidor.time, "sleep", side_effect=Fim):
            with self.assertRaises(Fim):
                servidor.status_em_loop(pronto)
        self.assertTrue(pronto.is_set())

    def test_analise_retomada_do_banco_apos_reinicio(self):
        self.escreve("claude/projects/-p/s1.jsonl", user("oi", 10) + "\n")
        transcritos._lista["chave"] = None
        self.assertEqual(transcritos.atualizar()["analisados"], 1)
        transcritos._lista["chave"] = None
        with mock.patch.object(transcritos, "analisar_claude", side_effect=AssertionError("reanalisou")):
            self.assertEqual(transcritos.atualizar()["analisados"], 0)


if __name__ == "__main__":
    unittest.main()
