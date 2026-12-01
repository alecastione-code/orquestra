"""14/11: o painel troca de aba na hora mesmo com a máquina carregada: nenhum pedido da tela espera gh, ps ou transcritos."""
import json
import os
import threading
import time
import unittest
from unittest import mock

from orquestra import aovivo, coletores, db, sellerturbo, servidor
from tests.base import Base


class TestCacheDeRota(Base):
    def setUp(self):
        super().setUp()
        os.environ["ORQUESTRA_CACHE_SEG"] = "15"
        servidor._cache_get.clear()

    def tearDown(self):
        servidor._cache_get.clear()
        super().tearDown()

    def test_resposta_velha_volta_na_hora_e_recalcula_em_segundo_plano(self):
        n = {"v": 0}
        lento = threading.Event()

        def api_get(c, q):
            n["v"] += 1
            if n["v"] > 1:
                lento.wait(5)
            return {"n": n["v"]}
        with mock.patch.object(servidor, "api_get", api_get):
            self.assertEqual(servidor.api_get_cache("/api/visao", ""), {"n": 1})
            servidor._cache_get["/api/visao?"]["em"] = time.time() - 60      # ficou velha
            t = time.time()
            self.assertEqual(servidor.api_get_cache("/api/visao", ""), {"n": 1})
            self.assertLess(time.time() - t, 0.1)                           # não esperou o recálculo lento
            self.assertEqual(servidor.api_get_cache("/api/visao", ""), {"n": 1})
            lento.set()
            for _ in range(50):
                if servidor._cache_get["/api/visao?"]["valor"] == {"n": 2}:
                    break
                time.sleep(0.02)
            self.assertEqual(servidor.api_get_cache("/api/visao", ""), {"n": 2})
            self.assertEqual(n["v"], 2)                                     # 1 recálculo só, não 1 por pedido

    def test_depois_de_post_o_get_espera_um_pouco_pelo_valor_novo(self):
        n = {"v": 0}

        def api_get(c, q):
            n["v"] += 1
            return {"n": n["v"]}
        with mock.patch.object(servidor, "api_get", api_get):
            servidor.api_get_cache("/api/tarefas", "")
            servidor.limpar_cache_get()
            self.assertEqual(servidor.api_get_cache("/api/tarefas", ""), {"n": 2})

    def test_erro_no_primeiro_calculo_chega_ao_pedido_e_nao_fica_guardado(self):
        with mock.patch.object(servidor, "api_get", side_effect=servidor.Erro(404, "regra não encontrada")):
            with self.assertRaises(servidor.Erro):
                servidor.api_get_cache("/api/hierarquia", "")
        self.assertNotIn("/api/hierarquia?", servidor._cache_get)

    def test_rota_rapida_nao_passa_pelo_cache(self):
        servidor.api_get_cache("/api/mensagens", "")
        self.assertEqual(servidor._cache_get, {})


