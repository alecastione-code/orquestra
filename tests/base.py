import json
import os
import shutil
import tempfile
import unittest
from unittest import mock


PROJETO_TESTE = {"nome": "meu-app", "repo": "dono/meu-app", "fila": "fila.out", "runner": "fila.sh", "diario": "DIARIO.md", "chat_orquestrador": "ferramentas",
                 "chat_fale_aqui": "ORQUESTRADOR Meu App (fale aqui)", "tarefa_orquestrador": "orquestrador-meu-app", "runner_ci": "actions-runner-meu-app",
                 "prefixos_ramo": r"^(qa/|fix/|jarvis/|t\d+)", "rotulo_vez": "fila:vez", "gate_suite": r"^Release tests \d/\d$",
                 "prova_pr": {"comando": r"node scripts/ci-afetados\.cjs\s+\S+\s+HEAD", "saida": r"# fail 0\b"},
                 "causas": {"502-deploy": ["S13", r"(\d+)\s+502"], "timeout-api": ["S02", r"(\d+)\s+linhas"], "venda-sem-custo": ["N15", r"(\d+)\s+vendas? sem custo"],
                            "429-paginacao-ml": ["ML-429-paginacao", r"(\d+)\s+pagina[cç][oõ]es desistidas"], "nf-ml-sem-vinculo": ["NF-sem-vinculo", r"(\d+)\s+linhas"],
                            "laco-notas-ml": ["callback-notas-ml", r"(\d+)\s+vezes"], "anuncios-teste": ["N18", r"(\d+)\s+an[uú]ncios? de teste"]}}


class Base(unittest.TestCase):
    """Isola tudo em pastas temporárias: nada toca a casa real."""
    projeto_extra = {}

    def setUp(self):
        from orquestra import db as _db
        self._app_patcher = mock.patch('orquestra.app_codex.garantir_aberto', return_value=None)
        self._app_patcher.start()
        self.addCleanup(self._app_patcher.stop)
        _db._DURACAO_CACHE.clear()      # cache de 10 min da duração média não atravessa testes
        self.tmp = tempfile.mkdtemp(prefix="orq-test-")
        self.env = {
            "ORQUESTRA_DB": os.path.join(self.tmp, "db", "o.db"),
            "ORQUESTRA_QA_DIR": os.path.join(self.tmp, "qa"),
            "ORQUESTRA_CODEX_HOME": os.path.join(self.tmp, "codex"),
            "ORQUESTRA_CLAUDE_HOME": os.path.join(self.tmp, "claude"),
            "ORQUESTRA_SKILLS": os.path.join(self.tmp, "claude", "skills"),
            "ORQUESTRA_SKILLS_OFF": os.path.join(self.tmp, "claude", "skills-desativadas"),
            "ORQUESTRA_LOGS_CODEX": os.path.join(self.tmp, "logs"),
            "ORQUESTRA_SEM_GH": "1",
            "ORQUESTRA_CODEX_BIN": os.path.join(self.tmp, "sem-codex"),      # nenhum teste lança Codex de verdade
            "ORQUESTRA_SEM_TOP": "1",
            "ORQUESTRA_CACHE_SEG": "0",          # cache de rota do servidor desligado (cada teste tem seu banco)
            "ORQUESTRA_PS": "",
            "ORQUESTRA_PS_PP": "",
            "ORQUESTRA_STATUS_JSON": os.path.join(self.tmp, "home", "status.json"),
            "ORQUESTRA_FILA_UNICA": os.path.join(self.tmp, "fila.out"),
            "ORQUESTRA_DIARIO": os.path.join(self.tmp, "diario.md"),
            "ORQUESTRA_APP_SESSIONS": os.path.join(self.tmp, "app"),
            "ORQUESTRA_PROJETOS": os.path.join(self.tmp, "projetos.json"),
        }
        os.makedirs(self.tmp, exist_ok=True)
        with open(self.env["ORQUESTRA_PROJETOS"], "w") as f:       # projeto fictício acompanhado
            json.dump({"projetos": [dict(PROJETO_TESTE, **self.projeto_extra)]}, f)
        self._antigo = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        from orquestra import aovivo, coletores
        aovivo.AMOSTRADOR.__init__()                     # o amostrador é um singleton: nada de estado de outro teste
        coletores._ultimo.update(quando=0, dados={})
        coletores._ultima_exec.update(t=0, v=None)     # 15/11: a "última execução do Codex" de outro teste vazava e o "há N s" mudava entre coletas
        for d in ("codex", "claude/skills", "logs"):
            os.makedirs(os.path.join(self.tmp, d))

    def tearDown(self):
        for k, v in self._antigo.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def escreve(self, rel, texto, binario=False):
        p = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(texto)
        return p
