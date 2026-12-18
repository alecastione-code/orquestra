import time
import unittest
from unittest import mock

from orquestra import db, efeito, melhorias
from tests.base import Base

DIA = 86400


class TestMetricaRetroativa(Base):
    def cartao(self, chave, problema, proposta="resolver", dias=20):
        ts = time.time() - dias * DIA
        with db.conectar() as con:
            cur = con.execute("INSERT INTO melhorias(chave,problema,proposta,estado,efeito,criado,atualizado) VALUES (?,?,?,'feita','nao_mensuravel',?,?)", (chave, problema, proposta, ts, ts))
        return cur.lastrowid, ts

    def pendente(self):
        melhorias.fechar_pendentes()
        with db.conectar() as con:
            r = con.execute("SELECT problema FROM melhorias WHERE chave='criar-metricas-pendentes' AND estado='sugerida'").fetchone()
        return r["problema"] if r else ""

    def test_tres_saidas_e_base_pela_data_antiga(self):
        a, ts = self.cartao("x:1", "Retrabalho alto nos PRs")
        b, _ = self.cartao("repetido-cmd:orq vagas", "Comando rodado 9×")
        c, _ = self.cartao("manual:y", "Regra de processo qualquer")
        with mock.patch.object(efeito, "valor", return_value=7.0) as leitura:
            sa = melhorias.decidir_retro(melhorias._get(a))
            sb = melhorias.decidir_retro(melhorias._get(b))
            sc = melhorias.decidir_retro(melhorias._get(c))
        self.assertEqual(sa[:3], ("catalogo", "retrabalho", 7.0))
        self.assertEqual(leitura.call_args_list[0].args, ("retrabalho", efeito.dias_antes(ts)))     # base pela data do cartão, não por hoje
        self.assertEqual(sb[:3], ("contador", "cmd:orq vagas", 7.0))
        self.assertEqual(sc[0], "sem_metrica")
        melhorias.aplicar_retro(a, *sa)
        m = melhorias._get(a)
        self.assertEqual((m["metrica"], m["linha_base"], m["efeito"], m["linha_base_em"]), ("retrabalho", 7.0, "aguardando", ts))

    def test_sem_serie_vira_sem_metrica(self):
        a, _ = self.cartao("x:2", "Gate lento demais")
        with mock.patch.object(efeito, "valor", return_value=None):
            s = melhorias.decidir_retro(melhorias._get(a))
        self.assertEqual(s[0], "sem_metrica")
        self.assertIn("sem série", s[1])

    def test_contador_em_pasta_temporaria_vira_sem_metrica(self):
        tmp, _ = self.cartao("repetido-cmd:python /private/tmp/session/run", "Comando temporário")
        normal, _ = self.cartao("repetido-cmd:python scripts/run", "Comando normal")
        with mock.patch.object(melhorias, "_metrica_automatica", side_effect=[("cmd:/private/tmp/session/run", None), ("cmd:scripts/run", None)]), \
             mock.patch.object(efeito, "valor", return_value=3.0):
            a = melhorias.decidir_retro(melhorias._get(tmp))
            b = melhorias.decidir_retro(melhorias._get(normal))
        self.assertEqual(a[:2], ("sem_metrica", "contador dependia de pasta temporária"))
        self.assertEqual(b[0], "contador")

    def test_contador_com_base_zero_vira_sem_metrica(self):
        z, _ = self.cartao("repetido-cmd:python scripts/run", "Comando sem histórico")
        with mock.patch.object(melhorias, "_metrica_automatica", return_value=("cmd:scripts/run", None)):
            with mock.patch.object(efeito, "valor", return_value=0.0):
                a = melhorias.decidir_retro(melhorias._get(z))
            with mock.patch.object(efeito, "valor", return_value=3.0):
                b = melhorias.decidir_retro(melhorias._get(z))
        self.assertEqual(a[:3], ("sem_metrica", "contador sem histórico antes da aplicação (base 0)", None))
        self.assertEqual(b[0], "contador")

    def test_sem_metrica_possivel_nao_reaparece_no_cartao(self):
        a, _ = self.cartao("manual:a", "Regra de processo")
        b, _ = self.cartao("manual:b", "Outra regra")
        self.assertIn("#%d" % a, self.pendente())
        for mid in (a, b):
            melhorias.aplicar_retro(mid, "sem_metrica", "regra de processo", None, 0)
        self.assertEqual(self.pendente(), "")
        m = melhorias._get(a)
        self.assertEqual(m["efeito_nota"], "sem métrica possível: regra de processo")
        melhorias.medir(forcar=True)
        self.assertEqual(melhorias._get(a)["efeito"], "sem_metrica")
        self.assertEqual(melhorias.pendentes_retro(), [])

    def test_metrica_aplicada_sai_do_cartao(self):
        a, _ = self.cartao("x:3", "Retrabalho alto")
        with mock.patch.object(efeito, "valor", return_value=3.0):
            melhorias.aplicar_retro(a, *melhorias.decidir_retro(melhorias._get(a)))
        self.assertEqual(self.pendente(), "")


if __name__ == "__main__":
    unittest.main()


class TestTravamentoTemMetrica(Base):
    def test_travamento_vira_travadas_dia(self):
        m = {"chave": "travamentos", "problema": "7 travamento(s) de agente no período", "proposta": "pulso no brief", "ganho": "", "evidencia": "", "criado": time.time()}
        with mock.patch.object(efeito, "inferir", return_value={"metrica": "", "meta": None}):
            self.assertEqual(melhorias._metrica_automatica(m)[0], "travadas_dia")


class TestFeitaSemAplicadaEMedida(Base):
    def test_feita_com_base_sem_evidencia_e_medida(self):
        agora = time.time()
        base_em = agora - 10 * DIA
        with db.conectar() as con:
            mid = con.execute("INSERT INTO melhorias(chave,problema,proposta,estado,efeito,metrica,linha_base,linha_base_em,criado,atualizado) "
                              "VALUES ('metrica:retrabalho','Retrabalho alto','x','feita','aguardando','retrabalho',18,?,?,?)",
                              (base_em, agora - 30 * DIA, agora - 30 * DIA)).lastrowid
        with mock.patch.object(efeito, "valor", return_value=10.0), mock.patch.dict("os.environ", {"ORQUESTRA_SEM_GH": "1"}):
            out = melhorias.medir(agora=agora, forcar=True)
        self.assertIn(mid, [o["id"] for o in out])
        m = melhorias._get(mid)
        self.assertEqual(m["aplicado_em"], base_em)
        self.assertNotEqual(m["efeito"], "aguardando")