class TestNadaPesadoNoPedido(Base):
    def test_retrato_com_dado_nao_espera_a_coleta(self):
        coletores._ultimo.update(quando=time.time() - 600, dados={"claude_sessoes": [], "velho": True})
        lento = threading.Event()
        with mock.patch.object(coletores, "coletar_tudo", side_effect=lambda: lento.wait(5)) as m:
            t = time.time()
            self.assertTrue(coletores.retrato()["velho"])
            self.assertLess(time.time() - t, 0.1)
            coletores.retrato()                               # 2º pedido com a coleta em curso: não dispara outra
            lento.set()
            time.sleep(0.05)
        self.assertEqual(m.call_count, 1)

    def test_fotografia_com_amostra_nao_amostra_de_novo(self):
        aovivo.AMOSTRADOR.ultima = {"quando": time.time() - 600, "itens": [], "resumo": {}}
        with mock.patch.object(aovivo.AMOSTRADOR, "amostrar") as m:
            aovivo.fotografia()
        m.assert_not_called()

    def test_laco_do_ao_vivo_fica_lento_sem_ninguem_olhando(self):
        aovivo._visto["quando"] = 0
        self.assertEqual(aovivo.intervalo_do_laco(), 20)
        aovivo.AMOSTRADOR.ultima = {"quando": time.time(), "itens": [], "resumo": {}}
        aovivo.fotografia()
        self.assertEqual(aovivo.intervalo_do_laco(), 3)

    def test_visao_chama_a_fotografia_uma_vez(self):
        coletores._ultimo.update(quando=time.time(), dados={"claude_sessoes": [], "codex_processos": [], "codex_sessoes": []})
        aovivo.AMOSTRADOR.ultima = {"quando": time.time(), "itens": [], "resumo": {}}
        with mock.patch.object(aovivo, "fotografia", wraps=aovivo.fotografia) as m:
            servidor.visao()
        self.assertEqual(m.call_count, 1)

    def test_status_e_executores_nao_recalculam_no_pedido(self):
        with mock.patch.object(servidor.trabalhos, "ultimo", return_value={"pronto": 1}), \
             mock.patch.object(servidor.trabalhos, "status") as st, mock.patch.object(servidor.executores, "sincronizar") as sy:
            self.assertEqual(servidor.api_get("/api/status", {}), {"pronto": 1})
            servidor.api_get("/api/executores", {})
        st.assert_not_called(); sy.assert_not_called()


class TestGhGuardado(Base):
    def setUp(self):
        super().setUp()
        sellerturbo._ci.update(quando=0, dados=None, buscando=False)

    def tearDown(self):
        sellerturbo._ci.update(quando=0, dados=None, buscando=False)
        super().tearDown()

    def test_falha_do_gh_fica_guardada_e_nao_roda_a_cada_pedido(self):
        with mock.patch.object(sellerturbo, "_rodar", side_effect=RuntimeError("sem rede")) as m:
            self.assertEqual(sellerturbo.runs_ci(), [])
            self.assertEqual(sellerturbo.runs_ci(), [])
            self.assertIsNone(sellerturbo.ci_minutos())
        self.assertEqual(m.call_count, 1)

    def test_dado_velho_volta_na_hora(self):
        sellerturbo._ci.update(quando=time.time() - 7200, dados=[("2026-11-14", 3.0)])
        lento = threading.Event()
        with mock.patch.object(sellerturbo, "_rodar", side_effect=lambda *a, **k: lento.wait(5) and []):
            t = time.time()
            self.assertEqual(sellerturbo.runs_ci(), [("2026-11-14", 3.0)])
            self.assertLess(time.time() - t, 0.1)
            lento.set()


class TestTranscriptIncremental(Base):
    def linha(self, i, modelo="claude-sonnet-5-5"):
        return json.dumps({"cwd": "/x/proj", "timestamp": "2026-11-14T12:00:00Z",
                           "message": {"id": "m%d" % i, "model": modelo, "usage": {"input_tokens": 10, "output_tokens": i}}}) + "\n"

    def test_le_so_o_que_cresceu_e_da_o_mesmo_que_a_leitura_inteira(self):
        p = self.escreve("t.jsonl", "".join(self.linha(i) for i in range(3)))
        st = os.stat(p)
        a = coletores._ler_transcript(p, st.st_mtime, st.st_size)
        with open(p, "a") as f:
            f.write(self.linha(3) + self.linha(1))           # m1 de novo (streaming): vale a última
        os.utime(p, (st.st_mtime + 5,) * 2)
        st = os.stat(p)
        b = coletores._ler_transcript(p, st.st_mtime, st.st_size)
        coletores._cache_transcript.clear()
        c = coletores._ler_transcript(p, st.st_mtime, st.st_size)
        self.assertEqual(b["tokens"], c["tokens"])
        self.assertNotEqual(a["tokens"], b["tokens"])
        self.assertEqual(b["_pos"], st.st_size)

    def test_arquivo_reescrito_e_relido_do_zero(self):
        p = self.escreve("t.jsonl", "".join(self.linha(i) for i in range(3)))
        st = os.stat(p)
        coletores._ler_transcript(p, st.st_mtime, st.st_size)
        self.escreve("t.jsonl", "".join(self.linha(i, "claude-opus-5-5") for i in range(4)))
        os.utime(p, (st.st_mtime + 5,) * 2)
        st = os.stat(p)
        r = coletores._ler_transcript(p, st.st_mtime, st.st_size)
        self.assertEqual(list(r["tokens"]["2026-11-14"].keys()) if "2026-11-14" in r["tokens"] else list(list(r["tokens"].values())[0]), ["claude-opus-5-5"])

    def test_linha_incompleta_fica_para_depois(self):
        p = self.escreve("t.jsonl", self.linha(0) + self.linha(1)[:20])
        st = os.stat(p)
        r = coletores._ler_transcript(p, st.st_mtime, st.st_size)
        self.assertEqual(r["_pos"], len(self.linha(0).encode()))


