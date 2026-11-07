"use strict";
const $ = (s, r = document) => r.querySelector(s);
const NIVEL = ["N0 script", "N1 leitura", "N2 código", "N3 decisão"];
let aba = "visao", cacheAV = null, cacheDia = null, cacheML = null, cacheST = null, V = null, cacheSkills = [], cacheTar = [], cacheMsg = [], cachePrj = [];
let digitando = false;

function h(tag, attrs, ...filhos) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const f of filhos.flat(Infinity)) if (f != null && f !== false) e.append(f.nodeType ? f : document.createTextNode(String(f)));
  return e;
}
const api = async (url, corpo) => {
  const r = await fetch(url, corpo ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo) } : {});
  const j = await r.json();
  if (!r.ok) throw new Error(j.erro || r.status);
  return j;
};
function dur(s) {
  if (s == null) return "—";
  if (s < 60) return s + " s";
  if (s < 3600) return Math.floor(s / 60) + " min";
  if (s < 86400) return Math.floor(s / 3600) + " h " + Math.floor((s % 3600) / 60) + " min";
  return Math.floor(s / 86400) + " d";
}
const hora = (t) => t ? new Date(t * 1000).toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—";
const mi = (n) => n >= 1e6 ? (n / 1e6).toFixed(1) + " mi" : n >= 1e3 ? (n / 1e3).toFixed(1) + " mil" : String(n);
const tagN = (n) => h("span", { class: "tag n" + n }, NIVEL[n]);

function confirmar(titulo, texto) {
  return new Promise((ok) => {
    $("#m-t").textContent = titulo; $("#m-p").textContent = texto; $("#modal").hidden = false;
    const fim = (v) => { $("#modal").hidden = true; $("#m-s").onclick = $("#m-n").onclick = null; ok(v); };
    $("#m-s").onclick = () => fim(true); $("#m-n").onclick = () => fim(false);
  });
}

