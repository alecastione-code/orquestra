"""Leitura dos JSON de sessão do app Claude com cache por (mtime, tamanho).

14/11: são ~2.800 arquivos; reler e decodificar todos a cada 3 s (Ao vivo) e a cada pedido da Visão
deixava o servidor a 45–95% de CPU direto. Agora só relê o arquivo que mudou; o resto custa um stat."""
import glob
import json
import os
import threading

from . import config

# Campos do app que ninguém aqui lê e que somam ~160 MB nos ~6.300 arquivos (#277: o cache guardava 670 MB de objetos Python).
PESADOS = ("remoteMcpServersConfig", "promptAppendSnapshot", "sessionPermissionUpdates", "scratchPromptRecents",
           "toolSurfaceSnapshot", "folderPlace")

_cache = {}          # caminho -> (mtime_ns, tamanho, dict ou None)
_trava = threading.Lock()


def ler_todas(com_caminho=False):
    """Lista de dicts (cópias rasas) de todas as sessões do app, arquivadas inclusive. `com_caminho`: cada dict ganha `_arquivo`."""
    out, vistos = [], set()
    for p in glob.glob(os.path.join(config.sessoes_app(), "*", "*", "local_*.json")):
        vistos.add(p)
        try:
            st = os.stat(p)
        except OSError:
            continue
        with _trava:
            c = _cache.get(p)
        if c and c[0] == st.st_mtime_ns and c[1] == st.st_size:
            d = c[2]
        else:
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    d = json.load(f)
            except (OSError, ValueError):
                d = None
            if not isinstance(d, dict):
                d = None
            else:
                for k in PESADOS:
                    d.pop(k, None)
            with _trava:
                _cache[p] = (st.st_mtime_ns, st.st_size, d)
        if d is not None:
            out.append(dict(d, _arquivo=p) if com_caminho else dict(d))
    with _trava:
        for p in [p for p in _cache if p not in vistos]:
            del _cache[p]
    return out