class TestBancoELog(Base):
    def test_with_fecha_a_conexao(self):
        with db.conectar() as con:
            con.execute("SELECT 1")
        import sqlite3
        with self.assertRaises(sqlite3.ProgrammingError):
            con.execute("SELECT 1")

    def test_broken_pipe_nao_vai_para_o_log(self):
        srv = servidor.criar(porta=0)
        try:
            with mock.patch("socketserver.BaseServer.handle_error") as pai:
                try:
                    raise BrokenPipeError()
                except BrokenPipeError:
                    srv.handle_error(None, ("127.0.0.1", 1))
                pai.assert_not_called()
        finally:
            srv.server_close()

    def test_log_grande_e_aparado_na_partida(self):
        p = self.escreve("servidor.log", "linha velha\n" * 200000)
        self.assertTrue(servidor.aparar_log(p, maximo=100000, manter=1000))
        self.assertLess(os.path.getsize(p), 1100)
        self.assertFalse(servidor.aparar_log(p, maximo=100000))


if __name__ == "__main__":
    unittest.main()


class TestStatusPeloServidor(Base):
    """01/12: `orq status --json` lia ~5.000 sessões do app do zero (2,7 s); o servidor já as tem em cache."""

    def test_rota_com_fixadas_calcula_com_elas(self):
        with mock.patch.object(servidor.trabalhos, "ultimo", return_value={"velho": 1}), \
             mock.patch.object(servidor.trabalhos, "status", return_value={"novo": 1}) as st:
            self.assertEqual(servidor.api_get("/api/status", {"fixadas": ["local_a,local_b"]}), {"novo": 1})
        st.assert_called_once_with(fixadas={"local_a", "local_b"})

    def test_cli_usa_o_servidor_e_cai_para_local_sem_ele(self):
        from orquestra import cli
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = json.dumps({"trabalhos": [], "contagem": {}}).encode()
        os.environ.pop("ORQUESTRA_DB")
        try:
            with mock.patch("urllib.request.urlopen", return_value=resp) as u:
                self.assertEqual(cli._status_do_servidor({"local_x"}), {"trabalhos": [], "contagem": {}})
            self.assertIn("fixadas=local_x", u.call_args[0][0])
            with mock.patch("urllib.request.urlopen", side_effect=OSError("sem servidor")):
                self.assertIsNone(cli._status_do_servidor(set()))
        finally:
            os.environ["ORQUESTRA_DB"] = self.env["ORQUESTRA_DB"]
        self.assertIsNone(cli._status_do_servidor(set()))       # banco de teste/cópia: nunca pergunta ao servidor real


class TestVigiasIsolados(Base):
    def test_falha_de_um_vigia_nao_pula_os_outros(self):
        with mock.patch.object(servidor.sellerturbo, "_cache", {"quando": time.time()}), \
             mock.patch.object(servidor.desperdicio, "verificar", side_effect=FileNotFoundError("sumiu")), \
             mock.patch.object(servidor.orcamento, "verificar", side_effect=RuntimeError("x")), \
             mock.patch.object(servidor.melhorias, "rodada_diaria") as m:
            servidor.rodar_vigias()
        m.assert_called_once()
