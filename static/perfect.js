/* FlowLog v2 — Perfect Delivery: faturamento no prazo (atrasados e adiantados). Atrás da senha de administrador. */
(function () {
  'use strict';
  const FL = window.FL;
  const esc = FL.esc;
  const G = () => FL.grafico; // gráficos do Dashboard (carregado antes)
  const REVENDA = [['todos', 'Todos'], ['com', 'Com revenda'], ['sem', 'Sem revenda']];
  const PERIODOS = [['tudo', 'Tudo'], ['mes', 'Este mês'], ['3m', '3 meses'], ['6m', '6 meses'], ['ano', 'Este ano']];
  const MESES = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez'];
  const COR = { atrasados: '#d33a2c', adiantados: '#1baf7a' };
  const TEXTO = {
    atrasados: { titulo: 'Atrasados', hero: 'Pedidos atrasados', fora: 'faturados no prazo', qtd: 'Pedidos atrasados', media: 'Atraso médio', mediana: 'Atraso mediano', maior: 'Maior atraso', cliente: 'Cliente com mais atrasos', mes: '% de pedidos atrasados, por mês de entrega', faixas: 'Quanto atrasaram', prazo: 'Atraso conforme o prazo dado ao cliente', transp: 'Atraso por transportadora', top: '15 clientes com mais atrasos', col: 'Atrasos', dias: 'de atraso', tabela: 'Atraso' },
    adiantados: { titulo: 'Adiantados', hero: 'Pedidos adiantados', fora: 'faturados antes do prazo', qtd: 'Pedidos adiantados', media: 'Antecedência média', mediana: 'Antecedência mediana', maior: 'Maior antecedência', cliente: 'Cliente com mais adiantados', mes: '% de pedidos adiantados, por mês de entrega', faixas: 'Quanto adiantaram', prazo: 'Adiantamento conforme o prazo dado ao cliente', transp: 'Adiantamento por transportadora', top: '15 clientes com mais adiantados', col: 'Adiantados', dias: 'de antecedência', tabela: 'Antecedência' }
  };
  let el, st;

  const pct = (v) => (v == null ? '—' : FL.num(v, 1) + '%');
  const dias = (v, un) => (v == null ? '—' : FL.num(v, v % 1 ? 1 : 0) + ' ' + (v === 1 ? un.slice(0, -1) : un));
  const mesTxt = (m) => MESES[Number(m.slice(5, 7)) - 1] + '/' + m.slice(2, 4);
  const unidade = () => (st.uteis ? 'dias úteis' : 'dias');

  const secao = (titulo, corpo, nota) => `<section class="fl-secao dash-secao"><div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;align-items:baseline"><h2>${esc(titulo)}</h2>${nota ? `<span class="dash-nota">${esc(nota)}</span>` : ''}</div>${corpo}</section>`;
  const bloco = (titulo, corpo) => `<div class="dash-bloco"><h3>${esc(titulo)}</h3>${corpo}</div>`;

  function tabelaClientes(b, t) {
    const chave = st.ordem.col, sinal = st.ordem.dir;
    const lista = b.clientes.slice().sort((x, y) => {
      const a = x[chave], c = y[chave];
      return (typeof a === 'string' ? a.localeCompare(c, 'pt-BR') : a - c) * sinal || y.qtd - x.qtd;
    });
    const vis = st.todos ? lista : lista.slice(0, 25);
    const th = (col, rotulo, dir) => `<th${dir ? ' style="text-align:right"' : ''}><button type="button" class="link" data-ordenar="${col}" style="font-weight:700">${esc(rotulo)}${st.ordem.col === col ? (st.ordem.dir > 0 ? ' ▲' : ' ▼') : ''}</button></th>`;
    return `<div style="overflow-x:auto"><table class="tabela-interna"><thead><tr>${th('nome', 'Cliente')}${th('qtd', t.col, 1)}${th('total', 'Pedidos faturados', 1)}${th('pct', '%', 1)}${th('media', t.tabela + ' médio', 1)}${th('maximo', 'Maior', 1)}</tr></thead><tbody>
      ${vis.map((c) => {
        const aberto = st.aberto.has(c.nome);
        return `<tr data-abrir="${esc(c.nome)}" style="cursor:pointer"><td><b>${aberto ? '▾' : '▸'} ${esc(c.nome)}</b></td><td style="text-align:right">${FL.num(c.qtd)}</td><td style="text-align:right">${FL.num(c.total)}</td><td style="text-align:right">${pct(c.pct)}</td><td style="text-align:right">${dias(c.media, unidade())}</td><td style="text-align:right">${dias(c.maximo, unidade())}</td></tr>
        ${aberto ? `<tr><td colspan="6" style="background:var(--c1,#f6f7f6)"><table class="tabela-interna"><thead><tr><th>Pedido</th><th>1ª NF</th><th>Outras NFs</th><th>Emissão</th><th>Entrega</th><th>Data da NF</th><th style="text-align:right">${esc(t.tabela)}</th><th style="text-align:right">Prazo dado</th><th>Transportadora</th></tr></thead><tbody>
          ${c.pedidos.map((p) => `<tr><td class="nw"><b>${esc(p.pedido)}</b></td><td class="nw">${esc(p.nf)}</td><td>${esc((p.outras_nfs || []).join(', ') || '—')}</td><td class="nw">${FL.data(p.emissao)}</td><td class="nw">${FL.data(p.entrega)}</td><td class="nw">${FL.data(p.data_nf)}</td><td class="nw" style="text-align:right"><b>${dias(p.dias, unidade())}</b></td><td class="nw" style="text-align:right">${p.prazo == null ? '—' : FL.plural(p.prazo, 'dia', 'dias')}</td><td>${esc(p.transportadora)}</td></tr>`).join('')}</tbody></table></td></tr>` : ''}`;
      }).join('')}</tbody></table></div>
      ${lista.length > 25 ? `<button type="button" class="btn sec" data-todos style="align-self:flex-start;margin-top:10px">${st.todos ? 'Mostrar só os 25 primeiros' : `Mostrar todos (${lista.length})`}</button>` : ''}`;
  }

  function corpo(d) {
    const b = d[st.aba], t = TEXTO[st.aba], cor = COR[st.aba], g = G(), un = unidade();
    if (!d.pedidos) return '<div class="fl-secao fl-entra d1"><p class="dash-vazio">Nenhum pedido faturado no período.</p></div>';
    const cartoes = [
      g.tile(pct(st.aba === 'atrasados' ? b.pct_fora : b.pct), '% ' + t.fora, FL.plural(d.pedidos, 'pedido faturado', 'pedidos faturados')),
      g.tile(FL.num(b.qtd), t.qtd, pct(b.pct) + ' do total', cor),
      g.tile(dias(b.media, un), t.media, ''),
      g.tile(dias(b.mediana, un), t.mediana, ''),
      g.tile(b.maior ? dias(b.maior.dias, un) : '—', t.maior, b.maior ? 'pedido ' + b.maior.pedido + ' · ' + b.maior.cliente : ''),
      g.tile(b.cliente_top ? FL.num(b.cliente_top.qtd) : '—', t.cliente, b.cliente_top ? b.cliente_top.nome + ' (de ' + FL.num(b.cliente_top.total) + ')' : '')
    ].join('');
    const meses = b.por_mes.map((m) => mesTxt(m.mes));
    return `<div class="fl-cartoes fl-entra d1 dash-6">${cartoes}</div>
      <div class="dash-grade2 fl-entra d2">
        ${secao('Evolução', g.linhaPct([{ nome: t.titulo, cor, v: b.por_mes.map((m) => m.pct) }], meses, { rotulo: t.mes }), 'meses com 10 pedidos ou mais · ' + t.mes.toLowerCase())}
        ${secao('Distribuição', g.barrasH(b.faixas.map((f) => ({ r: f.faixa + (f.faixa === '1' ? ' dia' : ' dias'), v: f.qtd, cor })), (v) => FL.num(v), { colR: 'Faixa', colV: 'Pedidos' }), t.faixas + ' (' + un + ')')}
      </div>
      <div class="dash-grade2 fl-entra d2">
        ${secao('Prazo dado ao cliente', g.barrasH(b.por_prazo.map((f) => ({ r: f.faixa, v: f.pct, cor, extra: f.qtd + ' de ' + f.total + ' pedidos' })), (v) => pct(v), { colR: 'Prazo', colV: '%' }), 'entrega − emissão do pedido · ' + t.prazo.toLowerCase())}
        ${secao('Transportadora', g.barrasH(b.por_transportadora.map((f) => ({ r: f.nome, v: f.pct, cor, extra: f.qtd + ' de ' + f.total + ' pedidos' })), (v) => pct(v), { colR: 'Transportadora', colV: '%' }), 'com 15 pedidos ou mais; as demais em "Outras"')}
      </div>
      ${secao('Clientes', g.barrasH(b.top_clientes.map((f) => ({ r: f.nome, v: f.qtd, cor, extra: 'de ' + f.total + ' pedidos faturados' })), (v) => FL.num(v), { colR: 'Cliente', colV: t.col }), t.top)}
      ${secao('Por cliente', tabelaClientes(b, t), 'clique no cliente para ver os pedidos')}
      <section class="fl-secao dash-secao"><h2>Sobre os dados</h2><div class="dash-nota" style="line-height:1.6">
        Compara a <b>data de entrega prometida</b> com a data da <b>1ª nota fiscal</b> do pedido (várias NFs: vale a mais antiga; nota cancelada não conta).
        <b>Atrasado</b>: 1ª NF depois da data de entrega. <b>Adiantado</b>: 1ª NF pelo menos 2 dias corridos antes. <b>No prazo</b>: no dia ou 1 dia antes.
        A classificação é sempre em dias corridos; a opção "dias úteis" (segunda a sexta, sem feriados) só muda a contagem mostrada.
        Pedidos sem NF (em aberto) e cancelados ficam fora. Clientes com o mesmo nome (filiais) contam juntos.
        ${d.excluidos ? `<br>${FL.plural(d.excluidos, 'pedido', 'pedidos')} de clientes fora da análise.` : ''}
        ${d.a_vista ? `<br>${FL.plural(d.a_vista, 'pedido à vista fora', 'pedidos à vista fora')} da análise (pela condição de pagamento do Mega).` : ''}
        ${d.sem_condicao ? `<br>${FL.plural(d.sem_condicao, 'pedido', 'pedidos')} sem condição de pagamento conhecida (entram na análise) — use "Pedidos à vista › Buscar condições no Mega".` : ''}
        ${d.revenda !== 'todos' ? `<br>Mostrando só pedidos <b>${d.revenda === 'com' ? 'com' : 'sem'} item de revenda</b> (tipo "Revenda" no cadastro de itens do PCP; um item de revenda no pedido já basta para ele contar como "com").` : ''}
        ${d.revenda !== 'todos' && !d.itens_revenda ? '<br><b>Atenção:</b> não há nenhum item marcado como Revenda no cadastro do PCP.' : ''}
        ${d.sem_itens ? `<br>${FL.plural(d.sem_itens, 'pedido', 'pedidos')} sem itens conhecidos ficaram fora deste filtro — use "Pedidos à vista › Buscar condições no Mega", que também traz os itens.` : ''}
        ${d.de ? `<br>Entregas de ${FL.data(d.de)} a ${FL.data(d.ate)}.` : ''}</div></section>`;
  }

  function desenhar() {
    const d = st.d;
    const cab = `<div class="fl-cabeca fl-entra"><div class="txt"><h1>Perfect Delivery</h1><p>${esc(TEXTO[st.aba].hero)} — faturamento comparado com a data de entrega prometida</p></div>
      <div class="fl-acoes-topo" style="flex-wrap:wrap">
        <div class="seg" role="group" aria-label="Período" style="grid-template-columns:repeat(5,auto)">${PERIODOS.map((p) => `<button type="button" data-periodo="${p[0]}" aria-pressed="${p[0] === st.periodo}">${p[1]}</button>`).join('')}</div>
        <div class="seg" role="group" aria-label="Contagem" style="grid-template-columns:repeat(2,auto)"><button type="button" data-contagem="corridos" aria-pressed="${!st.uteis}">Dias corridos</button><button type="button" data-contagem="uteis" aria-pressed="${st.uteis}">Dias úteis</button></div>
        <div class="seg" role="group" aria-label="Revenda" style="grid-template-columns:repeat(3,auto)">${REVENDA.map((r) => `<button type="button" data-revenda="${r[0]}" aria-pressed="${r[0] === st.revenda}">${r[1]}</button>`).join('')}</div>
        <button type="button" class="btn sec" data-fora>Clientes fora da análise</button>
        <button type="button" class="btn sec" data-vista>Pedidos à vista</button></div></div>`;
    const abas = FL.htmlAbas([
      { id: 'atrasados', rotulo: 'Atrasados', qtd: d ? FL.num(d.atrasados.qtd) : '' },
      { id: 'adiantados', rotulo: 'Adiantados', qtd: d ? FL.num(d.adiantados.qtd) : '' }], st.aba, 'Abas do Perfect Delivery');
    el.innerHTML = cab + `<div class="fl-entra d1"><div class="fl-barra-abas">${abas}</div></div>` + (d ? corpo(d) : '<div class="carregando"><div class="esqueleto"></div></div>');
  }

  async function carregar() {
    st.d = null; desenhar();
    const r = await FL.api('GET', `/api/v2/perfect-delivery?periodo=${st.periodo}&uteis=${st.uteis}&revenda=${st.revenda}`, null, { senha: true });
    if (r) st.d = r;
    desenhar();
  }

  function abrirForaDaAnalise() {
    const g = FL.gaveta({
      sobre: 'PERFECT DELIVERY', titulo: 'Clientes fora da análise',
      sub: 'Um nome (ou pedaço do nome) por linha. Pedidos desses clientes não entram nas contas. Não diferencia maiúsculas nem acentos.',
      html: `<label class="oculto" for="pdFora">Clientes</label><textarea id="pdFora" rows="10" style="width:100%" placeholder="Um cliente por linha">${esc((st.d.clientes_fora || []).join('\n'))}</textarea>`,
      semAutor: true, botao: 'Salvar e recalcular',
      aoSalvar: async (gav) => {
        const nomes = gav.querySelector('#pdFora').value.split('\n').map((x) => x.trim()).filter(Boolean);
        const r = await FL.api('PUT', '/api/v2/perfect-delivery/clientes-fora', { nomes }, { senha: true });
        if (!r) return false;
        carregar();
        return true;
      }
    });
    return g;
  }


  // Pedidos à vista: escolhe quais condições de pagamento do Mega contam como à vista
  async function abrirAVista() {
    let r = await FL.api('GET', '/api/v2/perfect-delivery/condicoes', null, { senha: true });
    if (!r) return;
    const marcadas = new Set(r.condicoes.filter((c) => c.a_vista).map((c) => c.codigo));
    let tempo = null;
    const status = (x) => x.rodando ? 'Buscando no Mega… (leva alguns minutos; pode fechar esta janela)'
      : x.ultima ? (x.ultima.andamento ? 'Buscando… até ' + FL.data(x.ultima.ate) : (x.ultima.ok ? 'Última busca: ' : 'Última busca com erro: ') + FL.plural(x.ultima.gravados || 0, 'pedido atualizado', 'pedidos atualizados') + ((x.ultima.erros || []).length ? ' · ' + x.ultima.erros[0] : '')) : 'Ainda não buscou as condições no Mega.';
    const corpo = () => `<p class="dash-nota" data-status>${esc(status(r))}</p>
      <button type="button" class="btn sec" data-buscar-cond ${r.rodando ? 'disabled' : ''} style="align-self:flex-start;margin:6px 0 14px">Buscar condições no Mega</button>
      <p style="margin:0 0 8px"><b>Marque as condições que são à vista</b>${r.sem_condicao ? ` <span class="dash-nota">(${FL.plural(r.sem_condicao, 'pedido', 'pedidos')} ainda sem condição)</span>` : ''}</p>
      ${r.condicoes.length ? `<div class="chips">${r.condicoes.map((c) => `<button type="button" class="chip" data-cond="${esc(c.codigo)}" aria-pressed="${marcadas.has(c.codigo)}">${esc(c.codigo)} · ${FL.num(c.pedidos)}</button>`).join('')}</div>` : '<p class="dash-vazio">Nenhuma condição guardada ainda. Clique em "Buscar condições no Mega".</p>'}`;
    const g = FL.gaveta({
      sobre: 'PERFECT DELIVERY', titulo: 'Pedidos à vista',
      sub: 'Pedidos com as condições marcadas ficam fora da análise. Cada botão mostra o código da condição de pagamento e quantos pedidos faturados têm.',
      html: '<div data-cond-area></div>', semAutor: true, botao: 'Salvar e recalcular',
      aoFechar: () => { clearInterval(tempo); },
      aoSalvar: async () => {
        const x = await FL.api('PUT', '/api/v2/perfect-delivery/a-vista', { codigos: [...marcadas] }, { senha: true });
        if (!x) return false;
        carregar();
        return true;
      }
    });
    const area = g.querySelector('[data-cond-area]');
    const desenharG = () => { area.innerHTML = corpo(); };
    desenharG();
    g.addEventListener('click', async (e) => {
      const c = e.target.closest('[data-cond]');
      if (c) { const v = c.dataset.cond; marcadas.has(v) ? marcadas.delete(v) : marcadas.add(v); desenharG(); return; }
      if (e.target.closest('[data-buscar-cond]')) {
        const x = await FL.api('POST', '/api/v2/perfect-delivery/condicoes/buscar', null, { senha: true });
        if (!x) return;
        r = Object.assign(r, x); desenharG();
        clearInterval(tempo);
        tempo = setInterval(async () => {
          const n = await FL.api('GET', '/api/v2/perfect-delivery/condicoes', null, { senha: true, silencioso: true });
          if (!n) return;
          r = n; desenharG();
          if (!n.rodando) clearInterval(tempo);
        }, 6000);
      }
    });
  }

  function ligarEventos() {
    el.addEventListener('click', (e) => {
      const t = e.target.closest('button, tr[data-abrir]');
      if (!t) return;
      if (t.dataset.aba) { st.aba = t.dataset.aba; st.aberto = new Set(); st.todos = false; desenhar(); return; }
      if (t.dataset.periodo) { st.periodo = t.dataset.periodo; carregar(); return; }
      if (t.dataset.revenda) { st.revenda = t.dataset.revenda; st.aberto = new Set(); st.todos = false; carregar(); return; }
      if (t.dataset.contagem) { st.uteis = t.dataset.contagem === 'uteis'; carregar(); return; }
      if ('fora' in t.dataset) { abrirForaDaAnalise(); return; }
      if ('vista' in t.dataset) { abrirAVista(); return; }
      if (t.dataset.ordenar) { const c = t.dataset.ordenar; st.ordem = { col: c, dir: st.ordem.col === c ? -st.ordem.dir : (c === 'nome' ? 1 : -1) }; desenhar(); return; }
      if ('todos' in t.dataset) { st.todos = !st.todos; desenhar(); return; }
      if (t.dataset.abrir) { const n = t.dataset.abrir; st.aberto.has(n) ? st.aberto.delete(n) : st.aberto.add(n); desenhar(); }
    });
    const dica = document.createElement('div');
    dica.className = 'dash-dica'; dica.hidden = true; document.body.appendChild(dica);
    el.addEventListener('mousemove', (e) => {
      const a = e.target.closest && e.target.closest('.dash-alvo');
      if (!a) { dica.hidden = true; return; }
      dica.textContent = a.dataset.tip; dica.hidden = false;
      dica.style.left = Math.min(window.innerWidth - dica.offsetWidth - 8, e.clientX + 12) + 'px';
      dica.style.top = (e.clientY - dica.offsetHeight - 10) + 'px';
    });
    el.addEventListener('mouseleave', () => { dica.hidden = true; });
  }

  FL.telas['perfect-delivery'] = {
    montar: async function (alvo) {
      el = alvo;
      st = { aba: 'atrasados', periodo: 'tudo', uteis: false, revenda: 'todos', d: null, aberto: new Set(), todos: false, ordem: { col: 'qtd', dir: -1 } };
      ligarEventos();
      await carregar();
    }
  };
})();
