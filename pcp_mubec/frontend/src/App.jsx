import { useState, useEffect, useRef, useMemo } from 'react';
import './App.css';

// ─── helpers ─────────────────────────────────────────────────────────────────
const api = async (path, opts = {}) => {
  const r = await fetch(path, opts);
  if (!r.ok) {
    const err = await r.json().catch(() => ({}));
    throw new Error(err.detail || r.statusText || `Erro ${r.status} no servidor`);
  }
  return r.json();
};

const fmt = (v) => v == null ? '—' : v;
const fmtNum = (v) => v == null ? '—' : Number(v).toLocaleString('pt-BR');
const fmtMoeda = (v) => v == null ? '—' : `R$ ${Number(v).toLocaleString('pt-BR', { minimumFractionDigits: 2 })}`;
const fmtData = (v) => {
  if (!v) return '—';
  try {
    // Normaliza: aceita "2026-05-15" ou "2026-05-15 00:00:00" ou "2026-05-15T..."
    const s = String(v).split(' ')[0].split('T')[0];
    // Usa T12:00 para evitar virar dia anterior por fuso
    return new Date(s + 'T12:00:00').toLocaleDateString('pt-BR');
  } catch { return String(v); }
};
const hoje = () => new Date().toISOString().slice(0, 10);

// Selos de status (Design Mubec): o estado se distingue pela forma e pelo
// preenchimento, não só pela cor — preto sólido, contorno, verde, tom de alerta.
const SELO = {
  alerta:   { background: '#8A2C0D', color: '#FFFFFF', border: '1px solid #8A2C0D' },
  atencao:  { background: '#FFE8D9', color: '#8A2C0D', border: '1px solid #E9B9A3' },
  solido:   { background: '#000000', color: '#FFFFFF', border: '1px solid #000000' },
  contorno: { background: '#FFFFFF', color: '#000000', border: '1px solid #000000' },
  verde:    { background: '#48D597', color: '#000000', border: '1px solid #48D597' },
  ok:       { background: '#E3F7EE', color: '#1E7A52', border: '1px solid #48D597' },
  neutro:   { background: '#E3E6E6', color: '#000000', border: '1px solid #D9DCDC' },
};
function Selo({ tipo, children }) {
  return (
    <span style={{
      ...SELO[tipo], borderRadius: '0 6px 0 6px', padding: '2px 8px', whiteSpace: 'nowrap',
      fontSize: 11, fontWeight: 700, letterSpacing: '.03em', textTransform: 'uppercase',
    }}>{children}</span>
  );
}

function StatusBadge({ status }) {
  const tipo = status === 'CRÍTICO' ? 'alerta'
    : status === 'OP ATRASADA'      ? 'solido'
    : status === 'ATENÇÃO'          ? 'atencao'
    : status === 'EM PRODUÇÃO'      ? 'contorno'
    : status === 'ATENDIDO'         ? 'verde'
    : status === 'OK'               ? 'ok'
    : 'neutro';
  return <Selo tipo={tipo}>{status || '—'}</Selo>;
}

function OpStatusBadge({ status }) {
  const tipo = !status || status === 'Não iniciada' ? 'neutro'
    : status === 'Concluída' ? 'verde'
    : status.startsWith('Em') ? 'contorno'
    : 'atencao';
  return <Selo tipo={tipo}>{status || 'Não iniciada'}</Selo>;
}

// ─── Ordenação reutilizável (clique no cabeçalho p/ ordenar A-Z, data, número) ─
function useSort(dados, defaultKey = null, defaultDir = 'asc') {
  const [sortKey, setSortKey] = useState(defaultKey);
  const [sortDir, setSortDir] = useState(defaultDir);

  const ordenar = (key) => {
    if (sortKey === key) setSortDir(d => d === 'asc' ? 'desc' : 'asc');
    else { setSortKey(key); setSortDir('asc'); }
  };

  const dadosOrdenados = useMemo(() => {
    if (!sortKey) return dados;
    const arr = [...dados];
    arr.sort((a, b) => {
      const va = a[sortKey], vb = b[sortKey];
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      if (typeof va === 'number' && typeof vb === 'number') return va - vb;
      return String(va).localeCompare(String(vb), 'pt-BR', { numeric: true, sensitivity: 'base' });
    });
    if (sortDir === 'desc') arr.reverse();
    return arr;
  }, [dados, sortKey, sortDir]);

  return { dadosOrdenados, sortKey, sortDir, ordenar };
}

function SetaOrdenacao({ ativo, dir }) {
  if (!ativo) return null;
  return <span style={{ marginLeft: 4, fontSize: 10 }}>{dir === 'asc' ? '▲' : '▼'}</span>;
}

