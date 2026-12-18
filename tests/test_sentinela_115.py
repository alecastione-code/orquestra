import os
import time
from datetime import datetime
from unittest.mock import patch

from orquestra import db, sentinela
from tests.base import Base

DIA = 86400


class TestSentinela(Base):
    def cartao(self, chave='causa:x', quando=None, evidencia=''):
        quando = quando or time.time() - 10 * DIA
        with db.conectar() as con:
            return con.execute("INSERT INTO melhorias(chave,problema,estado,efeito,criado,atualizado,aplicado_em,evidencia) VALUES (?,?,'feita','sem_metrica',?,?,?,?)", (chave, 'teste', quando, quando, quando, evidencia)).lastrowid

    def efeito(self, mid):
        with db.conectar() as con:
            return dict(con.execute('SELECT * FROM melhorias WHERE id=?', (mid,)).fetchone())

    def test_cartao_novo_e_evidencia(self):
        agora = time.time()
        mid = self.cartao(quando=agora - 10 * DIA)
        with db.conectar() as con:
            con.execute("INSERT INTO melhorias(chave,problema,criado,atualizado) VALUES ('causa:x','novo',?,?)", (agora - 7 * DIA, agora - 7 * DIA))
        self.assertEqual(sentinela.rodar(agora)['voltou'], 1)
        self.assertEqual(self.efeito(mid)['efeito'], 'voltou')
        mid2 = self.cartao('causa:y', agora - 10 * DIA, datetime.fromtimestamp(agora - 7 * DIA).strftime('%Y-%m-%d: voltou'))
        sentinela.rodar(agora + 21 * 3600)
        self.assertEqual(self.efeito(mid2)['efeito'], 'voltou')

    def test_mesmo_dia_aguarda(self):
        agora = time.time()
        quando = agora - 10 * DIA
        mid = self.cartao(quando=quando, evidencia=datetime.fromtimestamp(quando).strftime('%Y-%m-%d: original'))
        self.assertEqual(sentinela.rodar(agora)['aguardando'], 1)
        self.assertEqual(self.efeito(mid)['efeito'], 'sem_metrica')

    def test_feedback_mtime(self):
        agora = time.time()
        mid = self.cartao('feedback:regra', agora - 15 * DIA)
        p = self.escreve('claude/projects/p/memory/regra.md', '---\ntype: feedback\nname: regra\n---\ntexto')
        os.utime(p, (agora - 13 * DIA, agora - 13 * DIA))
        sentinela.rodar(agora)
        self.assertEqual(self.efeito(mid)['efeito'], 'voltou')
        mid2 = self.cartao('feedback:antiga', agora - 15 * DIA)
        p2 = self.escreve('claude/projects/p/memory/antiga.md', '---\ntype: feedback\nname: antiga\n---\ntexto')
        os.utime(p2, (agora - 16 * DIA, agora - 16 * DIA))
        sentinela.rodar(agora + 21 * 3600)
        self.assertEqual(self.efeito(mid2)['efeito'], 'sem_recorrencia')

    def test_lote_simular_e_intervalo(self):
        agora = time.time()
        mid = self.cartao(quando=agora - 10 * DIA)
        def leitura(m, dias):
            return (60 if max(dias) < datetime.fromtimestamp(agora - 10 * DIA).strftime('%Y-%m-%d') else 40) if m == 'gate_1a' else None
        with patch('orquestra.melhorias._leitura', side_effect=leitura):
            self.assertEqual(sentinela.rodar(agora, simular=True)['suspeitas'], 1)
            self.assertNotIn('suspeita', self.efeito(mid)['efeito_nota'])
            self.assertEqual(sentinela.rodar(agora)['suspeitas'], 1)
            self.assertIn('suspeita de piora: gate_1a', self.efeito(mid)['efeito_nota'])
            self.assertEqual(sentinela.rodar(agora + 3600)['ids'], [])
            self.assertEqual(sentinela.rodar(agora + 21 * 3600)['suspeitas'], 0)
        with db.conectar() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM eventos WHERE tipo='melhoria-suspeita'").fetchone()[0], 1)

    def test_lote_pequena_variacao(self):
        agora = time.time()
        mid = self.cartao(quando=agora - 10 * DIA)
        with patch('orquestra.melhorias._leitura', side_effect=lambda m, dias: (60 if len(dias) and dias[0] < datetime.fromtimestamp(agora - 10 * DIA).strftime('%Y-%m-%d') else 58) if m == 'gate_1a' else None):
            self.assertEqual(sentinela.rodar(agora)['suspeitas'], 0)
        self.assertNotIn('suspeita', self.efeito(mid)['efeito_nota'])

    def test_dono_corrigiu_e_reavaliacao_tardia(self):
        agora = time.time()
        mid = self.cartao('manual:comando-x', agora - 20 * DIA)
        sentinela.rodar(agora)
        self.assertEqual(self.efeito(mid)['efeito'], 'sem_recorrencia')
        p = self.escreve('claude/projects/p/memory/ajuste.md', '---\ntype: feedback\nname: ajuste\n---\nCorrigir #1')
        os.utime(p, (agora + DIA, agora + DIA))
        sentinela.rodar(agora + 2 * DIA)
        self.assertEqual(self.efeito(mid)['efeito'], 'voltou')
        self.assertIn('dono corrigiu', self.efeito(mid)['efeito_nota'])
