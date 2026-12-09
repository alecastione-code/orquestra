"""Passos = chamadas de ferramenta de um executor. Cada uma relê o contexto inteiro, então o número de voltas é o que encarece a tarefa.
Separa 'explorar' (ler, procurar) de 'agir' (editar, rodar teste, commitar, instalar). Brief com arquivo:linha corta a exploração."""
import json
import re

LIMITE_PASSOS = 40       # tarefa com mais passos que isso "procurou demais"
LIMITE_EXPLORAR = 70     # ... ou com mais de 70% deles explorando

_EXPLORA_CLAUDE = {"Read", "Grep", "Glob", "LS", "WebFetch", "WebSearch", "ToolSearch", "NotebookRead"}
_MCP_LEITURA = re.compile(r"(search|list|get|read|query|find|fetch|describe|status|logs?|docs?)", re.I)
_LEITURA = {"cat", "grep", "egrep", "fgrep", "rg", "ls", "head", "tail", "wc", "awk", "sort", "uniq", "cut", "tr", "stat", "file", "tree",
            "pwd", "cd", "echo", "printf", "true", "which", "type", "du", "df", "diff", "jq", "nl", "column", "readlink", "basename",
            "dirname", "realpath", "date", "env", "less", "more", "tac", "fd", "ag", "test", "["}
_GIT_LEITURA = {"log", "show", "diff", "status", "branch", "ls-files", "blame", "grep", "rev-parse", "remote", "shortlog", "describe", "ls-tree", "cat-file"}
_ASPAS = re.compile(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'')
_SEPARADOR = re.compile(r"&&|\|\||[;|\n]")


def _segmento_le(seg):
    p = seg.split()
    while p and re.match(r"^\w+=", p[0]):          # FOO=bar cmd
        p.pop(0)
    if p and p[0] == "xargs":
        p = [x for x in p[1:] if not x.startswith("-")]
    if not p:
        return True
    cmd = p[0].rsplit("/", 1)[-1]
    if cmd == "git":
        sub = next((x for x in p[1:] if not x.startswith("-")), "")
        return sub in _GIT_LEITURA
    if cmd == "sed":
        return not any(x.startswith("-i") or x == "--in-place" for x in p[1:])
    if cmd == "find":
        return not any(x in ("-delete", "-exec", "-execdir") for x in p[1:])
    return cmd in _LEITURA


def bash_explora(cmd):
    """True se o comando só lê (cat, sed -n, grep, rg, find, ls, head, tail, git log/show/diff...); teste, commit, instalação e escrita são ação."""
    s = _ASPAS.sub("Q", str(cmd or ""))
    if "<<" in s:
        return False
    s = re.sub(r"\d?>&\d|\d?>\s*/dev/null", "", s)
    if ">" in s:                                    # redireciona para arquivo: escreve
        return False
    return all(_segmento_le(seg) for seg in _SEPARADOR.split(s))


def classificar_claude(nome, entrada=None):
    """'explorar' ou 'agir' para um bloco tool_use do Claude."""
    nome = str(nome or "")
    if nome == "Bash":
        return "explorar" if bash_explora((entrada or {}).get("command")) else "agir"
    if nome in _EXPLORA_CLAUDE:
        return "explorar"
    if nome.startswith("mcp__"):
        return "explorar" if _MCP_LEITURA.search(nome.split("__")[-1]) else "agir"
    return "agir"


_RE_NESTED = re.compile(r"tools\.(\w+)\s*\(")
_RE_CMD = re.compile(r"""\bcmd\s*:\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`[^`]*`)""")


def _literal(s):
    try:
        return json.loads(s) if s[0] == '"' else s[1:-1]
    except ValueError:
        return s[1:-1]


def classificar_codex(entrada):
    """Lista de 'explorar'/'agir', uma por chamada `tools.X(...)` dentro de um custom_tool_call `exec` do Codex."""
    txt = str(entrada or "")
    ms = list(_RE_NESTED.finditer(txt))
    out = []
    for n, m in enumerate(ms):
        trecho = txt[m.end(): ms[n + 1].start() if n + 1 < len(ms) else len(txt)]
        nome = m.group(1)
        if nome == "exec_command":
            c = _RE_CMD.search(trecho)
            out.append("explorar" if c and bash_explora(_literal(c.group(1))) else "agir")
        elif nome in ("view_image", "clock__curr_time") or nome.startswith("web"):
            out.append("explorar")
        elif nome.startswith("mcp__"):
            out.append(classificar_claude(nome))
        else:                                       # apply_patch, write_stdin, image_gen...
            out.append("agir")
    return out


def classificar_codex_direto(nome):
    """function_call de nível raiz do Codex: espera/dormir não é passo."""
    return None if nome in ("sleep", "wait", "wait_agent", "list_agents") else "agir"


def contar(classes):
    e = sum(1 for c in classes if c == "explorar")
    return {"t": len(classes), "e": e, "a": len(classes) - e}


def pct_explorar(passos, explorar):
    return round(100 * explorar / passos) if passos else 0


def procurou_demais(passos, explorar):
    return passos > LIMITE_PASSOS or (passos > 0 and 100 * explorar / passos > LIMITE_EXPLORAR and passos >= 5)
