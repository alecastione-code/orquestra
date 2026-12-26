"""`orq teste -- comando`: espera uma vaga de teste (trava de arquivo, sem ps) e roda o comando."""
import fcntl
import os
import subprocess
import sys
import time

VAGAS = 2
ESPERA_MAX_S = 3600


def _pasta():
    # /tmp é gravável dentro do sandbox do Codex; a pasta de dados do Orquestra nem sempre é
    pasta = os.environ.get("ORQ_VAGAS_TESTE") or "/tmp/orquestra-vagas-teste-%d" % os.getuid()
    os.makedirs(pasta, mode=0o700, exist_ok=True)
    return pasta


def _tentar():
    for n in range(VAGAS):
        caminho = os.path.join(_pasta(), "vaga-%d.lock" % n)
        try:
            f = open(caminho, "a")
        except PermissionError:  # sandbox só leitura (--leitura): a trava também vale em arquivo aberto para ler
            f = open(caminho)
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except BlockingIOError:
            f.close()
    return None


def rodar(comando, dormir=time.sleep, espera_max=ESPERA_MAX_S):
    if not comando:
        raise ValueError("uso: orq teste -- <comando>")
    inicio = time.monotonic()
    try:
        vaga = _tentar()
    except OSError as e:  # só leitura e a trava ainda não existe: melhor testar sem vaga do que não testar
        print("sem trava de teste (%s); rodando sem esperar vaga" % e, file=sys.stderr, flush=True)
        vaga = open(os.devnull)
    if not vaga:
        print("esperando vaga de teste (%d em uso)…" % VAGAS, file=sys.stderr, flush=True)
    while not vaga:
        if time.monotonic() - inicio > espera_max:
            print("sem vaga de teste em %d min; o teste NÃO rodou" % (espera_max // 60), file=sys.stderr)
            return 75
        dormir(2)
        vaga = _tentar()
    with vaga:
        try:
            rc = subprocess.run(comando).returncode
        except FileNotFoundError:
            print("comando não encontrado: %s" % comando[0], file=sys.stderr)
            return 127
    return 128 - rc if rc < 0 else rc
