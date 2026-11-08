"""Redação de segredos em textos curtos exibidos no painel."""
import re

SEGREDO = re.compile(r"(sk-[A-Za-z0-9_-]{10,}|gh[pousr]_\w{10,}|Bearer\s+\S+|"
                     r"(?i:token|secret|senha|password|passwd|api[_-]?key|authorization)\s*[=:]\s*(?:Bearer\s+)?\S+)")


def ocultar(txt, n=160):
    return SEGREDO.sub("[oculto]", " ".join((txt or "").split()))[:n]