// ---------- telas
function cotaCard(c) {
  const alta = c.acima_ritmo;
  return h("div", { class: "cota" },
    h("div", { class: "linha" }, h("div", {}, h("b", {}, c.agente === "codex" ? "Codex" : c.agente), h("br"), h("small", {}, "renova " + hora(c.renova_em) + (c.dias_ate_renovar != null ? " · em " + c.dias_ate_renovar.toFixed(1) + " dias" : ""))),
      h("big", {}, Math.round(c.usado_pct) + "%")),
    h("div", { class: "barra" + (alta ? " alta" : "") }, h("div", { style: "width:" + Math.min(100, c.usado_pct) + "%" })),
    h("small", {}, "Sobra " + c.restante + "% · ritmo do dia " + (c.ritmo_dia != null ? c.ritmo_dia + " pts" : "—") + " · hoje " + c.consumo_hoje.toFixed(1) + " pts"),
    alta ? h("div", { class: "alerta", style: "margin-top:10px" }, "Acima do ritmo do dia — só nível 0–1 e urgentes.") : null);
}
function agenteLinha(a) {
  const rot = { orquestrador: "Orquestrador", claude: "Sessão Claude", codex: "Codex" }[a.tipo];
  return h("div", { class: "ag" + (a.vivo ? " vivo" : "") },
    h("i", { class: "pt" }),
    h("div", {}, h("b", {}, a.nome), tagN(a.nivel), h("span", { class: "tag n0" }, rot),
      h("small", {}, [a.modelo !== "?" ? a.modelo : "", a.tarefa, a.idade_log != null ? "log mexeu há " + dur(a.idade_log) : ""].filter(Boolean).join(" · "))),
    h("span", { class: "tempo" }, a.vivo ? "há " + dur(a.ha_segundos) : "parada " + dur(a.ha_segundos)));
}
function telaVisao() {
  const d = V, c = d.tarefas_contagem;
  const vivos = d.agentes.filter((a) => a.vivo), parados = d.agentes.filter((a) => !a.vivo).slice(0, 5);
  const tok = Object.entries(d.tokens_hoje);
  const recIn = h("input", { placeholder: "Descreva a tarefa — ex.: consertar bug com teste", onfocus() { digitando = true; }, onblur() { digitando = false; } });
  const recOut = h("div", {});
  const recomendar = async () => {
    if (!recIn.value.trim()) return;
    const r = await api("/api/recomendar", { descricao: recIn.value });
    recOut.replaceChildren(h("div", { class: "resp" }, h("b", {}, "Nível " + r.nivel + " · " + r.executor), " (" + r.modelo + ")" + (r.dono ? " · precisa do dono" : ""), h("br"), r.porque,
      r.alternativa ? h("div", { style: "margin-top:6px;color:var(--mudo)" }, "Alternativa: " + r.alternativa) : null));
  };
  recIn.addEventListener("keydown", (e) => e.key === "Enter" && recomendar());
  return h("div", { class: "grade" },
    d.economia_dia && d.economia_dia.tarefas ? h("div", { class: "c12" }, h("div", { class: "resp" }, h("b", {}, "Economia estimada hoje: R$ " + d.economia_dia.valor.toFixed(2)), " em " + d.economia_dia.tarefas + " tarefa(s) vs. executar no modelo do orquestrador (estimativa por tokens × config/precos.json).")) : null,
    d.desperdicio && d.desperdicio.length ? h("div", { class: "c12" }, d.desperdicio.map((x) => h("div", { class: "alerta" }, h("b", {}, "Desperdício · " + x.projeto + " (" + x.modelo + "): "), x.sugestao))) : null,
    d.alertas.length ? h("div", { class: "c12" }, d.alertas.map((a) => h("div", { class: "alerta" }, a))) : null,
    h("section", { class: "card c7" }, h("h2", {}, "Agentes vivos agora", h("em", {}, d.vivos + " ativos")),
      vivos.length ? vivos.map(agenteLinha) : h("div", { class: "vazio" }, "Ninguém trabalhando neste minuto."),
      parados.length ? [h("h2", { style: "margin-top:18px" }, "Atividade recente (24 h)"), parados.map(agenteLinha)] : null),
    h("section", { class: "card c5" }, h("h2", {}, "Cotas"), d.cotas.length ? d.cotas.map(cotaCard) : h("div", { class: "vazio" }, "Sem leitura de cota. Use orq cota <agente> --usado N --renova DATA.")),
    h("section", { class: "card c5" }, h("h2", {}, "Quadro"),
      h("div", { class: "kpis" }, [["nova", "Novas"], ["pega", "Em andamento"], ["aguardando", "Aguardando revisão"], ["feita", "Feitas"], ["bloqueada", "Bloqueadas"]].map(([e, n]) => h("div", { class: "kpi" }, h("b", {}, c[e] || 0), h("span", {}, n))))),
    h("section", { class: "card c12" }, h("h2", {}, "Placar por executor", h("em", {}, "entrega de primeira")),
      d.placar && d.placar.length ? h("div", { class: "tok", style: "grid-template-columns:auto 1fr auto auto auto auto" }, ["nível", "modelo · tipo", "total", "1ª vez", "voltou", "quebrou"].map((x) => h("span", {}, x)),
        d.placar.map((r) => [h("b", { style: "text-align:left" }, "N" + r.nivel), h("b", { style: "text-align:left" }, (r.modelo || "?") + " · " + (r.tipo || "—")), h("b", {}, r.total), h("b", {}, Math.round(r.taxa_primeira * 100) + "%"), h("b", {}, r.voltou || 0), h("b", {}, r.quebrou || 0)]))
        : h("div", { class: "vazio" }, "Sem tarefas revisadas ainda — o placar nasce quando o orquestrador aprova ou devolve.")),
    h("section", { class: "card c7" }, h("h2", {}, "Tokens de hoje por modelo"),
      tok.length ? h("div", { class: "tok" }, h("span", {}, "modelo"), h("span", {}, "entrada/cache"), h("span", {}, "saída"),
        tok.sort((a, b) => b[1].saida - a[1].saida).map(([m, v]) => [h("b", { style: "text-align:left" }, m), h("b", {}, mi(v.entrada) + " / " + mi(v.cache)), h("b", {}, mi(v.saida))]))
        : h("div", { class: "vazio" }, "Nenhuma sessão Claude hoje.")),
    h("section", { class: "card c12" }, h("h2", {}, "Recomendar executor"),
      h("div", { class: "rec" }, recIn, h("button", { class: "btn", onclick: recomendar }, "Recomendar")), recOut));
}
function telaTarefas() {
  const nome = { nova: "Novas", pega: "Em andamento", aguardando: "Aguardando revisão", feita: "Feitas", bloqueada: "Bloqueadas" };
  const tit = h("input", { placeholder: "Título da tarefa", onfocus() { digitando = true; }, onblur() { digitando = false; } });
  const niv = h("select", {}, [0, 1, 2, 3].map((n) => h("option", { value: n, selected: n === 2 }, NIVEL[n])));
  const prj = h("input", { placeholder: "Projeto", onfocus() { digitando = true; }, onblur() { digitando = false; } });
  const criar = async () => { if (!tit.value.trim()) return; await api("/api/tarefas", { titulo: tit.value, nivel: +niv.value, projeto: prj.value }); tit.value = ""; await carregar(); };
  const acao = (t, ac, extra) => h("button", { class: ac === "bloqueada" ? "sec" : "", onclick: async () => { try { await api("/api/tarefas/" + t.id, { acao: ac, ...extra() }); await carregar(); } catch (e) { alert(e.message); } } }, { pegar: "Pegar", feita: "Concluir", revisada: "Aprovar revisão", voltou: "Devolver", bloqueada: "Bloquear" }[ac]);
  return h("div", {},
    h("div", { class: "form" }, tit, niv, prj, h("button", { class: "btn", onclick: criar }, "Nova tarefa")),
    h("div", { class: "quadro" }, Object.keys(nome).map((e) => {
      const ts = cacheTar.filter((t) => t.estado === e);
      return h("div", { class: "col" }, h("h3", {}, nome[e], h("span", {}, ts.length)),
        ts.map((t) => h("div", { class: "tar" }, h("b", {}, "#" + t.id + " " + t.titulo), tagN(t.nivel),
          h("small", {}, [t.projeto, t.agente, t.resultado].filter(Boolean).join(" · ") || "—"),
          t.custo && (t.custo.custou != null || t.custo.fatia_cota_codex_pts != null) ? h("small", {}, "≈ " + t.custo.texto) : null,
          t.espera ? h("small", { style: "color:#f5c542" }, "⏸ em espera: " + t.espera) : null,
          t.entrega ? h("small", {}, "entrega: " + t.entrega + (t.voltas ? " · voltou " + t.voltas + "×" : "")) : null,
          e === "feita" ? null : h("div", { class: "bt" },
            e === "nova" ? acao(t, "pegar", () => ({ agente: prompt("Quem pega?", "orquestrador") || "dono" })) : null,
            e === "aguardando" ? acao(t, "revisada", () => ({ por: "dono" })) : acao(t, "feita", () => ({ resultado: prompt("Resultado em 3 linhas:") || "" })),
            e === "aguardando" ? acao(t, "voltou", () => ({ motivo: prompt("Por que volta?") || "ajustar" })) : null,
            e === "bloqueada" ? null : acao(t, "bloqueada", () => ({ motivo: prompt("Motivo:") || "sem motivo" }))))),
        ts.length ? null : h("div", { class: "vazio" }, "—"));
    })));
}
function telaConversa() {
  const para = h("input", { placeholder: "Para (orquestrador, codex, …)", value: "orquestrador", onfocus() { digitando = true; }, onblur() { digitando = false; } });
  const txt = h("input", { placeholder: "Mensagem do dono", onfocus() { digitando = true; }, onblur() { digitando = false; } });
  const enviar = async () => { if (!txt.value.trim()) return; await api("/api/mensagens", { de: "dono", para: para.value, texto: txt.value }); txt.value = ""; await carregar(); };
  txt.addEventListener("keydown", (e) => e.key === "Enter" && enviar());
  return h("section", { class: "card" }, h("h2", {}, "Conversa entre agentes"),
    h("div", { class: "form", style: "grid-template-columns:1fr 3fr auto" }, para, txt, h("button", { class: "btn", onclick: enviar }, "Enviar")),
    cacheMsg.length ? cacheMsg.map((m) => h("div", { class: "msg" + (m.de === "dono" ? " dono" : "") }, h("small", {}, m.de + " → " + m.para + " · " + hora(m.criado) + (m.lida ? "" : " · não lida")), m.texto))
      : h("div", { class: "vazio" }, "Sem mensagens. Agentes falam por `orq msg <para> \"texto\"`."));
}
function telaProjetos() {
  const nome = h("input", { placeholder: "Novo projeto", onfocus() { digitando = true; }, onblur() { digitando = false; } });
  return h("section", { class: "card" }, h("h2", {}, "Projetos"),
    h("div", { class: "rec" }, nome, h("button", { class: "btn", onclick: async () => { if (nome.value.trim()) { await api("/api/projetos", { nome: nome.value.trim() }); await carregar(); } } }, "Criar")),
    cachePrj.length ? cachePrj.map((p) => h("div", { class: "pj" }, h("b", {}, p.nome),
      h("span", { class: "tempo" }, ["nova", "pega", "feita", "bloqueada"].map((e) => (p.tarefas[e] || 0) + " " + e).join(" · "))))
      : h("div", { class: "vazio" }, "Nenhum projeto. Crie um acima ou via `orq projeto novo`."));
}
function telaSkills() {
  const busca = h("input", { placeholder: "Filtrar skills…", oninput() { lista.replaceChildren(...linhas()); } });
  const linhas = () => cacheSkills.filter((s) => !busca.value || s.nome.includes(busca.value.toLowerCase())).map((s) =>
    h("div", { class: "skill" + (s.ativa ? "" : " off") },
      h("div", {}, h("b", {}, s.nome), h("p", { class: "ef" }, h("strong", {}, s.ativa ? s.se_ativa.slice(0, 7) : s.se_desativada.slice(0, 11)), (s.ativa ? s.se_ativa : s.se_desativada).replace(/^(Ativa|Desativada):/, ""))),
      h("button", { class: "chave" + (s.ativa ? " on" : ""), "aria-label": (s.ativa ? "Desativar " : "Ativar ") + s.nome, title: s.ativa ? "Desativar" : "Ativar", async onclick() {
        const ac = s.ativa ? "desativar" : "ativar";
        if (!(await confirmar((s.ativa ? "Desativar " : "Ativar ") + s.nome + "?", s.ativa ? "O link vai para ~/.claude/skills-desativadas/ (nada é apagado). " + s.se_desativada : "O link volta para ~/.claude/skills/. " + s.se_ativa))) return;
        try { await api("/api/skills", { nome: s.nome, acao: ac, confirmar: true }); await carregar(); } catch (e) { alert(e.message); }
      } })));
  const lista = h("div", {}, ...linhas());
  return h("section", { class: "card" }, h("h2", {}, "Skills", h("em", {}, cacheSkills.filter((s) => s.ativa).length + " ativas · " + cacheSkills.filter((s) => !s.ativa).length + " desativadas")), busca, lista);
}

