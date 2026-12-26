"""Abre o app que fornece a ponte de controle de tela ao Codex."""
import subprocess
import time


def garantir_aberto():
    """Retorna o motivo da falha, ou None quando o processo ChatGPT está ativo."""
    def ativo():
        p = subprocess.run(["pgrep", "-x", "ChatGPT"], capture_output=True, text=True, timeout=1)
        if p.returncode not in (0, 1):
            raise OSError("pgrep falhou: " + (p.stderr.strip() or str(p.returncode)))
        return p.returncode == 0

    try:
        if ativo():
            return None
        p = subprocess.run(["open", "-g", "-j", "-a", "/Applications/ChatGPT.app"],
                           capture_output=True, text=True, timeout=3)
        if p.returncode:
            return "open falhou: " + (p.stderr.strip() or str(p.returncode))
        prazo = time.monotonic() + 10
        while time.monotonic() < prazo:
            if ativo():
                return None
            time.sleep(0.25)
        return "processo ChatGPT não apareceu em 10 s"
    except (OSError, subprocess.TimeoutExpired) as erro:
        return str(erro)
