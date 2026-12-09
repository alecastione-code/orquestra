"""Gate do CI do projeto acompanhado no Ao vivo (09/11): cada metade da suíte (--test-shard=N/M num actions-runner local)
vira tarefa de nível 0 com o PR da vez, a máquina e quantas vezes a fila já rodou de novo."""
import re

from . import config, db, projeto



def _alvo():
    """Processo do runner: `runner_ci` do projeto (prefixo do diretório do actions-runner) + `-N`/ --test-shard=N/M."""
    return re.compile(re.escape(config.projeto().get("runner_ci") or "actions-runner") + r"(?:-(\d+))?/.*--test-shard=(\d+)/(\d+)")



NUM = re.compile(r"#(\d+)")


def pr_da_vez():
    """PR no gate: o pendente com fila:vez no último retrato (sem chamar o gh); senão o último #N citado na fila única."""
    dados = projeto._cache.get("dados") or {}
    for p in dados.get("prs") or []:
        if p.get("vez") and p.get("gate") == "pendente":
            return p["numero"]
    for linha in reversed(projeto.fila_unica(40)):
        if " fim" in linha[-5:]:
            continue
        m = NUM.search(linha)
        if m:
            return int(m.group(1))
    return None


def reruns(numero):
    return sum(1 for l in projeto.fila_unica(200) if ("#%d gate falhou" % numero) in l)


def titulo(numero, shard, total, maquina, n_rerun):
    pr = "Gate #%d" % numero if numero else "Gate do CI"
    tentativa = " · %dª tentativa" % (n_rerun + 1) if n_rerun else ""
    return "%s · testes %s/%s · máquina %s%s" % (pr, shard, total, maquina, tentativa)


def verificar(rows, agora=None):
    vivos = {}
    for r in rows:
        m = _alvo().search(r["cmd"])
        if m and "grep" not in r["cmd"]:
            vivos[r["pid"]] = (m.group(1) or "1", m.group(2), m.group(3), r.get("ppid"))
    vivos = {pid: v[:3] for pid, v in vivos.items() if v[3] not in vivos}  # o node --test abre filhos com a mesma linha: 1 card por metade
    abertas = [t for t in db.tarefas("pega") if t["projeto"] == "gate"]
    novos = sorted(set(vivos) - {t["pid"] for t in abertas})
    numero = pr_da_vez() if novos else None
    for pid in novos:
        maquina, shard, total = vivos[pid]
        tid = db.tarefa_nova(titulo(numero, shard, total, maquina, reruns(numero) if numero else 0),
                             nivel=0, projeto="gate", executor="CI", tipo="gate")
        db.tarefa_pegar(tid, "gate")
        db.tarefa_vincular(tid, pid=pid)
    for t in abertas:
        if t["pid"] not in vivos:
            db.tarefa_feita(t["id"], "testes terminaram; o resultado do gate aparece na aba do projeto")
    return len(vivos)