function spark(hist, cor) {
  const ns = "http://www.w3.org/2000/svg", W = 220, H = 44, svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 " + W + " " + H); svg.setAttribute("class", "spark");
  if (!hist || hist.length < 2) { const t = document.createElementNS(ns, "text"); t.setAttribute("x", 4); t.setAttribute("y", 26); t.setAttribute("fill", "#a9aaa5"); t.setAttribute("font-size", "11"); t.textContent = "sem leitura de CPU"; svg.append(t); return svg; }
  const max = Math.max(10, ...hist.map((p) => p[1])), pts = hist.map((p, i) => [(i / (hist.length - 1)) * W, H - 3 - (p[1] / max) * (H - 8)]);
  const d = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
  const area = document.createElementNS(ns, "path"); area.setAttribute("d", d + " L" + W + " " + H + " L0 " + H + " Z"); area.setAttribute("fill", cor); area.setAttribute("opacity", ".16");
  const ln = document.createElementNS(ns, "path"); ln.setAttribute("d", d); ln.setAttribute("fill", "none"); ln.setAttribute("stroke", cor); ln.setAttribute("stroke-width", "2"); ln.setAttribute("stroke-linejoin", "round");
  svg.append(area, ln); return svg;
}
const ESTADO = { ativa: ["Ativa", "#5fd39a"], quieta: ["Quieta", "#a9aaa5"], travada: ["Travada", "#ff5d5d"], pausada: ["Pausada", "#f5c542"],
  esperando_dono: ["Esperando o dono", "#7cb7ff"], terminou: ["Terminou", "#5fd39a"], falhou: ["Falhou", "#ff5d5d"] };
