import fcntl
import hashlib
import os
import select
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from orquestra import custo, db, lancar
from tests.base import Base


class TestVagasProva(Base):
    def _provas_em_pastas_distintas(self, vagas):
        pastas = [os.path.dirname(self.escreve("p%d/arquivo" % n, "")) for n in range(2)]
        entrou = [threading.Event(), threading.Event()]
        liberar = threading.Event()
        esperando = threading.Event()

        def rodar(pasta, prova):
            entrou[pastas.index(pasta)].set()
            if not liberar.wait(5):
                raise AssertionError("teste não liberou a prova")
            return 0, "", False

        etapas = []

        def etapa(texto):
            etapas.append(texto)
            if texto == lancar.ESPERANDO_VAGA_PROVA:
                esperando.set()

        db.tarefas()
        with mock.patch.object(custo, "carregar_config", return_value={"provas_simultaneas": vagas}), \
             mock.patch.object(lancar, "_rodar_prova", side_effect=rodar), ThreadPoolExecutor(2) as executor:
            primeira = executor.submit(lancar._rodar_prova_com_diff, pastas[0], {})
            try:
                self.assertTrue(entrou[0].wait(3))
                segunda = executor.submit(lancar._rodar_prova_com_diff, pastas[1], {}, etapa)
                if vagas == 1:
                    self.assertTrue(esperando.wait(3))
                    self.assertFalse(entrou[1].is_set())
                else:
                    self.assertTrue(entrou[1].wait(3))
                    self.assertFalse(esperando.is_set())
            finally:
                liberar.set()
            self.assertEqual(primeira.result(3)[0][0], 0)
            self.assertEqual(segunda.result(3)[0][0], 0)
        esperadas = [lancar.ESPERANDO_VAGA_PROVA] if vagas == 1 else []
        self.assertEqual(etapas, esperadas + [lancar.RODANDO_PROVA])

    def test_uma_vaga_serializa_pastas_distintas(self):
        self._provas_em_pastas_distintas(1)

    def test_duas_vagas_permitem_pastas_distintas_ao_mesmo_tempo(self):
        self._provas_em_pastas_distintas(2)

    def test_espera_da_trava_da_pasta_nao_consume_timeout(self):
        db.tarefas()
        dados = os.path.dirname(self.env["ORQUESTRA_DB"])
        chave = hashlib.sha256(os.path.realpath(self.tmp).encode()).hexdigest()
        lock = os.path.join(dados, "prova-" + chave + ".lock")
        esperando = threading.Event()

        def etapa(texto):
            if texto == lancar.ESPERANDO_PASTA_PROVA:
                esperando.set()

        with mock.patch.object(custo, "_pastas", return_value=[self.tmp]), ThreadPoolExecutor(1) as executor:
            with open(lock, "a") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                futuro = executor.submit(lancar._rodar_prova_com_diff, self.tmp,
                                         {"rodar": ["sh", "-c", "exit 0"], "timeout_s": 0.1}, etapa)
                self.assertTrue(esperando.wait(3))
                time.sleep(0.2)
                self.assertFalse(futuro.done())
            self.assertEqual(futuro.result(3)[0], (0, "", False))

    def test_dono_morto_libera_vaga(self):
        db.tarefas()
        dados = os.path.dirname(self.env["ORQUESTRA_DB"])
        codigo = (
            "import sys, time; from orquestra import lancar\n"
            "with lancar._vaga_prova(sys.argv[1], print):\n"
            "    print('ocupada', flush=True)\n"
            "    time.sleep(30)\n"
        )
        with mock.patch.object(custo, "carregar_config", return_value={"provas_simultaneas": 1}), \
             subprocess.Popen([sys.executable, "-c", codigo, dados], stdout=subprocess.PIPE, text=True,
                              env=dict(os.environ, ORQUESTRA_HOME=self.tmp)) as dono, \
             ThreadPoolExecutor(1) as executor:
            try:
                self.assertTrue(select.select([dono.stdout], [], [], 3)[0])
                self.assertEqual(dono.stdout.readline().strip(), "ocupada")
                esperando = threading.Event()
                prova = {"rodar": [sys.executable, "-c", "pass"]}
                futuro = executor.submit(lancar._rodar_prova_com_diff, self.tmp, prova, lambda _: esperando.set())
                self.assertTrue(esperando.wait(3))
                self.assertFalse(futuro.done())
            finally:
                if dono.poll() is None:
                    dono.kill()
                dono.wait(timeout=3)
            self.assertEqual(futuro.result(3)[0], (0, "", False))

    def test_config_ausente_ou_invalida_usa_uma_vaga(self):
        with mock.patch.object(custo, "_pastas", return_value=[self.tmp]):
            self.assertEqual(lancar._provas_simultaneas(), 1)
            for valor in ("{}", '{"provas_simultaneas": 0}', '{"provas_simultaneas": -1}',
                          '{"provas_simultaneas": "2"}', '{"provas_simultaneas": 1.5}',
                          '{"provas_simultaneas": true}', '{"provas_simultaneas": null}', "[]", "{"):
                with self.subTest(config=valor):
                    self.escreve("vagas.json", valor)
                    self.assertEqual(lancar._provas_simultaneas(), 1)
