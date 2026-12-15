"""Caminhos e constantes. Tudo lido do ambiente a cada chamada (os testes trocam por pastas temporárias)."""
import os

PORTA = 4747
HOST = "127.0.0.1"
INTERVALO_COLETA = 60

# config/qualidade.json: mínimo de gate verde na primeira tentativa (85%)
# e máximo de tarefas com ajuste na semana (15%). Lidos por custo_total.

# Nunca lidos pelos coletores, em qualquer pasta.
ARQUIVOS_PROIBIDOS = ("auth.json", ".env", "credentials.json", "token", "tokens.json", "id_rsa", "id_ed25519")


def _p(var, padrao):
    return os.path.expanduser(os.environ.get(var) or padrao)


def casa_orquestra():
    return _p("ORQUESTRA_HOME", "~/Library/Application Support/Orquestra")


def fonte_orquestra():
    """Checkout git do Orquestra onde o Codex trabalha as melhorias (env ORQUESTRA_FONTE, senão chave "fonte" do projeto "orquestra" em projetos.json,
    para o CLI funcionar sem a env do launchd). Vazio = não lança sozinho."""
    v = projeto("orquestra").get("fonte") if any(p["nome"] == "orquestra" for p in projetos()) else ""
    return _p("ORQUESTRA_FONTE", v if isinstance(v, str) else "")


def caminho_db():
    return _p("ORQUESTRA_DB", os.path.join(casa_orquestra(), "orquestra.db"))


def codex_home():
    return _p("ORQUESTRA_CODEX_HOME", "~/.codex")


def claude_home():
    return _p("ORQUESTRA_CLAUDE_HOME", "~/.claude")


def skills_ativas():
    return _p("ORQUESTRA_SKILLS", os.path.join(claude_home(), "skills"))


def skills_desativadas():
    return _p("ORQUESTRA_SKILLS_OFF", os.path.join(claude_home(), "skills-desativadas"))


def arquivo_projetos():
    """ORQUESTRA_PROJETOS, senão <casa>/config/projetos.json (sobrevive à reinstalação), senão config/projetos.json do pacote."""
    if os.environ.get("ORQUESTRA_PROJETOS"):
        return _p("ORQUESTRA_PROJETOS", "")
    for base in (os.path.join(casa_orquestra(), "config"), os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config")):
        if os.path.exists(os.path.join(base, "projetos.json")):
            return os.path.join(base, "projetos.json")
    return os.path.join(casa_orquestra(), "config", "projetos.json")


def projetos():
    """Projetos acompanhados (config/projetos.json, não versionado). Sem o arquivo: lista vazia e nada quebra."""
    import json
    try:
        with open(arquivo_projetos(), encoding="utf-8") as f:
            lista = json.load(f).get("projetos", [])
    except (OSError, ValueError, AttributeError):
        return []
    return [p for p in lista if isinstance(p, dict) and p.get("nome")]


def projeto(nome=None):
    """O projeto pelo nome, ou o primeiro (o acompanhado por padrão); {} se não houver."""
    for p in projetos():
        if not nome or p["nome"] == nome:
            return p
    return {}


def projeto_valor(chave, padrao=""):
    v = projeto().get(chave)
    return os.path.expanduser(v) if isinstance(v, str) and v else padrao


def pasta_logs_codex():
    return _p("ORQUESTRA_LOGS_CODEX", projeto_valor("pasta", "~/.orquestra/logs"))


def pasta_web():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


def pasta_vigia():
    return _p("ORQUESTRA_VIGIA_DIR", os.path.join(pasta_logs_codex(), "vigia"))


def repo_projeto(nome=None):
    if nome:
        return projeto(nome).get("repo", "")
    return os.environ.get("ORQUESTRA_REPO") or os.environ.get("ORQUESTRA_REPO_GH") or projeto().get("repo", "")


def sessoes_app():
    """Metadados das sessões do app Claude (só título e id são lidos)."""
    return _p("ORQUESTRA_APP_SESSIONS", "~/Library/Application Support/Claude/claude-code-sessions")


def banco_de_producao():
    return os.path.expanduser("~/Library/Application Support/Orquestra/orquestra.db")
