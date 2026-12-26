# Como usar a Orquestra

[English](USAGE.md) · [README](../README.pt-BR.md) · [Lançar Codex](LANCAR.md) · [Configuração avançada](ADVANCED.md)

Este é o jeito que nós usamos no dia a dia. É um ponto de partida: mude o que não servir para você.

## Para o agente que está ajudando na instalação

Se você é o Claude ou o Codex de quem acabou de instalar, siga estes passos:

1. Leia este guia inteiro e explique em poucas frases o que a Orquestra faz.
2. Descubra o que a pessoa tem: só Claude, só Codex ou os dois, e se quer acompanhar um repositório.
3. Apresente as opções de [O que você pode ligar ou desligar](#o-que-você-pode-ligar-ou-desligar), uma por vez: o que faz, o que custa e o padrão. **Pergunte se ela quer deixar ligada.** Não decida por ela.
4. Mostre o que vai gravar e, com o ok, grave só as escolhas que mudam o padrão, na pasta pessoal descrita abaixo. Se o arquivo já existir, preserve o que está nele.
5. Pergunte se ela quer guardar as regras de trabalho (papéis, modelos, revisão) no `CLAUDE.md` ou `AGENTS.md` dela. Só escreva lá com um sim.
6. Confira com `orq executor` e `orq vagas` e resuma o que ficou ligado.

Não lance tarefas, não configure um repositório e não altere hooks sem a pessoa pedir.

## A ideia

| Papel | Quem | O que faz |
| --- | --- | --- |
| Orquestrador | Claude | Decide, escreve o brief, revisa o diff, integra e conta o resultado |
| Executor | Codex | Programa, testa, conserta, levanta dados |
| Dono | Você | Diz o que quer e aprova o que é arriscado ou irreversível |

O modelo mais caro gasta pouco, porque só decide e revisa. O trabalho longo vai para o executor. O quadro `orq` guarda o que está em andamento, para nenhum chat depender da memória de outro.

Só tem um dos dois? O quadro, as mensagens e o painel continuam úteis. O lançamento automático (`orq lancar` e `orq tarefa pronta`) é só para o Codex.

## O fluxo de uma tarefa

```bash
# 1. Crie a tarefa com um brief (o comando mostra o número dela)
orq tarefa nova "Corrigir a soma do carrinho" --executor codex --brief brief.md

# 2. Veja quem deve executar e se há vaga
orq executor
orq vagas

# 3. Deixe pronta: a Orquestra lança quando houver vaga
orq tarefa pronta 12 --dir ~/projetos/loja --peso pesado --pr-novo --branch fix/carrinho

# 4. Espere terminar
orq esperar --feita 12 --timeout 6h

# 5. Leia o diff e o resultado; depois aprove ou devolva
orq tarefa revisada 12
orq tarefa voltou 12 --motivo "faltou testar o carrinho vazio"
```

Para lançar na hora, sem criar a tarefa antes, use `orq lancar codex --brief brief.md --dir ~/projetos/loja --leitura --esperar`. Os modos (`--leitura`, `--pr-novo`, `--pr N`) estão em [LANCAR.md](LANCAR.md).

"Terminou" não é "está certo". O orquestrador lê o diff e a prova antes de marcar como revisada.

## O que vai no brief

O executor não viu a sua conversa. Um bom brief cabe em uma página:

```markdown
# Corrigir a soma do carrinho

Objetivo: o total deve incluir o desconto uma única vez.
Contexto: o erro aparece com dois cupons; veja src/carrinho.py.
Escopo: só o cálculo. Não mexer na tela nem no banco.
Pronto quando: há um teste com dois cupons e a suíte passa.
Prova: cole o comando de teste e a saída no resultado.
```

Uma tarefa por brief. Se aparecerem dois objetivos, faça duas tarefas.

## Qual modelo usar

| Trabalho | Modelo |
| --- | --- |
| Decidir, escrever brief, revisar, integrar | O modelo forte do Claude, no chat orquestrador |
| Código complexo, conserto difícil, mudança de risco | `gpt-6.2-sol` (o padrão) |
| Leitura, conferência, tarefa pequena e bem delimitada | `gpt-6-luna` (`--modelo gpt-6-luna`) |

Escolha pelo custo de errar, não só pelo tamanho. O que mexe com dinheiro, segurança, saúde ou dados que não voltam fica no modelo forte e com revisão, mesmo que seja uma linha.

## Vagas

No máximo três Codex rodam ao mesmo tempo, contando todos os chats. Em geral, dois podem ser pesados; a terceira vaga é para tarefa leve ou urgente, ou para uma pesada quando a máquina está folgada. O resto espera na fila: urgente primeiro, depois leve, depois ordem de chegada.

O máximo de três é fixo no código. Os limites de carga e memória que definem "folgada" ficam em `vagas.json`.

Use `--urgente` só para o que não pode esperar. Se tudo é urgente, a fila perde o sentido.

## Passar a vez

Conversa longa custa mais a cada resposta, porque o histórico vai junto. Quando um chat cresce muito (nós usamos cerca de 120 mil tokens acima do início), fazemos assim:

1. Terminar só o passo em andamento.
2. Escrever um `PASSAGEM.md` curto: papel do chat, o que está pronto e o que falta, em ordem.
3. Abrir um chat novo com "Leia PASSAGEM.md e continue do primeiro pendente".

Isso é um hábito, não uma função instalada: este repositório não inclui um aviso automático de tamanho. Se quiser, peça ao seu agente para pôr a regra no seu `CLAUDE.md` ou `AGENTS.md`.

## O que você pode ligar ou desligar

Suas escolhas ficam em `~/Library/Application Support/Orquestra/config/` (ou em `$ORQUESTRA_HOME/config/`). Elas valem mais que a pasta `config/` do repositório e não se perdem ao reinstalar.

### Economia de cota: `executor.json`

Escreva só as chaves que quer mudar; as outras seguem o padrão.

| Pergunta | Chave | Padrão | Para mudar |
| --- | --- | --- | --- |
| Segurar o modelo forte quando a cota do Codex está sendo gasta rápido demais? | `ritmo_folga` | `1.5`: segura quando o uso passa de 1,5 vez o esperado para o momento da semana (e já chegou a 20%). Urgente e `luna` continuam | `0` desliga; número menor segura antes |
| Parar depois de muitas idas e voltas no mesmo caso? | `max_ajustes` | `2`: do "Ajuste 3" no título em diante, o brief precisa de uma linha `Rumo decidido: …` | `0` desliga |
| Resumir o histórico do Codex em sessões longas? | `codex_compactar_tokens` | `150000`: pede ao Codex para compactar nesse tamanho. A opção é enviada, mas ainda não a vimos agir numa sessão real | `0` desliga |
| Usar o modelo leve do Codex? | `luna_para_sol` | `false`: `luna` funciona normalmente | `true` manda tudo para o `sol`, que gasta mais |
| Até onde usar cada cota semanal? | `claude_usado_teto`, `codex_usado_teto` | `90` e `95` (% usado) | Baixe para guardar uma reserva |
| Quando dividir a fila entre Claude e Codex? | `fila_muita` | `4` tarefas | Aumente para dividir menos |

Exemplo de quem quer uma reserva maior no Codex e não quer o limite de ajustes:

```json
{
  "codex_usado_teto": 80,
  "max_ajustes": 0
}
```

`orq executor` responde `codex`, `codex+` (há sobra no Codex, que também pode revisar), `claude` ou `os-dois`. O comando não abre sessões do Claude: quem age é o orquestrador. Enquanto a resposta for `claude`, as tarefas marcadas com `orq tarefa pronta` esperam, exceto as urgentes.

### Outros arquivos

`ocioso.json` e `teto_orquestrador.json` também aceitam só as chaves que mudam; crie o arquivo se não existir. Para `vagas.json` e os demais, copie o arquivo **inteiro** de `config/` antes de editar: a cópia pessoal substitui a original, sem completar o que faltar.

| Pergunta | Onde | Padrão |
| --- | --- | --- |
| Acompanhar PRs e entregas de um repositório? | `projetos.json`, a partir de `projetos.exemplo.json` | Desligado |
| Com um repositório configurado, usar vagas livres para lançar sozinho ajustes de PR? **Gasta cota sem você pedir** e depende de registros e de um script de revisão do nosso fluxo, que não vêm neste repositório. Para começar, sugerimos desligar | `ocioso.json`: `{"ligado": false}` desliga; `max_ajustes_dia_pr` limita por PR | Ligado, até 2 ajustes por PR por dia |
| Deixar a Orquestra fazer commit, push e PR do que o Codex produzir? | `publicar_remoto` e `commit_pelo_orquestra` no projeto; veja [LANCAR.md](LANCAR.md) | Push só com `repo` configurado e igual ao `origin` |
| Abrir o app do ChatGPT ao lançar um Codex? | `abrir_app_chatgpt` em `vagas.json` | Ligado |
| Exigir mais folga da máquina para a terceira vaga? | `fator_carga_5m`, `fator_carga_1m`, `memoria_livre_min_pct` em `vagas.json` | `0.7`, `0.8`, `25` |
| Receber avisos quando uma tarefa gasta demais? | `teto_orquestrador.json`: `{"ligado": false}` desliga; limites em [ADVANCED.md](ADVANCED.md) | Ligado |
| Registrar a atividade das sessões do Claude no painel? | Hook opcional, em [HOOKS.md](HOOKS.md) | Desligado |

## Regras que nos poupam trabalho

- Uma tarefa, um brief, um resultado.
- Dois executores nunca mexem nos mesmos arquivos ao mesmo tempo.
- Peça prova (comando e saída), não só "feito".
- Na segunda devolução do mesmo caso, pare e repense o brief.
- Publicar, apagar e gastar dinheiro pedem o seu ok.