function cartaoAV(i) {
  const [rot, cor] = ESTADO[i.estado] || [i.estado, "#a9aaa5"];
  return h("div", { class: "av" + (i.estado === "travada" || i.estado === "falhou" ? " mal" : "") },
    h("div", { class: "av-topo" }, h("div", {}, h("b", {}, i.titulo || i.nome), tagN(i.nivel), h("span", { class: "tag n0" }, i.modelo)),
      h("span", { class: "est", style: "color:" + cor + ";border-color:" + cor }, rot)),
    h("p", { class: "motivo" }, i.motivo),
    h("p", { class: "etapa" }, h("strong", {}, "Etapa: "), i.etapa_agente || i.etapa || "—"),
    h("div", { class: "av-nums" },
      h("div", {}, h("b", {}, i.cpu != null ? i.cpu + "%" : "—"), h("span", {}, "CPU" + (i.processos > 1 ? " · " + i.processos + " proc." : ""))),
      h("div", {}, h("b", {}, i.rss_mb != null ? i.rss_mb + " MB" : "—"), h("span", {}, "memória")),
      h("div", {}, h("b", {}, i.energia ? i.energia.valor + (i.energia.estimativa ? " CPU-s" : "") : "—"), h("span", {}, i.energia && i.energia.estimativa ? "energia (estimativa)" : "energia")),
      h("div", {}, h("b", {}, dur(i.tempo_s)), h("span", {}, "rodando")),
      h("div", {}, h("b", {}, i.eta_texto), h("span", {}, "para terminar"))),
    spark(i.cpu_hist, cor),
    i.pid && i.vivo && i.tipo === "codex" ? h("div", { class: "bt acoes-av" },
      i.estado === "pausada" ? btnAcao("Retomar", i, "retomar") : btnAcao("Pausar", i, "pausar"),
      h("button", { class: "sec", onclick: async () => { const ex = prompt("Redistribuir para qual executor? (ex.: Claude Sonnet)", "Claude Sonnet"); if (!ex) return;
        try { await api("/api/acoes", { acao: "redistribuir", tarefa_id: i.tarefa_id, executor: ex, titulo: i.titulo, nivel: i.nivel }); alert("Tarefa devolvida à fila para " + ex + ". Encerre o processo antigo se não quiser que continue."); } catch (e) { alert(e.message); } } }, "Redistribuir"),
      h("button", { class: "perigo", onclick: async () => { if (!(await confirmar("Encerrar " + (i.titulo || i.nome) + "?", "Envia SIGTERM ao processo " + i.pid + " e filhos. O trabalho em andamento pode ser perdido."))) return;
        try { await api("/api/acoes", { acao: "encerrar", id: i.id, confirmar: true }); await carregar(); } catch (e) { alert(e.message); } } }, "Encerrar")) : null);
}
function btnAcao(rot, i, ac) {
  return h("button", { class: "sec", onclick: async () => { try { await api("/api/acoes", { acao: ac, id: i.id, tarefa_id: i.tarefa_id }); await carregar(); } catch (e) { alert(e.message); } } }, rot);
}
function telaAoVivo() {
  const d = cacheAV; if (!d) return h("div", { class: "vazio" }, "Carregando…");
  const r = d.resumo;
  return h("div", {}, h("div", { class: "kpis", style: "margin-bottom:14px" },
    [["ativa", "Ativas"], ["travada", "Travadas"], ["pausada", "Pausadas"], ["esperando_dono", "Esperando o dono"], ["falhou", "Falhas"]].map(([k, n]) =>
      h("div", { class: "kpi" }, h("b", { style: (k === "travada" || k === "falhou") && r[k] ? "color:var(--mal)" : "" }, r[k]), h("span", {}, n)))),
    h("p", { class: "vazio" }, "Atualiza a cada 3 s · energia: " + d.energia),
    h("div", { class: "avgrade" }, d.itens.length ? d.itens.map(cartaoAV) : h("div", { class: "vazio" }, "Nenhum agente ou tarefa rodando.")));
}