// ─── Tabela genérica ─────────────────────────────────────────────────────────
function Tabela({ colunas, dados, onRowClick, rowKey, sortable = true }) {
  const { dadosOrdenados, sortKey, sortDir, ordenar } = useSort(dados);
  if (!dados.length) return <p style={{ color: '#5C6566' }}>Nenhum registro.</p>;
  const linhas = sortable ? dadosOrdenados : dados;
  return (
    <div style={{ overflowX: 'auto' }}>
      <table>
        <thead>
          <tr>
            {colunas.map(c => (
              <th key={c.key}
                onClick={sortable ? () => ordenar(c.key) : undefined}
                style={sortable ? { cursor: 'pointer', userSelect: 'none' } : undefined}
                title={sortable ? 'Clique para ordenar' : undefined}>
                {c.label}
                {sortable && <SetaOrdenacao ativo={sortKey === c.key} dir={sortDir} />}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {linhas.map((row, i) => (
            <tr
              key={rowKey ? row[rowKey] : i}
              onClick={() => onRowClick && onRowClick(row)}
              style={{ cursor: onRowClick ? 'pointer' : 'default' }}
            >
              {colunas.map(c => (
                <td key={c.key}>{c.render ? c.render(row[c.key], row) : fmt(row[c.key])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ─── APP ─────────────────────────────────────────────────────────────────────
export default function App() {
  const [tab, setTab] = useState('dashboard');
  const [status, setStatus] = useState(null);
  const [kitsSemComposicaoTotal, setKitsSemComposicaoTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [erro, setErro] = useState('');
  const [avisoChumbadores, setAvisoChumbadores] = useState(null); // null = ainda não checou; [] = checou e não achou

  useEffect(() => {
    fetchStatus();
    fetchKitsSemComposicaoCount();
    fetchAvisoChumbadores();
  }, []);

  const fetchStatus = async () => {
    try { setStatus(await api('/api/status')); }
    catch (e) { console.error(e); }
  };

  const fetchKitsSemComposicaoCount = async () => {
    try {
      const d = await api('/api/kits_sem_composicao');
      setKitsSemComposicaoTotal(d.length || 0);
    } catch { }
  };

  // Aviso ao entrar no site: chumbadores com pedido em carteira.
  const fetchAvisoChumbadores = async () => {
    try {
      const carteira = await api('/api/carteira');
      const chumbadores = carteira.filter(r => (r.descricao || '').toUpperCase().includes('CHUMBADOR'));
      setAvisoChumbadores(chumbadores);
    } catch { setAvisoChumbadores([]); }
  };

  const navBtn = (id, label) => (
    <button
      key={id}
      className={tab === id ? 'active' : ''}
      onClick={() => setTab(id)}
    >
      {label}
    </button>
  );

  return (
    <div className="app">
      <header className="header">
        <div className="marca">
          <img src="mubec-horizontal-branco.svg" alt="MUBEC" />
          <span>PCP</span>
        </div>
        <p>{status?.timestamp ? new Date(status.timestamp).toLocaleString('pt-BR') : '...'}</p>
        {window.location.pathname.startsWith('/pcp') && <a className="voltar" href="/novo">FlowLog</a>}
      </header>

      <nav className="nav">
        {navBtn('dashboard',  'Dashboard')}
        <span className="nav-sep" />
        {navBtn('carteira',             'Carteira')}
        {navBtn('necessidade_carteira','Falta (Carteira)')}
        {navBtn('necessidade_estoque', 'Falta (Estoque)')}
        {navBtn('revenda',             'Revenda')}
        {navBtn('ordens_compra',       'Ordens de Compra')}
        <span className="nav-sep" />
        {navBtn('ops_hoje',   'OPs de Hoje')}
        {navBtn('ops',        'Ordens de Prod.')}
        {navBtn('maquinas',   'Máquinas')}
        {navBtn('folhas',     'Proc. Externos')}
        {navBtn('gf',         'GF')}
        <span className="nav-sep" />
        {navBtn('visao',      'Leitura de Folha')}
        <span className="nav-sep" />
        {navBtn('cadastro',   'Cadastro')}
        {navBtn('itens',      `Itens${kitsSemComposicaoTotal > 0 ? ` (${kitsSemComposicaoTotal})` : ''}`)}
        {navBtn('import',     'Importar')}
      </nav>

      {erro && (
        <div style={{
          background: '#FFE8D9', border: '1px solid #E9B9A3',
          color: '#8A2C0D', padding: '8px 16px', margin: '8px 0'
        }}>
          {erro} <button onClick={() => setErro('')} style={{ marginLeft: 8 }}>✕</button>
        </div>
      )}

      <main className={`content${(tab === 'carteira' || tab === 'necessidade_carteira' || tab === 'necessidade_estoque' || tab === 'revenda' || tab === 'ordens_compra') ? ' content-wide' : ''}`}>
        {tab === 'dashboard'            && <TabDashboard status={status} onRefresh={fetchStatus} />}
        {tab === 'carteira'             && <TabCarteira />}
        {tab === 'necessidade_carteira' && <TabNecessidade tipoFiltro="carteira" />}
        {tab === 'necessidade_estoque'  && <TabNecessidade tipoFiltro="estoque" />}
        {tab === 'revenda'              && <TabNecessidade tipoFiltro="carteira" endpoint="/api/necessidade-revenda" titulo="Lista de Falta (Revenda)" />}
        {tab === 'ordens_compra'        && <TabOrdensCompra />}
        {tab === 'ops_hoje'    && <TabOPsHoje />}
        {tab === 'folhas'      && <TabFolhasProcesso />}
        {tab === 'ops'         && <TabOPs />}
        {tab === 'maquinas'    && <TabMaquinas />}
        {tab === 'gf'          && <TabGF />}

        {tab === 'visao'       && <TabVisao />}
        {tab === 'cadastro'    && <TabCadastro />}
        {tab === 'itens'       && <TabItens />}
        {tab === 'import'      && <TabImportar onImported={fetchStatus} />}
      </main>

      {avisoChumbadores && avisoChumbadores.length > 0 && (
        <AvisoChumbadores itens={avisoChumbadores} onClose={() => setAvisoChumbadores([])} />
      )}
    </div>
  );
}

// ─── Aviso: chumbadores em carteira (popup ao entrar no site) ────────────────
function AvisoChumbadores({ itens, onClose }) {
  return (
    <div style={{
      position: 'fixed', inset: 0, background: 'rgba(0, 0, 0, 0.55)',
      display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1000,
    }} onClick={onClose}>
      <div style={{
        background: '#fff', borderRadius: '0 18px 0 18px', padding: 20, width: 'min(640px, 92vw)',
        maxHeight: '80vh', overflowY: 'auto',
      }} onClick={e => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
          <h2 style={{ margin: 0, fontSize: 18 }}>Chumbadores em carteira</h2>
          <button onClick={onClose} style={{
            background: 'none', border: 'none', fontSize: 18, cursor: 'pointer', color: '#4D5556',
          }}>✕</button>
        </div>
        <p style={{ margin: '4px 0 12px', fontSize: 13, color: '#4D5556' }}>
          {itens.length} pedido{itens.length > 1 ? 's' : ''} em aberto com chumbador.
        </p>
        <table style={{ width: '100%', fontSize: 13, borderCollapse: 'collapse' }}>
          <thead>
            <tr style={{ textAlign: 'left', color: '#4D5556', borderBottom: '1px solid #E3E6E6' }}>
              <th style={{ padding: '4px 6px' }}>Pedido</th>
              <th style={{ padding: '4px 6px' }}>Cliente</th>
              <th style={{ padding: '4px 6px' }}>Item</th>
              <th style={{ padding: '4px 6px', textAlign: 'right' }}>Qtd</th>
              <th style={{ padding: '4px 6px' }}>Entrega</th>
            </tr>
          </thead>
          <tbody>
            {itens.map((r, i) => (
              <tr key={i} style={{ borderBottom: '1px solid #F4F5F5' }}>
                <td style={{ padding: '4px 6px', fontFamily: 'monospace' }}>{r.pedido}</td>
                <td style={{ padding: '4px 6px', maxWidth: 180, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{r.cliente}</td>
                <td style={{ padding: '4px 6px' }}>{r.descricao}</td>
                <td style={{ padding: '4px 6px', textAlign: 'right' }}>{fmtNum(r.quantidade)}</td>
                <td style={{ padding: '4px 6px' }}>{fmtData(r.data_entrega)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div style={{ textAlign: 'right', marginTop: 14 }}>
          <button onClick={onClose} style={{
            background: '#000000', color: '#fff', border: 'none', borderRadius: 6,
            padding: '6px 16px', cursor: 'pointer', fontSize: 13,
          }}>Fechar</button>
        </div>
      </div>
    </div>
  );
}

// ─── Dashboard ───────────────────────────────────────────────────────────────
function TabDashboard({ status, onRefresh }) {
  const tabelas = status?.tabelas || {};
  const cards = [
    { label: 'Itens cadastrados',  key: 'itens',           icon: '' },
    { label: 'Pedidos (carteira)', key: 'carteira',         icon: '' },
    { label: 'Em estoque',         key: 'estoque',          icon: '' },
    { label: 'Ordens de produção', key: 'ordens_producao',  icon: ''  },
    { label: 'Compras em aberto',  key: 'compras',          icon: '' },
    { label: 'Cadastro pendente',  key: 'cadastro_pendente',icon: '' },
  ];
  return (
    <section>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <h2>Dashboard</h2>
        <button onClick={onRefresh}>Atualizar</button>
      </div>
      <div style={{
        display: 'grid', gridTemplateColumns: 'repeat(auto-fill,minmax(180px,1fr))',
        gap: 12, marginTop: 16
      }}>
        {cards.map(c => (
          <div key={c.key} style={{
            background: '#F4F5F5', border: '1px solid #E3E6E6',
            borderRadius: 8, padding: 16, textAlign: 'center'
          }}>
            <div style={{ fontSize: 28, fontWeight: 700, color: '#000000' }}>
              {fmtNum(tabelas[c.key] ?? 0)}
            </div>
            <div style={{ fontSize: 12, color: '#4D5556', marginTop: 4 }}>{c.label}</div>
          </div>
        ))}
      </div>
    </section>
  );
}

// ─── Carteira ────────────────────────────────────────────────────────────────
function TabCarteira() {
  const [linhas, setLinhas] = useState([]);
  const [loading, setLoading] = useState(false);
  const [filtro, setFiltro] = useState('');
  const [filtroSituacao, setFiltroSituacao] = useState('');
  const [expandidos, setExpandidos] = useState(new Set());

  useEffect(() => { carregar(); }, []);

  const carregar = async () => {
    setLoading(true);
    try { setLinhas(await api('/api/carteira')); }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  // Agrupa por pedido
  const pedidos = useMemo(() => {
    const map = {};
    linhas.forEach(r => {
      if (!map[r.pedido]) map[r.pedido] = {
        pedido: r.pedido, cliente: r.cliente,
        situacao: r.situacao, itens: [],
        data_min: r.data_entrega,
        qtd_total: 0,
      };
      const p = map[r.pedido];
      p.itens.push(r);
      p.qtd_total += (r.quantidade || 0);
      if (r.data_entrega && (!p.data_min || r.data_entrega < p.data_min))
        p.data_min = r.data_entrega;
    });
    return Object.values(map).sort((a, b) => (a.data_min || '').localeCompare(b.data_min || ''));
  }, [linhas]);

  const hoje_str = hoje();

  const situacoesDisponiveis = [...new Set(pedidos.map(p => p.situacao).filter(Boolean))].sort();

  const filtradoBusca = pedidos.filter(p =>
    (!filtro ||
      String(p.pedido).includes(filtro) ||
      (p.cliente || '').toLowerCase().includes(filtro.toLowerCase()) ||
      (p.situacao || '').toLowerCase().includes(filtro.toLowerCase())
    )
    && (!filtroSituacao || p.situacao === filtroSituacao)
  );

  const { dadosOrdenados: filtrado, sortKey, sortDir, ordenar } = useSort(filtradoBusca, 'data_min');

  const atrasados = pedidos.filter(p =>
    p.data_min && p.data_min < hoje_str &&
    !['Faturado', 'Entregue', 'Encerrado'].includes(p.situacao)
  ).length;

  const toggleExp = (pedido) => setExpandidos(prev => {
    const next = new Set(prev);
    next.has(pedido) ? next.delete(pedido) : next.add(pedido);
    return next;
  });

  const COR_SIT = {
    'Aberto': '#E3F7EE', 'Em aberto': '#E3F7EE', 'Aprovado': '#EEF0F0',
    'Liberado': '#EEF0F0', 'Faturado': '#E3E6E6', 'Encerrado': '#E3E6E6',
  };

  return (
    <section>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 12, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0 }}>Carteira ({filtrado.length} pedidos)</h2>
        {atrasados > 0 && (
          <span style={{ background: '#FFE8D9', border: '1px solid #E9B9A3',
            color: '#8A2C0D', borderRadius: 4, padding: '2px 8px', fontSize: 12 }}>
            ⚠ {atrasados} atrasados
          </span>
        )}
        <input placeholder="Filtrar por pedido, cliente ou situação..."
          value={filtro} onChange={e => setFiltro(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC', flex: '1 1 200px' }} />
        <select value={filtroSituacao} onChange={e => setFiltroSituacao(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC' }}>
          <option value="">Todas as situações</option>
          {situacoesDisponiveis.map(s => <option key={s} value={s}>{s}</option>)}
        </select>
        <button onClick={carregar}>Atualizar</button>
      </div>
      {loading ? <p>Carregando...</p> : (
        <div style={{ overflowX: 'auto' }}>
          <table>
            <thead>
              <tr>
                <th style={{ width: 32 }}></th>
                {[
                  { key: 'pedido', label: 'Pedido' },
                  { key: 'cliente', label: 'Cliente' },
                  { key: 'qtd_total', label: 'Qtd total', align: 'right' },
                  { key: null, label: 'Itens' },
                  { key: 'data_min', label: 'Entrega' },
                  { key: 'situacao', label: 'Situação' },
                ].map(c => c.key ? (
                  <th key={c.key} onClick={() => ordenar(c.key)}
                    style={{ cursor: 'pointer', userSelect: 'none', textAlign: c.align }}
                    title="Clique para ordenar">
                    {c.label}<SetaOrdenacao ativo={sortKey === c.key} dir={sortDir} />
                  </th>
                ) : <th key="itens">{c.label}</th>)}
              </tr>
            </thead>
            <tbody>
              {filtrado.map(p => {
                const exp = expandidos.has(p.pedido);
                const atrasado = p.data_min && p.data_min < hoje_str &&
                  !['Faturado', 'Entregue', 'Encerrado'].includes(p.situacao);
                const corSit = COR_SIT[p.situacao] || '#F4F5F5';
                return (<>
                  <tr key={p.pedido}
                    onClick={() => toggleExp(p.pedido)}
                    style={{ cursor: 'pointer', fontWeight: 500 }}>
                    <td>
                      <button onClick={e => { e.stopPropagation(); toggleExp(p.pedido); }}
                        style={{ background: 'none', border: '1px solid #D9DCDC',
                          borderRadius: 3, padding: '1px 5px', cursor: 'pointer', fontSize: 11 }}>
                        {exp ? '▾' : '▸'}
                      </button>
                    </td>
                    <td style={{ fontFamily: 'monospace' }}>{p.pedido}</td>
                    <td>{p.cliente}</td>
                    <td style={{ textAlign: 'right' }}>{fmtNum(p.qtd_total)}</td>
                    <td style={{ color: '#4D5556', fontSize: 12 }}>{p.itens.length} item{p.itens.length !== 1 ? 'ns' : ''}</td>
                    <td>
                      <span style={{ color: atrasado ? '#8A2C0D' : '#4D5556', fontWeight: atrasado ? 700 : undefined }}>
                        {fmtData(p.data_min)}{atrasado ? ' ⚠' : ''}
                      </span>
                    </td>
                    <td>
                      <span style={{ background: corSit, borderRadius: 4,
                        padding: '2px 8px', fontSize: 12 }}>{p.situacao}</span>
                    </td>
                  </tr>
                  {exp && p.itens.map((it, i) => (
                    <tr key={`${p.pedido}-${i}`} style={{ background: '#F4F5F5', fontSize: 12 }}>
                      <td></td>
                      <td style={{ paddingLeft: 24, color: '#5C6566', fontFamily: 'monospace' }}>
                        {it.item_codigo}
                      </td>
                      <td colSpan={2} style={{ color: '#000000' }}>{it.descricao}</td>
                      <td style={{ textAlign: 'right', fontWeight: 600 }}>{fmtNum(it.quantidade)}</td>
                      <td style={{ color: it.data_entrega && it.data_entrega < hoje_str ? '#8A2C0D' : '#4D5556' }}>
                        {fmtData(it.data_entrega)}
                      </td>
                      <td></td>
                    </tr>
                  ))}
                </>);
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// Início "na hora": a produção fica pronta até 1 dia (corrido) antes da entrega e
// começa o mais tarde possível. Mesma regra de pcp/scheduling.py (_inicio_na_hora).
// Ex.: entrega 20/12 e prazo de 2 dias → pronto até 19/12 → começa 17/12.
function inicioSugerido(entregaStr, lead) {
  if (!entregaStr) return '';
  if (!lead) return entregaStr;
  const d = new Date(entregaStr + 'T12:00:00');
  d.setDate(d.getDate() - 1);
  let restante = Math.max(1, Math.round(lead));
  while (restante > 0) {
    d.setDate(d.getDate() - 1);
    const dow = d.getDay();
    if (dow !== 0 && dow !== 6) restante--;
  }
  return d.toISOString().slice(0, 10);
}

// Dia em que o item fica pronto: o dia seguinte ao último dia útil de trabalho.
// Começando 17/12 (qui) com prazo de 2 dias, trabalha 17 e 18 e fica pronto em 19/12.
function terminoTrabalho(inicioStr, lead) {
  if (!inicioStr || !lead) return null;
  const d = new Date(inicioStr + 'T12:00:00');
  while (d.getDay() === 0 || d.getDay() === 6) d.setDate(d.getDate() + 1);
  let restante = Math.max(1, Math.round(lead)) - 1;
  while (restante > 0) {
    d.setDate(d.getDate() + 1);
    const dow = d.getDay();
    if (dow !== 0 && dow !== 6) restante--;
  }
  d.setDate(d.getDate() + 1);
  return d.toISOString().slice(0, 10);
}

// ─── Simulador de viabilidade ────────────────────────────────────────────────
// Adiciona dias úteis a uma data (sem depender do backend)
function addDiasUteis(dataStr, dias) {
  if (!dataStr || !dias) return null;
  let d = new Date(dataStr + 'T12:00:00');
  let restante = Math.round(dias);
  while (restante > 0) {
    d.setDate(d.getDate() + 1);
    const dow = d.getDay();
    if (dow !== 0 && dow !== 6) restante--;
  }
  return d.toISOString().slice(0, 10);
}

function CelulaDataInicio({ row }) {
  const dataInicio = row.data_inicio_sugerida || '';

  const dataFimEstimada = dataInicio
    ? terminoTrabalho(dataInicio, (row.lead_time_dias || 0))
    : null;

  const prazoMaxTermino = row.data_entrega || null;
  // "Suprida" só conta se o item fica pronto pelo menos 1 dia antes da entrega
  // (por isso < estrito, não <=: terminar no mesmo dia da entrega não é margem).
  const atende = dataFimEstimada && prazoMaxTermino
    ? dataFimEstimada < prazoMaxTermino
    : null;

  return (
    <td style={{ minWidth: 180 }}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
        <span style={{ fontSize: 12, color: '#000000' }}>{dataInicio ? fmtData(dataInicio) : '—'}</span>
        {dataFimEstimada && (
          <span style={{
            fontSize: 11,
            color: atende === false ? '#8A2C0D' : atende === true ? '#1E7A52' : '#4D5556',
            fontWeight: atende === false ? 600 : undefined,
          }}>
            {atende === true
              ? `✓ Termina ${fmtData(dataFimEstimada)}`
              : atende === false
              ? `✗ Termina ${fmtData(dataFimEstimada)} — entrega ${fmtData(row.data_entrega)}`
              : `Término: ${fmtData(dataFimEstimada)}`
            }
          </span>
        )}
        {!row.lead_time_dias && (
          <span style={{ fontSize: 11, color: '#5C6566' }}>sem lead time</span>
        )}
      </div>
    </td>
  );
}

// ─── Ordens de Compra (Revenda) ──────────────────────────────────────────────
function TabOrdensCompra() {
  const [dados, setDados] = useState([]);
  const [loading, setLoading] = useState(false);
  const [selecionados, setSelecionados] = useState(new Set());
  const [filtroStatus, setFiltroStatus] = useState('pendente');
  const [filtroBusca, setFiltroBusca] = useState('');
  const [exportando, setExportando] = useState(false);

  const { dadosOrdenados, sortKey, sortDir, ordenar } = useSort(
    dados.filter(d =>
      (!filtroStatus || d.status === filtroStatus) &&
      (!filtroBusca ||
        String(d.pedido || '').includes(filtroBusca) ||
        String(d.item_codigo || '').includes(filtroBusca) ||
        (d.descricao || '').toLowerCase().includes(filtroBusca.toLowerCase()) ||
        (d.cliente_nome || '').toLowerCase().includes(filtroBusca.toLowerCase()))
    )
  );

  useEffect(() => { carregar(); }, []);

  const carregar = async () => {
    setLoading(true);
    setSelecionados(new Set());
    try { setDados(await api('/api/ordens-compra')); }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  const toggle = id => setSelecionados(prev => {
    const n = new Set(prev); n.has(id) ? n.delete(id) : n.add(id); return n;
  });
  const toggleTodos = () =>
    setSelecionados(selecionados.size === dadosOrdenados.length
      ? new Set()
      : new Set(dadosOrdenados.map(d => d.oc_id)));

  const exportar = async () => {
    const ids = selecionados.size > 0 ? [...selecionados] : dadosOrdenados.map(d => d.oc_id);
    if (ids.length === 0) return alert('Nenhuma OC para exportar.');
    if (!confirm(`Exportar ${ids.length} Ordem(ns) de Compra para Excel?`)) return;
    setExportando(true);
    try {
      const resp = await fetch('/api/ordens-compra/exportar', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ oc_ids: ids }),
      });
      if (!resp.ok) throw new Error(await resp.text());
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = `ordens_compra_${hoje()}.xlsx`; a.click();
      URL.revokeObjectURL(url);
      await carregar();
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setExportando(false); }
  };

  const cancelar = async (oc_id) => {
    if (!confirm('Cancelar esta Ordem de Compra? O pedido voltará a aparecer na Lista de Falta.')) return;
    try {
      await api(`/api/ordens-compra/${oc_id}`, { method: 'DELETE' });
      await carregar();
    } catch (e) { alert('Erro: ' + e.message); }
  };

  const statusBadge = s => {
    if (s === 'pendente')  return <span style={{ background: '#FFE8D9', color: '#8A2C0D', borderRadius: 4, padding: '1px 6px', fontSize: 11 }}>Pendente</span>;
    if (s === 'exportado') return <span style={{ background: '#E3F7EE', color: '#1E7A52', borderRadius: 4, padding: '1px 6px', fontSize: 11 }}>Exportado</span>;
    if (s === 'cancelado') return <span style={{ background: '#FFE8D9', color: '#8A2C0D', borderRadius: 4, padding: '1px 6px', fontSize: 11 }}>Cancelado</span>;
    return s;
  };

  const colunas = [
    { key: 'pedido',       label: 'Pedido' },
    { key: 'item_codigo',  label: 'Código' },
    { key: 'descricao',    label: 'Descrição' },
    { key: 'cliente_nome', label: 'Cliente' },
    { key: 'quantidade',   label: 'Qtd', render: fmtNum },
    { key: 'data_entrega', label: 'Entrega', render: fmtData },
    { key: 'data_criacao', label: 'Criação', render: fmtData },
    { key: 'status',       label: 'Status', render: statusBadge },
  ];

  const nSel = selecionados.size;

  return (
    <section>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 12, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0 }}>Ordens de Compra ({dadosOrdenados.length})</h2>
        <input
          placeholder="Buscar pedido, código, descrição..."
          value={filtroBusca}
          onChange={e => setFiltroBusca(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC', width: 240 }}
        />
        <select value={filtroStatus} onChange={e => setFiltroStatus(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC' }}>
          <option value="">Todos os status</option>
          <option value="pendente">Pendente</option>
          <option value="exportado">Exportado</option>
          <option value="cancelado">Cancelado</option>
        </select>
        <button onClick={carregar}>Atualizar</button>
        <button onClick={exportar} disabled={exportando}
          style={{ background: '#000000', color: '#fff', border: 'none', borderRadius: 4,
            padding: '6px 14px', cursor: 'pointer', fontWeight: 600 }}>
          {exportando ? 'Exportando...' : `Exportar Excel${nSel > 0 ? ` (${nSel})` : ''}`}
        </button>
      </div>

      {loading ? <p>Carregando...</p> : (
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
          <thead>
            <tr>
              <th style={{ padding: '6px 8px', background: '#000000', color: '#fff', width: 32 }}>
                <input type="checkbox"
                  checked={dadosOrdenados.length > 0 && selecionados.size === dadosOrdenados.length}
                  onChange={toggleTodos} />
              </th>
              {colunas.map(c => (
                <th key={c.key} onClick={() => ordenar(c.key)}
                  style={{ padding: '6px 8px', background: '#000000', color: '#fff',
                    textAlign: c.key === 'quantidade' ? 'right' : 'left', cursor: 'pointer', userSelect: 'none' }}>
                  {c.label}{sortKey === c.key ? (sortDir === 'asc' ? ' ▲' : ' ▼') : ''}
                </th>
              ))}
              <th style={{ padding: '6px 8px', background: '#000000', color: '#fff', width: 40 }}></th>
            </tr>
          </thead>
          <tbody>
            {dadosOrdenados.length === 0
              ? <tr><td colSpan={colunas.length + 2} style={{ textAlign: 'center', padding: 20, color: '#5C6566' }}>Nenhuma ordem de compra encontrada.</td></tr>
              : dadosOrdenados.map((d, i) => {
                  const sel = selecionados.has(d.oc_id);
                  return (
                    <tr key={d.oc_id}
                      onClick={() => d.status !== 'cancelado' && toggle(d.oc_id)}
                      style={{ background: sel ? '#EEF0F0' : i % 2 === 0 ? '#F4F5F5' : '#fff',
                        cursor: d.status === 'cancelado' ? 'default' : 'pointer' }}>
                      <td style={{ padding: '4px 8px' }} onClick={e => e.stopPropagation()}>
                        {d.status !== 'cancelado' &&
                          <input type="checkbox" checked={sel} onChange={() => toggle(d.oc_id)} />}
                      </td>
                      {colunas.map(c => (
                        <td key={c.key}
                          style={{ padding: '4px 8px', textAlign: c.key === 'quantidade' ? 'right' : 'left',
                            fontFamily: c.key === 'pedido' || c.key === 'item_codigo' ? 'monospace' : undefined }}>
                          {c.render ? c.render(d[c.key]) : (d[c.key] ?? '—')}
                        </td>
                      ))}
                      <td style={{ padding: '4px 8px', textAlign: 'center' }}>
                        {d.status !== 'cancelado' && (
                          <button onClick={e => { e.stopPropagation(); cancelar(d.oc_id); }}
                            title="Cancelar OC"
                            style={{ background: 'none', border: 'none', cursor: 'pointer', color: '#8A2C0D', fontSize: 15 }}>✕</button>
                        )}
                      </td>
                    </tr>
                  );
                })
            }
          </tbody>
        </table>
      )}
    </section>
  );
}

// ─── Junção de família (GE/NAT/GF/BICRO da mesma peça) na Falta de Estoque ───
const SIGLA_ACAB = { Natural: 'NAT', Zincagem: 'GE', 'Galvanização Fogo': 'GF', Bicro: 'BICRO' };
const ORDEM_STATUS_GERAL = ['OP ATRASADA', 'CRÍTICO', 'ATENÇÃO', 'EM PRODUÇÃO', 'OK'];

// Junta as linhas de estoque da mesma família numa só, sob o item primitivo
// (NAT): demanda, estoque, em compra, em OP e falta são somados. Linhas fora de
// família ficam como estão. `familia_membros` guarda o detalhe de cada acabamento.
function mesclarFamiliasEstoque(rows) {
  const porGrupo = new Map();
  const saida = [];
  rows.forEach(r => {
    if (!r.grupo_merge) { saida.push(r); return; }
    if (!porGrupo.has(r.grupo_merge)) {
      porGrupo.set(r.grupo_merge, []);
      saida.push({ __grupo: r.grupo_merge });
    }
    porGrupo.get(r.grupo_merge).push(r);
  });

  const soma = (ms, k) => ms.reduce((t, m) => t + (m[k] || 0), 0);
  return saida.map(x => {
    if (!x.__grupo) return x;
    const ms = porGrupo.get(x.__grupo);
    const primCod = ms[0].primitivo_merge;
    const prim = ms.find(m => m.item_codigo === primCod) || ms[0];
    return {
      ...prim,
      id: `${primCod}-estoque`,
      item_codigo: primCod,
      descricao: x.__grupo.replace('{ACAB}', 'NAT'),
      acabamento: 'Natural',
      demanda: soma(ms, 'demanda'),
      estoque: soma(ms, 'estoque'),
      estoque_fisico: soma(ms, 'estoque_fisico'),
      em_compra: soma(ms, 'em_compra'),
      em_op: soma(ms, 'em_op'),
      falta: soma(ms, 'falta'),
      status: ms.map(m => m.status).sort((a, b) => ORDEM_STATUS_GERAL.indexOf(a) - ORDEM_STATUS_GERAL.indexOf(b))[0],
      ops_atrasadas: ms.flatMap(m => m.ops_atrasadas || []),
      lead_time_dias: Math.max(...ms.map(m => m.lead_time_dias || 0)),
      // mostra de onde vem a falta sempre que algum membro não é o próprio NAT
      familia_membros: ms.some(m => m.item_codigo !== primCod) ? ms.map(m => ({
        item_codigo: m.item_codigo, sigla: SIGLA_ACAB[m.acabamento] || m.acabamento, falta: m.falta,
      })) : null,
    };
  });
}

// ─── Lista de Falta (Necessidade Líquida) ────────────────────────────────────
function TabNecessidade({ tipoFiltro = null, endpoint = '/api/necessidade-liquida', titulo = null }) {
  const modoRevenda = endpoint === '/api/necessidade-revenda';
  const [dados, setDados] = useState([]);
  const [loading, setLoading] = useState(false);
  const [gerandoOPs, setGerandoOPs] = useState(false);
  const [filtro, setFiltro] = useState('todos');
  const [filtroBusca, setFiltroBusca] = useState('');
  const [filtroAcabamento, setFiltroAcabamento] = useState('');
  const [selecionados, setSelecionados] = useState(new Set());
  const [expandidos, setExpandidos] = useState(new Set());
  // linhas-pai (1 por item) abertas — ao expandir aparece a demanda de
  // estoque e a de carteira (que por sua vez expande nos pedidos)
  const [itensAbertos, setItensAbertos] = useState(new Set());
  // fragmentar estoque: { [id]: [{quantidade, data}] }
  const [fragmentar, setFragmentar] = useState({});
  // pedidosSel: { [rowId]: Set<index> }
  const [pedidosSel, setPedidosSel] = useState({});
  // datas de entrega por pedido: { [rowId]: { [idx]: 'YYYY-MM-DD' } }
  const [pedidosDatas, setPedidosDatas] = useState({});
  // datas de início por pedido: { [rowId]: { [idx]: 'YYYY-MM-DD' } }
  const [pedidosInicio, setPedidosInicio] = useState({});
  // data de início da OP editada pelo usuário: { [rowId]: 'YYYY-MM-DD' }
  const [datasInicio, setDatasInicio] = useState({});

  useEffect(() => { carregar(); }, []);

  // Pré-filtra por tipo de demanda (carteira ou estoque) conforme a aba
  const dadosTipoBruto = tipoFiltro ? dados.filter(r => r.tipo === tipoFiltro) : dados;
  // Na Falta de Estoque, GE/NAT/GF/BICRO da mesma peça aparecem como 1 linha só (sob o NAT)
  const dadosTipo = tipoFiltro === 'estoque' ? mesclarFamiliasEstoque(dadosTipoBruto) : dadosTipoBruto;

  const carregar = async () => {
    setLoading(true);
    setSelecionados(new Set());
    setExpandidos(new Set());
    setFragmentar({});
    setPedidosSel({});
    setPedidosDatas({});
    setPedidosInicio({});
    setDatasInicio({});
    try { setDados(await api(endpoint)); }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  const acabamentosDisponiveis = [...new Set(dadosTipo.map(r => r.acabamento).filter(Boolean))].sort();

  const filtradoBusca = dadosTipo.filter(r =>
    (filtro === 'todos'       ? (r.falta > 0 || r.status === 'EM PRODUÇÃO' || r.status === 'OP ATRASADA' || r.status === 'ATENDIDO')
    : filtro === 'critico'   ? (r.status === 'CRÍTICO' || r.status === 'OP ATRASADA')
    : filtro === 'atencao'   ? r.status === 'ATENÇÃO'
    : filtro === 'producao'  ? (r.status === 'EM PRODUÇÃO' || r.status === 'OP ATRASADA')
    : filtro === 'atendido'  ? r.status === 'ATENDIDO'
    : (r.falta > 0 || r.status === 'ATENDIDO'))
    && (!filtroBusca ||
      String(r.item_codigo).includes(filtroBusca) ||
      (r.descricao || '').toLowerCase().includes(filtroBusca.toLowerCase())
    )
    && (!filtroAcabamento || r.acabamento === filtroAcabamento)
  );

  const { dadosOrdenados: filtrado, sortKey, sortDir, ordenar } = useSort(filtradoBusca);

  // Agrupa as linhas (hoje 1 por tipo: carteira/estoque) por item — o item
  // aparece 1 vez só na tabela; expandir mostra a demanda de estoque e a de
  // carteira (que por sua vez expande nos pedidos individuais, como já era).
  const ORDEM_STATUS = ['OP ATRASADA', 'CRÍTICO', 'ATENÇÃO', 'EM PRODUÇÃO', 'OK'];
  const gruposPorItem = useMemo(() => {
    // Map (não objeto plano!) pra preservar a ordem de chegada — chaves
    // numéricas em objeto JS sempre iteram em ordem crescente de valor,
    // ignorando a ordem de inserção, o que quebrava a ordenação por
    // qualquer outra coluna (ex: Descrição) vinda do useSort acima.
    const porItem = new Map();
    filtrado.forEach(r => {
      if (!porItem.has(r.item_codigo)) {
        porItem.set(r.item_codigo, {
          item_codigo: r.item_codigo, descricao: r.descricao, acabamento: r.acabamento,
          demanda: 0, falta: 0, estoque: null, em_compra: r.em_compra, em_op: r.em_op,
          status: 'OK', linhas: [],
        });
      }
      const g = porItem.get(r.item_codigo);
      g.linhas.push(r);
      g.demanda += r.demanda || 0;
      g.falta += r.falta || 0;
      if (r.tipo === 'carteira') g.estoque = r.estoque;
      if (g.estoque == null) g.estoque = r.estoque;
      if (ORDEM_STATUS.indexOf(r.status) < ORDEM_STATUS.indexOf(g.status)) g.status = r.status;
    });
    return Array.from(porItem.values());
  }, [filtrado]);

  const toggleItem = (itemCodigo) => setItensAbertos(prev => {
    const next = new Set(prev); next.has(itemCodigo) ? next.delete(itemCodigo) : next.add(itemCodigo); return next;
  });

  const toggle = (id) => setSelecionados(prev => {
    const next = new Set(prev);
    next.has(id) ? next.delete(id) : next.add(id);
    const row = dados.find(r => r.id === id);
    if (row?.tipo === 'estoque' && next.has(id)) {
      setFragmentar(f => f[id] ? f : { ...f, [id]: [{ quantidade: row.falta, data: hoje() }] });
    }
    return next;
  });

  const toggleExpand = (id, e) => {
    e.stopPropagation();
    setExpandidos(prev => {
      const next = new Set(prev); next.has(id) ? next.delete(id) : next.add(id); return next;
    });
  };

  const togglePedido = (rowId, idx) => {
    setPedidosSel(prev => {
      const next = { ...prev };
      const set = new Set(next[rowId] || []);
      set.has(idx) ? set.delete(idx) : set.add(idx);
      next[rowId] = set;
      return next;
    });
  };

  // Clique na linha CART (sem expandir pedidos):
  // seleciona todos os pedidos não cobertos de uma vez, igual a marcá-los um a um.
  const toggleCarteiraToda = (row) => {
    const pedidosAbertos = (row.pedidos || []).map((p, i) => ({ p, i })).filter(({ p }) => !p.coberto);
    // Se não há pedidos individuais (revenda sem pedido vinculado), usa seleção simples
    if (pedidosAbertos.length === 0) {
      setSelecionados(prev => {
        const n = new Set(prev);
        n.has(row.id) ? n.delete(row.id) : n.add(row.id);
        return n;
      });
      return;
    }
    const pedSel = pedidosSel[row.id] || new Set();
    const todosSelec = pedidosAbertos.every(({ i }) => pedSel.has(i));
    if (todosSelec) {
      // Deseleciona todos
      setPedidosSel(prev => ({ ...prev, [row.id]: new Set() }));
    } else {
      // Seleciona todos os não cobertos + expande para mostrar visualmente
      setPedidosSel(prev => ({ ...prev, [row.id]: new Set(pedidosAbertos.map(({ i }) => i)) }));
      setExpandidos(prev => { const n = new Set(prev); n.add(row.id); return n; });
    }
  };

  const setPedidoData = (rowId, idx, data) => {
    setPedidosDatas(prev => ({
      ...prev,
      [rowId]: { ...(prev[rowId] || {}), [idx]: data },
    }));
  };

  const setPedidoInicio = (rowId, idx, data) => {
    setPedidosInicio(prev => ({
      ...prev,
      [rowId]: { ...(prev[rowId] || {}), [idx]: data },
    }));
  };

  // Fragmentação estoque: array de {quantidade, data}
  // Sugere hoje como data inicial; o usuário altera se precisar.
  const fragLinhas = (id, falta) => fragmentar[id] || [{ quantidade: falta, data: hoje() }];

  const addFragLinha = (id, e) => {
    e.stopPropagation();
    setFragmentar(f => ({ ...f, [id]: [...fragLinhas(id, 0), { quantidade: 0, data: hoje() }] }));
  };
  const removeFragLinha = (id, idx, e) => {
    e.stopPropagation();
    setFragmentar(f => {
      const arr = [...fragLinhas(id, 0)];
      if (arr.length <= 1) return f;
      arr.splice(idx, 1);
      return { ...f, [id]: arr };
    });
  };
  const setFragLinha = (id, idx, field, value, e) => {
    if (e) e.stopPropagation();
    setFragmentar(f => {
      const arr = [...fragLinhas(id, 0)];
      arr[idx] = { ...arr[idx], [field]: field === 'quantidade' ? Math.max(0, Math.round(+value || 0)) : value };
      return { ...f, [id]: arr };
    });
  };

  const gerarOPs = async () => {
    // Conta OPs de carteira com pedidos selecionados (não precisam ter row pai selecionado)
    const opsCarteiraPedidos = [];
    for (const row of filtrado.filter(r => r.tipo === 'carteira')) {
      const pedSel = pedidosSel[row.id];
      if (!pedSel || pedSel.size === 0) continue;

      const selecionadosPed = [];
      (row.pedidos || []).forEach((p, i) => {
        if (pedSel.has(i)) {
          selecionadosPed.push({
            pedido:       p.pedido,
            quantidade:   p.quantidade,
            data_entrega: pedidosDatas[row.id]?.[i] || p.data_entrega,
            data_inicio:  pedidosInicio[row.id]?.[i]
              || inicioSugerido(pedidosDatas[row.id]?.[i] || p.data_entrega, row.lead_time_dias)
              || row.data_inicio_sugerida || null,
          });
        }
      });

      // Item não sob_demanda (produzido pra estoque): junta todos os pedidos
      // selecionados em 1 OP só, vinculando todos eles (op_pedidos) — não faz
      // sentido abrir 1 OP por pedido pra um item cuja produção é compartilhada.
      const combinar = !row.is_revenda && row.politica && row.politica !== 'sob_demanda';
      if (combinar) {
        const quantidade = selecionadosPed.reduce((s, x) => s + (x.quantidade || 0), 0);
        const dataEntrega = selecionadosPed.reduce((min, x) =>
          x.data_entrega && (!min || x.data_entrega < min) ? x.data_entrega : min, null);
        opsCarteiraPedidos.push({
          item_codigo: row.item_codigo,
          quantidade,
          data_entrega: dataEntrega,
          data_inicio: selecionadosPed.reduce((min, x) =>
            x.data_inicio && (!min || x.data_inicio < min) ? x.data_inicio : min, null) || row.data_inicio_sugerida || null,
          pedidos: selecionadosPed.map(x => x.pedido),   // vincula a OP a todos os pedidos
        });
      } else {
        for (const x of selecionadosPed) {
          opsCarteiraPedidos.push({
            item_codigo: row.item_codigo,
            quantidade: x.quantidade,
            data_entrega: x.data_entrega,
            data_inicio: x.data_inicio,
            pedido: x.pedido,   // vincula a OP ao pedido específico
          });
        }
      }
    }

    const linhasSel = filtrado.filter(r => selecionados.has(r.id));
    const ops = [...opsCarteiraPedidos];

    for (const row of linhasSel) {
      if (row.falta <= 0) continue;
      if (row.tipo === 'carteira') {
        const pedSel = pedidosSel[row.id];
        if (!pedSel || pedSel.size === 0) {
          // Fallback (item sem pedidos vinculados): 1 OP com total da falta
          ops.push({ item_codigo: row.item_codigo, quantidade: row.falta, data_entrega: row.data_entrega,
            data_inicio: datasInicio[row.id] || row.data_inicio_sugerida || null });
        }
        // Se tem pedidos selecionados, já foram adicionados em opsCarteiraPedidos acima
      } else {
        // Estoque: array de {quantidade, data}
        const arr = fragLinhas(row.id, row.falta);
        for (const linha of arr) {
          if ((linha.quantidade || 0) > 0)
            ops.push({ item_codigo: row.item_codigo, quantidade: linha.quantidade, data_entrega: linha.data || null });
        }
      }
    }

    // Deduplica (inclui pedido na chave para não remover OPs de pedidos diferentes com mesma qtd/data)
    const uniq = ops.filter((op, i, arr) =>
      arr.findIndex(o => o.item_codigo === op.item_codigo && o.quantidade === op.quantidade
        && o.data_entrega === op.data_entrega && o.data_inicio === op.data_inicio
        && o.pedido === op.pedido) === i
    );

    // Separa revenda de produção — usa linha de carteira como referência (tem pedidos e is_revenda)
    const carteiraRowMap = Object.fromEntries(
      filtrado.filter(r => r.tipo === 'carteira').map(r => [r.item_codigo, r])
    );
    const rowMap = Object.fromEntries(filtrado.map(r => [r.item_codigo, r]));
    const opsProducao = uniq.filter(op => !rowMap[op.item_codigo]?.is_revenda);
    const opsRevenda  = uniq.filter(op => rowMap[op.item_codigo]?.is_revenda);

    if (opsRevenda.length > 0) {
      // Monta payload para Ordens de Compra.
      // ops já foi montado com 1 entrada por pedido (seja via seleção individual
      // ou via "carteira inteira"), então agora basta repassar o op.pedido.
      const itensOC = opsRevenda.map(op => {
        const row = carteiraRowMap[op.item_codigo] || rowMap[op.item_codigo];
        // Achar dados do pedido (cliente, data_entrega real) na lista de pedidos do item
        const pedidoInfo = (row?.pedidos || []).find(p => p.pedido === op.pedido);
        return {
          pedido:       op.pedido ?? null,
          item_codigo:  op.item_codigo,
          descricao:    row?.descricao || '',
          cliente_nome: pedidoInfo?.cliente || '',
          quantidade:   op.quantidade,
          data_entrega: op.data_entrega || pedidoInfo?.data_entrega || null,
        };
      });
      try {
        const r = await api('/api/ordens-compra/criar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ itens: itensOC }),
        });
        alert(`${r.criadas} Ordem(ns) de Compra criada(s)! Acesse a aba Ordens de Compra para exportar o Excel.`);
      } catch (e) { alert('Erro ao criar Ordens de Compra: ' + e.message); }
    }

    if (opsProducao.length === 0) {
      if (opsRevenda.length === 0) alert('Nada selecionado para gerar OPs.');
      return;
    }

    if (!confirm(`Criar ${opsProducao.length} OP${opsProducao.length > 1 ? 's' : ''}${opsRevenda.length > 0 ? ` + exportar ${opsRevenda.length} revenda(s)` : ''}?`)) return;
    setGerandoOPs(true);
    try {
      const r = await api('/api/ops/gerar-lista', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ops: opsProducao }),
      });
      const msg = r.ops_criadas + ' OPs criadas!' + (opsRevenda.length > 0 ? ` + ${opsRevenda.length} revenda(s) exportadas.` : '');
      alert('' + msg);
      setSelecionados(new Set());
      setFragmentar({});
      setPedidosSel({});
      setPedidosDatas({});
      setPedidosInicio({});
      setDatasInicio({});
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setGerandoOPs(false); }
  };

  // Conta seleções efetivas (linhas + pedidos individuais)
  const nPedidosSel = Object.values(pedidosSel).reduce((acc, s) => acc + s.size, 0);
  const nSel = selecionados.size + nPedidosSel;

  return (
    <section>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 12, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0 }}>
          {titulo ? titulo
          : tipoFiltro === 'carteira' ? 'Lista de Falta (Carteira)'
          : tipoFiltro === 'estoque' ? 'Lista de Falta (Estoque)'
          : 'Lista de Falta'}
        </h2>
        <input
          placeholder="Buscar código/descrição..."
          value={filtroBusca}
          onChange={e => setFiltroBusca(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC', width: 200 }}
        />
        <select value={filtro} onChange={e => { setFiltro(e.target.value); setSelecionados(new Set()); }}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC' }}>
          <option value="todos">Todos com falta / em produção</option>
          <option value="producao">Em Produção / OP Atrasada</option>
          <option value="critico">Críticos / OP Atrasada</option>
          <option value="atencao">Somente Atenção</option>
          <option value="atendido">Atendidos (OP/OC vinculada)</option>
        </select>
        <select value={filtroAcabamento} onChange={e => setFiltroAcabamento(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC' }}>
          <option value="">Todos os acabamentos</option>
          {acabamentosDisponiveis.map(a => <option key={a} value={a}>{a}</option>)}
        </select>
        <span style={{ color: '#4D5556', fontSize: 13 }}>{filtrado.length} linhas</span>
        <button onClick={carregar}>Recalcular</button>
        {nSel > 0 ? (
          <button onClick={gerarOPs} disabled={gerandoOPs}
            style={{ background: '#000000', color: '#fff', border: 'none',
              borderRadius: 4, padding: '6px 14px', cursor: 'pointer', fontWeight: 600 }}>
            {gerandoOPs ? 'Gerando...' : modoRevenda ? `Gerar OCs (${nSel} itens)` : `Gerar OPs (${nSel} itens)`}
          </button>
        ) : (
          <span style={{ color: '#5C6566', fontSize: 12 }}>← Marque para gerar {modoRevenda ? 'OCs' : 'OPs'}</span>
        )}
      </div>

      {loading ? <p>Calculando...</p> : (
        <div style={{ overflowX: 'auto' }}>
          <table>
            <thead>
              <tr>
                <th style={{ width: 32 }}></th>
                {[
                  ...(tipoFiltro === 'carteira' ? [{ key: '_exp', label: '', style: { width: 32 } }] : []),
                  ...(tipoFiltro ? [] : [{ key: 'tipo', label: 'Tipo', style: { width: 80 } }]),
                  { key: 'item_codigo', label: 'Código' },
                  { key: 'descricao', label: 'Descrição' },
                  { key: 'demanda', label: 'Demanda' },
                  { key: 'estoque', label: 'Estoque' },
                  { key: 'em_compra', label: 'Em Compra' },
                  { key: 'em_op', label: 'Em OP' },
                  { key: 'falta', label: 'Falta' },
                  { key: 'data_entrega', label: 'Entrega' },
                  { key: 'data_inicio_sugerida', label: 'Iniciar em' },
                  { key: 'status', label: 'Status' },
                ].map(c => (
                  <th key={c.key} style={{ ...c.style, cursor: 'pointer', userSelect: 'none' }}
                    onClick={() => ordenar(c.key)} title="Clique para ordenar">
                    {c.label}<SetaOrdenacao ativo={sortKey === c.key} dir={sortDir} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {gruposPorItem.map(grupo => {
                // Na aba Carteira: sem linha de grupo, linhas sempre visíveis
                const semGrupo = tipoFiltro === 'carteira';
                const itemAberto = semGrupo || itensAbertos.has(grupo.item_codigo);
                return (<>
                  {!semGrupo && (
                    <tr key={`grupo-${grupo.item_codigo}`}
                      onClick={() => toggleItem(grupo.item_codigo)}
                      style={{ cursor: 'pointer', background: '#F4F5F5', fontWeight: 600 }}>
                      <td onClick={e => e.stopPropagation()}>
                        <button onClick={e => { e.stopPropagation(); toggleItem(grupo.item_codigo); }}
                          style={{ background: 'none', border: '1px solid #D9DCDC',
                            borderRadius: 3, padding: '1px 5px', cursor: 'pointer', fontSize: 11, lineHeight: 1 }}>
                          {itemAberto ? '▾' : '▸'}
                        </button>
                      </td>
                      <td style={{ fontFamily: 'monospace', fontSize: 12 }}>{grupo.item_codigo}</td>
                      <td style={{ maxWidth: 260, fontSize: 13 }}>
                        {grupo.descricao}
                        <span style={{ marginLeft: 6, fontSize: 11, color: '#5C6566', fontWeight: 400 }}>
                          ({grupo.linhas.length} fonte{grupo.linhas.length > 1 ? 's' : ''})
                        </span>
                        {grupo.linhas[0].familia_membros && (
                          <div style={{ fontSize: 11, color: '#4D5556', fontWeight: 400, marginTop: 2 }}>
                            falta somada: {grupo.linhas[0].familia_membros.map(m => `${m.sigla} ${fmtNum(m.falta)}`).join(' + ')}
                          </div>
                        )}
                      </td>
                      <td style={{ textAlign: 'right' }}>{fmtNum(grupo.demanda)}</td>
                      <td style={{ textAlign: 'right' }}>{fmtNum(grupo.estoque)}</td>
                      <td style={{ textAlign: 'right' }}>{fmtNum(grupo.em_compra)}</td>
                      <td style={{ textAlign: 'right' }}>
                        {grupo.em_op > 0 ? <span style={{ color: '#000000' }}>{fmtNum(grupo.em_op)}</span> : '—'}
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        <strong style={{ color: grupo.falta > 0 ? '#8A2C0D' : '#1E7A52' }}>{fmtNum(grupo.falta)}</strong>
                      </td>
                      <td></td>
                      <td></td>
                      <td><StatusBadge status={grupo.status} /></td>
                    </tr>
                  )}
                  {itemAberto && grupo.linhas.map(row => {
                const sel = selecionados.has(row.id);
                const exp = expandidos.has(row.id);
                const atrasado = row.data_entrega && row.data_entrega < hoje();
                const isCart = row.tipo === 'carteira';
                const isEst  = row.tipo === 'estoque';
                const bgRow  = sel ? (isCart ? '#EEF0F0' : '#EEF0F0') : undefined;
                const borderColor = sel ? (isCart ? '#000000' : '#8A2C0D') : 'transparent';
                const fragArr = fragLinhas(row.id, row.falta);
                const fragTotal = fragArr.reduce((s, l) => s + (l.quantidade || 0), 0);

                // "Suprida" (verde) só quando a produção realmente termina pelo
                // menos 1 dia antes da entrega — não basta a quantidade fechar.
                const dataInicioRow = datasInicio[row.id] ?? (row.data_inicio_sugerida || '');
                const dataFimEstimadaRow = dataInicioRow
                  ? terminoTrabalho(dataInicioRow, row.lead_time_dias || 0)
                  : null;
                const atendeRow = isCart && dataFimEstimadaRow && row.data_entrega
                  ? dataFimEstimadaRow < row.data_entrega
                  : null;
                const faltaEmRisco = row.falta === 0 && isCart && row.em_op > 0 && atendeRow === false;
                const corFalta = row.falta > 0 ? '#8A2C0D' : (faltaEmRisco ? '#8A2C0D' : '#1E7A52');

                // Para linha CART: checkbox marcado = todos os pedidos não cobertos selecionados
                const pedidosAbertos = isCart ? (row.pedidos || []).map((p, i) => ({ p, i })).filter(({ p }) => !p.coberto) : [];
                // Linha CART sem pedidos vinculados (ex: revenda sem OC criada): usa seleção simples
                const cartSemPedidos = isCart && (row.pedidos || []).length === 0;
                // Linha CART totalmente coberta = nenhum pedido disponível para nova OP
                const cartTotalmenteCoberta = isCart && !cartSemPedidos && (row.pedidos || []).length > 0 && pedidosAbertos.length === 0;
                const cartChecked = isCart
                  ? (cartSemPedidos ? sel : pedidosAbertos.length > 0 && pedidosAbertos.every(({ i }) => pedidosSel[row.id]?.has(i)))
                  : sel;
                const cartIndeterminate = isCart && !cartSemPedidos && !cartChecked && pedidosAbertos.some(({ i }) => pedidosSel[row.id]?.has(i));
                const cartBg = isCart
                  ? (cartTotalmenteCoberta ? '#E3F7EE' : cartChecked || cartIndeterminate ? '#EEF0F0' : undefined)
                  : bgRow;
                const cartBorder = isCart
                  ? (cartTotalmenteCoberta ? '#48D597' : cartChecked || cartIndeterminate ? '#000000' : 'transparent')
                  : borderColor;

                return (<>
                  <tr key={row.id}
                    onClick={() => cartTotalmenteCoberta ? undefined : isCart ? toggleCarteiraToda(row) : toggle(row.id)}
                    style={{ cursor: cartTotalmenteCoberta ? 'default' : 'pointer', background: cartBg, borderLeft: `3px solid ${cartBorder}`, opacity: cartTotalmenteCoberta ? 0.75 : 1 }}>
                    <td onClick={e => e.stopPropagation()}>
                      {cartTotalmenteCoberta
                        ? <span title="Todos os pedidos já têm OP vinculada" style={{ color: '#1E7A52', fontSize: 13 }}>✓</span>
                        : <input type="checkbox"
                            checked={cartChecked}
                            ref={el => { if (el) el.indeterminate = !!cartIndeterminate; }}
                            onChange={() => isCart ? toggleCarteiraToda(row) : toggle(row.id)} />
                      }
                    </td>
                    {!tipoFiltro && <td>
                      {isCart ? (
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                          <span style={{ fontSize: 11, color: '#000000', fontWeight: 600 }}>CART</span>
                        </span>
                      ) : (
                        <span style={{ fontSize: 11, color: '#8A2C0D', fontWeight: 600 }}>EST</span>
                      )}
                    </td>}
                    {tipoFiltro === 'carteira' && <td>
                      <button onClick={e => toggleExpand(row.id, e)}
                        style={{ background: 'none', border: '1px solid #D9DCDC',
                          borderRadius: 3, padding: '1px 5px', cursor: 'pointer', fontSize: 11, lineHeight: 1 }}>
                        {exp ? '▾' : '▸'}
                      </button>
                    </td>}
                    {tipoFiltro === 'estoque' && <td>
                      <span style={{ fontSize: 11, color: '#8A2C0D', fontWeight: 600 }}>EST</span>
                    </td>}
                    <td style={{ fontFamily: 'monospace', fontSize: 12 }}>{row.item_codigo}</td>
                    <td style={{ maxWidth: 260, fontSize: 13 }}>
                      {row.descricao}
                      {row.familia_membros && (
                        <div style={{ fontSize: 11, color: '#4D5556', marginTop: 2 }}>
                          falta somada: {row.familia_membros.map(m => `${m.sigla} ${fmtNum(m.falta)}`).join(' + ')}
                        </div>
                      )}
                    </td>
                    <td style={{ textAlign: 'right' }}>{fmtNum(row.demanda)}</td>
                    <td style={{ textAlign: 'right' }}
                      title={row.tipo === 'estoque' && row.estoque_fisico !== row.estoque
                        ? `Físico em estoque: ${fmtNum(row.estoque_fisico)} — mas a carteira consome primeiro, então sobrou ${fmtNum(row.estoque)} pra reposição`
                        : undefined}>
                      {fmtNum(row.estoque)}
                      {row.tipo === 'estoque' && row.estoque_fisico > row.estoque && (
                        <span style={{ fontSize: 10, color: '#5C6566' }}> (de {fmtNum(row.estoque_fisico)})</span>
                      )}
                    </td>
                    <td style={{ textAlign: 'right' }}>{fmtNum(row.em_compra)}</td>
                    <td style={{ textAlign: 'right' }}>
                      {row.em_op > 0 ? (
                        <span style={{ color: (row.ops_atrasadas?.length > 0) ? '#000000' : '#000000', fontWeight: 600 }}>
                          {fmtNum(row.em_op)}{row.ops_atrasadas?.length > 0 ? ' ⚠' : ''}
                        </span>
                      ) : '—'}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      <strong style={{ color: corFalta }} title={faltaEmRisco ? 'Quantidade coberta, mas a OP termina depois (ou no mesmo dia) do prazo de entrega' : undefined}>
                        {fmtNum(row.falta)}{faltaEmRisco ? ' ⚠' : ''}
                      </strong>
                    </td>
                    <td>
                      {isCart ? (
                        <span style={{ color: atrasado ? '#8A2C0D' : '#4D5556',
                          fontWeight: atrasado ? 600 : undefined, fontSize: 12 }}>
                          {fmtData(row.data_entrega)}{atrasado ? ' ⚠' : ''}
                        </span>
                      ) : <span style={{ color: '#D9DCDC', fontSize: 12 }}>sem prazo</span>}
                    </td>
                    {isCart ? (
                      <CelulaDataInicio row={row} />
                    ) : <td><span style={{ color: '#D9DCDC', fontSize: 12 }}>—</span></td>}
                    <td><StatusBadge status={row.status} /></td>
                  </tr>

                  {/* Sub-linhas de pedidos (carteira expandida) */}
                  {isCart && exp && (row.pedidos || []).map((p, i) => {
                    const pedSel = pedidosSel[row.id];
                    const chkd = pedSel ? pedSel.has(i) : false;
                    const atrasadoPed = p.data_entrega && p.data_entrega < hoje();
                    const coberto = p.coberto === true;
                    return (
                      <tr key={`${row.id}-p${i}`}
                        onClick={e => { if (!coberto) { e.stopPropagation(); togglePedido(row.id, i); } }}
                        style={{ background: coberto ? '#E3F7EE' : chkd ? '#EEF0F0' : '#F4F5F5', fontSize: 12, cursor: coberto ? 'default' : 'pointer', opacity: coberto ? 0.75 : 1 }}>
                        <td onClick={e => e.stopPropagation()}>
                          {coberto
                            ? <span title="OP já vinculada a este pedido" style={{ color: '#1E7A52', fontSize: 13 }}>✓</span>
                            : <input type="checkbox" checked={chkd} onChange={() => togglePedido(row.id, i)} />
                          }
                        </td>
                        <td colSpan={2} style={{ paddingLeft: 20, color: '#5C6566', fontFamily: 'monospace' }}>
                          {p.pedido}
                          {coberto && <span style={{ marginLeft: 6, fontSize: 10, background: '#E3F7EE', color: '#1E7A52', borderRadius: 4, padding: '1px 5px', fontFamily: 'sans-serif' }}>OP vinculada</span>}
                        </td>
                        <td style={{ color: '#4D5556', maxWidth: 180, overflow: 'hidden', textOverflow: 'ellipsis' }}>{p.cliente}</td>
                        <td style={{ textAlign: 'right', fontWeight: 600 }}>{fmtNum(p.quantidade)}</td>
                        <td colSpan={2}></td>
                        <td>
                          <span style={{ color: atrasadoPed ? '#8A2C0D' : '#4D5556', fontWeight: atrasadoPed ? 700 : undefined }}>
                            {fmtData(p.data_entrega)}{atrasadoPed ? ' ⚠' : ''}
                          </span>
                        </td>
                        <td>
                          {chkd && (() => {
                            // início sugerido a partir da entrega DESTE pedido (não do mais antigo do item)
                            const entregaPed = pedidosDatas[row.id]?.[i] || p.data_entrega;
                            const dataInicioPed = pedidosInicio[row.id]?.[i] ?? inicioSugerido(entregaPed, row.lead_time_dias);
                            const dataFimPed = dataInicioPed ? terminoTrabalho(dataInicioPed, row.lead_time_dias || 0) : null;
                            const atendePed = dataFimPed && entregaPed ? dataFimPed < entregaPed : null;
                            return (
                              <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                                <input type="date"
                                  value={dataInicioPed}
                                  onChange={e => { e.stopPropagation(); setPedidoInicio(row.id, i, e.target.value); }}
                                  onClick={e => e.stopPropagation()}
                                  title="Data de início desta OP"
                                  style={{ fontSize: 11, padding: '1px 4px', borderRadius: 3,
                                    border: '1px solid #D9DCDC', color: '#000000' }} />
                                {dataFimPed && (
                                  <span style={{
                                    fontSize: 10,
                                    color: atendePed === false ? '#8A2C0D' : atendePed === true ? '#1E7A52' : '#4D5556',
                                    fontWeight: atendePed === false ? 600 : undefined,
                                  }}>
                                    {atendePed === true
                                      ? `✓ Termina ${fmtData(dataFimPed)}`
                                      : atendePed === false
                                      ? `✗ Termina ${fmtData(dataFimPed)} — entrega ${fmtData(p.data_entrega)}`
                                      : `Término: ${fmtData(dataFimPed)}`}
                                  </span>
                                )}
                              </div>
                            );
                          })()}
                        </td>
                        <td colSpan={2}></td>
                      </tr>
                    );
                  })}

                  {/* Dica quando carteira expandida mas sem pedidos marcados */}
                  {isCart && exp && (pedidosSel[row.id]?.size || 0) === 0 && (row.pedidos || []).length > 1 && (
                    <tr key={`${row.id}-dica`} style={{ background: '#EEF0F0' }}>
                      <td></td>
                      <td colSpan={10} style={{ fontSize: 12, color: '#000000', padding: '4px 8px' }}>
                        Marque pedidos individuais para criar uma OP por pedido com data própria. Sem marcação → selecione a linha principal para 1 OP total.
                      </td>
                    </tr>
                  )}

                  {/* Painel de fragmentação estoque (array de {quantidade, data}) */}
                  {isEst && sel && row.falta > 0 && (
                    <tr key={`${row.id}-frag`} style={{ background: '#FFE8D9' }}>
                      <td></td>
                      <td colSpan={10} onClick={e => e.stopPropagation()}>
                        <div style={{ padding: '8px 12px' }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
                            <span style={{ color: '#8A2C0D', fontWeight: 700, fontSize: 13 }}>
                              Dividir demanda de {fmtNum(row.falta)} em OPs:
                            </span>
                            <span style={{ fontSize: 12, color: fragTotal === row.falta ? '#1E7A52' : '#8A2C0D', fontWeight: 600 }}>
                              {fmtNum(fragTotal)} / {fmtNum(row.falta)}
                              {fragTotal !== row.falta ? ' ⚠ total diferente da falta' : ' ✓'}
                            </span>
                          </div>
                          {fragArr.map((linha, idx) => (
                            <div key={idx} style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4 }}>
                              <span style={{ color: '#8A2C0D', fontSize: 12, minWidth: 28 }}>OP {idx + 1}</span>
                              <input type="number" min={1} placeholder="Qtd"
                                value={linha.quantidade || ''}
                                onChange={e => setFragLinha(row.id, idx, 'quantidade', e.target.value, e)}
                                onClick={e => e.stopPropagation()}
                                style={{ width: 90, padding: '2px 6px', borderRadius: 4,
                                  border: '1px solid #E9B9A3', textAlign: 'right', fontSize: 12 }} />
                              <span style={{ color: '#8A2C0D', fontSize: 12 }}>unid.</span>
                              <input type="date"
                                value={linha.data || ''}
                                onChange={e => setFragLinha(row.id, idx, 'data', e.target.value, e)}
                                onClick={e => e.stopPropagation()}
                                style={{ padding: '2px 6px', borderRadius: 4,
                                  border: '1px solid #E9B9A3', fontSize: 12 }} />
                              {fragArr.length > 1 && (
                                <button onClick={e => removeFragLinha(row.id, idx, e)}
                                  style={{ background: '#FFE8D9', color: '#8A2C0D', border: 'none',
                                    borderRadius: 3, padding: '2px 7px', cursor: 'pointer', fontSize: 12 }}>
                                  ✕
                                </button>
                              )}
                            </div>
                          ))}
                          <button onClick={e => addFragLinha(row.id, e)}
                            style={{ marginTop: 4, background: '#FFE8D9', color: '#8A2C0D',
                              border: '1px solid #E9B9A3', borderRadius: 4,
                              padding: '3px 10px', cursor: 'pointer', fontSize: 12 }}>
                            + Adicionar OP
                          </button>
                        </div>
                      </td>
                    </tr>
                  )}
                </>);
              })}
                </>);
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// ─── Ordens de Produção (Fase 7) ─────────────────────────────────────────────
function TabOPs() {
  const [ops, setOps] = useState([]);
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState(null);
  const [detalhe, setDetalhe] = useState(null);
  const [datasEtapa, setDatasEtapa] = useState({});
  const [destinos, setDestinos] = useState([]);
  const [pedidosOP, setPedidosOP] = useState(null);
  const [maquinasOP, setMaquinasOP] = useState(null);
  const [loadingDetalhe, setLoadingDetalhe] = useState(false);
  const [filtro, setFiltro] = useState('');
  const [filtroStatus, setFiltroStatus] = useState('');
  const [filtroAcabamento, setFiltroAcabamento] = useState('');

  useEffect(() => { carregar(); }, []);

  const carregar = async () => {
    setLoading(true);
    try { setOps(await api('/api/ops')); }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  const carregarDatasEtapa = async (opId) => {
    try {
      const r = await api(`/api/ops/${opId}/datas`);
      const map = {};
      (r.datas || []).forEach(d => { map[d.etapa] = d.data_fim; });
      setDatasEtapa(map);
    } catch (e) { setDatasEtapa({}); }
  };

  const salvarPrazoEtapa = async (etapa, novaData) => {
    if (!novaData || !selected) return;
    try {
      await api(`/api/ops/${selected.op_id}/datas/${encodeURIComponent(etapa)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ data_fim: novaData }),
      });
      setDatasEtapa(prev => ({ ...prev, [etapa]: novaData }));
    } catch (e) { alert('Erro ao salvar prazo: ' + e.message); }
  };

  const abrirDetalhe = async (op) => {
    setSelected(op);
    setDetalhe(null);
    setDestinos([]);
    setPedidosOP(null);
    setMaquinasOP(null);
    setLoadingDetalhe(true);
    carregarDatasEtapa(op.op_id);
    api(`/api/ops/${op.op_id}/maquinas`)
      .then(r => setMaquinasOP(r.maquinas || {}))
      .catch(() => setMaquinasOP({}));
    api(`/api/ops/${op.op_id}/pedidos`)
      .then(r => setPedidosOP(r.pedidos || []))
      .catch(() => setPedidosOP([]));
    try {
      setDetalhe(await api(`/api/ops/${op.op_id}/status`));
      const d = await api(`/api/ops/${op.op_id}/destinos`);
      setDestinos(d.destinos || []);
    }
    catch (e) { alert(e.message); }
    finally { setLoadingDetalhe(false); }
  };

  const fecharDetalhe = () => { setSelected(null); setDetalhe(null); setDestinos([]); setPedidosOP(null); setMaquinasOP(null); };

  const excluirOP = async () => {
    if (!selected) return;
    if (!confirm(`Excluir a OP ${selected.op_id}? Isso apaga todos os eventos e datas dela. Não dá pra desfazer.`)) return;
    try {
      const resp = await fetch(`/api/ops/${selected.op_id}`, { method: 'DELETE' });
      if (!resp.ok) throw new Error((await resp.json()).detail || resp.statusText);
      setOps(prev => prev.filter(op => op.op_id !== selected.op_id));
      fecharDetalhe();
    } catch (e) { alert('Erro ao excluir: ' + e.message); }
  };

  // Atualiza só a OP afetada (status + detalhe) sem recarregar a tabela inteira,
  // pra não perder filtro/posição de scroll a cada evento registrado.
  const atualizarAposEvento = async () => {
    const det = await api(`/api/ops/${selected.op_id}/status`);
    setDetalhe(det);
    setOps(prev => prev.map(op =>
      op.op_id === selected.op_id ? { ...op, status_geral: det.status_geral } : op
    ));
    setSelected(prev => prev && { ...prev, status_geral: det.status_geral });
  };

  const excluirEvento = async (eventoId) => {
    if (!confirm('Excluir esse lançamento? Não dá pra desfazer.')) return;
    try {
      const resp = await fetch(`/api/ops/${selected.op_id}/evento/${eventoId}`, { method: 'DELETE' });
      if (!resp.ok) throw new Error((await resp.json()).detail || resp.statusText);
      await atualizarAposEvento();
      if (destinos.length > 0) {
        const d = await api(`/api/ops/${selected.op_id}/destinos`);
        setDestinos(d.destinos || []);
      }
    } catch (e) { alert('Erro ao excluir: ' + e.message); }
  };

  const filtrado = ops.filter(op =>
    (!filtro ||
      String(op.op_id).includes(filtro) ||
      String(op.item_codigo).includes(filtro) ||
      (op.descricao || '').toLowerCase().includes(filtro.toLowerCase())
    )
    && (!filtroStatus || op.status_geral === filtroStatus)
    && (!filtroAcabamento || op.acabamento === filtroAcabamento)
  );

  const statusDisponiveis = [...new Set(ops.map(op => op.status_geral).filter(Boolean))].sort();
  const acabamentosDisponiveis = [...new Set(ops.map(op => op.acabamento).filter(Boolean))].sort();

  const colunas = [
    { key: 'op_id',       label: 'OP' },
    { key: 'item_codigo', label: 'Item' },
    { key: 'descricao',   label: 'Descrição' },
    { key: 'quantidade',  label: 'Qtd',  render: fmtNum },
    { key: 'acabamento',  label: 'Acabamento' },
    { key: 'data_criacao',label: 'Criação', render: fmtData },
    { key: 'origem',      label: 'Origem' },
    { key: 'status_geral',label: 'Status', render: v => <OpStatusBadge status={v} /> },
  ];

  return (
    <section>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 12, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0 }}>Ordens de Produção ({filtrado.length})</h2>
        <input
          placeholder="Buscar OP/item/descrição..."
          value={filtro}
          onChange={e => setFiltro(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC', width: 220 }}
        />
        <select value={filtroStatus} onChange={e => setFiltroStatus(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC' }}>
          <option value="">Todos os status</option>
          {statusDisponiveis.map(s => <option key={s} value={s}>{s}</option>)}
        </select>
        <select value={filtroAcabamento} onChange={e => setFiltroAcabamento(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC' }}>
          <option value="">Todos os acabamentos</option>
          {acabamentosDisponiveis.map(a => <option key={a} value={a}>{a}</option>)}
        </select>
        <button onClick={carregar}>Atualizar</button>
      </div>

      {loading ? <p>Carregando...</p> : (
        <Tabela colunas={colunas} dados={filtrado} rowKey="op_id" onRowClick={abrirDetalhe} />
      )}

      {/* Modal de detalhe */}
      {selected && (
        <div style={{
          position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.5)',
          display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 100
        }} onClick={fecharDetalhe}>
          <div style={{
            background: '#fff', borderRadius: 10, padding: 24, minWidth: 480,
            maxWidth: '90vw', maxHeight: '80vh', overflowY: 'auto'
          }} onClick={e => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 12 }}>
              <h3 style={{ margin: 0 }}>OP {selected.op_id} — {selected.descricao}</h3>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                <button onClick={excluirOP}
                  style={{ border: '1px solid #E9B9A3', background: '#FFE8D9', color: '#8A2C0D',
                    borderRadius: 4, padding: '4px 10px', fontSize: 12, cursor: 'pointer', fontWeight: 600 }}>
                  Excluir OP
                </button>
                <button onClick={fecharDetalhe} style={{ border: 'none', background: 'none', fontSize: 18, cursor: 'pointer' }}>✕</button>
              </div>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginBottom: 16, fontSize: 13 }}>
              <div><strong>Item:</strong> {selected.item_codigo}</div>
              <div><strong>Qtd:</strong> {fmtNum(selected.quantidade)}</div>
              <div><strong>Acabamento:</strong> {selected.acabamento || '—'}</div>
              <div><strong>Criação:</strong> {fmtData(selected.data_criacao)}</div>
              <div><strong>Origem:</strong> {selected.origem}</div>
              <div><strong>Status:</strong> <OpStatusBadge status={selected.status_geral} /></div>
              <div style={{ gridColumn: '1 / -1' }}><strong>Máquinas:</strong>{' '}
                {maquinasOP === null ? '…'
                  : (maquinasOP.cortadora || maquinasOP.laminadora)
                    ? ['trefila', 'cortadora', 'laminadora'].filter(t => maquinasOP[t]).map(t => maquinasOP[t].nome).join(' → ')
                    : <span style={{ color: '#717C7D' }}>ainda não vinculada (vincula ao gerar a folha do dia)</span>}
              </div>
            </div>

            <div style={{ marginBottom: 16, fontSize: 13 }}>
              <h4 style={{ margin: '0 0 6px' }}>Pedido vinculado</h4>
              {pedidosOP === null ? <span style={{ color: '#717C7D' }}>Carregando...</span>
                : pedidosOP.length === 0 ? <span style={{ color: '#717C7D' }}>Sem pedido vinculado (OP para estoque).</span>
                : (
                  <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                    <thead>
                      <tr style={{ background: '#000', color: '#fff', textAlign: 'left' }}>
                        <th style={{ padding: '5px 8px' }}>Pedido</th>
                        <th style={{ padding: '5px 8px' }}>Cliente</th>
                        <th style={{ padding: '5px 8px', textAlign: 'right' }}>Qtd</th>
                        <th style={{ padding: '5px 8px' }}>Entrega</th>
                      </tr>
                    </thead>
                    <tbody>
                      {pedidosOP.map(p => (
                        <tr key={p.pedido} style={{ borderBottom: '1px solid #E3E6E6' }}>
                          <td style={{ padding: '5px 8px', fontWeight: 700 }}>{p.pedido}</td>
                          <td style={{ padding: '5px 8px' }}>{p.cliente || (p.na_carteira ? '—' : 'fora da carteira')}</td>
                          <td style={{ padding: '5px 8px', textAlign: 'right' }}>{fmtNum(p.quantidade)}</td>
                          <td style={{ padding: '5px 8px', fontWeight: 700 }}>{p.data_entrega ? fmtData(p.data_entrega) : '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
            </div>

            {loadingDetalhe ? <p>Carregando detalhe...</p> : detalhe && (
              <>
                <h4>Roteiro de produção</h4>
                <div style={{ display: 'flex', gap: 0, overflowX: 'auto', marginBottom: 16 }}>
                  {(detalhe.roteiro || []).map((etapaObj, i) => {
                    const etapa = etapaObj.etapa;
                    const ev = detalhe.status_por_etapa?.[etapa] || {};
                    const cor = !ev.sentido ? '#E3E6E6'
                      : ev.sentido === 'concluido' ? '#48D597'
                      : ev.sentido === 'iniciado' ? '#EEF0F0'
                      : ev.sentido === 'retorno' ? '#717C7D'
                      : '#E9B9A3';
                    return (
                      <div key={etapa} style={{
                        background: cor, border: '1px solid #D9DCDC',
                        borderLeft: i === 0 ? undefined : 'none',
                        padding: '8px 12px', flex: '0 0 auto', minWidth: 100
                      }}>
                        <div style={{ fontWeight: 600, fontSize: 12 }}>{etapa}</div>
                        <div style={{ fontSize: 11, color: '#4D5556', marginTop: 2 }}>
                          {ev.sentido || 'pendente'}
                        </div>
                        {ev.data && <div style={{ fontSize: 10, color: '#5C6566' }}>{fmtData(ev.data)}</div>}
                        <div style={{ marginTop: 4 }}>
                          <input type="date"
                            title="Prazo (data fim) desta etapa, só nesta OP"
                            value={datasEtapa[etapa] || ''}
                            onChange={e => salvarPrazoEtapa(etapa, e.target.value)}
                            style={{ fontSize: 10, padding: '1px 2px', width: '100%',
                              border: '1px solid #D9DCDC', borderRadius: 3 }} />
                        </div>
                      </div>
                    );
                  })}
                </div>

                <h4>Eventos registrados</h4>
                {!detalhe.eventos || detalhe.eventos.length === 0
                  ? <p style={{ color: '#5C6566' }}>Nenhum evento ainda.</p>
                  : (
                    <table style={{ width: '100%', fontSize: 12 }}>
                      <thead><tr><th>Etapa</th><th>Sentido</th><th>Data</th><th>Origem</th><th></th></tr></thead>
                      <tbody>
                        {detalhe.eventos.map(ev => (
                          <tr key={ev.evento_id}>
                            <td>{ev.etapa}</td>
                            <td>{ev.sentido}</td>
                            <td>{fmtData(ev.data)}</td>
                            <td>{ev.origem}</td>
                            <td>
                              <button onClick={() => excluirEvento(ev.evento_id)}
                                title="Excluir este lançamento"
                                style={{ border: 'none', background: 'none', color: '#8A2C0D', cursor: 'pointer', fontSize: 12 }}>
                                ✕
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )
                }

                {destinos.length > 0 && (
                  <DestinosOP
                    opId={selected.op_id}
                    destinos={destinos}
                    onAtualizar={async () => {
                      const d = await api(`/api/ops/${selected.op_id}/destinos`);
                      setDestinos(d.destinos || []);
                      atualizarAposEvento();
                    }}
                  />
                )}

                <RegistrarEventoOP
                  opId={selected.op_id}
                  onSalvo={atualizarAposEvento}
                  temDestinos={destinos.length > 0}
                />
              </>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

// ─── Estoque ─────────────────────────────────────────────────────────────────
function TabEstoque() {
  const [dados, setDados] = useState([]);
  const [loading, setLoading] = useState(false);
  const [filtro, setFiltro] = useState('');
  const [filtroGrupo, setFiltroGrupo] = useState('');

  useEffect(() => { carregar(); }, []);
  const carregar = async () => {
    setLoading(true);
    try { setDados(await api('/api/estoque')); }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  const gruposDisponiveis = [...new Set(dados.map(d => d.grupo).filter(Boolean))].sort();

  const filtrado = dados.filter(d =>
    (!filtro ||
      String(d.item_codigo).includes(filtro) ||
      (d.descricao || '').toLowerCase().includes(filtro.toLowerCase())
    )
    && (!filtroGrupo || d.grupo === filtroGrupo)
  );

  const colunas = [
    { key: 'item_codigo', label: 'Código' },
    { key: 'descricao',   label: 'Descrição' },
    { key: 'quantidade',  label: 'Qtd',   render: fmtNum },
    { key: 'grupo',       label: 'Grupo' },
    { key: 'valor_total', label: 'Valor', render: fmtMoeda },
  ];

  return (
    <section>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 12, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0 }}>Estoque ({filtrado.length})</h2>
        <input
          placeholder="Buscar código/descrição..."
          value={filtro}
          onChange={e => setFiltro(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC', width: 220 }}
        />
        <select value={filtroGrupo} onChange={e => setFiltroGrupo(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC' }}>
          <option value="">Todos os grupos</option>
          {gruposDisponiveis.map(g => <option key={g} value={g}>{g}</option>)}
        </select>
        <button onClick={carregar}>Atualizar</button>
      </div>
      {loading ? <p>Carregando...</p> : <Tabela colunas={colunas} dados={filtrado} />}
    </section>
  );
}

// ─── Cadastro Pendente — Pré-cadastro em lote ────────────────────────────────
const TIPOS = ['Produção', 'Matéria Prima', 'Produto Acabado', 'Embalagem', 'Kit', 'Revenda'];
const ACABAMENTOS = ['Zincagem', 'Bicro', 'Galvanização Fogo', 'Natural', 'Revenda', 'Sem acabamento', 'Inox', 'Transforma'];

const COR_CONF = {
  alta:     { bg: '#E3F7EE', borda: '#48D597', texto: '#1E7A52', label: '● Alta' },
  media:    { bg: '#EEF0F0', borda: '#E9B9A3', texto: '#8A2C0D', label: '◐ Média' },
  baixa:    { bg: '#FFE8D9', borda: '#E9B9A3', texto: '#8A2C0D', label: '○ Baixa' },
  sem_desc: { bg: '#F4F5F5', borda: '#E3E6E6', texto: '#4D5556', label: '? Sem desc' },
};

function CelulaEdit({ valor, opcoes, tipo = 'text', onChange }) {
  const s = { padding: '3px 6px', fontSize: 12, borderRadius: 4,
               border: '1px solid #D9DCDC', width: '100%', boxSizing: 'border-box' };
  if (opcoes) return (
    <select style={s} value={valor || ''} onChange={e => onChange(e.target.value)}>
      <option value="">—</option>
      {opcoes.map(o => <option key={o} value={o}>{o}</option>)}
    </select>
  );
  if (tipo === 'checkbox') return (
    <input type="checkbox" checked={!!valor} onChange={e => onChange(e.target.checked)} />
  );
  return <input style={s} type={tipo} value={valor || ''} onChange={e => onChange(e.target.value)} />;
}

function TabCadastro() {
  const [itens, setItens] = useState([]);
  const [loading, setLoading] = useState(false);
  const [confirmando, setConfirmando] = useState(false);
  const [filtroConf, setFiltroConf] = useState('todos');
  const [filtroBusca, setFiltroBusca] = useState('');

  useEffect(() => { carregar(); }, []);

  const carregar = async () => {
    setLoading(true);
    try { setItens(await api('/api/cadastro_pendente/pre-cadastro')); }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  const atualizar = (codigo, campo, valor) =>
    setItens(prev => prev.map(i => i.codigo === codigo ? { ...i, [campo]: valor } : i));

  const filtradoBusca = itens.filter(i =>
    (filtroConf === 'todos' ? true
      : filtroConf === 'com_desc' ? i.confianca !== 'sem_desc'
      : i.confianca === filtroConf)
    && (!filtroBusca ||
      String(i.codigo).includes(filtroBusca) ||
      (i.descricao || '').toLowerCase().includes(filtroBusca.toLowerCase())
    )
  );

  const { dadosOrdenados: filtrado, sortKey, sortDir, ordenar } = useSort(filtradoBusca);

  const confirmarSelecionados = async (lista) => {
    if (!lista.length) return;
    setConfirmando(true);
    try {
      const r = await api('/api/cadastro_pendente/confirmar-lote', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ itens: lista }),
      });
      alert(`${r.salvos} itens cadastrados!${r.erros.length ? `\n⚠ ${r.erros.length} erros.` : ''}`);
      await carregar();
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setConfirmando(false); }
  };

  const confirmarTodos = () => confirmarSelecionados(filtrado);

  const stats = {
    alta:  itens.filter(i => i.confianca === 'alta').length,
    media: itens.filter(i => i.confianca === 'media').length,
    baixa: itens.filter(i => i.confianca === 'baixa').length,
    sem:   itens.filter(i => i.confianca === 'sem_desc').length,
  };

  return (
    <section>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 14, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0 }}>Pré-Cadastro ({filtrado.length} pendentes)</h2>
        <input
          placeholder="Buscar código/descrição..."
          value={filtroBusca}
          onChange={e => setFiltroBusca(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC', width: 200 }}
        />
        <button onClick={carregar} disabled={loading}>Recarregar</button>
        <button
          onClick={confirmarTodos}
          disabled={confirmando || filtrado.length === 0}
          style={{ marginLeft: 'auto', background: '#1E7A52', color: '#fff',
            border: 'none', borderRadius: 6, padding: '7px 16px', fontWeight: 700, cursor: 'pointer' }}
        >
          {confirmando ? 'Salvando...' : `Confirmar ${filtrado.length} itens`}
        </button>
      </div>

      {/* Resumo de confiança */}
      <div style={{ display: 'flex', gap: 8, marginBottom: 16, flexWrap: 'wrap' }}>
        {[
          { key: 'todos',    label: `Todos (${itens.length})`,         cor: '#4D5556' },
          { key: 'alta',     label: `Alta confiança (${stats.alta})`,  cor: '#1E7A52' },
          { key: 'media',    label: `Média (${stats.media})`,          cor: '#8A2C0D' },
          { key: 'baixa',    label: `Baixa (${stats.baixa})`,          cor: '#8A2C0D' },
          { key: 'sem_desc', label: `Sem descrição (${stats.sem})`,    cor: '#4D5556' },
        ].map(({ key, label, cor }) => (
          <button key={key} onClick={() => setFiltroConf(key)}
            style={{ padding: '4px 12px', borderRadius: 999, fontSize: 12,
              border: '1px solid', borderColor: filtroConf === key ? cor : '#E3E6E6',
              background: filtroConf === key ? cor : '#fff',
              color: filtroConf === key ? '#fff' : cor, cursor: 'pointer', fontWeight: 500 }}
          >
            {label}
          </button>
        ))}
      </div>

      {loading ? <p>Gerando sugestões automáticas...</p> : (
        <div style={{ overflowX: 'auto' }}>
          <table style={{ fontSize: 12 }}>
            <thead>
              <tr>
                {[
                  { key: 'codigo', label: 'Cód.', style: { width: 60 } },
                  { key: 'descricao', label: 'Descrição' },
                  { key: 'confianca', label: 'Conf.', style: { width: 70 } },
                ].map(c => (
                  <th key={c.key} style={{ ...c.style, cursor: 'pointer', userSelect: 'none' }}
                    onClick={() => ordenar(c.key)} title="Clique para ordenar">
                    {c.label}<SetaOrdenacao ativo={sortKey === c.key} dir={sortDir} />
                  </th>
                ))}
                <th style={{ minWidth: 120 }}>Similar (base)</th>
                {[
                  { key: 'tipo', label: 'Tipo', style: { width: 100 } },
                  { key: 'politica', label: 'Política', style: { width: 90 } },
                  { key: 'acabamento', label: 'Acabamento', style: { width: 110 } },
                  { key: 'unidade', label: 'Un.', style: { width: 50 } },
                ].map(c => (
                  <th key={c.key} style={{ ...c.style, cursor: 'pointer', userSelect: 'none' }}
                    onClick={() => ordenar(c.key)} title="Clique para ordenar">
                    {c.label}<SetaOrdenacao ativo={sortKey === c.key} dir={sortDir} />
                  </th>
                ))}
                <th style={{ width: 40 }}>Dobra</th>
                <th style={{ width: 60 }} title="Dias úteis em Laminação">Lam.</th>
                <th style={{ width: 60 }} title="Dias úteis em Dobra">Dobra d.</th>
                <th style={{ width: 60 }} title="Dias úteis em Banho/Acabamento">Banho d.</th>
                <th style={{ width: 60 }} title="Dias úteis em Finalização">Final.</th>
                <th style={{ width: 60 }}>Ação</th>
              </tr>
            </thead>
            <tbody>
              {filtrado.map(item => {
                const c = COR_CONF[item.confianca] || COR_CONF.baixa;
                return (
                  <tr key={item.codigo} style={{ background: c.bg, borderLeft: `3px solid ${c.borda}` }}>
                    <td><strong>{item.codigo}</strong></td>
                    <td>
                      {item.descricao
                        ? item.descricao
                        : <input style={{ padding: '2px 4px', fontSize: 12, width: '100%', border: '1px solid #E9B9A3', borderRadius: 3, background: '#FFE8D9' }}
                            placeholder="Digite a descrição..."
                            onChange={e => atualizar(item.codigo, 'descricao', e.target.value)} />
                      }
                    </td>
                    <td>
                      <span style={{ color: c.texto, fontWeight: 600, fontSize: 11 }}>{c.label}</span>
                      {item.similar_descricao && (
                        <div style={{ fontSize: 10, color: '#5C6566', marginTop: 2 }} title={item.similar_descricao}>
                          {item.similar_descricao.slice(0, 28)}{item.similar_descricao.length > 28 ? '…' : ''}
                        </div>
                      )}
                    </td>
                    <td style={{ fontSize: 10, color: '#5C6566' }}>
                      {item.similar_codigo ? `#${item.similar_codigo}` : '—'}
                    </td>
                    <td><CelulaEdit valor={item.tipo} opcoes={TIPOS}
                        onChange={v => atualizar(item.codigo, 'tipo', v)} /></td>
                    <td>
                      <select style={{ padding: '3px 4px', fontSize: 11, borderRadius: 4, border: '1px solid #D9DCDC' }}
                        value={item.politica || ''}
                        onChange={e => atualizar(item.codigo, 'politica', e.target.value)}>
                        <option value="">—</option>
                        <option value="estoque">Estoque</option>
                        <option value="sob_demanda">Sob Dem.</option>
                      </select>
                    </td>
                    <td><CelulaEdit valor={item.acabamento} opcoes={ACABAMENTOS}
                        onChange={v => atualizar(item.codigo, 'acabamento', v)} /></td>
                    <td><CelulaEdit valor={item.unidade}
                        onChange={v => atualizar(item.codigo, 'unidade', v)} /></td>
                    <td style={{ textAlign: 'center' }}>
                      <CelulaEdit tipo="checkbox" valor={item.tem_dobra}
                        onChange={v => atualizar(item.codigo, 'tem_dobra', v)} />
                    </td>
                    {['prazo_laminacao', 'prazo_dobra', 'prazo_banho', 'prazo_finalizacao'].map(campo => (
                      <td key={campo}>
                        <input type="number" min="0" step="0.5" placeholder="—"
                          value={item[campo] ?? ''}
                          onChange={e => atualizar(item.codigo, campo, e.target.value === '' ? null : +e.target.value)}
                          style={{ width: 52, padding: '2px 4px', fontSize: 11, borderRadius: 3,
                            border: '1px solid #D9DCDC', textAlign: 'center' }} />
                      </td>
                    ))}
                    <td>
                      <button onClick={() => confirmarSelecionados([item])}
                        style={{ background: '#000000', color: '#fff', border: 'none',
                          borderRadius: 4, padding: '3px 8px', fontSize: 11, cursor: 'pointer' }}>
                        ✓
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// ─── Edição de cadastro: Itens, Kits e Transformas (composição/BOM) ──────────
const ITEM_TIPOS = ['Produção', 'Matéria Prima', 'Produto Acabado', 'Embalagem', 'KIT', 'Transforma', 'Revenda'];
const ITEM_ACABAMENTOS = ['Zincagem', 'Bicro', 'Galvanização Fogo', 'Natural', 'Revenda', 'Sem acabamento', 'Inox', 'KIT', 'Transforma'];
const TIPOS_COM_COMPOSICAO = ['KIT', 'Transforma'];

function ComposicaoBom({ kitCodigo }) {
  const [componentes, setComponentes] = useState([]);
  const [loading, setLoading] = useState(true);
  const [salvando, setSalvando] = useState(false);
  const [novoCodigo, setNovoCodigo] = useState('');
  const [novaQtd, setNovaQtd] = useState('');

  const carregar = async () => {
    setLoading(true);
    try { setComponentes(await api(`/api/bom/${kitCodigo}`)); }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  useEffect(() => { carregar(); }, [kitCodigo]);

  const removerLinha = (codigo) =>
    setComponentes(prev => prev.filter(c => c.componente_codigo !== codigo));

  const atualizarQtd = (codigo, valor) =>
    setComponentes(prev => prev.map(c =>
      c.componente_codigo === codigo ? { ...c, quantidade: valor } : c));

  const adicionarLinha = () => {
    const codigo = Number(novoCodigo);
    const qtd = Number(novaQtd);
    if (!codigo || !qtd) return alert('Informe código do componente e quantidade.');
    if (componentes.some(c => c.componente_codigo === codigo)) return alert('Componente já está na lista.');
    setComponentes(prev => [...prev, { componente_codigo: codigo, descricao: null, quantidade: qtd }]);
    setNovoCodigo(''); setNovaQtd('');
  };

  const salvar = async () => {
    setSalvando(true);
    try {
      await api(`/api/bom/${kitCodigo}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ componentes: componentes.map(c => ({
          componente_codigo: c.componente_codigo, quantidade: Number(c.quantidade),
        })) }),
      });
      alert('Composição salva!');
      await carregar();
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setSalvando(false); }
  };

  if (loading) return <p>Carregando composição...</p>;

  return (
    <div style={{ marginTop: 8 }}>
      <table style={{ width: '100%', fontSize: 12, marginBottom: 8 }}>
        <thead><tr><th>Componente</th><th>Descrição</th><th style={{ width: 90 }}>Qtd/Kit</th><th style={{ width: 36 }}></th></tr></thead>
        <tbody>
          {componentes.map(c => (
            <tr key={c.componente_codigo}>
              <td>{c.componente_codigo}</td>
              <td style={{ color: c.descricao ? undefined : '#5C6566' }}>{c.descricao || '(não cadastrado)'}</td>
              <td>
                <input type="number" min="0" step="0.01" value={c.quantidade ?? ''}
                  onChange={e => atualizarQtd(c.componente_codigo, e.target.value)}
                  style={{ width: 70, padding: '2px 4px', fontSize: 12 }} />
              </td>
              <td>
                <button onClick={() => removerLinha(c.componente_codigo)}
                  style={{ border: 'none', background: 'none', color: '#8A2C0D', cursor: 'pointer' }}>✕</button>
              </td>
            </tr>
          ))}
          {componentes.length === 0 && (
            <tr><td colSpan={4} style={{ color: '#5C6566', textAlign: 'center', padding: 8 }}>Nenhum componente ainda.</td></tr>
          )}
        </tbody>
      </table>

      <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 10 }}>
        <input placeholder="Cód. componente" type="number" value={novoCodigo}
          onChange={e => setNovoCodigo(e.target.value)}
          style={{ width: 110, padding: '4px 6px', fontSize: 12 }} />
        <input placeholder="Qtd/Kit" type="number" min="0" step="0.01" value={novaQtd}
          onChange={e => setNovaQtd(e.target.value)}
          style={{ width: 80, padding: '4px 6px', fontSize: 12 }} />
        <button onClick={adicionarLinha}>+ Adicionar</button>
      </div>

      <button onClick={salvar} disabled={salvando}
        style={{ background: '#1E7A52', color: '#fff', border: 'none', borderRadius: 6,
          padding: '6px 14px', fontWeight: 700, cursor: 'pointer' }}>
        {salvando ? 'Salvando...' : 'Salvar composição'}
      </button>
    </div>
  );
}

const ETAPAS_PRAZO = ["Laminação", "Dobra", "Zincagem", "Bicro", "Galvanização Fogo", "Finalização"];

function PrazosEtapa({ codigo }) {
  const [prazos, setPrazos] = useState([]);
  const [loading, setLoading] = useState(true);
  const [salvando, setSalvando] = useState(false);

  const carregar = async () => {
    setLoading(true);
    try { setPrazos(await api(`/api/itens/${codigo}/prazos`)); }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  useEffect(() => { carregar(); }, [codigo]);

  const setDias = (etapa, dias) => setPrazos(prev => {
    const existe = prev.some(p => p.etapa === etapa);
    if (dias === '') return prev.filter(p => p.etapa !== etapa);
    const v = { etapa, dias: Number(dias) };
    return existe ? prev.map(p => p.etapa === etapa ? v : p) : [...prev, v];
  });

  const diasDe = (etapa) => prazos.find(p => p.etapa === etapa)?.dias ?? '';

  const salvar = async () => {
    setSalvando(true);
    try {
      await api(`/api/itens/${codigo}/prazos`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ prazos }),
      });
      alert('Prazos salvos!');
      await carregar();
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setSalvando(false); }
  };

  if (loading) return <p>Carregando prazos...</p>;

  return (
    <div style={{ marginTop: 8 }}>
      <p style={{ fontSize: 12, color: '#4D5556', marginTop: 0 }}>
        Dias úteis estimados por etapa para este item. Etapa sem valor usa o prazo padrão do acabamento.
      </p>
      <table style={{ width: '100%', fontSize: 12, marginBottom: 8 }}>
        <thead><tr><th>Etapa</th><th style={{ width: 100 }}>Dias úteis</th></tr></thead>
        <tbody>
          {ETAPAS_PRAZO.map(etapa => (
            <tr key={etapa}>
              <td>{etapa}</td>
              <td>
                <input type="number" min="0" step="0.5" value={diasDe(etapa)}
                  placeholder="padrão"
                  onChange={e => setDias(etapa, e.target.value)}
                  style={{ width: 80, padding: '2px 4px', fontSize: 12 }} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <button onClick={salvar} disabled={salvando}
        style={{ background: '#1E7A52', color: '#fff', border: 'none', borderRadius: 6,
          padding: '6px 14px', fontWeight: 700, cursor: 'pointer' }}>
        {salvando ? 'Salvando...' : 'Salvar prazos'}
      </button>
    </div>
  );
}

function ItemEditModal({ item, onClose, onSaved }) {
  const [form, setForm] = useState({ ...item });
  const [salvando, setSalvando] = useState(false);
  const set = (campo, valor) => setForm(prev => ({ ...prev, [campo]: valor }));

  const salvar = async () => {
    setSalvando(true);
    try {
      await api(`/api/itens/${item.codigo}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(form),
      });
      alert('Item atualizado!');
      onSaved();
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setSalvando(false); }
  };

  const temComposicao = TIPOS_COM_COMPOSICAO.includes(form.tipo);

  return (
    <div style={{
      position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.5)',
      display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 100
    }} onClick={onClose}>
      <div style={{
        background: '#fff', borderRadius: 10, padding: 24, minWidth: 480,
        maxWidth: '90vw', maxHeight: '85vh', overflowY: 'auto'
      }} onClick={e => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 12 }}>
          <h3 style={{ margin: 0 }}>Item {item.codigo}</h3>
          <button onClick={onClose} style={{ border: 'none', background: 'none', fontSize: 18, cursor: 'pointer' }}>✕</button>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginBottom: 8, fontSize: 13 }}>
          <label style={{ gridColumn: '1 / -1' }}>
            Descrição
            <input value={form.descricao || ''} onChange={e => set('descricao', e.target.value)}
              style={{ width: '100%', padding: '4px 6px', marginTop: 2 }} />
          </label>
          <label>
            Tipo
            <select value={form.tipo || ''} onChange={e => set('tipo', e.target.value)}
              style={{ width: '100%', padding: '4px 6px', marginTop: 2 }}>
              <option value="">—</option>
              {ITEM_TIPOS.map(t => <option key={t} value={t}>{t}</option>)}
            </select>
          </label>
          <label>
            Política
            <select value={form.politica || ''} onChange={e => set('politica', e.target.value)}
              style={{ width: '100%', padding: '4px 6px', marginTop: 2 }}>
              <option value="">—</option>
              <option value="estoque">Estoque</option>
              <option value="sob_demanda">Sob Demanda</option>
            </select>
          </label>
          <label>
            Acabamento
            <select value={form.acabamento || ''} onChange={e => set('acabamento', e.target.value)}
              style={{ width: '100%', padding: '4px 6px', marginTop: 2 }}>
              <option value="">—</option>
              {ITEM_ACABAMENTOS.map(a => <option key={a} value={a}>{a}</option>)}
            </select>
          </label>
          <label>
            Unidade
            <input value={form.unidade || ''} onChange={e => set('unidade', e.target.value)}
              style={{ width: '100%', padding: '4px 6px', marginTop: 2 }} />
          </label>
          <label>
            Peso/m
            <input type="number" step="0.01" value={form.peso_m ?? ''}
              onChange={e => set('peso_m', e.target.value === '' ? null : +e.target.value)}
              style={{ width: '100%', padding: '4px 6px', marginTop: 2 }} />
          </label>
          <label>
            <input type="checkbox" checked={!!form.tem_dobra}
              onChange={e => set('tem_dobra', e.target.checked)} /> Tem dobra
          </label>
          <label title="Produzido continuamente, sem precisar de planejamento — não entra na Lista de Falta nem nas OPs combinadas">
            <input type="checkbox" checked={!!form.producao_continua}
              onChange={e => set('producao_continua', e.target.checked)} /> Produção contínua (não planejar)
          </label>
        </div>

        <button onClick={salvar} disabled={salvando}
          style={{ background: '#000000', color: '#fff', border: 'none', borderRadius: 6,
            padding: '6px 14px', fontWeight: 700, cursor: 'pointer', marginBottom: 16 }}>
          {salvando ? 'Salvando...' : 'Salvar cadastro'}
        </button>

        <hr />
        <h4>Prazos por etapa</h4>
        <PrazosEtapa codigo={item.codigo} />

        {temComposicao && (
          <>
            <hr />
            <h4>Composição (BOM)</h4>
            <ComposicaoBom kitCodigo={item.codigo} />
          </>
        )}
      </div>
    </div>
  );
}

function TabItens() {
  const [itens, setItens] = useState([]);
  const [busca, setBusca] = useState('');
  const [loading, setLoading] = useState(false);
  const [editando, setEditando] = useState(null);
  const [semComposicao, setSemComposicao] = useState([]);
  const [soSemComposicao, setSoSemComposicao] = useState(false);

  const carregar = async (filtroBusca = busca) => {
    setLoading(true);
    try { setItens(await api(`/api/itens${filtroBusca ? `?busca=${encodeURIComponent(filtroBusca)}` : ''}`)); }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  const carregarSemComposicao = async () => {
    try { setSemComposicao(await api('/api/kits_sem_composicao')); }
    catch (e) { console.error(e); }
  };

  useEffect(() => { carregar(); carregarSemComposicao(); }, []);

  const codigosSemComposicao = new Set(semComposicao.map(i => i.codigo));
  const [filtroTipo, setFiltroTipo] = useState('');
  const [filtroAcabamento, setFiltroAcabamento] = useState('');
  const dadosFiltrados = (soSemComposicao ? itens.filter(i => codigosSemComposicao.has(i.codigo)) : itens)
    .filter(i => !filtroTipo || i.tipo === filtroTipo)
    .filter(i => !filtroAcabamento || i.acabamento === filtroAcabamento);
  const { dadosOrdenados: dados, sortKey, sortDir, ordenar } = useSort(dadosFiltrados, 'descricao');
  const tiposDisponiveis = [...new Set(itens.map(i => i.tipo).filter(Boolean))].sort();
  const acabamentosDisponiveis = [...new Set(itens.map(i => i.acabamento).filter(Boolean))].sort();

  const fecharModal = () => setEditando(null);
  const aoSalvar = () => { fecharModal(); carregar(); carregarSemComposicao(); };

  return (
    <section>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 12, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0 }}>Itens, Kits e Transformas</h2>
        <input
          placeholder="Buscar código/descrição..."
          value={busca}
          onChange={e => setBusca(e.target.value)}
          onKeyDown={e => e.key === 'Enter' && carregar()}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC', width: 220 }}
        />
        <button onClick={() => carregar()}>Buscar</button>
        <select value={filtroTipo} onChange={e => setFiltroTipo(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC' }}>
          <option value="">Todos os tipos</option>
          {tiposDisponiveis.map(t => <option key={t} value={t}>{t}</option>)}
        </select>
        <select value={filtroAcabamento} onChange={e => setFiltroAcabamento(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC' }}>
          <option value="">Todos os acabamentos</option>
          {acabamentosDisponiveis.map(a => <option key={a} value={a}>{a}</option>)}
        </select>
        <button
          onClick={() => setSoSemComposicao(v => !v)}
          style={{
            marginLeft: 'auto', borderRadius: 999, padding: '4px 12px', fontSize: 12, cursor: 'pointer',
            border: '1px solid', borderColor: soSemComposicao ? '#8A2C0D' : '#E9B9A3',
            background: soSemComposicao ? '#8A2C0D' : '#FFE8D9',
            color: soSemComposicao ? '#fff' : '#8A2C0D', fontWeight: 600,
          }}
        >
          ⚠ Kits/Transformas sem composição ({semComposicao.length})
        </button>
      </div>

      {loading ? <p>Carregando...</p> : (
        <div style={{ overflowX: 'auto' }}>
          <table style={{ fontSize: 12 }}>
            <thead>
              <tr>
                {[
                  { key: 'codigo', label: 'Cód.' },
                  { key: 'descricao', label: 'Descrição' },
                  { key: 'tipo', label: 'Tipo' },
                  { key: 'politica', label: 'Política' },
                  { key: 'acabamento', label: 'Acabamento' },
                  { key: 'unidade', label: 'Un.' },
                ].map(c => (
                  <th key={c.key} onClick={() => ordenar(c.key)}
                    style={{ cursor: 'pointer', userSelect: 'none' }} title="Clique para ordenar">
                    {c.label}<SetaOrdenacao ativo={sortKey === c.key} dir={sortDir} />
                  </th>
                ))}
                <th></th>
              </tr>
            </thead>
            <tbody>
              {dados.map(item => (
                <tr key={item.codigo}
                  style={codigosSemComposicao.has(item.codigo)
                    ? { background: '#FFE8D9', borderLeft: '3px solid #E9B9A3' } : undefined}>
                  <td><strong>{item.codigo}</strong></td>
                  <td>{item.descricao}</td>
                  <td>{item.tipo}{codigosSemComposicao.has(item.codigo) ? ' ⚠' : ''}</td>
                  <td>{item.politica || '—'}</td>
                  <td>{item.acabamento || '—'}</td>
                  <td>{item.unidade || '—'}</td>
                  <td>
                    <button onClick={() => setEditando(item)}>Editar</button>
                  </td>
                </tr>
              ))}
              {dados.length === 0 && (
                <tr><td colSpan={7} style={{ color: '#5C6566', textAlign: 'center', padding: 12 }}>Nenhum item encontrado.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      {editando && (
        <ItemEditModal item={editando} onClose={fecharModal} onSaved={aoSalvar} />
      )}
    </section>
  );
}

// ─── Destinos de uma OP combinada (itens "iguais", acabamento diferente) ────
function DestinosOP({ opId, destinos, onAtualizar }) {
  const [data, setData] = useState(hoje());
  const [salvando, setSalvando] = useState(null); // `${item_codigo}:${etapa}:${sentido}` em andamento

  const registrar = async (destinoItemCodigo, etapa, sentido) => {
    const chave = `${destinoItemCodigo}:${etapa}:${sentido}`;
    setSalvando(chave);
    try {
      const resp = await fetch(`/api/ops/${opId}/evento`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ etapa, sentido, data, origem: 'manual', destino_item_codigo: destinoItemCodigo }),
      });
      const json = await resp.json();
      if (!resp.ok) throw new Error(json.detail || resp.statusText);
      await onAtualizar();
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setSalvando(null); }
  };

  const excluir = async (eventoId) => {
    if (!confirm('Excluir esse lançamento? Não dá pra desfazer.')) return;
    try {
      const resp = await fetch(`/api/ops/${opId}/evento/${eventoId}`, { method: 'DELETE' });
      if (!resp.ok) throw new Error((await resp.json()).detail || resp.statusText);
      await onAtualizar();
    } catch (e) { alert('Erro ao excluir: ' + e.message); }
  };

  return (
    <div style={{ marginTop: 16 }}>
      <h4>Destinos (item primitivo combinado)</h4>
      <p style={{ fontSize: 12, color: '#4D5556', marginTop: -4, marginBottom: 8 }}>
        Laminação/Dobra são da OP toda. A partir do banho, cada destino segue sozinho.
      </p>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10 }}>
        <strong style={{ fontSize: 13 }}>Data do evento</strong>
        <input type="date" value={data} onChange={e => setData(e.target.value)}
          style={{ padding: '3px 6px', borderRadius: 4, border: '1px solid #D9DCDC' }} />
      </div>
      {destinos.map(dest => (
        <div key={dest.item_codigo} style={{
          border: '1px solid #E3E6E6', borderRadius: 6, padding: '10px 12px', marginBottom: 8,
          background: dest.concluido ? '#E3F7EE' : '#fff',
        }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 6 }}>
            <span style={{ fontSize: 13 }}>
              <strong>{dest.item_codigo}</strong> — {dest.descricao} ({dest.acabamento})
            </span>
            <span style={{ textAlign: 'right' }}>
              <span style={{ fontSize: 13, fontWeight: 600 }}>{fmtNum(dest.quantidade)}</span>
              {(dest.quantidade_pedido > 0 || dest.quantidade_estoque > 0) && (
                <div style={{ fontSize: 10, color: '#4D5556' }}>
                  {dest.quantidade_pedido > 0 && <span>{fmtNum(dest.quantidade_pedido)} pedido</span>}
                  {dest.quantidade_pedido > 0 && dest.quantidade_estoque > 0 && ' · '}
                  {dest.quantidade_estoque > 0 && <span>{fmtNum(dest.quantidade_estoque)} estoque</span>}
                </div>
              )}
            </span>
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            {dest.roteiro.filter(et => et !== 'Laminação' && et !== 'Dobra').map(etapa => {
              const evAtual = dest.status_por_etapa?.[etapa];
              const sentidoAtual = evAtual?.sentido || null;
              const externo = etapa !== 'Finalização';
              return (
                <div key={etapa} style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                  <span style={{ fontSize: 11, color: '#4D5556' }}>{etapa}:</span>
                  {(externo ? ['envio', 'retorno'] : ['concluido']).map(sentido => {
                    const chave = `${dest.item_codigo}:${etapa}:${sentido}`;
                    const ativo = sentidoAtual === sentido;
                    return (
                      <button key={sentido}
                        onClick={() => registrar(dest.item_codigo, etapa, sentido)}
                        disabled={salvando === chave}
                        style={{
                          fontSize: 11, padding: '2px 8px', borderRadius: 4, cursor: 'pointer',
                          border: `1px solid ${ativo ? '#1E7A52' : '#D9DCDC'}`,
                          background: ativo ? '#1E7A52' : '#fff',
                          color: ativo ? '#fff' : '#000000', fontWeight: ativo ? 700 : 400,
                        }}>
                        {sentido}
                      </button>
                    );
                  })}
                  {evAtual?.evento_id && (
                    <button onClick={() => excluir(evAtual.evento_id)}
                      title="Excluir este lançamento"
                      style={{ border: 'none', background: 'none', color: '#8A2C0D', cursor: 'pointer', fontSize: 12, padding: '0 2px' }}>
                      ✕
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      ))}
    </div>
  );
}

// ─── Registrar Evento de OP ───────────────────────────────────────────────────
function RegistrarEventoOP({ opId, onSalvo, temDestinos = false }) {
  const [etapas, setEtapas] = useState(null); // [{etapa, externo, sentidoAtual}]
  const [data, setData] = useState(hoje());
  const [salvando, setSalvando] = useState(false);
  const [erro, setErro] = useState(null);

  // Carrega o roteiro + estado atual direto do backend ao montar
  useEffect(() => {
    if (!opId) return;
    api(`/api/ops/${opId}/status`)
      .then(d => {
        // Numa OP combinada, "Finalização" é sempre por destino (ver
        // DestinosOP) — registrar aqui, sem dizer qual destino, fica
        // ambíguo e não baixa a falta de ninguém. Só Laminação/Dobra
        // (compartilhadas) ficam disponíveis neste painel genérico.
        const roteiro = temDestinos
          ? (d.roteiro || []).filter(r => r.etapa === 'Laminação' || r.etapa === 'Dobra')
          : (d.roteiro || []);
        const itens = roteiro.map(r => ({
          etapa: r.etapa,
          externo: r.externo,
          sentidoAtual: d.status_por_etapa?.[r.etapa]?.sentido || null,
        }));
        setEtapas(itens);
      })
      .catch(e => setErro(e.message));
  }, [opId, temDestinos]);

  const registrar = async (etapa, sentido) => {
    setSalvando(true);
    setErro(null);
    try {
      const resp = await fetch(`/api/ops/${opId}/evento`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ etapa, sentido, data, origem: 'manual' }),
      });
      const json = await resp.json();
      if (!resp.ok) throw new Error(json.detail || resp.statusText);
      // Atualiza estado local sem recarregar tudo
      setEtapas(prev => prev.map(e =>
        e.etapa === etapa ? { ...e, sentidoAtual: sentido } : e
      ));
      onSalvo();
    } catch (e) {
      setErro(e.message);
    } finally {
      setSalvando(false);
    }
  };

  if (!etapas) return <p style={{ color: '#5C6566', fontSize: 13 }}>{erro ? `Erro: ${erro}` : 'Carregando roteiro...'}</p>;

  return (
    <div style={{ marginTop: 16 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10 }}>
        <strong style={{ fontSize: 14 }}>Registrar evento</strong>
        <input type="date" value={data} onChange={e => setData(e.target.value)}
          style={{ padding: '3px 8px', borderRadius: 4, border: '1px solid #D9DCDC', fontSize: 13 }} />
      </div>
      {erro && <p style={{ color: '#8A2C0D', fontSize: 12, marginBottom: 8 }}>Erro: {erro}</p>}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
        {etapas.map(({ etapa, externo, sentidoAtual }) => {
          const concluida = sentidoAtual === 'concluido';
          // Determina próximo botão disponível
          let botao = null;
          if (!sentidoAtual || sentidoAtual === 'iniciado') {
            botao = externo
              ? { label: 'Enviar', sentido: 'envio', cor: '#8A2C0D' }
              : { label: 'Concluir', sentido: 'concluido', cor: '#1E7A52' };
          } else if (sentidoAtual === 'envio') {
            botao = { label: 'Retornou', sentido: 'retorno', cor: '#000000' };
          } else if (sentidoAtual === 'retorno') {
            botao = { label: 'OK ✓', sentido: 'concluido', cor: '#1E7A52' };
          }
          const bgCard = concluida ? '#E3F7EE' : sentidoAtual === 'envio' ? '#FFE8D9' : sentidoAtual === 'retorno' ? '#EEF0F0' : sentidoAtual === 'iniciado' ? '#EEF0F0' : '#fff';
          const borderCard = concluida ? '#48D597' : sentidoAtual ? '#717C7D' : '#E3E6E6';
          return (
            <div key={etapa} style={{ background: bgCard, border: `1px solid ${borderCard}`, borderRadius: 8, padding: '10px 14px', minWidth: 140 }}>
              <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 6, color: concluida ? '#1E7A52' : '#000000' }}>
                {etapa} {concluida ? '✓' : sentidoAtual ? `(${sentidoAtual})` : ''}
              </div>
              {botao ? (
                <button
                  disabled={salvando}
                  onClick={() => registrar(etapa, botao.sentido)}
                  style={{ background: botao.cor, color: '#fff', border: 'none', borderRadius: 4,
                    padding: '5px 10px', cursor: salvando ? 'not-allowed' : 'pointer',
                    fontWeight: 600, fontSize: 12, width: '100%', opacity: salvando ? 0.7 : 1 }}>
                  {salvando ? '...' : botao.label}
                </button>
              ) : (
                <span style={{ fontSize: 11, color: '#5C6566' }}>concluída</span>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ─── OPs de Hoje ─────────────────────────────────────────────────────────────
// ─── Máquinas: trefila → cortadoras → laminadoras ────────────────────────────
const TIPOS_MAQUINA = [
  { tipo: 'trefila',    titulo: 'Trefila',     sub: 'toda a matéria-prima passa por ela' },
  { tipo: 'cortadora',  titulo: 'Cortadoras',  sub: '' },
  { tipo: 'laminadora', titulo: 'Laminadoras', sub: '' },
];
const BTN_PRETO = { background: '#000', color: '#fff', border: '1px solid #000', borderRadius: '0 10px 0 10px',
  padding: '8px 16px', fontWeight: 700, fontSize: 13, cursor: 'pointer' };
const BTN_CONTORNO = { background: '#fff', color: '#000', border: '1px solid #000', borderRadius: '0 10px 0 10px',
  padding: '8px 16px', fontWeight: 700, fontSize: 13, cursor: 'pointer' };
const BTN_VERDE = { background: '#48D597', color: '#000', border: '1px solid #48D597', borderRadius: '0 10px 0 10px',
  padding: '8px 16px', fontWeight: 700, fontSize: 13, cursor: 'pointer' };

function SelectMaquina({ valor, opcoes, onChange, carga, extra, disabled, width = 150 }) {
  return (
    <select value={valor ?? ''} disabled={disabled}
      onChange={e => onChange(e.target.value === '' ? null : Number(e.target.value))}
      onClick={e => e.stopPropagation()}
      style={{ padding: '4px 6px', borderRadius: 4, border: '1px solid #D9DCDC', fontSize: 13, width }}>
      <option value="">— sem —</option>
      {opcoes.map(m => {
        const n = (carga?.[m.id] || 0) + (extra?.[m.id] || 0);
        return <option key={m.id} value={m.id}>{m.nome} · {n} OP{n === 1 ? '' : 's'}</option>;
      })}
    </select>
  );
}

// Dashboard das máquinas
function TabMaquinas() {
  const [dados, setDados] = useState(null);
  const [loading, setLoading] = useState(false);
  const [gerenciar, setGerenciar] = useState(false);
  const [ordem, setOrdem] = useState({ chave: 'entrega', dir: 'asc' });
  const [busca, setBusca] = useState('');
  // "Iniciadas sem laminadora": a lista fica fixa durante o uso (a OP não some ao receber a máquina);
  // só muda ao clicar em Atualizar.
  const [semLista, setSemLista] = useState([]);
  const [vinc, setVinc] = useState({});
  const [distribuindo, setDistribuindo] = useState(false);

  const carregar = async (reiniciarLista = true) => {
    setLoading(true);
    try {
      const d = await api('/api/maquinas/painel');
      setDados(d);
      if (reiniciarLista) { setSemLista(d.sem_maquina); setVinc({}); }
    }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };
  useEffect(() => { carregar(true); }, []);

  const mover = async (op_id, tipo, mid) => {
    try {
      await api('/api/maquinas/atribuir', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ atribuicoes: [{ op_id, [tipo + '_id']: mid }] }) });
      carregar(false);
    } catch (e) { alert(e.message); }
  };

  const valorSem = (o, tipo) => (vinc[o.op_id] && (tipo + '_id') in vinc[o.op_id] ? vinc[o.op_id][tipo + '_id'] : o[tipo + '_id']) ?? null;
  const vincularSem = async (op_id, tipo, mid) => {
    try {
      await api('/api/maquinas/atribuir', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ atribuicoes: [{ op_id, [tipo + '_id']: mid }] }) });
      setVinc(prev => ({ ...prev, [op_id]: { ...prev[op_id], [tipo + '_id']: mid } }));
      carregar(false);
    } catch (e) { alert('Erro ao vincular: ' + e.message); }
  };
  // Preenche só o que falta (cortadora e laminadora), equilibrando as OPs entre as máquinas.
  const distribuirSem = async () => {
    const alvo = semLista.filter(o => !valorSem(o, 'cortadora') || !valorSem(o, 'laminadora'));
    if (alvo.length === 0) return;
    if (!confirm(`Distribuir automaticamente ${alvo.length} OP${alvo.length > 1 ? 's' : ''} entre as cortadoras e laminadoras ativas?\n\nSó entram as máquinas que ainda estão vazias; o que você já escolheu fica como está.`)) return;
    setDistribuindo(true);
    try {
      const r = await api('/api/maquinas/sugestao', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ op_ids: alvo.map(o => o.op_id) }) });
      const atribuicoes = [], novo = {};
      alvo.forEach(o => {
        const sg = r.sugestao[o.op_id]; if (!sg) return;
        const a = { op_id: o.op_id };
        if (!valorSem(o, 'cortadora') && sg.cortadora_id) a.cortadora_id = sg.cortadora_id;
        if (!valorSem(o, 'laminadora') && sg.laminadora_id) a.laminadora_id = sg.laminadora_id;
        if (Object.keys(a).length > 1) { atribuicoes.push(a); novo[o.op_id] = { ...vinc[o.op_id], ...a }; }
      });
      if (atribuicoes.length) {
        await api('/api/maquinas/atribuir', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ atribuicoes }) });
        setVinc(prev => ({ ...prev, ...novo }));
        carregar(false);
      }
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setDistribuindo(false); }
  };

  const baixar = async (url, nomeFallback) => {
    try {
      const resp = await fetch(url);
      if (!resp.ok) throw new Error(await resp.text());
      const blob = await resp.blob();
      const m = /filename="([^"]+)"/.exec(resp.headers.get('Content-Disposition') || '');
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob); a.download = m ? m[1] : nomeFallback; a.click();
      URL.revokeObjectURL(a.href);
    } catch (e) { alert('Erro ao gerar a folha: ' + e.message); }
  };

  if (!dados) return <section><h2>Máquinas</h2><p>{loading ? 'Carregando…' : ''}</p></section>;
  const por = (t) => dados.maquinas.filter(m => m.tipo === t);
  const ativas = (t) => por(t).filter(m => m.ativa);
  const ocupadas = (t) => ativas(t).filter(m => m.total_ops > 0).length;

  const Kpi = ({ valor, rotulo, destaque }) => (
    <div style={{ background: destaque ? '#FFE8D9' : '#F4F5F5', borderRadius: '0 10px 0 10px', padding: '12px 16px', minWidth: 170 }}>
      <div style={{ fontSize: 28, fontWeight: 900, color: destaque ? '#8A2C0D' : '#000' }}>{valor}</div>
      <div style={{ fontSize: 12, color: '#4D5556' }}>{rotulo}</div>
    </div>
  );

  const COLS_OPS = [
    { k: 'op_id', l: 'OP' },
    { k: 'descricao', l: 'Item' },
    { k: 'quantidade', l: 'Qtd', dir: 'right' },
    { k: 'entrega', l: 'Entrega' },
    { k: 'atribuida_em', l: 'Na máquina desde' },
    { k: 'situacao', l: 'Situação' },
  ];
  const situacaoOp = (o) => (o.laminacao_iniciada ? 'Em laminação' : 'A iniciar');
  const clicarOrdem = (k) => setOrdem(o => (o.chave === k ? { chave: k, dir: o.dir === 'asc' ? 'desc' : 'asc' } : { chave: k, dir: 'asc' }));

  // filtra pela busca e ordena (vazios sempre por último, em qualquer direção)
  const preparar = (ops) => {
    const q = busca.trim().toLowerCase();
    const lista = ops.map(o => ({ ...o, situacao: situacaoOp(o) })).filter(o => !q ||
      String(o.op_id).includes(q) || String(o.item_codigo || '').includes(q) ||
      (o.descricao || '').toLowerCase().includes(q));
    const f = ordem.dir === 'asc' ? 1 : -1;
    return lista.sort((x, y) => {
      const vx = x[ordem.chave], vy = y[ordem.chave];
      const nx = vx == null || vx === '', ny = vy == null || vy === '';
      if (nx && ny) return x.op_id - y.op_id;
      if (nx) return 1;
      if (ny) return -1;
      const c = (typeof vx === 'number' && typeof vy === 'number') ? vx - vy
        : String(vx).localeCompare(String(vy), 'pt-BR', { numeric: true, sensitivity: 'base' });
      return c !== 0 ? c * f : x.op_id - y.op_id;
    });
  };

  const Cartao = ({ m }) => {
    const outras = ativas(m.tipo).filter(x => x.id !== m.id);
    const ops = preparar(m.ops);
    const th = { padding: '4px 6px', fontSize: 11, textAlign: 'left', cursor: 'pointer', userSelect: 'none',
      color: '#4D5556', borderBottom: '1px solid #D9DCDC', whiteSpace: 'nowrap', background: 'transparent' };
    const td = { padding: '5px 6px', fontSize: 12, borderTop: '1px solid #EEF0F0', verticalAlign: 'middle' };
    return (
      <div style={{ border: '1px solid #D9DCDC', borderRadius: '0 18px 0 18px', padding: 14,
        background: m.ativa ? '#fff' : '#F4F5F5', opacity: m.ativa ? 1 : 0.6 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6, flexWrap: 'wrap' }}>
          <strong style={{ fontSize: 15 }}>{m.nome}</strong>
          {!m.ativa && <Selo tipo="neutro">desativada</Selo>}
          <span style={{ marginLeft: 'auto', fontSize: 12, color: '#4D5556' }}>
            {m.total_ops === 0 ? 'livre' : `${m.total_ops} OP${m.total_ops > 1 ? 's' : ''} · ${fmtNum(m.total_quantidade)} pç`}
          </span>
          {m.total_ops > 0 && (
            <button style={{ ...BTN_CONTORNO, padding: '3px 10px', fontSize: 12 }}
              onClick={() => baixar(`/api/maquinas/${m.id}/folha`, `folha_${m.nome}.xlsx`)}
              title={`Gerar a folha de OPs da ${m.nome}`}>
              Imprimir folha
            </button>
          )}
        </div>
        <div style={{ height: 4, background: '#E3E6E6', marginBottom: 8 }}>
          <div style={{ height: 4, background: m.total_ops === 0 ? '#E3E6E6' : '#48D597',
            width: `${Math.min(100, m.total_ops * 20)}%` }} />
        </div>
        {m.ops.length === 0 ? <div style={{ fontSize: 12, color: '#717C7D' }}>Nenhuma OP</div>
          : ops.length === 0 ? <div style={{ fontSize: 12, color: '#717C7D' }}>Nenhuma OP com “{busca}”</div> : (
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead>
                <tr>
                  {COLS_OPS.map(c => (
                    <th key={c.k} onClick={() => clicarOrdem(c.k)} style={{ ...th, textAlign: c.dir || 'left' }}
                      title="Clique para ordenar">
                      {c.l}<SetaOrdenacao ativo={ordem.chave === c.k} dir={ordem.dir} />
                    </th>
                  ))}
                  {m.tipo !== 'trefila' && <th style={{ ...th, cursor: 'default' }} />}
                </tr>
              </thead>
              <tbody>
                {ops.map(o => (
                  <tr key={o.op_id}>
                    <td style={{ ...td, fontWeight: 700 }}>{o.op_id}</td>
                    <td style={{ ...td, maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                      title={`${o.item_codigo ? o.item_codigo + ' · ' : ''}${o.descricao}`}>{o.descricao}</td>
                    <td style={{ ...td, textAlign: 'right' }}>{fmtNum(o.quantidade)}</td>
                    <td style={{ ...td, whiteSpace: 'nowrap', color: o.entrega && o.entrega < hoje() ? '#8A2C0D' : '#4D5556',
                      fontWeight: o.entrega && o.entrega < hoje() ? 700 : 400 }}>{o.entrega ? fmtData(o.entrega) : '—'}</td>
                    <td style={{ ...td, whiteSpace: 'nowrap', color: '#4D5556' }}>{o.atribuida_em ? fmtData(o.atribuida_em.slice(0, 10)) : '—'}</td>
                    <td style={{ ...td, whiteSpace: 'nowrap' }}>
                      <span style={{ color: o.laminacao_iniciada ? '#1E7A52' : '#4D5556', fontWeight: o.laminacao_iniciada ? 700 : 400 }}>{o.situacao}</span>
                    </td>
                    {m.tipo !== 'trefila' && (
                      <td style={td}>
                        <select value="" onChange={e => { if (e.target.value) mover(o.op_id, m.tipo, e.target.value === 'x' ? null : Number(e.target.value)); }}
                          style={{ width: 24, padding: 0, border: '1px solid #D9DCDC', borderRadius: 4, fontSize: 12 }} title="Mover ou tirar da máquina">
                          <option value="">⋯</option>
                          {outras.map(x => <option key={x.id} value={x.id}>Mover p/ {x.nome}</option>)}
                          <option value="x">Tirar desta máquina</option>
                        </select>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    );
  };

  return (
    <section>
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', marginBottom: 14, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0 }}>Máquinas</h2>
        <button style={BTN_CONTORNO} onClick={() => carregar(true)}>Atualizar</button>
        <button style={BTN_CONTORNO} onClick={() => setGerenciar(true)}>Gerenciar máquinas</button>
        <button style={BTN_VERDE} onClick={() => baixar('/api/maquinas/folhas', 'folhas_maquinas.xlsx')}
          title="Um Excel com uma aba por cortadora e laminadora que tem OPs">
          Folhas de todas as máquinas
        </button>
      </div>
      <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', marginBottom: 20 }}>
        <Kpi valor={dados.totais.ops_em_maquina} rotulo="OPs em máquina" />
        <Kpi valor={`${ocupadas('cortadora')}/${ativas('cortadora').length}`} rotulo="cortadoras ocupadas" />
        <Kpi valor={`${ocupadas('laminadora')}/${ativas('laminadora').length}`} rotulo="laminadoras ocupadas" />
        <Kpi valor={dados.totais.sem_maquina} rotulo="OPs iniciadas sem laminadora" destaque={dados.totais.sem_maquina > 0} />
      </div>

      <div style={{ display: 'flex', gap: 10, alignItems: 'center', marginBottom: 16, flexWrap: 'wrap' }}>
        <input placeholder="Buscar OP / item / descrição…" value={busca} onChange={e => setBusca(e.target.value)}
          style={{ padding: '6px 10px', borderRadius: 4, border: '1px solid #D9DCDC', width: 240, fontSize: 13 }} />
        <label style={{ fontSize: 12, color: '#4D5556', display: 'flex', alignItems: 'center', gap: 6 }}>
          Ordenar por
          <select value={ordem.chave} onChange={e => setOrdem(o => ({ ...o, chave: e.target.value }))}
            style={{ padding: '5px 8px', borderRadius: 4, border: '1px solid #D9DCDC', fontSize: 13 }}>
            {COLS_OPS.map(c => <option key={c.k} value={c.k}>{c.l}</option>)}
          </select>
        </label>
        <button style={{ ...BTN_CONTORNO, padding: '5px 12px' }}
          onClick={() => setOrdem(o => ({ ...o, dir: o.dir === 'asc' ? 'desc' : 'asc' }))}
          title="Inverter a ordem">
          {ordem.dir === 'asc' ? 'Crescente ▲' : 'Decrescente ▼'}
        </button>
        <span style={{ fontSize: 12, color: '#717C7D' }}>Vale para todas as máquinas; também dá para clicar no cabeçalho da lista.</span>
      </div>

      {TIPOS_MAQUINA.map(t => (
        <div key={t.tipo} style={{ marginBottom: 24 }}>
          <h3 style={{ margin: '0 0 8px' }}>{t.titulo}{t.sub && <span style={{ fontSize: 12, fontWeight: 400, color: '#4D5556', marginLeft: 8 }}>{t.sub}</span>}</h3>
          <div style={{ display: 'grid', gap: 12,
            gridTemplateColumns: t.tipo === 'trefila' ? '1fr' : 'repeat(auto-fill, minmax(460px, 1fr))' }}>
            {por(t.tipo).filter(m => m.ativa || m.total_ops > 0).map(m => <Cartao key={m.id} m={m} />)}
          </div>
        </div>
      ))}

      {semLista.length > 0 && (() => {
        const lista = preparar(semLista);
        const carga = Object.fromEntries(dados.maquinas.map(m => [m.id, m.total_ops]));
        const pend = semLista.filter(o => !valorSem(o, 'laminadora')).length;
        const thS = { cursor: 'pointer', userSelect: 'none' };
        const cab = (k, l, extra) => (
          <th style={{ ...thS, ...extra }} onClick={() => clicarOrdem(k)} title="Clique para ordenar">
            {l}<SetaOrdenacao ativo={ordem.chave === k} dir={ordem.dir} />
          </th>
        );
        return (
          <div style={{ marginBottom: 24 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', margin: '0 0 6px' }}>
              <h3 style={{ margin: 0, color: pend > 0 ? '#8A2C0D' : '#1E7A52' }}>
                Iniciadas sem laminadora ({pend} pendente{pend === 1 ? '' : 's'} de {semLista.length})
              </h3>
              <button style={BTN_VERDE} disabled={distribuindo || pend === 0 && semLista.every(o => valorSem(o, 'cortadora'))}
                onClick={distribuirSem}
                title="Preenche cortadora e laminadora das OPs que ainda estão sem máquina, equilibrando a carga">
                {distribuindo ? 'Distribuindo…' : 'Distribuir automaticamente'}
              </button>
            </div>
            <p style={{ fontSize: 12, color: '#4D5556', margin: '0 0 8px' }}>
              A folha foi impressa sem vincular, ou a OP é anterior ao controle de máquinas. Escolha a cortadora e a laminadora de cada OP:
              o vínculo é salvo na hora, e a OP continua nesta lista (com ✓) até você clicar em Atualizar.
            </p>
            <div style={{ overflowX: 'auto' }}>
              <table>
                <thead><tr>
                  {cab('op_id', 'OP')}{cab('descricao', 'Item')}{cab('quantidade', 'Qtd', { textAlign: 'right' })}{cab('entrega', 'Entrega')}
                  <th>Cortadora</th><th>Laminadora</th><th />
                </tr></thead>
                <tbody>
                  {lista.map(o => {
                    const feita = !!valorSem(o, 'laminadora');
                    return (
                      <tr key={o.op_id} style={{ background: feita ? '#EAF8F1' : undefined }}>
                        <td><strong>{o.op_id}</strong></td><td>{o.descricao}</td>
                        <td style={{ textAlign: 'right' }}>{fmtNum(o.quantidade)}</td>
                        <td style={{ color: o.entrega && o.entrega < hoje() ? '#8A2C0D' : undefined }}>{o.entrega ? fmtData(o.entrega) : '—'}</td>
                        <td><SelectMaquina valor={valorSem(o, 'cortadora')} opcoes={ativas('cortadora')} carga={carga} width={140}
                          onChange={v => vincularSem(o.op_id, 'cortadora', v)} /></td>
                        <td><SelectMaquina valor={valorSem(o, 'laminadora')} opcoes={ativas('laminadora')} carga={carga}
                          onChange={v => vincularSem(o.op_id, 'laminadora', v)} /></td>
                        <td style={{ color: '#1E7A52', fontWeight: 700 }}>{feita ? '✓' : ''}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        );
      })()}
      {gerenciar && <ModalGerenciarMaquinas maquinas={dados.maquinas} onFechar={() => { setGerenciar(false); carregar(true); }} />}
    </section>
  );
}

function ModalGerenciarMaquinas({ maquinas, onFechar }) {
  const [lista, setLista] = useState(maquinas.map(m => ({ id: m.id, tipo: m.tipo, nome: m.nome, ativa: m.ativa })));
  const atualizar = async (id, campos) => {
    try {
      await api(`/api/maquinas/${id}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(campos) });
      setLista(l => l.map(m => m.id === id ? { ...m, ...campos } : m));
    } catch (e) { alert(e.message); }
  };
  const nova = async (tipo) => {
    const nome = prompt(`Nome da nova ${tipo}:`); if (!nome) return;
    try {
      const m = await api('/api/maquinas', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ tipo, nome }) });
      setLista(l => [...l, m]);
    } catch (e) { alert(e.message); }
  };
  return (
    <div style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.5)', display: 'flex',
      alignItems: 'center', justifyContent: 'center', zIndex: 100 }} onClick={onFechar}>
      <div style={{ background: '#fff', borderRadius: '0 18px 0 18px', padding: 24, width: 560, maxWidth: '95vw',
        maxHeight: '88vh', overflowY: 'auto' }} onClick={e => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 10 }}>
          <h3 style={{ margin: 0 }}>Gerenciar máquinas</h3>
          <button onClick={onFechar} style={{ border: 'none', background: 'none', fontSize: 18, cursor: 'pointer' }}>✕</button>
        </div>
        <p style={{ fontSize: 12, color: '#4D5556', margin: '0 0 12px' }}>
          Renomeie ou desative uma máquina parada (ela deixa de ser sugerida; as OPs dela continuam visíveis).
        </p>
        {TIPOS_MAQUINA.map(t => (
          <div key={t.tipo} style={{ marginBottom: 16 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 6 }}>
              <strong>{t.titulo}</strong>
              {t.tipo !== 'trefila' && <button style={{ ...BTN_CONTORNO, padding: '3px 10px', fontSize: 12 }} onClick={() => nova(t.tipo)}>+ Adicionar</button>}
            </div>
            {lista.filter(m => m.tipo === t.tipo).map(m => (
              <div key={m.id} style={{ display: 'flex', gap: 10, alignItems: 'center', padding: '3px 0' }}>
                <input defaultValue={m.nome} style={{ flex: 1, padding: '4px 8px', border: '1px solid #D9DCDC', borderRadius: 4 }}
                  onBlur={e => { const v = e.target.value.trim(); if (v && v !== m.nome) atualizar(m.id, { nome: v }); }} />
                <label style={{ fontSize: 12, display: 'flex', gap: 4, alignItems: 'center' }}>
                  <input type="checkbox" checked={m.ativa} disabled={t.tipo === 'trefila'}
                    onChange={e => atualizar(m.id, { ativa: e.target.checked })} /> ativa
                </label>
              </div>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

function TabOPsHoje() {
  const [ops, setOps] = useState([]);
  const [loading, setLoading] = useState(false);
  const [selecionados, setSelecionados] = useState(new Set());
  const [gerandoPdf, setGerandoPdf] = useState(false);
  const [dataFiltro, setDataFiltro] = useState(hoje());
  const [filtro, setFiltro] = useState('');
  const [filtroAcabamento, setFiltroAcabamento] = useState('');

  useEffect(() => { carregar(dataFiltro); }, [dataFiltro]);

  const carregar = async (data) => {
    setLoading(true);
    setSelecionados(new Set());
    try { setOps(await api(`/api/ops/hoje?data=${data}`)); }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  const toggle = (id) => setSelecionados(prev => {
    const n = new Set(prev); n.has(id) ? n.delete(id) : n.add(id); return n;
  });
  const acabamentosDisponiveis = [...new Set(ops.map(o => o.acabamento).filter(Boolean))].sort();

  const filtradoBusca = ops.filter(op =>
    (!filtro ||
      String(op.op_id).includes(filtro) ||
      String(op.item_codigo).includes(filtro) ||
      (op.descricao || '').toLowerCase().includes(filtro.toLowerCase())
    )
    && (!filtroAcabamento || op.acabamento === filtroAcabamento)
  );

  const { dadosOrdenados: filtrado, sortKey, sortDir, ordenar } = useSort(filtradoBusca);

  const toggleTodos = () =>
    setSelecionados(selecionados.size === filtrado.length ? new Set() : new Set(filtrado.map(o => o.op_id)));

  // Máquinas: cada OP recebe cortadora e laminadora aqui mesmo (a trefila entra sozinha).
  const [maquinas, setMaquinas] = useState([]);
  const [carga, setCarga] = useState({});
  const [sugerindo, setSugerindo] = useState(false);
  const cortadoras = maquinas.filter(m => m.tipo === 'cortadora' && m.ativa);
  const laminadoras = maquinas.filter(m => m.tipo === 'laminadora' && m.ativa);

  const carregarMaquinas = async () => {
    try {
      const p = await api('/api/maquinas/painel');
      setMaquinas(p.maquinas);
      setCarga(Object.fromEntries(p.maquinas.map(m => [m.id, m.total_ops])));
    } catch (e) { /* o vínculo é opcional; a tela segue funcionando */ }
  };
  useEffect(() => { carregarMaquinas(); }, []);

  const salvarMaquinas = async (atribuicoes) => {
    await api('/api/maquinas/atribuir', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ atribuicoes }) });
    carregarMaquinas();
  };

  const mudarMaquina = async (op_id, tipo, mid) => {
    const campo = tipo + '_id';
    const anterior = ops.find(o => o.op_id === op_id)?.[campo] ?? null;
    setOps(prev => prev.map(o => o.op_id === op_id ? { ...o, [campo]: mid } : o));
    try { await salvarMaquinas([{ op_id, [campo]: mid }]); }
    catch (e) {
      setOps(prev => prev.map(o => o.op_id === op_id ? { ...o, [campo]: anterior } : o));
      alert('Erro ao vincular: ' + e.message);
    }
  };

  // Preenche só o que está vazio, equilibrando as OPs entre as máquinas.
  const sugerirMaquinas = async () => {
    const alvo = selecionados.size > 0 ? filtrado.filter(o => selecionados.has(o.op_id)) : filtrado;
    if (alvo.length === 0) return;
    setSugerindo(true);
    try {
      const r = await api('/api/maquinas/sugestao', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ op_ids: alvo.map(o => o.op_id) }) });
      const atribuicoes = [];
      const novo = {};
      alvo.forEach(o => {
        const s = r.sugestao[o.op_id]; if (!s) return;
        const a = { op_id: o.op_id };
        if (!o.cortadora_id && s.cortadora_id) a.cortadora_id = s.cortadora_id;
        if (!o.laminadora_id && s.laminadora_id) a.laminadora_id = s.laminadora_id;
        if (Object.keys(a).length > 1) { atribuicoes.push(a); novo[o.op_id] = a; }
      });
      if (atribuicoes.length) {
        await salvarMaquinas(atribuicoes);
        setOps(prev => prev.map(o => novo[o.op_id] ? { ...o, ...novo[o.op_id] } : o));
      }
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setSugerindo(false); }
  };

  const limparMaquinas = async () => {
    const alvo = (selecionados.size > 0 ? filtrado.filter(o => selecionados.has(o.op_id)) : filtrado)
      .filter(o => o.cortadora_id || o.laminadora_id);
    if (alvo.length === 0) return;
    if (!confirm(`Tirar o vínculo de máquinas de ${alvo.length} OP${alvo.length > 1 ? 's' : ''}?`)) return;
    try {
      await salvarMaquinas(alvo.map(o => ({ op_id: o.op_id, cortadora_id: null, laminadora_id: null })));
      const ids = new Set(alvo.map(o => o.op_id));
      setOps(prev => prev.map(o => ids.has(o.op_id) ? { ...o, cortadora_id: null, laminadora_id: null } : o));
    } catch (e) { alert('Erro: ' + e.message); }
  };

  const gerarPDF = async () => {
    const alvo = selecionados.size > 0 ? filtrado.filter(o => selecionados.has(o.op_id)) : filtrado;
    if (alvo.length === 0) return;
    const semC = alvo.filter(o => !o.cortadora_id).length;
    const semL = alvo.filter(o => !o.laminadora_id).length;
    if ((semC > 0 || semL > 0) &&
        !confirm(`${semC} OP${semC === 1 ? '' : 's'} sem cortadora e ${semL} sem laminadora.\n\nGerar o Excel mesmo assim? (use "Sugerir máquinas" para preencher)`)) return;
    await executarGeracao(alvo.map(o => o.op_id));
  };

  const executarGeracao = async (ids) => {
    setGerandoPdf(true);
    try {
      // 1. Gera e baixa o Excel (já com as máquinas vinculadas)
      const resp = await fetch('/api/ops/folha-pdf', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ op_ids: ids, data: dataFiltro }),
      });
      if (!resp.ok) throw new Error(await resp.text());
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = `folha_producao_${dataFiltro}.xlsx`; a.click();
      URL.revokeObjectURL(url);
      // 2. Auto-inicia as OPs da folha
      const r = await api('/api/ops/iniciar-lote', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ op_ids: ids }),
      });
      if (r.iniciadas > 0) {
        carregar(dataFiltro);
        carregarMaquinas();
      }
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setGerandoPdf(false); }
  };

  const todosMarcados = filtrado.length > 0 && selecionados.size === filtrado.length;

  return (
    <section>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 14, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0 }}>OPs para Iniciar</h2>
        <input type="date" value={dataFiltro} onChange={e => setDataFiltro(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC', fontSize: 14 }} />
        {dataFiltro !== hoje() && (
          <button onClick={() => setDataFiltro(hoje())} style={{ fontSize: 12, color: '#000000' }}>
            Voltar para hoje
          </button>
        )}
        <input
          placeholder="Buscar OP/item/descrição..."
          value={filtro}
          onChange={e => setFiltro(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC', width: 200 }}
        />
        <select value={filtroAcabamento} onChange={e => setFiltroAcabamento(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC' }}>
          <option value="">Todos os acabamentos</option>
          {acabamentosDisponiveis.map(a => <option key={a} value={a}>{a}</option>)}
        </select>
        <span style={{ background: '#EEF0F0', color: '#000000', borderRadius: 999,
          padding: '2px 10px', fontSize: 13, fontWeight: 600 }}>
          {filtrado.length} OPs
        </span>
        <button onClick={() => { carregar(dataFiltro); carregarMaquinas(); }}>Atualizar</button>
        <button style={BTN_VERDE} disabled={sugerindo || filtrado.length === 0} onClick={sugerirMaquinas}
          title="Preenche cortadora e laminadora das OPs que estão sem máquina, equilibrando a carga">
          {sugerindo ? 'Sugerindo…' : `Sugerir máquinas${selecionados.size > 0 ? ` (${selecionados.size})` : ''}`}
        </button>
        <button style={BTN_CONTORNO} disabled={filtrado.length === 0} onClick={limparMaquinas}>Limpar máquinas</button>
        <button
          onClick={gerarPDF}
          disabled={gerandoPdf || filtrado.length === 0}
          style={{ background: '#8A2C0D', color: '#fff', border: 'none',
            borderRadius: 6, padding: '7px 16px', cursor: 'pointer',
            fontWeight: 700, fontSize: 14, marginLeft: 'auto' }}
        >
          {gerandoPdf ? 'Gerando...' : `Gerar Excel${selecionados.size > 0 ? ` (${selecionados.size})` : ' (todas)'}`}
        </button>
      </div>
      {filtrado.length > 0 && (
        <p style={{ fontSize: 12, color: '#4D5556', marginBottom: 8 }}>
          Escolha a cortadora e a laminadora de cada OP (a trefila entra sozinha). O vínculo é salvo na hora e sai no Excel;
          ao gerar o Excel, as OPs são iniciadas no sistema.
        </p>
      )}

      {loading ? <p>Carregando...</p> : filtrado.length === 0 ? (
        <div style={{ textAlign: 'center', padding: 40, color: '#4D5556' }}>
          <div style={{ fontSize: 48 }}>✓</div>
          <p>Nenhuma OP programada até {fmtData(dataFiltro)}.</p>
        </div>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table>
            <thead>
              <tr>
                <th style={{ width: 36 }}>
                  <input type="checkbox" checked={todosMarcados} onChange={toggleTodos} />
                </th>
                {[
                  { key: 'op_id', label: 'OP' },
                  { key: 'item_codigo', label: 'Cód. Item' },
                  { key: 'descricao', label: 'Descrição' },
                  { key: 'quantidade', label: 'Qtd' },
                  { key: 'acabamento', label: 'Acabamento' },
                  { key: 'data_inicio', label: 'Início (1ª etapa)' },
                  { key: 'data_fim_etapa', label: 'Prazo 1ª etapa' },
                ].map(c => (
                  <th key={c.key} onClick={() => ordenar(c.key)}
                    style={{ cursor: 'pointer', userSelect: 'none' }} title="Clique para ordenar">
                    {c.label}<SetaOrdenacao ativo={sortKey === c.key} dir={sortDir} />
                  </th>
                ))}
                <th>Cortadora</th>
                <th>Laminadora</th>
              </tr>
            </thead>
            <tbody>
              {filtrado.map(op => (
                <tr key={op.op_id}
                  onClick={() => toggle(op.op_id)}
                  style={{ cursor: 'pointer',
                    background: selecionados.has(op.op_id) ? '#EEF0F0' : undefined,
                    borderLeft: selecionados.has(op.op_id) ? '3px solid #000000' : '3px solid transparent' }}
                >
                  <td onClick={e => e.stopPropagation()}>
                    <input type="checkbox" checked={selecionados.has(op.op_id)}
                      onChange={() => toggle(op.op_id)} />
                  </td>
                  <td><strong>{op.op_id}</strong></td>
                  <td>{op.item_codigo}</td>
                  <td>{op.descricao}</td>
                  <td>{fmtNum(op.quantidade)}</td>
                  <td>{op.acabamento || '—'}</td>
                  <td>
                    <span style={{ color: op.data_inicio < hoje() ? '#8A2C0D' : '#1E7A52', fontWeight: 600 }}>
                      {fmtData(op.data_inicio)}
                      {op.data_inicio < hoje() ? ' ⚠ atrasado' : op.data_inicio === hoje() ? ' ← hoje' : ''}
                    </span>
                  </td>
                  <td style={{ color: '#4D5556', fontSize: 13 }}>{fmtData(op.data_fim_etapa)}</td>
                  <td onClick={e => e.stopPropagation()}>
                    <SelectMaquina valor={op.cortadora_id} opcoes={cortadoras} carga={carga} width={140}
                      onChange={v => mudarMaquina(op.op_id, 'cortadora', v)} />
                  </td>
                  <td onClick={e => e.stopPropagation()}>
                    <SelectMaquina valor={op.laminadora_id} opcoes={laminadoras} carga={carga} width={150}
                      onChange={v => mudarMaquina(op.op_id, 'laminadora', v)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// ─── Folhas de Processo Externo ──────────────────────────────────────────────
const PROCESSOS_EXTERNOS = [
  { key: 'dobra',          label: 'Dobra',            icone: '', cor: '#000000' },
  { key: 'zincagem-bicro', label: 'Zincagem / Bicro', icone: '', cor: '#1E7A52' },
];

function TabFolhasProcesso() {
  const [processoAtivo, setProcessoAtivo] = useState('dobra');
  const [fila, setFila] = useState([]);
  const [loading, setLoading] = useState(false);
  const [selecionados, setSelecionados] = useState(new Set());
  const [gerandoPdf, setGerandoPdf] = useState(false);
  const [filtro, setFiltro] = useState('');

  useEffect(() => { carregarFila(processoAtivo); }, [processoAtivo]);

  const carregarFila = async (proc) => {
    setLoading(true); setSelecionados(new Set());
    try {
      const d = await api(`/api/ops/fila/${proc}`);
      setFila(d.ops || []);
    } catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  const filaFiltradaBusca = fila.filter(op =>
    !filtro ||
    String(op.op_id).includes(filtro) ||
    String(op.item_codigo).includes(filtro) ||
    (op.descricao || '').toLowerCase().includes(filtro.toLowerCase())
  );

  const { dadosOrdenados: filaFiltrada, sortKey, sortDir, ordenar } = useSort(filaFiltradaBusca);

  // Chave única por linha: uma OP combinada pode ter 2 destinos (ex: um pra
  // Zincagem, outro pra Bicro) com o MESMO op_id — usar só op_id na seleção
  // faria marcar os dois ao clicar em um só.
  const chaveLinha = (op) => `${op.op_id}:${op.item_codigo}`;

  const toggle = (chave) => setSelecionados(prev => {
    const n = new Set(prev); n.has(chave) ? n.delete(chave) : n.add(chave); return n;
  });
  const toggleTodos = () =>
    setSelecionados(selecionados.size === filaFiltrada.length ? new Set() : new Set(filaFiltrada.map(chaveLinha)));

  const gerarPDF = async () => {
    const linhasSelecionadas = selecionados.size > 0
      ? filaFiltrada.filter(o => selecionados.has(chaveLinha(o)))
      : filaFiltrada;
    if (linhasSelecionadas.length === 0) return;
    const itens = linhasSelecionadas.map(o => ({
      op_id: o.op_id, item_codigo: o.destino ? o.item_codigo : null,
    }));
    setGerandoPdf(true);
    try {
      const resp = await fetch(`/api/ops/folha-pdf/${processoAtivo}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ itens, data: hoje() }),
      });
      if (!resp.ok) throw new Error(await resp.text());
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `folha_${processoAtivo}_${hoje()}.xlsx`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setGerandoPdf(false); }
  };

  const proc = PROCESSOS_EXTERNOS.find(p => p.key === processoAtivo);
  const todosMarcados = filaFiltrada.length > 0 && selecionados.size === filaFiltrada.length;

  return (
    <section>
      <h2 style={{ marginBottom: 12 }}>Folhas de Processo Externo</h2>

      {/* Seletores de processo */}
      <div style={{ display: 'flex', gap: 8, marginBottom: 20, flexWrap: 'wrap' }}>
        {PROCESSOS_EXTERNOS.map(p => (
          <button key={p.key}
            onClick={() => setProcessoAtivo(p.key)}
            style={{
              padding: '8px 18px', borderRadius: 8, border: '2px solid',
              borderColor: processoAtivo === p.key ? p.cor : '#E3E6E6',
              background: processoAtivo === p.key ? p.cor : '#fff',
              color: processoAtivo === p.key ? '#fff' : '#000000',
              fontWeight: 600, cursor: 'pointer', fontSize: 14,
            }}
          >
            {p.icone} {p.label}
          </button>
        ))}
      </div>

      {/* Cabeçalho da fila */}
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 12 }}>
        <span style={{ background: '#EEF0F0', color: '#000000', borderRadius: 999,
          padding: '2px 10px', fontSize: 13, fontWeight: 600 }}>
          {filaFiltrada.length} OPs prontas para {proc?.label}
        </span>
        <input
          placeholder="Buscar OP/item/descrição..."
          value={filtro}
          onChange={e => setFiltro(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC', width: 200 }}
        />
        <button onClick={() => carregarFila(processoAtivo)}>Atualizar</button>
        <button
          onClick={gerarPDF}
          disabled={gerandoPdf || filaFiltrada.length === 0}
          style={{ marginLeft: 'auto', background: proc?.cor || '#000000', color: '#fff',
            border: 'none', borderRadius: 6, padding: '7px 16px',
            cursor: 'pointer', fontWeight: 700, fontSize: 14 }}
        >
          {gerandoPdf ? 'Gerando...' : `Gerar Excel da Folha${selecionados.size > 0 ? ` (${selecionados.size})` : ' (todas)'}`}
        </button>
      </div>

      {loading ? <p>Carregando...</p> : filaFiltrada.length === 0 ? (
        <div style={{ textAlign: 'center', padding: 40, color: '#4D5556' }}>
          <div style={{ fontSize: 48 }}>✓</div>
          <p>Nenhuma OP aguardando {proc?.label} no momento.</p>
          <p style={{ fontSize: 13 }}>Itens aparecem aqui quando a etapa anterior é marcada como concluída.</p>
        </div>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table>
            <thead>
              <tr>
                <th style={{ width: 36 }}>
                  <input type="checkbox" checked={todosMarcados} onChange={toggleTodos} />
                </th>
                {[
                  { key: 'op_id', label: 'OP' },
                  { key: 'item_codigo', label: 'Cód. Item' },
                  { key: 'descricao', label: 'Descrição' },
                  { key: 'quantidade', label: 'Qtd' },
                  { key: 'acabamento', label: 'Acabamento' },
                  { key: 'data_entrega', label: 'Entrega' },
                ].map(c => (
                  <th key={c.key} onClick={() => ordenar(c.key)}
                    style={{ cursor: 'pointer', userSelect: 'none' }} title="Clique para ordenar">
                    {c.label}<SetaOrdenacao ativo={sortKey === c.key} dir={sortDir} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {filaFiltrada.map(op => (
                <tr key={chaveLinha(op)}
                  onClick={() => toggle(chaveLinha(op))}
                  style={{ cursor: 'pointer',
                    background: selecionados.has(chaveLinha(op)) ? '#EEF0F0' : undefined,
                    borderLeft: selecionados.has(chaveLinha(op)) ? `3px solid ${proc?.cor}` : '3px solid transparent' }}
                >
                  <td onClick={e => e.stopPropagation()}>
                    <input type="checkbox" checked={selecionados.has(chaveLinha(op))}
                      onChange={() => toggle(chaveLinha(op))} />
                  </td>
                  <td><strong>{op.op_id}</strong></td>
                  <td>{op.item_codigo}</td>
                  <td>{op.descricao}</td>
                  <td>
                    {fmtNum(op.quantidade)}
                    {op.destino && (op.quantidade_pedido > 0 || op.quantidade_estoque > 0) && (
                      <div style={{ fontSize: 10, color: '#4D5556' }}>
                        {op.quantidade_pedido > 0 && <span>{fmtNum(op.quantidade_pedido)} pedido</span>}
                        {op.quantidade_pedido > 0 && op.quantidade_estoque > 0 && ' · '}
                        {op.quantidade_estoque > 0 && <span>{fmtNum(op.quantidade_estoque)} estoque</span>}
                      </div>
                    )}
                  </td>
                  <td>{op.acabamento}</td>
                  <td>{fmtData(op.data_entrega)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// ─── Aba GF — Galvanização Fogo ──────────────────────────────────────────────
function TabGF() {
  const [itens, setItens] = useState([]);
  const [loading, setLoading] = useState(false);
  const [selecionados, setSelecionados] = useState(new Set());
  const [gerandoExcel, setGerandoExcel] = useState(false);
  const [filtro, setFiltro] = useState('');
  const { dadosOrdenados, sortKey, sortDir, ordenar } = useSort(
    itens.filter(it =>
      !filtro ||
      String(it.item_codigo).includes(filtro) ||
      (it.descricao || '').toLowerCase().includes(filtro.toLowerCase()) ||
      String(it.pedido || '').includes(filtro) ||
      (it.cliente_nome || '').toLowerCase().includes(filtro.toLowerCase())
    )
  );

  const carregar = async () => {
    setLoading(true); setSelecionados(new Set());
    try { setItens(await api('/api/gf/carteira')); }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  useEffect(() => { carregar(); }, []);

  const chave = it => `${it.pedido}-${it.item_codigo}`;
  const toggle = k => setSelecionados(prev => { const n = new Set(prev); n.has(k) ? n.delete(k) : n.add(k); return n; });
  const toggleTodos = () =>
    setSelecionados(selecionados.size === dadosOrdenados.length ? new Set() : new Set(dadosOrdenados.map(chave)));

  const marcarEnviado = async (it) => {
    try {
      await fetch('/api/gf/marcar-enviado', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ itens: [{ pedido: it.pedido, op_id: it.op_id, oc_id: it.oc_id, item_codigo: it.item_codigo }] }),
      });
      await carregar();
    } catch (e) { alert('Erro: ' + e.message); }
  };

  const desfazerEnviado = async (it) => {
    try {
      await api('/api/gf/desmarcar-enviado', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pedido: it.pedido, item_codigo: it.item_codigo }),
      });
      await carregar();
    } catch (e) { alert('Erro: ' + e.message); }
  };

  const gerarExcel = async () => {
    const sel = selecionados.size > 0 ? dadosOrdenados.filter(it => selecionados.has(chave(it))) : dadosOrdenados;
    if (sel.length === 0) return;
    setGerandoExcel(true);
    try {
      const resp = await fetch('/api/gf/excel', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ itens: sel }),
      });
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = `gf_${hoje()}.xlsx`; a.click();
      URL.revokeObjectURL(url);
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setGerandoExcel(false); }
  };

  const todosMarcados = dadosOrdenados.length > 0 && selecionados.size === dadosOrdenados.length;

  return (
    <section>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 12 }}>
        <h2 style={{ margin: 0 }}>Galvanização Fogo</h2>
        <span style={{ color: '#4D5556', fontSize: 13 }}>{dadosOrdenados.length} {dadosOrdenados.length === 1 ? 'item' : 'itens'}</span>
        <input
          placeholder="Buscar..."
          value={filtro}
          onChange={e => setFiltro(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC', width: 200 }}
        />
        <button onClick={carregar}>Atualizar</button>
        <button
          onClick={gerarExcel}
          disabled={gerandoExcel || dadosOrdenados.length === 0}
          style={{ marginLeft: 'auto', background: '#8A2C0D', color: '#fff',
            border: 'none', borderRadius: 6, padding: '7px 16px',
            cursor: 'pointer', fontWeight: 700, fontSize: 14 }}
        >
          {gerandoExcel ? 'Gerando...' : `Gerar Excel${selecionados.size > 0 ? ` (${selecionados.size})` : ' (todos)'}`}
        </button>
      </div>

      {loading ? <p>Carregando...</p> : dadosOrdenados.length === 0 ? (
        <div style={{ textAlign: 'center', padding: 40, color: '#4D5556' }}>
          <div style={{ fontSize: 48 }}>✓</div>
          <p>Nenhum item GF na carteira.</p>
        </div>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table>
            <thead>
              <tr>
                <th style={{ width: 36 }}>
                  <input type="checkbox" checked={todosMarcados} onChange={toggleTodos} />
                </th>
                {[
                  { key: 'pedido',       label: 'Pedido' },
                  { key: 'item_codigo',  label: 'Cód. Item' },
                  { key: 'descricao',    label: 'Descrição' },
                  { key: 'quantidade',   label: 'Qtd' },
                  { key: 'cliente_nome', label: 'Cliente' },
                  { key: 'data_entrega', label: 'Entrega' },
                  { key: 'op_id',        label: 'OP / OC' },
                ].map(c => (
                  <th key={c.key} onClick={() => ordenar(c.key)}
                    style={{ cursor: 'pointer', userSelect: 'none' }} title="Clique para ordenar">
                    {c.label}<SetaOrdenacao ativo={sortKey === c.key} dir={sortDir} />
                  </th>
                ))}
                <th style={{ width: 100 }}></th>
              </tr>
            </thead>
            <tbody>
              {dadosOrdenados.map(it => (
                <tr key={chave(it)}
                  onClick={() => toggle(chave(it))}
                  style={{ cursor: 'pointer',
                    background: selecionados.has(chave(it)) ? '#FFE8D9' : undefined,
                    borderLeft: selecionados.has(chave(it)) ? '3px solid #8A2C0D' : '3px solid transparent' }}
                >
                  <td onClick={e => e.stopPropagation()}>
                    <input type="checkbox" checked={selecionados.has(chave(it))} onChange={() => toggle(chave(it))} />
                  </td>
                  <td>{it.pedido || '—'}</td>
                  <td>{it.item_codigo}</td>
                  <td>{it.descricao}</td>
                  <td>{fmtNum(it.quantidade)}</td>
                  <td>{it.cliente_nome || '—'}</td>
                  <td>{fmtData(it.data_entrega)}</td>
                  <td>
                    {it.op_id && <span style={{ background: '#EEF0F0', color: '#000000', borderRadius: 4, padding: '2px 6px', fontSize: 12, fontWeight: 700 }}>OP {it.op_id}</span>}
                    {it.oc_id && <span style={{ background: '#E3F7EE', color: '#1E7A52', borderRadius: 4, padding: '2px 6px', fontSize: 12, fontWeight: 700, marginLeft: it.op_id ? 4 : 0 }}>OC {it.oc_id}</span>}
                    {!it.op_id && !it.oc_id && <span style={{ color: '#5C6566', fontSize: 12 }}>—</span>}
                  </td>
                  <td onClick={e => e.stopPropagation()} style={{ textAlign: 'center' }}>
                    {it.enviado_gf ? (
                      <span style={{ fontSize: 12 }}>
                        <button disabled title="Já enviado para a GF"
                          style={{ background: '#E3E6E6', color: '#4D5556', border: 'none',
                            borderRadius: 5, padding: '4px 10px', fontWeight: 700, fontSize: 12, cursor: 'default' }}>
                          ✓ Enviado
                        </button>
                        {it.enviado_manual && (
                          <button onClick={() => desfazerEnviado(it)} title="Desfazer envio"
                            style={{ marginLeft: 6, background: 'none', border: 'none', color: '#5C6566',
                              cursor: 'pointer', fontSize: 11, textDecoration: 'underline', padding: 0 }}>
                            desfazer
                          </button>
                        )}
                      </span>
                    ) : (
                      <button
                        onClick={() => marcarEnviado(it)}
                        style={{ background: '#1E7A52', color: '#fff', border: 'none',
                          borderRadius: 5, padding: '4px 10px', cursor: 'pointer',
                          fontWeight: 700, fontSize: 12 }}
                      >
                        ✓ Enviado
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// ─── Fila de Processos ───────────────────────────────────────────────────────
const COR_ETAPA = {
  'Laminação':        { bg: '#F4F5F5', borda: '#000000', icone: '' },
  'Dobra':            { bg: '#F4F5F5', borda: '#717C7D', icone: '' },
  'Zincagem':         { bg: '#E3F7EE', borda: '#48D597', icone: '' },
  'Bicro':            { bg: '#E3F7EE', borda: '#48D597', icone: '' },
  'Galvanização Fogo':{ bg: '#F4F5F5', borda: '#000000', icone: '' },
  'Finalização':      { bg: '#E3F7EE', borda: '#1E7A52', icone: '' },
  'Concluída':        { bg: '#F4F5F5', borda: '#717C7D', icone: '' },
};

function TabFilaProcessos() {
  const [dados, setDados] = useState(null);
  const [loading, setLoading] = useState(false);
  const [etapaAberta, setEtapaAberta] = useState(null);
  const [filtro, setFiltro] = useState('');

  useEffect(() => { carregar(); }, []);

  const carregar = async () => {
    setLoading(true);
    try {
      const d = await api('/api/fila-processos');
      setDados(d);
      // Abre automaticamente a primeira etapa com itens (excluindo Concluída)
      const primeira = Object.keys(d.fila).find(k => k !== 'Concluída' && d.fila[k].length > 0);
      if (primeira) setEtapaAberta(primeira);
    }
    catch (e) { alert(e.message); }
    finally { setLoading(false); }
  };

  const fila = dados?.fila || {};
  const filaEtapaBusca = (etapaAberta && fila[etapaAberta]) ? fila[etapaAberta].filter(op =>
    !filtro ||
    String(op.op_id).includes(filtro) ||
    String(op.item_codigo).includes(filtro) ||
    (op.descricao || '').toLowerCase().includes(filtro.toLowerCase())
  ) : [];

  // useSort (e qualquer hook) precisa ser chamado em TODO render, antes de
  // qualquer return condicional — senão o React perde a contagem de hooks
  // entre renders (loading → carregado) e quebra a árvore inteira.
  const { dadosOrdenados: filaEtapaFiltrada, sortKey, sortDir, ordenar } = useSort(filaEtapaBusca);

  if (loading) return <section><p>Carregando fila...</p></section>;
  if (!dados) return <section><p>Sem dados.</p></section>;

  const { totais, total_ops } = dados;

  return (
    <section>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 16 }}>
        <h2 style={{ margin: 0 }}>Fila de Processos</h2>
        <span style={{ color: '#4D5556', fontSize: 13 }}>{total_ops} OPs no total</span>
        <input
          placeholder="Buscar OP/item/descrição..."
          value={filtro}
          onChange={e => setFiltro(e.target.value)}
          style={{ padding: '4px 8px', borderRadius: 4, border: '1px solid #D9DCDC', width: 200 }}
        />
        <button onClick={carregar}>Atualizar</button>
      </div>

      {/* Cards de resumo por etapa */}
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', marginBottom: 20 }}>
        {Object.entries(totais).map(([etapa, n]) => {
          const { bg, borda, icone } = COR_ETAPA[etapa] || { bg: '#F4F5F5', borda: '#5C6566', icone: '' };
          const ativo = etapaAberta === etapa;
          return (
            <div key={etapa}
              onClick={() => setEtapaAberta(ativo ? null : etapa)}
              style={{
                background: bg, border: `2px solid ${ativo ? borda : '#E3E6E6'}`,
                borderRadius: 10, padding: '12px 18px', cursor: 'pointer',
                minWidth: 120, textAlign: 'center',
                boxShadow: ativo ? `0 0 0 2px ${borda}` : undefined,
                transition: 'all 0.15s',
              }}
            >
              <div style={{ fontSize: 22 }}>{icone}</div>
              <div style={{ fontSize: 26, fontWeight: 700, color: '#000000' }}>{n}</div>
              <div style={{ fontSize: 12, color: '#4D5556', marginTop: 2 }}>{etapa}</div>
            </div>
          );
        })}
      </div>

      {/* Tabela da etapa selecionada */}
      {etapaAberta && fila[etapaAberta] && (
        <div>
          <h3 style={{ margin: '0 0 10px', color: (COR_ETAPA[etapaAberta] || {}).borda || '#000000' }}>
            {(COR_ETAPA[etapaAberta] || {}).icone} {etapaAberta} — {filaEtapaFiltrada.length} OPs
          </h3>
          <div style={{ overflowX: 'auto' }}>
            <table>
              <thead>
                <tr>
                  {[
                    { key: 'op_id', label: 'OP' },
                    { key: 'item_codigo', label: 'Cód. Item' },
                    { key: 'descricao', label: 'Descrição' },
                    { key: 'quantidade', label: 'Qtd' },
                    { key: 'acabamento', label: 'Acabamento' },
                    { key: 'data_criacao', label: 'Criação' },
                    { key: 'origem', label: 'Origem' },
                  ].map(c => (
                    <th key={c.key} onClick={() => ordenar(c.key)}
                      style={{ cursor: 'pointer', userSelect: 'none' }} title="Clique para ordenar">
                      {c.label}<SetaOrdenacao ativo={sortKey === c.key} dir={sortDir} />
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {filaEtapaFiltrada.map(op => (
                  <tr key={op.op_id}>
                    <td><strong>{op.op_id}</strong></td>
                    <td>{op.item_codigo}</td>
                    <td>{op.descricao}</td>
                    <td>{fmtNum(op.quantidade)}</td>
                    <td>{op.acabamento || '—'}</td>
                    <td>{fmtData(op.data_criacao)}</td>
                    <td><span style={{ fontSize: 11, color: '#4D5556' }}>{op.origem}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}

// ─── Importar ─────────────────────────────────────────────────────────────────
function UploadCard({ titulo, endpoint, descricao, onImported, cor, corFundo }) {
  const [loading, setLoading] = useState(false);
  const [resultado, setResultado] = useState(null);
  const [erro, setErro] = useState('');

  const handleFile = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setLoading(true); setErro(''); setResultado(null);
    try {
      const fd = new FormData();
      fd.append('file', file);
      const data = await api(endpoint, { method: 'POST', body: fd });
      if (data.erro) { setErro(data.erro); return; }
      setResultado(data.resultado ?? data);
      onImported?.();
    } catch (e) { setErro(e.message); }
    finally { setLoading(false); e.target.value = ''; }
  };

  return (
    <div style={{
      background: corFundo || '#fff', border: '1px solid #E3E6E6', borderRadius: 10,
      padding: 20, flex: '1 1 260px',
    }}>
      <h3 style={{ margin: '0 0 6px', fontSize: 16, color: cor }}>{titulo}</h3>
      <p style={{ color: cor || '#4D5556', fontSize: 13, margin: '0 0 12px' }}>{descricao}</p>
      <label style={{
        display: 'inline-block', background: cor || '#000000', color: '#fff',
        borderRadius: 6, padding: '8px 16px', cursor: loading ? 'not-allowed' : 'pointer',
        opacity: loading ? 0.6 : 1, fontSize: 14,
      }}>
        {loading ? 'Processando...' : 'Selecionar arquivo'}
        <input type="file" accept=".xlsx" onChange={handleFile}
          disabled={loading} style={{ display: 'none' }} />
      </label>
      {erro && (
        <div style={{ marginTop: 10, color: '#8A2C0D', fontSize: 13 }}>⚠ {erro}</div>
      )}
      {resultado && (
        <div style={{
          marginTop: 10, background: '#E3F7EE', border: '1px solid #48D597',
          borderRadius: 6, padding: '8px 12px', fontSize: 13,
        }}>
          {typeof resultado === 'object' && resultado.itens != null ? (
            <>✓ <strong>{resultado.itens}</strong> itens cadastrados,{' '}
            <strong>{resultado.prazos}</strong> prazos,{' '}
            <strong>{resultado.cadastro_pendente}</strong> pendentes na fila</>
          ) : (
            Object.entries(resultado).map(([k, v]) => (
              <div key={k}>
                <strong>{k}:</strong> {v?.linhas ?? v} linhas
                {v?.novos_itens > 0 && <span style={{ color: '#8A2C0D' }}>, {v.novos_itens} novos</span>}
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
}

function TabImportar({ onImported }) {
  return (
    <section>
      <h2>Importar Planilhas</h2>

      <p style={{ color: '#4D5556', marginBottom: 16 }}>
        Cada planilha é importada separadamente. O arquivo pode ter qualquer nome — a <strong>primeira aba</strong> é usada.
      </p>
      <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap' }}>
        <UploadCard
          titulo="Carteira de Pedidos"
          endpoint="/api/import/carteira"
          descricao="Export do ERP com os pedidos em aberto. Colunas: pedido, cliente, item, qtd, data entrega, situação."
          onImported={onImported}
        />
        <UploadCard
          titulo="Estoque"
          endpoint="/api/import/estoque"
          descricao="Snapshot do estoque atual. Colunas: item, quantidade, grupo, definição, valor unitário, valor total."
          onImported={onImported}
        />
        <UploadCard
          titulo="Compras em Aberto"
          endpoint="/api/import/compras"
          descricao="Pedidos de compra em andamento. Colunas: pedido, fornecedor, item, qtd programada, qtd recebida, data entrega."
          onImported={onImported}
        />
      </div>
    </section>
  );
}

// ─── Leitura de Folha via Câmera ─────────────────────────────────────────────
function TabVisao() {
  const [arquivo, setArquivo] = useState(null);
  const [preview, setPreview] = useState(null);
  const [loading, setLoading] = useState(false);
  const [resultado, setResultado] = useState(null);
  const inputRef = useRef(null);

  const onFile = (f) => {
    if (!f) return;
    setArquivo(f);
    setResultado(null);
    const reader = new FileReader();
    reader.onload = e => setPreview(e.target.result);
    reader.readAsDataURL(f);
  };

  const enviar = async () => {
    if (!arquivo) return;
    setLoading(true);
    setResultado(null);
    try {
      const form = new FormData();
      form.append('file', arquivo);
      const resp = await fetch('/api/vision/ler-folha', { method: 'POST', body: form });
      if (!resp.ok) throw new Error(await resp.text());
      setResultado(await resp.json());
    } catch (e) { alert('Erro: ' + e.message); }
    finally { setLoading(false); }
  };

  const confirmarEvento = async (eventoId, confirmado) => {
    try {
      await api(`/api/vision/validar/${eventoId}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirmado }),
      });
      setResultado(prev => {
        if (!prev) return prev;
        const linhas = prev.leitura.linhas.map(l => ({
          ...l,
          _validado: l._eventoId === eventoId ? (confirmado ? 'confirmado' : 'rejeitado') : l._validado,
        }));
        return { ...prev, leitura: { ...prev.leitura, linhas } };
      });
    } catch (e) { alert('Erro: ' + e.message); }
  };

  return (
    <section>
      <h2>Leitura de Folha de OP</h2>
      <p style={{ color: '#4D5556', fontSize: 14 }}>
        Tire uma foto da folha impressa e envie. A IA irá ler os campos marcados como "OK" e atualizar o status das OPs automaticamente.
      </p>

      <div style={{ display: 'flex', gap: 16, alignItems: 'flex-start', flexWrap: 'wrap', marginTop: 16 }}>
        {/* Upload */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <input ref={inputRef} type="file" accept="image/*" capture="environment"
            style={{ display: 'none' }} onChange={e => onFile(e.target.files[0])} />
          <button onClick={() => inputRef.current.click()}
            style={{ background: '#000000', color: '#fff', border: 'none', borderRadius: 8,
              padding: '10px 20px', cursor: 'pointer', fontWeight: 700, fontSize: 15 }}>
            Selecionar / Tirar Foto
          </button>
          {preview && (
            <img src={preview} alt="preview" style={{ maxWidth: 320, borderRadius: 8,
              border: '2px solid #D9DCDC' }} />
          )}
          {arquivo && (
            <button onClick={enviar} disabled={loading}
              style={{ background: '#1E7A52', color: '#fff', border: 'none', borderRadius: 8,
                padding: '10px 20px', cursor: 'pointer', fontWeight: 700, fontSize: 15 }}>
              {loading ? 'Processando com IA...' : 'Enviar para Leitura'}
            </button>
          )}
        </div>

        {/* Resultado */}
        {resultado && (
          <div style={{ flex: 1, minWidth: 300 }}>
            <div style={{ background: '#E3F7EE', border: '1px solid #48D597', borderRadius: 8, padding: 12, marginBottom: 12 }}>
              <strong>Resultado:</strong> {resultado.processamento.criados} eventos confirmados,{' '}
              {resultado.processamento.pendentes} pendentes de validação,{' '}
              {resultado.processamento.erros?.length || 0} erros
              {resultado.leitura.observacoes && (
                <p style={{ color: '#4D5556', fontSize: 13, margin: '6px 0 0' }}>
                  {resultado.leitura.observacoes}
                </p>
              )}
            </div>

            <table style={{ width: '100%', fontSize: 13 }}>
              <thead>
                <tr>
                  <th>OP</th>
                  <th>Etapas lidas</th>
                  <th>Confiança</th>
                  <th>Ação</th>
                </tr>
              </thead>
              <tbody>
                {resultado.leitura.linhas.map((linha, i) => {
                  const etapasOk = Object.entries(linha.etapas || {})
                    .filter(([, v]) => v?.toLowerCase() === 'ok')
                    .map(([k]) => k);
                  const incerto = linha.confianca !== 'alta';
                  return (
                    <tr key={i} style={{ background: incerto ? '#FFE8D9' : undefined }}>
                      <td style={{ fontFamily: 'monospace', fontWeight: 700 }}>{linha.codigo}</td>
                      <td>{etapasOk.length > 0 ? etapasOk.join(', ') : <span style={{ color: '#5C6566' }}>nenhuma</span>}</td>
                      <td>
                        <span style={{ background: linha.confianca === 'alta' ? '#1E7A52' : linha.confianca === 'media' ? '#8A2C0D' : '#8A2C0D',
                          color: '#fff', borderRadius: 4, padding: '1px 6px', fontSize: 11 }}>
                          {linha.confianca}
                        </span>
                      </td>
                      <td>
                        {incerto && !linha._validado && linha._eventoId && (
                          <span style={{ display: 'flex', gap: 4 }}>
                            <button onClick={() => confirmarEvento(linha._eventoId, true)}
                              style={{ background: '#1E7A52', color: '#fff', border: 'none', borderRadius: 4, padding: '2px 8px', cursor: 'pointer' }}>✓</button>
                            <button onClick={() => confirmarEvento(linha._eventoId, false)}
                              style={{ background: '#8A2C0D', color: '#fff', border: 'none', borderRadius: 4, padding: '2px 8px', cursor: 'pointer' }}>✗</button>
                          </span>
                        )}
                        {linha._validado && <span style={{ color: '#4D5556', fontSize: 12 }}>{linha._validado}</span>}
                        {!incerto && <span style={{ color: '#1E7A52', fontSize: 12 }}>✓ auto</span>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>

            {resultado.processamento.erros?.length > 0 && (
              <div style={{ marginTop: 12, background: '#FFE8D9', border: '1px solid #E9B9A3', borderRadius: 8, padding: 10 }}>
                <strong style={{ color: '#8A2C0D' }}>Erros:</strong>
                {resultado.processamento.erros.map((e, i) => (
                  <p key={i} style={{ margin: '2px 0', fontSize: 13, color: '#8A2C0D' }}>
                    OP {e.codigo}: {e.erro}
                  </p>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