function telaDia() {
  const d = cacheDia; if (!d) return h("div", { class: "vazio" }, "Carregando…");
  const baixar = async () => { const t = await (await fetch("/api/linha-do-tempo.md?dia=" + d.dia)).text(); const a = h("a", { href: URL.createObjectURL(new Blob([t], { type: "text/markdown" })), download: "linha-do-tempo-" + d.dia + ".md" }); document.body.append(a); a.click(); a.remove(); };
  return h("section", { class: "card" }, h("h2", {}, "Linha do tempo · " + d.dia, h("em", {}, "economia estimada R$ " + d.economia.valor.toFixed(2))),
    h("div", { class: "rec" }, h("button", { class: "btn", onclick: baixar }, "Exportar Markdown")),
    d.itens.length ? d.itens.map((i) => h("div", { class: "msg" },
      h("small", {}, new Date(i.quando * 1000).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" }) + " · " + (i.tipo === "tarefa" ? i.agente + " · N" + i.nivel + " · " + i.estado + (i.entrega ? " · " + i.entrega : "") : i.tipo.replace("evento:", ""))),
      i.tipo === "tarefa" ? [h("b", {}, "#" + i.id + " " + i.titulo), h("small", {}, (i.duracao_s ? dur(i.duracao_s) + " · " : "") + i.custo + (i.resultado ? " · " + i.resultado : ""))] : i.titulo))
      : h("div", { class: "vazio" }, "Nada registrado neste dia."));
}
const GATE = { falhou: ["Gate falhou", "#ff5d5d"], pendente: ["Rodando", "#f5c542"], ok: ["Gate ok", "#5fd39a"], "sem checks": ["Sem checks", "#a9aaa5"] };
function telaSeller() {
  const d = cacheST; if (!d) return h("div", { class: "vazio" }, "Carregando…");
  return h("div", { class: "grade" },
    d.erro ? h("div", { class: "c12" }, h("div", { class: "alerta" }, "Não consegui ler o GitHub: " + d.erro)) : null,
    h("section", { class: "card c7" }, h("h2", {}, "Fila de PRs", h("em", {}, d.prs.length + " abertos")),
      d.prs.length ? d.prs.map((p) => h("div", { class: "ag" }, h("i", { class: "pt", style: "background:" + GATE[p.gate][1] }),
        h("div", {}, h("b", {}, "#" + p.numero + " " + p.titulo), h("small", {}, p.ramo + (p.falhos.length ? " · falhou: " + p.falhos.join(", ") : ""))),
        h("span", { class: "est", style: "color:" + GATE[p.gate][1] + ";border-color:" + GATE[p.gate][1] }, GATE[p.gate][0]))) : h("div", { class: "vazio" }, "Nenhum PR aberto nos ramos qa/ fix/ jarvis/ t4xx.")),
    h("section", { class: "card c5" }, h("h2", {}, "Últimos deploys / gates"),
      d.deploys.length ? d.deploys.map((r) => h("div", { class: "pj" }, h("div", {}, h("b", {}, r.workflow), h("small", { style: "display:block;color:var(--mudo)" }, r.titulo.slice(0, 60))),
        h("span", { class: "tag " + (r.resultado === "failure" ? "n3" : r.resultado === "success" ? "n1" : "n0") }, r.resultado))) : h("div", { class: "vazio" }, "Sem execuções.")),
    h("section", { class: "card c12" }, h("h2", {}, "Fila única (últimas linhas)"), d.fila_unica.length ? h("pre", { class: "pre" }, d.fila_unica.join("\n")) : h("div", { class: "vazio" }, "fila-unica.out não encontrado.")));
}

function telaMelhorias() {
  const l = cacheML || [];
  const agir = (m, ac) => h("button", { class: ac === "recusar" ? "sec" : "", onclick: async () => { try { await api("/api/melhorias/" + m.id, { acao: ac }); await carregar(); } catch (e) { alert(e.message); } } }, { aprovar: "Aprovar", recusar: "Recusar", feita: "Marcar feita" }[ac]);
  const campo = (rot, v) => v ? h("p", { class: "ef" }, h("strong", {}, rot + ": "), v) : null;
  return h("section", { class: "card" }, h("h2", {}, "Melhorias sugeridas", h("em", {}, l.filter((m) => m.estado === "sugerida").length + " para decidir")),
    h("div", { class: "rec" }, h("button", { class: "btn", onclick: async () => { const r = await api("/api/melhorias", { acao: "analisar", periodo: "dia" }); alert(r.novas + " sugestão(ões) nova(s)."); await carregar(); } }, "Analisar agora (dia)"),
      h("button", { class: "btn sec", onclick: async () => { const r = await api("/api/melhorias", { acao: "analisar", periodo: "semana" }); alert(r.novas + " sugestão(ões) nova(s)."); await carregar(); } }, "Analisar a semana")),
    h("p", { class: "vazio" }, "A rodada automática roda todo dia às 22:00. Nada muda sozinho: aprovar cria uma tarefa no quadro."),
    l.length ? l.map((m) => h("div", { class: "skill" + (m.estado === "sugerida" ? "" : " off") },
      h("div", {}, h("b", {}, m.problema), h("span", { class: "tag " + (m.estado === "sugerida" ? "" : "n0") }, m.estado), campo("Evidência", m.evidencia), campo("Proposta", m.proposta),
        h("p", { class: "ef" }, h("strong", {}, "Ganho: "), m.ganho + " · ", h("strong", {}, "Custo: "), m.custo + " · ", h("strong", {}, "Executor: "), m.executor + " · ", h("strong", {}, "Risco: "), m.risco),
        m.tarefa_id ? h("p", { class: "ef" }, "→ tarefa #" + m.tarefa_id) : null),
      h("div", { class: "bt", style: "flex-direction:column" }, m.estado === "sugerida" ? [agir(m, "aprovar"), agir(m, "recusar")] : m.estado === "aprovada" ? [agir(m, "feita")] : null)))
      : h("div", { class: "vazio" }, "Nenhuma sugestão ainda. Clique em “Analisar agora”."));
}

// ---------- ciclo
const TELAS = { melhorias: telaMelhorias, dia: telaDia, seller: telaSeller, visao: telaVisao, aovivo: telaAoVivo, tarefas: telaTarefas, conversa: telaConversa, projetos: telaProjetos, skills: telaSkills };
function desenhar() {
  if (!V) return;
  $("#sub").textContent = V.vivos + " agentes ativos" + (V.cotas.find((c) => c.agente === "codex") ? " · Codex " + Math.round(V.cotas.find((c) => c.agente === "codex").usado_pct) + "%" : "");
  const p = $("#pulso"); p.classList.remove("off"); $("span", p).textContent = "coletado " + new Date(V.coletado_em * 1000).toLocaleTimeString("pt-BR");
  $("#main").replaceChildren(TELAS[aba]());
}
async function carregar() {
  try {
    V = await api("/api/visao");
    if (aba === "aovivo") cacheAV = await api("/api/ao-vivo");
    if (aba === "melhorias") cacheML = await api("/api/melhorias");
    if (aba === "dia") cacheDia = await api("/api/linha-do-tempo");
    if (aba === "seller") cacheST = await api("/api/seller-turbo");
    if (aba === "tarefas") cacheTar = await api("/api/tarefas");
    if (aba === "conversa") cacheMsg = await api("/api/mensagens?limite=100");
    if (aba === "projetos") cachePrj = await api("/api/projetos");
    if (aba === "skills") cacheSkills = await api("/api/skills");
    desenhar();
  } catch (e) { $("#pulso").classList.add("off"); $("#pulso span").textContent = "sem conexão com o servidor"; }
}
$("#abas").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  aba = b.dataset.aba; history.replaceState(null, "", "#" + aba); document.querySelectorAll("#abas button").forEach((x) => x.classList.toggle("on", x === b)); carregar();
});
{ const h0 = (location.hash || "").slice(1); if (TELAS[h0]) { aba = h0; document.querySelectorAll("#abas button").forEach((x) => x.classList.toggle("on", x.dataset.aba === h0)); } }
carregar();
setInterval(() => { if (!digitando && $("#modal").hidden && aba !== "aovivo") carregar(); }, 5000);
setInterval(() => { if (aba === "aovivo" && $("#modal").hidden) carregar(); }, 3000);
