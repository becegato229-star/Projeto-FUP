"""FastAPI app para PCP MUBEC."""
from fastapi import FastAPI, HTTPException, UploadFile, File, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, Response, HTMLResponse
from pathlib import Path
from datetime import datetime
import base64, os

# Carrega .env se existir
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

from pcp.db import connect, create_schema, DB_PATH
from pcp.import_feeds import import_all
from pcp.seed_master import seed_all, seed_from_produtos

app = FastAPI(
    title="PCP MUBEC",
    description="Sistema de Planejamento e Controle de Produção",
    version="0.2.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_DIR = Path(__file__).resolve().parent


@app.on_event("startup")
async def startup():
    """Garante que o banco e todas as tabelas existem (o schema só tem CREATE
    ... IF NOT EXISTS) e liga o agendador do relatório de vendas."""
    import asyncio
    from pcp.vendas_snapshot import agendador
    con = connect()
    create_schema(con)
    con.close()
    asyncio.create_task(agendador())


# ══════════════════════════════════════════════════════════════════════════════
# STATUS
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/status")
async def status():
    """Status do banco: quantas linhas em cada tabela."""
    con = connect()
    tables = {}
    for (t,) in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ):
        n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        tables[t] = n
    con.close()
    return {
        "banco": str(DB_PATH),
        "tabelas": tables,
        "timestamp": datetime.now().isoformat(),
    }


# ══════════════════════════════════════════════════════════════════════════════
# IMPORTAÇÃO — 3 arquivos separados + legado (arquivo único)
# ══════════════════════════════════════════════════════════════════════════════

async def _salvar_tmp(file: UploadFile) -> str:
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp.write(await file.read())
        return tmp.name


@app.post("/api/import/carteira")
async def import_carteira_endpoint(file: UploadFile = File(...)):
    """Importa arquivo de Carteira. Reseta OPs em aberto (não concluídas)."""
    try:
        from pcp.import_feeds import import_carteira
        tmp = await _salvar_tmp(file)
        con = connect()

        result = import_carteira(con, tmp)
        con.close()
        Path(tmp).unlink()
        return {
            "sucesso": True,
            "resultado": {"carteira": result},
            "timestamp": datetime.now().isoformat(),
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/import/estoque")
async def import_estoque_endpoint(file: UploadFile = File(...)):
    """Importa arquivo de Estoque (primeira aba usada, qualquer nome)."""
    try:
        from pcp.import_feeds import import_estoque
        tmp = await _salvar_tmp(file)
        con = connect()
        result = import_estoque(con, tmp)
        con.close()
        Path(tmp).unlink()
        return {"sucesso": True, "resultado": {"estoque": result}, "timestamp": datetime.now().isoformat()}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/import/compras")
async def import_compras_endpoint(file: UploadFile = File(...)):
    """Importa arquivo de Compras (primeira aba usada, qualquer nome)."""
    try:
        from pcp.import_feeds import import_compras
        tmp = await _salvar_tmp(file)
        con = connect()
        result = import_compras(con, tmp)
        con.close()
        Path(tmp).unlink()
        return {"sucesso": True, "resultado": {"compras": result}, "timestamp": datetime.now().isoformat()}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/import/ops")
async def import_ops_endpoint(file: UploadFile = File(...)):
    """Importa OPs existentes (legado). Colunas: item_codigo, quantidade,
    acabamento (opcional), data_criacao (opcional), etapa_atual (opcional)."""
    try:
        from pcp.import_feeds import import_ops
        tmp = await _salvar_tmp(file)
        con = connect()
        result = import_ops(con, tmp)
        con.close()
        Path(tmp).unlink()
        return {"sucesso": True, "resultado": {"ops": result}, "timestamp": datetime.now().isoformat()}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/admin/seed-produtos")
async def seed_produtos_endpoint(file: UploadFile = File(...)):
    """Recadastra todos os itens a partir do Gd_Produtos.xlsx.
    Apaga itens e prazos_etapa anteriores e reimporta do zero."""
    try:
        tmp = await _salvar_tmp(file)
        con = connect()
        result = seed_from_produtos(con, tmp)
        con.close()
        Path(tmp).unlink()
        return {"sucesso": True, "resultado": result, "timestamp": datetime.now().isoformat()}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/import")
async def import_all_endpoint(file: UploadFile = File(...)):
    """Legado: importa arquivo único com abas Carteira + Estoque + Compras."""
    try:
        import openpyxl
        tmp = await _salvar_tmp(file)
        wb = openpyxl.load_workbook(tmp, data_only=True)
        expected = {"Carteira", "Estoque", "Compras"}
        missing = expected - set(wb.sheetnames)
        if missing:
            Path(tmp).unlink()
            return {"erro": f"Abas faltando: {missing}", "encontradas": wb.sheetnames}
        wb.close()
        con = connect()
        result = import_all(con, tmp)
        con.close()
        Path(tmp).unlink()
        return {"sucesso": True, "resultado": result, "timestamp": datetime.now().isoformat()}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


# ══════════════════════════════════════════════════════════════════════════════
# CARTEIRA
# ══════════════════════════════════════════════════════════════════════════════

def _normalizar_data(v):
    """Converte datetime do SQLite para string YYYY-MM-DD."""
    if v is None:
        return None
    s = str(v).strip().split(" ")[0].split("T")[0]
    return s if len(s) == 10 else str(v)


@app.get("/api/carteira")
async def carteira_list(situacao: str = None):
    con = connect()
    sql = """
        SELECT c.pedido, c.cliente_nome, c.item_codigo,
               COALESCE(i.descricao, c.item_codigo) as descricao,
               c.quantidade, c.data_entrega, c.situacao
        FROM carteira c
        LEFT JOIN itens i ON i.codigo = c.item_codigo
        {where}
        ORDER BY c.data_entrega
    """
    if situacao:
        rows = con.execute(sql.format(where="WHERE c.situacao = ?"), (situacao,)).fetchall()
    else:
        rows = con.execute(sql.format(where="")).fetchall()
    con.close()
    return [
        {
            "pedido":       r[0],
            "cliente":      r[1],
            "item_codigo":  r[2],
            "descricao":    r[3],
            "quantidade":   r[4],
            "data_entrega": _normalizar_data(r[5]),
            "situacao":     r[6],
        }
        for r in rows
    ]


# ══════════════════════════════════════════════════════════════════════════════
# ESTOQUE
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/estoque")
async def estoque_list():
    con = connect()
    rows = con.execute(
        """SELECT e.item_codigo,
                  COALESCE(i.descricao, e.grupo) as descricao,
                  e.quantidade, e.grupo, e.definicao,
                  e.valor_total, e.data_snapshot
           FROM estoque e
           LEFT JOIN itens i ON e.item_codigo = i.codigo
           ORDER BY e.valor_total DESC"""
    ).fetchall()
    con.close()
    return [
        {
            "item_codigo":  r[0],
            "descricao":    r[1],
            "quantidade":   r[2],
            "grupo":        r[3],
            "definicao":    r[4],
            "valor_total":  r[5],
            "data_snapshot":r[6],
        }
        for r in rows
    ]


def _pagina_com_base(request: Request, html: str) -> HTMLResponse:
    """Preenche o prefixo das chamadas da página: '' quando o PCP roda na
    raiz, '/pcp' quando está montado dentro do FlowLog (root_path do mount)."""
    return HTMLResponse(content=html.replace("__ROOT_PATH__", request.scope.get("root_path", "")))


@app.get("/estoque-view", response_class=HTMLResponse)
async def estoque_view(request: Request):
    """Janela de consulta de estoque — 2 abas: tabela geral e consulta por item."""
    con = connect()
    # Tabela geral: estoque + carteira por item
    rows = con.execute(
        """SELECT e.item_codigo,
                  COALESCE(i.descricao, e.grupo) as descricao,
                  e.quantidade, e.grupo, e.definicao, e.unidade,
                  COALESCE((
                    SELECT SUM(c.quantidade) FROM carteira c
                    WHERE c.item_codigo = e.item_codigo
                    AND UPPER(TRIM(c.situacao)) IN ('APROVADO','ABERTO','EM ABERTO','EM PROCESSO','LIBERADO','BLOQUEADO')
                  ), 0) as em_carteira
           FROM estoque e
           LEFT JOIN itens i ON e.item_codigo = i.codigo
           ORDER BY e.definicao, descricao"""
    ).fetchall()
    con.close()

    from datetime import date as _date
    hoje_str = _date.today().strftime("%d/%m/%Y")

    def fq(v):
        if v is None: return "—"
        try: return f"{float(v):,.0f}".replace(",", ".")
        except: return str(v)

    # Monta linhas da tabela
    linhas_tab = ""
    for i, r in enumerate(rows):
        cod, desc, qty, grupo, defin, unid, cart = r
        bg = "#F4F5F5" if i % 2 == 0 else "#fff"
        disp = (qty or 0) - (cart or 0)
        cor_disp = "#8A2C0D" if disp < 0 else "#1E7A52" if disp > 0 else "#4D5556"
        linhas_tab += f"""<tr style="background:{bg}">
          <td style="font-family:monospace;font-size:12px;color:#4D5556;white-space:nowrap">{cod or ""}</td>
          <td>{desc or ""}</td>
          <td style="color:#4D5556;font-size:12px">{(defin or "")}</td>
          <td style="text-align:right;font-weight:600">{fq(qty)}</td>
          <td style="text-align:right;color:#000000">{fq(cart)}</td>
          <td style="text-align:right;font-weight:700;color:{cor_disp}">{fq(disp)}</td>
          <td style="text-align:center;color:#5C6566;font-size:12px">{unid or ""}</td>
        </tr>"""

    total_itens = len(rows)
    html = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Consulta de Estoque — MUBEC</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;700;900&display=swap">
  <link rel="icon" href="__ROOT_PATH__/mubec-forma-cor.svg">
  <style>
    *{{box-sizing:border-box;margin:0;padding:0}}
    body{{font-family:system-ui,sans-serif;background:#F4F5F5;color:#000000}}
    .hdr{{background:#000000;color:#fff;padding:12px 24px;display:flex;align-items:center;gap:16px}}
    .hdr h1{{font-size:17px;font-weight:700;flex:1}}
    .hdr span{{font-size:12px;color:#5C6566}}
    .tabs{{display:flex;gap:0;padding:0 24px;background:#fff;border-bottom:2px solid #E3E6E6}}
    .tab{{padding:10px 20px;cursor:pointer;font-size:14px;font-weight:500;color:#4D5556;border-bottom:2px solid transparent;margin-bottom:-2px}}
    .tab.active{{color:#000000;border-bottom-color:#000000}}
    .pane{{display:none;padding:16px 24px}}
    .pane.active{{display:block}}
    table{{width:100%;border-collapse:collapse;font-size:13px}}
    th{{background:#000000;color:#fff;padding:6px 10px;text-align:left;position:sticky;top:0}}
    td{{padding:4px 10px;border-bottom:1px solid #F4F5F5}}
    .search-box{{background:#fff;border-radius:8px;padding:20px;max-width:600px;margin:0 auto}}
    .search-box input{{width:100%;padding:10px 14px;font-size:16px;border:2px solid #E3E6E6;border-radius:6px}}
    .search-box input:focus{{outline:none;border-color:#000000}}
    .result-card{{background:#fff;border-radius:8px;padding:20px;margin-top:16px;max-width:700px;margin-left:auto;margin-right:auto}}
    .badge{{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:600}}
    .badge-a{{background:#FFE8D9;color:#8A2C0D}}
    .badge-bc{{background:#E3F7EE;color:#1E7A52}}
    .aviso-curva-bc{{
      margin-top:14px;padding:16px;text-align:center;border-radius:8px;
      background:#8A2C0D;color:#fff;font-size:22px;font-weight:800;
      letter-spacing:.3px;text-transform:uppercase;
      border:3px solid #8A2C0D;animation:piscaCurva 1.2s ease-in-out infinite;
    }}
    @keyframes piscaCurva{{
      0%,100%{{opacity:1}}
      50%{{opacity:.7}}
    }}
    .comp-table{{width:100%;border-collapse:collapse;font-size:12px;margin-top:12px}}
    .comp-table th{{background:#F4F5F5;color:#000000;padding:5px 8px}}
    .comp-table td{{padding:4px 8px;border-bottom:1px solid #F4F5F5}}
    @media print{{.no-print{{display:none}}.pane{{display:block!important}}}}
  </style>
  <style>
    /* Design Mubec — mesmos tokens do FlowLog */
    :root {{ --preto:#000000; --verde:#48D597; --verde-hover:#3BC487; --cinza:#717C7D; --texto2:#4D5556;
            --c1:#F4F5F5; --c2:#E3E6E6; --c3:#D9DCDC; --r-card:0 18px 0 18px; --r-btn:0 10px 0 10px; --r-badge:0 6px 0 6px; }}
    body {{ font-family: "DM Sans", Arial, sans-serif !important; background: #FFFFFF !important; }}
    .hdr {{ background: var(--preto) !important; padding: 16px 28px !important; gap: 18px !important; align-items: center; }}
    .hdr .logo {{ height: 26px; width: auto; display: block; }}
    .hdr h1 {{ font-size: 15px !important; font-weight: 700; color: #FFFFFF; padding-left: 18px; border-left: 1px solid var(--cinza); letter-spacing: .02em; }}
    .hdr span {{ color: #A3ABAC !important; }}
    .hdr #salvo.ok {{ color: var(--verde) !important; }}
    .hdr #salvo.erro {{ color: #E9B9A3 !important; }}
    .hdr input {{ border-radius: var(--r-badge) !important; border: 1px solid var(--cinza) !important; background: var(--preto) !important; color: #FFFFFF !important; padding: 7px 10px !important; }}
    .hdr input::placeholder {{ color: #A3ABAC; }}
    .hdr button {{ background: var(--verde) !important; color: var(--preto) !important; border: none !important; border-radius: var(--r-btn) !important; font-weight: 700 !important; padding: 8px 16px !important; }}
    .hdr button:hover {{ background: var(--verde-hover) !important; }}
    .tabela, .card, .search-box, .result-card {{ border: 1px solid var(--c3); border-radius: var(--r-card) !important; box-shadow: none !important; }}
    th {{ background: var(--preto) !important; color: #FFFFFF !important; font-weight: 700; }}
    input.campo, textarea, .search-box input {{ border-radius: var(--r-badge) !important; }}
    .salvar {{ background: var(--verde) !important; color: var(--preto) !important; border-radius: var(--r-btn) !important; font-weight: 700 !important; }}
    .salvar:disabled {{ background: var(--c2) !important; color: var(--texto2) !important; }}
    .modal-overlay {{ background: rgba(0,0,0,.55) !important; }}
    .modal {{ border-radius: var(--r-card) !important; box-shadow: none !important; }}
    .tab.active {{ border-bottom-color: var(--verde) !important; color: var(--preto) !important; font-weight: 700; }}
    .badge {{ border-radius: var(--r-badge) !important; }}
    .badge-a {{ background: var(--verde) !important; color: var(--preto) !important; }}
    .badge-bc {{ background: var(--c2) !important; color: var(--preto) !important; }}
    .aviso-curva-bc {{ border-radius: var(--r-card) !important; }}
    .aviso, .status .warn {{ border-radius: var(--r-badge) !important; }}
  </style>
</head>
<body>
  <div class="hdr no-print">
    <img class="logo" src="__ROOT_PATH__/mubec-horizontal-branco.svg" alt="MUBEC">
    <h1>Consulta de Estoque</h1>
    <span>{total_itens} itens · {hoje_str}</span>
    <button onclick="window.print()" style="background:#000000;color:#fff;border:none;border-radius:4px;padding:5px 14px;cursor:pointer;font-size:12px">Imprimir</button>
  </div>

  <div class="tabs no-print">
    <div class="tab active" onclick="showTab('tabela')">Estoque Geral</div>
    <div class="tab" onclick="showTab('consulta')">Consulta por Item</div>
  </div>

  <div id="tabela" class="pane active">
    <div style="overflow-x:auto;max-height:calc(100vh - 120px);overflow-y:auto">
      <table>
        <thead><tr>
          <th style="width:70px">Código</th>
          <th>Descrição</th>
          <th style="width:120px">Definição</th>
          <th style="text-align:right;width:90px">Estoque</th>
          <th style="text-align:right;width:90px">Carteira</th>
          <th style="text-align:right;width:90px">Disponível</th>
          <th style="text-align:center;width:50px">Un.</th>
        </tr></thead>
        <tbody>{linhas_tab}</tbody>
      </table>
    </div>
  </div>

  <div id="consulta" class="pane">
    <div class="search-box">
      <label style="font-size:13px;color:#4D5556;display:block;margin-bottom:6px">Código do item</label>
      <input id="cod-input" type="number" placeholder="Ex: 1657" autofocus
        onkeydown="if(event.key==='Enter') buscar()" />
      <button onclick="buscar()" class="no-print"
        style="margin-top:10px;background:#000000;color:#fff;border:none;border-radius:6px;padding:8px 20px;cursor:pointer;font-size:14px;width:100%">
        Buscar
      </button>
    </div>
    <div id="resultado"></div>
  </div>

  <script>
  const BASE = '__ROOT_PATH__';  // '' na raiz, '/pcp' dentro do FlowLog
    function showTab(id) {{
      document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
      document.querySelectorAll('.pane').forEach(p => p.classList.remove('active'));
      document.getElementById(id).classList.add('active');
      event.target.classList.add('active');
    }}

    function fq(v) {{
      if (v == null) return '—';
      return Math.round(v).toLocaleString('pt-BR');
    }}

    async function buscar() {{
      const cod = document.getElementById('cod-input').value.trim();
      if (!cod) return;
      const el = document.getElementById('resultado');
      el.innerHTML = '<p style="text-align:center;color:#5C6566;margin-top:20px">Buscando...</p>';
      try {{
        const r = await fetch(BASE + '/api/estoque/consulta/' + cod);
        if (r.status === 404) {{ el.innerHTML = '<div class="result-card" style="color:#8A2C0D">Item não encontrado.</div>'; return; }}
        const d = await r.json();

        const curva_badge = d.curva
          ? `<span class="badge ${{d.curva === 'Curva A' ? 'badge-a' : 'badge-bc'}}">${{d.curva}}</span>`
          : '';

        // Item de produção (não revenda) que não é Curva A — aviso bem
        // destacado: não tem giro garantido, prazo é à produzir.
        const aviso_nao_a = (d.curva !== 'Curva A' && d.tipo !== 'Revenda')
          ? `<div class="aviso-curva-bc">⚠CURVA B/C, PRAZO À PRODUZIR</div>`
          : '';

        const cor_disp = d.disponivel < 0 ? '#8A2C0D' : d.disponivel > 0 ? '#1E7A52' : '#4D5556';

        let comp_html = '';
        if (d.componentes && d.componentes.length > 0) {{
          const linhas = d.componentes.map(c => {{
            const disp_c = c.estoque - c.carteira;
            const cor_c = disp_c < 0 ? '#8A2C0D' : '#1E7A52';
            return `<tr>
              <td style="font-family:monospace;color:#4D5556">${{c.codigo}}</td>
              <td>${{c.descricao || '—'}}</td>
              <td style="text-align:right">${{fq(c.qtd_por_kit)}}</td>
              <td style="text-align:right;font-weight:600">${{fq(c.estoque)}}</td>
              <td style="text-align:right;color:#000000">${{fq(c.carteira)}}</td>
              <td style="text-align:right;font-weight:700;color:${{cor_c}}">${{fq(disp_c)}}</td>
            </tr>`;
          }}).join('');
          comp_html = `
            <h4 style="margin-top:20px;margin-bottom:8px;color:#000000;font-size:13px">
              Componentes do Kit
            </h4>
            <table class="comp-table">
              <thead><tr>
                <th>Código</th><th>Descrição</th>
                <th style="text-align:right">Qtd/Kit</th>
                <th style="text-align:right">Estoque</th>
                <th style="text-align:right">Carteira</th>
                <th style="text-align:right">Disponível</th>
              </tr></thead>
              <tbody>${{linhas}}</tbody>
            </table>`;
        }}

        el.innerHTML = `<div class="result-card">
          <div style="display:flex;align-items:flex-start;justify-content:space-between;flex-wrap:wrap;gap:8px">
            <div>
              <div style="font-size:12px;color:#5C6566;font-family:monospace">#${{d.codigo}}</div>
              <div style="font-size:18px;font-weight:700;color:#000000;margin:4px 0">${{d.descricao}}</div>
              <div style="font-size:12px;color:#4D5556">${{d.tipo || ''}} ${{d.acabamento ? '· ' + d.acabamento : ''}} ${{d.definicao ? '· ' + d.definicao : ''}}</div>
            </div>
            <div>${{curva_badge}}</div>
          </div>
          ${{aviso_nao_a}}
          <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:16px">
            <div style="background:#F4F5F5;border-radius:6px;padding:12px;text-align:center">
              <div style="font-size:11px;color:#4D5556;margin-bottom:4px">ESTOQUE</div>
              <div style="font-size:22px;font-weight:700">${{fq(d.estoque)}}</div>
              <div style="font-size:11px;color:#5C6566">${{d.unidade || 'PC'}}</div>
            </div>
            <div style="background:#F4F5F5;border-radius:0 10px 0 10px;padding:12px;text-align:center">
              <div style="font-size:11px;color:#4D5556;margin-bottom:4px">EM CARTEIRA</div>
              <div style="font-size:22px;font-weight:700;color:#000000">${{fq(d.carteira)}}</div>
              <div style="font-size:11px;color:#5C6566">${{d.unidade || 'PC'}}</div>
            </div>
            <div style="background:${{d.disponivel < 0 ? '#FFE8D9' : '#E3F7EE'}};border-radius:6px;padding:12px;text-align:center">
              <div style="font-size:11px;color:${{cor_disp}};margin-bottom:4px">DISPONÍVEL</div>
              <div style="font-size:22px;font-weight:700;color:${{cor_disp}}">${{fq(d.disponivel)}}</div>
              <div style="font-size:11px;color:#5C6566">${{d.unidade || 'PC'}}</div>
            </div>
          </div>
          ${{comp_html}}
        </div>`;
      }} catch(e) {{
        el.innerHTML = '<div class="result-card" style="color:#8A2C0D">Erro: ' + e.message + '</div>';
      }}
    }}
  </script>
</body>
</html>"""
    return _pagina_com_base(request, html)


# ══════════════════════════════════════════════════════════════════════════════
# COMPRAS
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/compras")
async def compras_list(status: str = None):
    con = connect()
    if status:
        rows = con.execute(
            "SELECT pedido, item_codigo, fornecedor, qtd_programada, qtd_recebida, "
            "data_entrega, status FROM compras WHERE status = ? ORDER BY data_entrega",
            (status,),
        ).fetchall()
    else:
        rows = con.execute(
            "SELECT pedido, item_codigo, fornecedor, qtd_programada, qtd_recebida, "
            "data_entrega, status FROM compras ORDER BY data_entrega"
        ).fetchall()
    con.close()
    return [
        {
            "pedido": r[0], "item_codigo": r[1], "fornecedor": r[2],
            "qtd_programada": r[3], "qtd_recebida": r[4],
            "data_entrega": r[5], "status": r[6],
        }
        for r in rows
    ]


# ══════════════════════════════════════════════════════════════════════════════
# CADASTRO PENDENTE
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/cadastro_pendente/pre-cadastro")
async def pre_cadastro():
    """Retorna todos os pendentes com sugestão automática baseada em itens similares."""
    from pcp.autocadastro import gerar_pre_cadastro
    con = connect()
    try:
        return gerar_pre_cadastro(con)
    finally:
        con.close()


@app.post("/api/cadastro_pendente/confirmar-lote")
async def confirmar_lote(payload: dict):
    """Confirma múltiplos itens de uma vez. Body: {"itens": [...]}"""
    from pcp.autocadastro import confirmar_cadastros
    itens = payload.get("itens", [])
    if not itens:
        raise HTTPException(status_code=400, detail="Nenhum item informado")
    con = connect()
    try:
        return confirmar_cadastros(con, itens)
    finally:
        con.close()


@app.get("/api/cadastro_pendente")
async def cadastro_pendente_list():
    con = connect()
    rows = con.execute(
        "SELECT codigo, descricao, origem, detectado_em FROM cadastro_pendente "
        "ORDER BY detectado_em DESC"
    ).fetchall()
    con.close()
    return [
        {"codigo": r[0], "descricao": r[1], "origem": r[2], "detectado_em": r[3]}
        for r in rows
    ]


@app.post("/api/cadastrar_item")
async def cadastrar_item(payload: dict):
    codigo    = payload.get("codigo")
    descricao = payload.get("descricao")
    tipo      = payload.get("tipo")
    politica  = payload.get("politica")
    acabamento = payload.get("acabamento")
    unidade   = payload.get("unidade", "PC")
    peso_m    = payload.get("peso_m")

    if not all([codigo, descricao, tipo, politica]):
        raise HTTPException(status_code=400, detail="Campos obrigatórios faltando")

    con = connect()
    tem_dobra = 1 if payload.get("tem_dobra") else 0
    con.execute(
        "INSERT OR REPLACE INTO itens "
        "(codigo, descricao, tipo, politica, acabamento, unidade, peso_m, tem_dobra) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (codigo, descricao, tipo, politica, acabamento, unidade, peso_m, tem_dobra),
    )
    con.execute("DELETE FROM cadastro_pendente WHERE codigo = ?", (codigo,))
    con.commit()
    con.close()
    return {"sucesso": True, "codigo": codigo}


# ══════════════════════════════════════════════════════════════════════════════
# EDIÇÃO DE CADASTROS: itens, kits e composição (BOM)
# ══════════════════════════════════════════════════════════════════════════════

TIPOS_COM_COMPOSICAO = ("KIT", "Transforma")


@app.get("/api/itens")
async def itens_list(busca: str = None, tipo: str = None):
    """Lista itens cadastrados, com busca por código/descrição e filtro por tipo."""
    con = connect()
    sql = ("SELECT codigo, descricao, tipo, politica, acabamento, unidade, peso_m, tem_dobra, "
           "COALESCE(producao_continua,0) FROM itens WHERE 1=1")
    params = []
    if busca:
        sql += " AND (CAST(codigo AS TEXT) LIKE ? OR descricao LIKE ?)"
        params += [f"%{busca}%", f"%{busca}%"]
    if tipo:
        sql += " AND tipo = ?"
        params.append(tipo)
    sql += " ORDER BY descricao LIMIT 500"
    rows = con.execute(sql, params).fetchall()
    con.close()
    return [
        {
            "codigo": r[0], "descricao": r[1], "tipo": r[2], "politica": r[3],
            "acabamento": r[4], "unidade": r[5], "peso_m": r[6], "tem_dobra": bool(r[7]),
            "producao_continua": bool(r[8]),
        }
        for r in rows
    ]


@app.put("/api/itens/{codigo}")
async def itens_atualizar(codigo: int, payload: dict):
    """Edita os campos de cadastro de um item já existente."""
    con = connect()
    existente = con.execute("SELECT codigo FROM itens WHERE codigo=?", (codigo,)).fetchone()
    if not existente:
        con.close()
        raise HTTPException(status_code=404, detail="Item não encontrado")

    campos = ["descricao", "tipo", "politica", "acabamento", "unidade", "peso_m"]
    sets, valores = [], []
    for campo in campos:
        if campo in payload:
            sets.append(f"{campo} = ?")
            valores.append(payload[campo])
    if "tem_dobra" in payload:
        sets.append("tem_dobra = ?")
        valores.append(1 if payload["tem_dobra"] else 0)
    if "producao_continua" in payload:
        sets.append("producao_continua = ?")
        valores.append(1 if payload["producao_continua"] else 0)

    if sets:
        valores.append(codigo)
        con.execute(f"UPDATE itens SET {', '.join(sets)} WHERE codigo = ?", valores)
        con.commit()
    con.close()
    return {"sucesso": True, "codigo": codigo}


@app.get("/api/kits_sem_composicao")
async def kits_sem_composicao():
    """Itens do tipo Kit/Transforma que ainda não têm nenhuma linha em `bom`."""
    con = connect()
    placeholders = ",".join("?" * len(TIPOS_COM_COMPOSICAO))
    rows = con.execute(
        f"""SELECT codigo, descricao, tipo, acabamento FROM itens
            WHERE tipo IN ({placeholders})
            AND codigo NOT IN (SELECT DISTINCT kit_codigo FROM bom)
            ORDER BY descricao""",
        TIPOS_COM_COMPOSICAO,
    ).fetchall()
    con.close()
    return [
        {"codigo": r[0], "descricao": r[1], "tipo": r[2], "acabamento": r[3]}
        for r in rows
    ]


@app.get("/api/bom/{kit_codigo}")
async def bom_get(kit_codigo: int):
    """Lista os componentes (BOM) de um kit/transforma."""
    con = connect()
    rows = con.execute(
        "SELECT b.componente_codigo, i.descricao, b.quantidade "
        "FROM bom b LEFT JOIN itens i ON i.codigo = b.componente_codigo "
        "WHERE b.kit_codigo = ? ORDER BY b.componente_codigo",
        (kit_codigo,),
    ).fetchall()
    con.close()
    return [
        {"componente_codigo": r[0], "descricao": r[1], "quantidade": r[2]}
        for r in rows
    ]


@app.put("/api/bom/{kit_codigo}")
async def bom_set(kit_codigo: int, payload: dict):
    """Substitui a composição de um kit. Body: {"componentes": [{"componente_codigo": int, "quantidade": float}]}"""
    componentes = payload.get("componentes", [])
    con = connect()
    if not con.execute("SELECT codigo FROM itens WHERE codigo=?", (kit_codigo,)).fetchone():
        con.close()
        raise HTTPException(status_code=404, detail="Kit não encontrado em itens")
    for c in componentes:
        if not c.get("componente_codigo") or not c.get("quantidade"):
            con.close()
            raise HTTPException(status_code=400, detail="Componente e quantidade são obrigatórios")
    con.execute("DELETE FROM bom WHERE kit_codigo = ?", (kit_codigo,))
    con.executemany(
        "INSERT INTO bom (kit_codigo, componente_codigo, quantidade) VALUES (?,?,?)",
        [(kit_codigo, c["componente_codigo"], c["quantidade"]) for c in componentes],
    )
    con.commit()
    con.close()
    return {"sucesso": True, "kit_codigo": kit_codigo, "total_componentes": len(componentes)}


@app.get("/api/itens/{codigo}/prazos")
async def prazos_item_get(codigo: int):
    """Lista os prazos (em dias) por etapa cadastrados para um item."""
    con = connect()
    rows = con.execute(
        "SELECT etapa, dias FROM prazos_etapa WHERE item_codigo = ? ORDER BY etapa",
        (codigo,),
    ).fetchall()
    con.close()
    return [{"etapa": r[0], "dias": r[1]} for r in rows]


@app.put("/api/itens/{codigo}/prazos")
async def prazos_item_set(codigo: int, payload: dict):
    """Substitui os prazos por etapa de um item. Body: {"prazos": [{"etapa": str, "dias": float}]}"""
    prazos = payload.get("prazos", [])
    con = connect()
    if not con.execute("SELECT codigo FROM itens WHERE codigo=?", (codigo,)).fetchone():
        con.close()
        raise HTTPException(status_code=404, detail="Item não encontrado")
    for p in prazos:
        if not p.get("etapa") or p.get("dias") is None:
            con.close()
            raise HTTPException(status_code=400, detail="Etapa e dias são obrigatórios")
    con.execute("DELETE FROM prazos_etapa WHERE item_codigo = ?", (codigo,))
    con.executemany(
        "INSERT INTO prazos_etapa (item_codigo, etapa, dias) VALUES (?,?,?)",
        [(codigo, p["etapa"], p["dias"]) for p in prazos],
    )
    con.commit()
    con.close()
    return {"sucesso": True, "item_codigo": codigo, "total_prazos": len(prazos)}


# ══════════════════════════════════════════════════════════════════════════════
# FASE 1: NECESSIDADE LÍQUIDA
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/necessidade-liquida")
async def necessidade_liquida():
    """Lista de falta: demanda - estoque - em_compra por item.
    Revenda tem aba própria (/api/necessidade-revenda) — não é produção."""
    from pcp.calc import calcular_necessidade_liquida
    con = connect()
    try:
        result = calcular_necessidade_liquida(con)
    finally:
        con.close()
    return [r for r in result if not r.get("is_revenda")]


@app.get("/api/necessidade-revenda")
async def necessidade_revenda():
    """Lista de falta apenas de itens de revenda (de onde se geram as OCs)."""
    from pcp.calc import calcular_necessidade_liquida
    con = connect()
    try:
        result = calcular_necessidade_liquida(con)
    finally:
        con.close()
    return [r for r in result if r.get("is_revenda")]


# ══════════════════════════════════════════════════════════════════════════════
# FASE 2: REPOSIÇÃO DE ESTOQUE
# ══════════════════════════════════════════════════════════════════════════════

@app.post("/api/reposicao/calcular")
async def calcular_reposicao(dias_cobertura: int = Query(default=30, ge=1, le=365)):
    """Calcula e gera OPs de reposição para itens com política='estoque'."""
    from pcp.forecast import prever_reposicao
    con = connect()
    try:
        result = prever_reposicao(con, dias_cobertura=dias_cobertura)
    finally:
        con.close()
    criados = sum(1 for r in result if r["criado"])
    return {"ops_criadas": criados, "itens": result}


# ══════════════════════════════════════════════════════════════════════════════
# FASE 3: ORDENS DE PRODUÇÃO
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/ops")
async def ops_list():
    """Lista todas as OPs com status derivado a partir do roteiro real de cada item
    (considera se o item tem ou não etapa de Dobra — evita pular etapas)."""
    from pcp.production import roteiro_por_item

    con = connect()
    rows = con.execute(
        """SELECT op.op_id, op.item_codigo, COALESCE(i.descricao,'') as descricao,
                  op.quantidade, op.acabamento, op.data_criacao, op.origem
           FROM ordens_producao op
           LEFT JOIN itens i ON op.item_codigo = i.codigo
           ORDER BY op.data_criacao DESC"""
    ).fetchall()

    result = []
    for op_id, item_codigo, descricao, quantidade, acabamento, data_criacao, origem in rows:
        eventos = con.execute(
            "SELECT etapa, sentido FROM eventos_etapa WHERE op_id = ? ORDER BY rowid", (op_id,)
        ).fetchall()
        por_etapa = {etapa: sentido for etapa, sentido in eventos}

        roteiro = roteiro_por_item(con, item_codigo, acabamento or "")
        nomes = [s["etapa"] for s in roteiro]

        if not eventos:
            status_geral = "Não iniciada"
        elif all(por_etapa.get(nome) == "concluido" for nome in nomes):
            status_geral = "Concluída"
        else:
            etapa_em_andamento = next(
                (nome for nome in nomes if por_etapa.get(nome) not in (None, "concluido")), None
            )
            if etapa_em_andamento:
                status_geral = f"Em {etapa_em_andamento}"
            else:
                proxima = next((nome for nome in nomes if nome not in por_etapa), None)
                status_geral = f"Aguardando {proxima}" if proxima else "Em produção"

        result.append({
            "op_id": op_id,
            "item_codigo": item_codigo,
            "descricao": descricao,
            "quantidade": quantidade,
            "acabamento": acabamento,
            "data_criacao": data_criacao,
            "origem": origem,
            "status_geral": status_geral,
        })
    con.close()
    return result


def _parse_data(s: str):
    from datetime import date as _date
    try:
        return _date.fromisoformat(s) if s else _date.today()
    except ValueError:
        return _date.today()


def _pdf_response(pdf_bytes: bytes, nome: str) -> Response:
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{nome}"'},
    )


def _xlsx_response(xlsx_bytes: bytes, nome: str) -> Response:
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{nome}"'},
    )


@app.post("/api/ops/folha-pdf")
async def folha_principal_pdf(payload: dict):
    """Folha principal (LAM + DOBRA) para as OPs selecionadas, em Excel."""
    from pcp.pdf_op import gerar_folha_principal_xlsx
    op_ids = payload.get("op_ids", [])
    if not op_ids:
        raise HTTPException(status_code=400, detail="Informe ao menos uma OP")
    data_ref = _parse_data(payload.get("data"))
    con = connect()
    try:
        xlsx = gerar_folha_principal_xlsx(con, op_ids, data_ref)
    finally:
        con.close()
    return _xlsx_response(xlsx, f"folha_producao_{data_ref.isoformat()}.xlsx")


SLUGS_PROCESSO_EXTERNO = {
    "dobra": ["Dobra"],
    "zincagem": ["Zincagem"],
    "bicro": ["Bicro"],
    "zincagem-bicro": ["Zincagem", "Bicro"],
    # "galvanizacao-fogo".replace("-"," ").title() viraria "Galvanizacao Fogo"
    # (sem acento) e nunca batia com a etapa real "Galvanização Fogo" do
    # roteiro — a fila e a folha desse processo ficavam sempre vazias.
    "galvanizacao-fogo": ["Galvanização Fogo"],
}


def _decodificar_processos(slug: str) -> list[str]:
    if slug in SLUGS_PROCESSO_EXTERNO:
        return SLUGS_PROCESSO_EXTERNO[slug]
    return [slug.replace("-", " ").title()]


@app.get("/api/ops/fila/{processo}")
async def fila_processo(processo: str):
    """Lista de OPs (e destinos de OPs combinadas) prontas para o(s)
    processo(s) informado(s) (etapa anterior concluída)."""
    from pcp.pdf_op import ops_prontas_para_processos, destinos_prontos_para_processos
    processos = _decodificar_processos(processo)
    con = connect()
    op_ids = ops_prontas_para_processos(con, processos)
    ops = []
    for op_id in op_ids:
        row = con.execute(
            """SELECT op.op_id, op.item_codigo, COALESCE(i.descricao,'') as desc,
                      op.quantidade, op.acabamento, op.data_criacao
               FROM ordens_producao op LEFT JOIN itens i ON i.codigo=op.item_codigo
               WHERE op.op_id=?""", (op_id,)
        ).fetchone()
        if row:
            dt = con.execute("SELECT MIN(data_entrega) FROM carteira WHERE item_codigo=?",
                             (row[1],)).fetchone()
            ops.append({
                "op_id": row[0], "item_codigo": row[1], "descricao": row[2],
                "quantidade": row[3], "acabamento": row[4],
                "data_entrega": _normalizar_data(dt[0] if dt else None),
                "destino": False,
            })

    for d in destinos_prontos_para_processos(con, processos):
        item = con.execute(
            "SELECT codigo, descricao FROM itens WHERE codigo=?", (d["item_codigo"],)
        ).fetchone()
        dt = con.execute("SELECT MIN(data_entrega) FROM carteira WHERE item_codigo=?",
                         (d["item_codigo"],)).fetchone()
        ops.append({
            "op_id": d["op_id"], "item_codigo": d["item_codigo"],
            "descricao": item[1] if item else f"[{d['item_codigo']}]",
            "quantidade": d["quantidade"], "acabamento": d["acabamento"],
            "quantidade_pedido": d["quantidade_pedido"], "quantidade_estoque": d["quantidade_estoque"],
            "data_entrega": _normalizar_data(dt[0] if dt else None),
            "destino": True,
        })

    con.close()
    return {"processo": " / ".join(processos), "ops": ops, "total": len(ops)}


@app.post("/api/ops/folha-pdf/{processo}")
async def folha_processo_pdf(processo: str, payload: dict):
    """Folha de processo externo (Dobra, Zincagem, Bicro, Galvanização Fogo), em Excel.
    Ao gerar a folha, registra automaticamente o evento de 'envio' de cada
    linha incluída — a OP (ou destino) já está saindo para o terceiro nesse
    momento.

    Body: {"itens": [{"op_id": 1, "item_codigo": 4646|null}], "data"?: ...}
    `item_codigo` é o destino específico (ver op_destinos) — None pra OP
    simples. É obrigatório vir explícito do front pra não ter ambiguidade
    quando uma OP combinada manda destinos pra mais de 1 dos `processos`
    pedidos juntos (ex: Zincagem + Bicro na mesma folha)."""
    from pcp.pdf_op import gerar_folha_processo_xlsx, _entradas_automaticas
    from pcp.production import adicionar_evento, roteiro_por_item
    from datetime import date as _date

    processos = _decodificar_processos(processo)
    itens_payload = payload.get("itens")   # None = usa fila automática
    data_ref = _parse_data(payload.get("data"))
    con = connect()
    try:
        if itens_payload is None:
            entradas = _entradas_automaticas(con, processos)
        else:
            entradas = [(int(it["op_id"]), it.get("item_codigo")) for it in itens_payload]
        xlsx = gerar_folha_processo_xlsx(con, processos, data_ref, entradas)

        # Para Galvanização Fogo o envio é confirmado manualmente via botão
        # "Enviado" por item — não registra o evento automaticamente aqui.
        if processo != "galvanizacao-fogo":
            hoje_iso = _date.today().isoformat()
            for op_id, destino_cod in entradas:
                if destino_cod:
                    acab_row = con.execute("SELECT acabamento FROM itens WHERE codigo=?", (destino_cod,)).fetchone()
                    etapa_op = acab_row[0] if acab_row else None
                else:
                    row = con.execute(
                        "SELECT item_codigo, acabamento FROM ordens_producao WHERE op_id=?", (op_id,)
                    ).fetchone()
                    if not row:
                        continue
                    roteiro_etapas = [s["etapa"] for s in roteiro_por_item(con, row[0], row[1] or "")]
                    etapa_op = next((p for p in processos if p in roteiro_etapas), None)
                if not etapa_op:
                    continue

                ja_tem_evento = con.execute(
                    "SELECT 1 FROM eventos_etapa WHERE op_id=? AND etapa=? AND "
                    + ("destino_item_codigo=?" if destino_cod else "destino_item_codigo IS NULL")
                    + " LIMIT 1",
                    (op_id, etapa_op, destino_cod) if destino_cod else (op_id, etapa_op),
                ).fetchone()
                if ja_tem_evento:
                    continue
                adicionar_evento(con, op_id, etapa_op, "envio", hoje_iso, origem="manual",
                                  destino_item_codigo=destino_cod)
    finally:
        con.close()
    nome = f"folha_{processo}_{data_ref.isoformat()}.xlsx"
    return _xlsx_response(xlsx, nome)


@app.post("/api/ops/marcar-enviado-gf")
async def marcar_enviado_gf(payload: dict):
    """Marca manualmente como 'enviado' para Galvanização Fogo.
    Body: {"itens": [{"op_id": 1, "item_codigo": null}]}
    """
    from pcp.production import adicionar_evento, roteiro_por_item
    from datetime import date as _date

    processos = SLUGS_PROCESSO_EXTERNO["galvanizacao-fogo"]
    itens_payload = payload.get("itens", [])
    if not itens_payload:
        raise HTTPException(status_code=400, detail="itens é obrigatório")

    hoje_iso = _date.today().isoformat()
    con = connect()
    try:
        for it in itens_payload:
            op_id = int(it["op_id"])
            destino_cod = it.get("item_codigo")
            if destino_cod:
                acab_row = con.execute("SELECT acabamento FROM itens WHERE codigo=?", (destino_cod,)).fetchone()
                etapa_op = acab_row[0] if acab_row else None
            else:
                row = con.execute(
                    "SELECT item_codigo, acabamento FROM ordens_producao WHERE op_id=?", (op_id,)
                ).fetchone()
                if not row:
                    continue
                roteiro_etapas = [s["etapa"] for s in roteiro_por_item(con, row[0], row[1] or "")]
                etapa_op = next((p for p in processos if p in roteiro_etapas), None)
            if not etapa_op:
                continue

            ja_tem_evento = con.execute(
                "SELECT 1 FROM eventos_etapa WHERE op_id=? AND etapa=? AND "
                + ("destino_item_codigo=?" if destino_cod else "destino_item_codigo IS NULL")
                + " LIMIT 1",
                (op_id, etapa_op, destino_cod) if destino_cod else (op_id, etapa_op),
            ).fetchone()
            if ja_tem_evento:
                continue
            adicionar_evento(con, op_id, etapa_op, "envio", hoje_iso, origem="manual",
                              destino_item_codigo=destino_cod)
    finally:
        con.close()
    return {"ok": True}


# ══════════════════════════════════════════════════════════════════════════════
# ABA GF — Galvanização Fogo: todos os itens em carteira com acabamento GF
# ══════════════════════════════════════════════════════════════════════════════

_SITU_ATIVAS = ("'APROVADO'","'ABERTO'","'EM ABERTO'","'EM PROCESSO'","'LIBERADO'","'BLOQUEADO'")

@app.get("/api/gf/carteira")
async def gf_carteira():
    """Todos os itens em carteira que são GF — acabamento 'Galvanização Fogo' OU
    'GF' no nome (pega kits e itens com acabamento cadastrado errado) —, com ou sem
    OP/OC. Tudo é ligado pelo número do pedido: `op_id`/`oc_id` só vêm preenchidos
    com vínculo ativo; `enviado_gf` = envio registrado na OP do pedido ou marcado
    à mão (gf_envios); `enviado_manual` = marcado à mão (pode ser desfeito)."""
    from pcp.production import roteiro_por_item
    con = connect()
    try:
        situ = ",".join(_SITU_ATIVAS)
        rows = con.execute(f"""
            SELECT c.pedido, c.item_codigo,
                   COALESCE(i.descricao, c.item_codigo) as descricao,
                   c.quantidade, c.data_entrega, c.cliente_nome
            FROM carteira c
            JOIN itens i ON i.codigo = c.item_codigo
            WHERE (i.acabamento = 'Galvanização Fogo'
                   OR i.descricao LIKE '% GF %' OR i.descricao LIKE '% GF')
              AND UPPER(TRIM(c.situacao)) IN ({situ})
            ORDER BY c.data_entrega, c.pedido
        """).fetchall()

        resultado = []
        for pedido, item_cod, desc, qtd, data_ent, cliente in rows:
            # OP ligada ao PEDIDO (coluna ordens_producao.pedido, ou op_pedidos
            # quando 1 OP atende vários pedidos). Não usa OP de outros pedidos.
            op_row = con.execute(
                """SELECT op_id FROM ordens_producao WHERE item_codigo=? AND pedido=?
                   UNION
                   SELECT op.op_id FROM op_pedidos opp
                     JOIN ordens_producao op ON op.op_id = opp.op_id
                    WHERE opp.pedido=? AND op.item_codigo=?
                   ORDER BY 1 DESC LIMIT 1""",
                (item_cod, pedido, pedido, item_cod)
            ).fetchone()
            op_id = op_row[0] if op_row else None

            # Envio já registrado: evento na OP do pedido OU marcação manual (gf_envios)
            enviado_op = False
            if op_id:
                enviado_op = con.execute(
                    "SELECT 1 FROM eventos_etapa WHERE op_id=? AND etapa='Galvanização Fogo' AND sentido='envio' LIMIT 1",
                    (op_id,)
                ).fetchone() is not None
                if enviado_op:
                    op_id = None  # sem OP ativa
            marcado = con.execute(
                "SELECT 1 FROM gf_envios WHERE pedido=? AND item_codigo=?", (pedido, item_cod)
            ).fetchone() is not None

            # Busca OC associada (pedido + item)
            oc_row = con.execute(
                "SELECT oc_id FROM ordens_compra WHERE item_codigo=? AND pedido=? AND status NOT IN ('cancelado','exportado') LIMIT 1",
                (item_cod, pedido)
            ).fetchone()
            oc_id = oc_row[0] if oc_row else None

            # Sem OP ativa nem OC do pedido: procura OC pendente sem filtro de
            # pedido (revenda sem pedido vinculado).
            if op_id is None and oc_id is None and not (enviado_op or marcado):
                oc_sem_pedido = con.execute(
                    "SELECT oc_id FROM ordens_compra WHERE item_codigo=? AND pedido IS NULL AND status NOT IN ('cancelado','exportado') LIMIT 1",
                    (item_cod,)
                ).fetchone()
                if oc_sem_pedido:
                    oc_id = oc_sem_pedido[0]

            resultado.append({
                "pedido": pedido,
                "item_codigo": item_cod,
                "descricao": desc,
                "quantidade": qtd,
                "data_entrega": data_ent,
                "cliente_nome": cliente,
                "op_id": op_id,
                "oc_id": oc_id,
                "enviado_gf": enviado_op or marcado,
                "enviado_manual": marcado and not enviado_op,
            })

        return resultado
    finally:
        con.close()


@app.post("/api/gf/marcar-enviado")
async def gf_marcar_enviado(payload: dict):
    """Marca item GF como enviado.
    Body: {"itens": [{"pedido": 21408, "op_id": 1|null, "oc_id": 2|null, "item_codigo": 123}]}
    - Sempre (com pedido): grava o envio em gf_envios.
    - Se tem op_id: registra evento 'envio' na etapa GF.
    - Se tem oc_id: atualiza status da OC para 'exportado'.
    """
    from pcp.production import adicionar_evento, roteiro_por_item
    from datetime import date as _date

    itens = payload.get("itens", [])
    if not itens:
        raise HTTPException(status_code=400, detail="itens é obrigatório")

    hoje_iso = _date.today().isoformat()
    processos = ["Galvanização Fogo"]
    con = connect()
    try:
        for it in itens:
            op_id  = it.get("op_id")
            oc_id  = it.get("oc_id")
            item_cod = it.get("item_codigo")
            pedido = it.get("pedido")

            # Vínculo direto pelo pedido — vale também pra item sem OP/OC
            if pedido and item_cod:
                con.execute(
                    "INSERT OR REPLACE INTO gf_envios (pedido, item_codigo, data_envio) VALUES (?,?,?)",
                    (int(pedido), int(item_cod), hoje_iso),
                )

            if op_id:
                row = con.execute(
                    "SELECT item_codigo, acabamento FROM ordens_producao WHERE op_id=?", (op_id,)
                ).fetchone()
                if row:
                    roteiro_etapas = [s["etapa"] for s in roteiro_por_item(con, row[0], row[1] or "")]
                    etapa_op = next((p for p in processos if p in roteiro_etapas), None) or "Galvanização Fogo"
                    ja = con.execute(
                        "SELECT 1 FROM eventos_etapa WHERE op_id=? AND etapa=? AND destino_item_codigo IS NULL LIMIT 1",
                        (op_id, etapa_op)
                    ).fetchone()
                    if not ja:
                        adicionar_evento(con, op_id, etapa_op, "envio", hoje_iso, origem="manual")

            if oc_id:
                con.execute("UPDATE ordens_compra SET status='exportado' WHERE oc_id=?", (oc_id,))
                con.commit()

        con.commit()
    finally:
        con.close()
    return {"ok": True}


@app.post("/api/gf/desmarcar-enviado")
async def gf_desmarcar_enviado(payload: dict):
    """Desfaz a marcação manual de envio. Body: {"pedido": 21408, "item_codigo": 123}.
    Não mexe em eventos já registrados na OP."""
    pedido, item_cod = payload.get("pedido"), payload.get("item_codigo")
    if not pedido or not item_cod:
        raise HTTPException(status_code=400, detail="pedido e item_codigo são obrigatórios")
    con = connect()
    try:
        con.execute("DELETE FROM gf_envios WHERE pedido=? AND item_codigo=?", (int(pedido), int(item_cod)))
        con.commit()
    finally:
        con.close()
    return {"ok": True}


@app.post("/api/gf/excel")
async def gf_excel(payload: dict):
    """Gera Excel com todos os itens GF selecionados (OP e OC)."""
    import io, openpyxl
    from fastapi.responses import StreamingResponse
    from datetime import date as _date

    itens = payload.get("itens", [])  # lista de {item_codigo, pedido, descricao, quantidade, data_entrega, cliente_nome, op_id, oc_id}
    if not itens:
        raise HTTPException(status_code=400, detail="itens é obrigatório")

    hoje = _date.today().isoformat()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "GF"
    cabecalho = ["Pedido", "Cód. Item", "Descrição", "Qtd", "Entrega", "Cliente", "OP", "OC"]
    ws.append(cabecalho)
    for it in itens:
        ws.append([
            it.get("pedido") or "",
            it.get("item_codigo") or "",
            it.get("descricao") or "",
            it.get("quantidade") or 0,
            it.get("data_entrega") or "",
            it.get("cliente_nome") or "",
            it.get("op_id") or "",
            it.get("oc_id") or "",
        ])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="gf_{hoje}.xlsx"'},
    )


@app.post("/api/ops/gerar")
async def gerar_ops_endpoint():
    """Gera OPs para TODOS os itens com falta > 0."""
    from pcp.calc import calcular_necessidade_liquida
    from pcp.production import gerar_ops
    con = connect()
    try:
        necessidade = calcular_necessidade_liquida(con)
        op_ids = gerar_ops(con, necessidade)
    finally:
        con.close()
    return {"ops_criadas": len(op_ids), "op_ids": op_ids}


@app.post("/api/ops/gerar-selecionados")
async def gerar_ops_selecionados(payload: dict):
    """Gera OPs apenas para os itens informados (lista de item_codigo)."""
    from pcp.calc import calcular_necessidade_liquida
    from pcp.production import gerar_ops
    codigos = set(payload.get("itens", []))
    if not codigos:
        raise HTTPException(status_code=400, detail="Nenhum item informado")
    con = connect()
    try:
        necessidade = calcular_necessidade_liquida(con)
        filtrada = [n for n in necessidade if n["item_codigo"] in codigos]
        op_ids = gerar_ops(con, filtrada)
    finally:
        con.close()
    return {"ops_criadas": len(op_ids), "op_ids": op_ids}


@app.post("/api/ops/gerar-lista")
async def gerar_ops_lista(payload: dict):
    """
    Gera OPs a partir de uma lista explícita de {item_codigo, quantidade, data_entrega?}.
    Permite múltiplas OPs por item (fragmentação de estoque).
    """
    from pcp.scheduling import calcular_datas_op, calcular_datas_op_por_inicio, salvar_datas_op
    from datetime import date as _date, datetime as _dt

    entradas = payload.get("ops", [])
    if not entradas:
        raise HTTPException(status_code=400, detail="Nenhuma OP informada")

    con = connect()
    hoje = _date.today()
    criados = []
    try:
        for entrada in entradas:
            cod = int(entrada["item_codigo"])
            qtd = int(entrada.get("quantidade") or 0)
            if qtd <= 0:
                continue

            def _parse_date(raw):
                if not raw:
                    return None
                try:
                    return _dt.strptime(str(raw).split("T")[0], "%Y-%m-%d").date()
                except Exception:
                    return None

            data_entrega = _parse_date(entrada.get("data_entrega")) or hoje
            data_inicio_explicita = _parse_date(entrada.get("data_inicio"))
            pedido_vinculado = entrada.get("pedido") or None
            if pedido_vinculado is not None:
                try:
                    pedido_vinculado = int(pedido_vinculado)
                except Exception:
                    pedido_vinculado = None

            # Itens não sob_demanda podem vincular VÁRIOS pedidos a 1 OP só
            # (op_pedidos) — diferente de `pedido` acima, que é 1:1 e usado
            # em sob_demanda (1 OP por pedido).
            pedidos_vinculados = []
            for p in (entrada.get("pedidos") or []):
                try:
                    pedidos_vinculados.append(int(p))
                except Exception:
                    continue

            row = con.execute("SELECT acabamento FROM itens WHERE codigo=?", (cod,)).fetchone()
            acabamento = row[0] if row else None

            data_criacao = data_inicio_explicita or hoje

            cur = con.execute(
                "INSERT INTO ordens_producao (item_codigo, quantidade, acabamento, data_criacao, origem, pedido) "
                "VALUES (?,?,?,?,?,?)",
                (cod, qtd, acabamento, data_criacao.isoformat(), "demanda", pedido_vinculado),
            )
            op_id = cur.lastrowid
            criados.append(op_id)

            for p in pedidos_vinculados:
                con.execute(
                    "INSERT OR IGNORE INTO op_pedidos (op_id, pedido) VALUES (?,?)",
                    (op_id, p),
                )

            if acabamento:
                if data_inicio_explicita:
                    # Usa a data de início fornecida pelo usuário → agenda etapas para frente
                    datas = calcular_datas_op_por_inicio(con, op_id, cod, acabamento, data_inicio_explicita)
                else:
                    datas = calcular_datas_op(con, op_id, cod, acabamento, data_entrega)
                if datas:
                    salvar_datas_op(con, op_id, datas)

        con.commit()
    finally:
        con.close()
    return {"ops_criadas": len(criados), "op_ids": criados}


@app.post("/api/ops/gerar-combinada")
async def gerar_op_combinada(payload: dict):
    """
    Gera 1 OP combinada pra itens 'iguais' (mesma peça, acabamento diferente
    — ex: NAT e GE da mesma medida) que tenham falta ao mesmo tempo e sejam
    política='estoque'. A OP é criada sob o item PRIMITIVO (Natural) com a
    quantidade somada de todos; Laminação/Dobra são compartilhadas, e cada
    variante entra em op_destinos com sua própria quantidade — a partir do
    banho, cada destino é rastreado (e aparece na fila/folha) separadamente.

    Body: {"item_codigos": [4642, 4646], "data_inicio"?: "YYYY-MM-DD"}
    """
    from datetime import date as _date, datetime as _dt
    from pcp.calc import calcular_necessidade_liquida, agrupar_familias_estoque
    from pcp.production import roteiro_por_item
    from pcp.scheduling import _prazo_etapa, _adicionar_dias_uteis

    item_codigos = [int(c) for c in payload.get("item_codigos", [])]
    if len(item_codigos) < 2:
        raise HTTPException(status_code=400, detail="Informe ao menos 2 itens da mesma família")

    hoje = _date.today()
    try:
        data_inicio = _dt.strptime(payload["data_inicio"], "%Y-%m-%d").date() if payload.get("data_inicio") else hoje
    except Exception:
        raise HTTPException(status_code=400, detail="data_inicio inválida")

    con = connect()
    try:
        familias = agrupar_familias_estoque(con)
        primitivos = {familias.get(cod, {}).get("primitivo") for cod in item_codigos}
        if None in primitivos or len(primitivos) != 1:
            raise HTTPException(
                status_code=400,
                detail="Os itens informados não pertencem todos à mesma família de estoque",
            )
        primitivo = primitivos.pop()

        linhas = calcular_necessidade_liquida(con)
        falta_pedido: dict[int, float] = {}
        falta_estoque: dict[int, float] = {}
        for l in linhas:
            if l["item_codigo"] not in item_codigos:
                continue
            destino_dict = falta_pedido if l["tipo"] == "carteira" else falta_estoque
            destino_dict[l["item_codigo"]] = destino_dict.get(l["item_codigo"], 0) + (l["falta"] or 0)

        destinos = [
            (cod, falta_pedido.get(cod, 0) + falta_estoque.get(cod, 0), falta_pedido.get(cod, 0), falta_estoque.get(cod, 0))
            for cod in item_codigos
            if falta_pedido.get(cod, 0) + falta_estoque.get(cod, 0) > 0
        ]
        if not destinos:
            raise HTTPException(status_code=400, detail="Nenhum dos itens informados tem falta no momento")

        qtd_total = sum(q for _, q, _, _ in destinos)

        cur = con.execute(
            "INSERT INTO ordens_producao (item_codigo, quantidade, acabamento, data_criacao, origem) "
            "VALUES (?,?,?,?,?)",
            (primitivo, qtd_total, "Natural", data_inicio.isoformat(), "demanda"),
        )
        op_id = cur.lastrowid

        # Etapas compartilhadas (Laminação + Dobra, se houver) — feitas uma
        # vez só pro lote inteiro, antes de se dividir nos destinos.
        roteiro_primitivo = roteiro_por_item(con, primitivo, "Natural")
        cursor_data = data_inicio
        datas_compartilhadas = []
        for etapa_obj in roteiro_primitivo:
            etapa = etapa_obj["etapa"]
            if etapa == "Finalização":
                continue
            dias = _prazo_etapa(con, primitivo, etapa, "Natural")
            if dias <= 0:
                continue
            fim = _adicionar_dias_uteis(cursor_data, dias)
            datas_compartilhadas.append((etapa, cursor_data, fim))
            cursor_data = fim
        ponto_pos_compartilhado = cursor_data

        con.executemany(
            "INSERT INTO op_datas_etapa (op_id, etapa, data_inicio, data_fim) VALUES (?,?,?,?)",
            [(op_id, et, ini.isoformat(), fim.isoformat()) for et, ini, fim in datas_compartilhadas],
        )

        destinos_info = []
        for item_cod, qtd, qtd_pedido, qtd_estoque in destinos:
            con.execute(
                "INSERT INTO op_destinos (op_id, item_codigo, quantidade, quantidade_pedido, quantidade_estoque) "
                "VALUES (?,?,?,?,?)",
                (op_id, item_cod, qtd, qtd_pedido, qtd_estoque),
            )
            acab_row = con.execute("SELECT acabamento FROM itens WHERE codigo=?", (item_cod,)).fetchone()
            acabamento_destino = acab_row[0] if acab_row else None
            tem_banho = acabamento_destino and acabamento_destino != "Natural" and any(
                e["etapa"] == acabamento_destino for e in roteiro_por_item(con, item_cod, acabamento_destino)
            )
            if tem_banho:
                dias = _prazo_etapa(con, item_cod, acabamento_destino, acabamento_destino)
                if dias > 0:
                    fim = _adicionar_dias_uteis(ponto_pos_compartilhado, dias)
                    con.execute(
                        "INSERT INTO op_datas_etapa (op_id, etapa, data_inicio, data_fim) VALUES (?,?,?,?)",
                        (op_id, acabamento_destino, ponto_pos_compartilhado.isoformat(), fim.isoformat()),
                    )
            destinos_info.append({
                "item_codigo": item_cod, "quantidade": qtd,
                "quantidade_pedido": qtd_pedido, "quantidade_estoque": qtd_estoque,
                "acabamento": acabamento_destino, "precisa_banho": bool(tem_banho),
            })

        con.commit()
    finally:
        con.close()

    return {
        "op_id": op_id,
        "item_primitivo": primitivo,
        "quantidade_total": qtd_total,
        "destinos": destinos_info,
    }


@app.get("/api/ops/hoje")
async def ops_para_hoje(data: str = None):
    """OPs cuja data_inicio_sugerida da primeira etapa é <= data (padrão: hoje), ainda não iniciadas."""
    from datetime import date as _date
    ref = data or _date.today().isoformat()
    con = connect()
    rows = con.execute(
        """SELECT op.op_id, op.item_codigo, COALESCE(i.descricao,'') as desc,
                  op.quantidade, op.acabamento, op.data_criacao,
                  ode.data_inicio, ode.data_fim, ode.etapa
           FROM ordens_producao op
           LEFT JOIN itens i ON i.codigo = op.item_codigo
           JOIN op_datas_etapa ode ON ode.op_id = op.op_id
           WHERE ode.etapa = (
               SELECT etapa FROM op_datas_etapa
               WHERE op_id = op.op_id ORDER BY data_inicio LIMIT 1
           )
           AND ode.data_inicio <= ?
           AND op.op_id NOT IN (
               SELECT DISTINCT op_id FROM eventos_etapa
           )
           ORDER BY ode.data_inicio""",
        (ref,),
    ).fetchall()
    from pcp.maquinas import vinculos_de_varias
    vinc = vinculos_de_varias(con, [r[0] for r in rows])
    con.close()
    return [
        {
            "op_id":         r[0],
            "item_codigo":   r[1],
            "descricao":     r[2],
            "quantidade":    r[3],
            "acabamento":    r[4],
            "data_criacao":  _normalizar_data(r[5]),
            "data_inicio":   r[6],
            "data_fim_etapa":r[7],
            "primeira_etapa":r[8],
            "cortadora_id":  (vinc.get(r[0], {}).get("cortadora") or {}).get("id"),
            "laminadora_id": (vinc.get(r[0], {}).get("laminadora") or {}).get("id"),
        }
        for r in rows
    ]


@app.post("/api/ops/iniciar-lote")
async def iniciar_ops_lote(payload: dict):
    """Registra início da primeira etapa para cada OP informada (se ainda não iniciada)."""
    from datetime import date as _date
    op_ids = payload.get("op_ids", [])
    if not op_ids:
        raise HTTPException(status_code=400, detail="Nenhuma OP informada")
    con = connect()
    hoje = _date.today().isoformat()
    iniciadas = 0
    for op_id in op_ids:
        # Descobre a primeira etapa
        row = con.execute(
            "SELECT etapa FROM op_datas_etapa WHERE op_id=? ORDER BY data_inicio LIMIT 1",
            (op_id,)
        ).fetchone()
        if not row:
            continue
        primeira_etapa = row[0]
        # Não registra se já há evento para essa OP
        ja = con.execute(
            "SELECT 1 FROM eventos_etapa WHERE op_id=? AND etapa=? LIMIT 1",
            (op_id, primeira_etapa)
        ).fetchone()
        if ja:
            continue
        con.execute(
            "INSERT INTO eventos_etapa (op_id, etapa, sentido, data, origem) VALUES (?,?,?,?,?)",
            (op_id, primeira_etapa, "iniciado", hoje, "manual")
        )
        iniciadas += 1
    con.commit()
    con.close()
    return {"iniciadas": iniciadas}


@app.get("/api/estoque/consulta/{codigo}")
async def estoque_consulta_item(codigo: int):
    """Detalhe de um item: estoque, carteira, curva, BOM se for kit."""
    con = connect()
    # Item info
    item = con.execute(
        "SELECT codigo, descricao, tipo, acabamento, unidade, curva FROM itens WHERE codigo=?",
        (codigo,)
    ).fetchone()
    if not item:
        raise HTTPException(status_code=404, detail="Item não encontrado")
    # Estoque
    est_row = con.execute(
        "SELECT SUM(quantidade), definicao FROM estoque WHERE item_codigo=?", (codigo,)
    ).fetchone()
    estoque_qty = est_row[0] or 0 if est_row else 0
    definicao = est_row[1] if est_row else None
    # Carteira
    cart_row = con.execute(
        "SELECT SUM(quantidade) FROM carteira WHERE item_codigo=? AND UPPER(TRIM(situacao)) IN ('APROVADO','ABERTO','EM ABERTO','EM PROCESSO','LIBERADO','BLOQUEADO')",
        (codigo,)
    ).fetchone()
    carteira_qty = cart_row[0] or 0 if cart_row else 0
    # BOM se for kit
    componentes = []
    filhos = con.execute(
        "SELECT b.componente_codigo, i.descricao, b.quantidade FROM bom b LEFT JOIN itens i ON i.codigo=b.componente_codigo WHERE b.kit_codigo=?",
        (codigo,)
    ).fetchall()
    for comp_cod, comp_desc, comp_qtd in filhos:
        est_comp = con.execute("SELECT SUM(quantidade) FROM estoque WHERE item_codigo=?", (comp_cod,)).fetchone()
        cart_comp = con.execute(
            "SELECT SUM(quantidade) FROM carteira WHERE item_codigo=? AND UPPER(TRIM(situacao)) IN ('APROVADO','ABERTO','EM ABERTO','EM PROCESSO','LIBERADO','BLOQUEADO')",
            (comp_cod,)
        ).fetchone()
        componentes.append({
            "codigo": comp_cod, "descricao": comp_desc,
            "qtd_por_kit": comp_qtd,
            "estoque": (est_comp[0] or 0) if est_comp else 0,
            "carteira": (cart_comp[0] or 0) if cart_comp else 0,
        })
    con.close()
    return {
        "codigo": item[0], "descricao": item[1], "tipo": item[2],
        "acabamento": item[3], "unidade": item[4], "curva": item[5],
        "definicao": definicao,
        "estoque": estoque_qty,
        "carteira": carteira_qty,
        "disponivel": estoque_qty - carteira_qty,
        "componentes": componentes,
    }


@app.get("/api/ops/{op_id}/datas")
async def op_datas_endpoint(op_id: int):
    """Datas sugeridas por etapa da OP e atrasos em relação a hoje."""
    from datetime import date as _date
    hoje = _date.today().isoformat()
    con = connect()
    rows = con.execute(
        "SELECT etapa, data_inicio, data_fim FROM op_datas_etapa WHERE op_id=? ORDER BY data_inicio",
        (op_id,),
    ).fetchall()
    # Último evento por etapa para saber o que foi concluído
    eventos = {}
    for etapa, sentido, data in con.execute(
        "SELECT etapa, sentido, data FROM eventos_etapa WHERE op_id=? ORDER BY rowid",
        (op_id,),
    ):
        eventos[etapa] = {"sentido": sentido, "data": data}
    con.close()

    datas = []
    for etapa, inicio, fim in rows:
        ev = eventos.get(etapa, {})
        concluida = ev.get("sentido") in ("concluido", "retorno")
        atrasada = not concluida and fim and fim < hoje
        datas.append({
            "etapa": etapa,
            "data_inicio": inicio,
            "data_fim": fim,
            "concluida": concluida,
            "atrasada": atrasada,
            "evento": ev or None,
        })
    return {"op_id": op_id, "datas": datas}


@app.put("/api/ops/{op_id}/datas/{etapa}")
async def op_data_etapa_set(op_id: int, etapa: str, payload: dict):
    """Ajusta manualmente o prazo (data_fim, e opcionalmente data_inicio) de
    UMA etapa de UMA OP específica — não afeta outras OPs do mesmo item.
    Body: {"data_fim": "YYYY-MM-DD", "data_inicio": "YYYY-MM-DD"?}"""
    data_fim = payload.get("data_fim")
    data_inicio = payload.get("data_inicio")
    if not data_fim:
        raise HTTPException(status_code=400, detail="data_fim é obrigatório")

    con = connect()
    row = con.execute(
        "SELECT 1 FROM op_datas_etapa WHERE op_id=? AND etapa=?", (op_id, etapa)
    ).fetchone()
    if not row:
        con.close()
        raise HTTPException(status_code=404, detail=f"Etapa '{etapa}' não encontrada na OP {op_id}")

    if data_inicio:
        con.execute(
            "UPDATE op_datas_etapa SET data_fim=?, data_inicio=? WHERE op_id=? AND etapa=?",
            (data_fim, data_inicio, op_id, etapa),
        )
    else:
        con.execute(
            "UPDATE op_datas_etapa SET data_fim=? WHERE op_id=? AND etapa=?",
            (data_fim, op_id, etapa),
        )
    con.commit()
    con.close()
    return {"sucesso": True, "op_id": op_id, "etapa": etapa, "data_fim": data_fim}


@app.get("/api/ops/{op_id}/status")
async def op_status_endpoint(op_id: int):
    """Status detalhado de uma OP (derivado dos eventos)."""
    from pcp.production import status_op
    con = connect()
    try:
        result = status_op(con, op_id)
    finally:
        con.close()
    if "erro" in result:
        raise HTTPException(status_code=404, detail=result["erro"])
    return result


@app.get("/api/ops/{op_id}/destinos")
async def op_destinos_endpoint(op_id: int):
    """Destinos de uma OP combinada (itens 'iguais' agrupados — ver
    op_destinos), cada um com seu status derivado a partir do banho."""
    from pcp.production import roteiro_por_item
    con = connect()
    try:
        rows = con.execute(
            """SELECT od.item_codigo, od.quantidade, COALESCE(i.descricao,''), i.acabamento,
                      od.quantidade_pedido, od.quantidade_estoque
               FROM op_destinos od LEFT JOIN itens i ON i.codigo = od.item_codigo
               WHERE od.op_id = ?""",
            (op_id,),
        ).fetchall()
        destinos = []
        for item_cod, qtd, desc, acabamento, qtd_pedido, qtd_estoque in rows:
            roteiro = [s["etapa"] for s in roteiro_por_item(con, item_cod, acabamento or "")]
            eventos_destino = con.execute(
                "SELECT etapa, sentido, data, evento_id FROM eventos_etapa WHERE op_id=? AND destino_item_codigo=? ORDER BY rowid",
                (op_id, item_cod),
            ).fetchall()
            eventos_op = con.execute(
                "SELECT etapa, sentido, data, evento_id FROM eventos_etapa WHERE op_id=? AND destino_item_codigo IS NULL ORDER BY rowid",
                (op_id,),
            ).fetchall()
            por_etapa = {}
            for etapa, sentido, data, evento_id in eventos_op + eventos_destino:
                por_etapa[etapa] = {"sentido": sentido, "data": data, "evento_id": evento_id}
            concluido_final = por_etapa.get("Finalização", {}).get("sentido") == "concluido"
            destinos.append({
                "item_codigo": item_cod,
                "descricao": desc,
                "quantidade": qtd,
                "quantidade_pedido": qtd_pedido,
                "quantidade_estoque": qtd_estoque,
                "acabamento": acabamento,
                "roteiro": roteiro,
                "status_por_etapa": por_etapa,
                "concluido": concluido_final,
            })
    finally:
        con.close()
    return {"op_id": op_id, "destinos": destinos}


@app.post("/api/ops/{op_id}/evento")
async def adicionar_evento_endpoint(op_id: int, payload: dict):
    """Registra evento de etapa numa OP. Se `destino_item_codigo` for
    informado, o evento é específico de um destino de OP combinada
    (ver op_destinos) — banho/finalização rastreados por destino."""
    from pcp.production import adicionar_evento
    etapa   = payload.get("etapa")
    sentido = payload.get("sentido")
    data    = payload.get("data")
    origem  = payload.get("origem", "manual")
    foto_ref = payload.get("foto_ref")
    destino_item_codigo = payload.get("destino_item_codigo")

    if not all([etapa, sentido, data]):
        raise HTTPException(status_code=400, detail="etapa, sentido e data são obrigatórios")

    con = connect()
    try:
        evento_id = adicionar_evento(con, op_id, etapa, sentido, data, origem, foto_ref,
                                      destino_item_codigo=destino_item_codigo)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        con.close()
    return {"sucesso": True, "evento_id": evento_id}


@app.delete("/api/ops/{op_id}/evento/{evento_id}")
async def excluir_evento_endpoint(op_id: int, evento_id: int):
    """Exclui um lançamento específico (ex: marcou 'enviado para Zincagem'
    por engano). Não tem como desfazer depois — é exclusão de verdade."""
    con = connect()
    try:
        row = con.execute(
            "SELECT 1 FROM eventos_etapa WHERE evento_id=? AND op_id=?", (evento_id, op_id)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Evento {evento_id} não encontrado nessa OP")
        con.execute("DELETE FROM eventos_etapa WHERE evento_id=?", (evento_id,))
        con.commit()
    finally:
        con.close()
    return {"sucesso": True, "evento_id": evento_id}


@app.get("/api/solicitacoes")
async def solicitacoes_list():
    """Lista as solicitações (mais recentes primeiro), importando antes as
    novas respostas do Google Forms. Se a planilha estiver inacessível,
    devolve o que já está salvo e informa o erro em `aviso`."""
    from pcp.solicitacoes import sincronizar
    con = connect()
    try:
        aviso = None
        try:
            sincronizar(con)
        except Exception as e:
            aviso = f"Não foi possível atualizar pela planilha: {e}"
        rows = con.execute(
            "SELECT id, nome, pedido, cliente, descricao, data_solicitacao, resposta, data_resposta "
            "FROM solicitacoes ORDER BY data_solicitacao DESC, id DESC"
        ).fetchall()
    finally:
        con.close()
    cols = ["id", "nome", "pedido", "cliente", "descricao", "data_solicitacao", "resposta", "data_resposta"]
    return {"aviso": aviso, "itens": [dict(zip(cols, r)) for r in rows]}


@app.get("/api/followup")
async def followup_list():
    """Linhas do follow up (sincroniza com a carteira antes de listar)."""
    from pcp.followup import listar
    con = connect()
    try:
        return {"itens": listar(con)}
    finally:
        con.close()


@app.put("/api/followup/{pedido}")
async def followup_atualizar(pedido: int, payload: dict):
    """Grava campos editáveis do pedido: data_prevista, data_prevista_2, motivo, vendedor."""
    from pcp.followup import atualizar
    con = connect()
    try:
        if not atualizar(con, pedido, payload):
            raise HTTPException(status_code=404, detail="Pedido não está no follow up")
    finally:
        con.close()
    return {"sucesso": True}


@app.get("/followup", response_class=HTMLResponse)
async def followup_pagina(request: Request):
    """Página standalone do follow up dos pedidos."""
    return _pagina_com_base(request, """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Follow up de Pedidos — MUBEC</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;700;900&display=swap">
  <link rel="icon" href="__ROOT_PATH__/mubec-forma-cor.svg">
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: system-ui, Arial, sans-serif; background: #F4F5F5; color: #000000; }
    .hdr { background: #000000; color: #fff; padding: 12px 24px; display: flex; align-items: center; gap: 16px; flex-wrap: wrap; }
    .hdr h1 { font-size: 17px; flex: 1; }
    .hdr span { font-size: 12px; color: #5C6566; }
    .hdr #salvo.ok { color: #48D597; }
    .hdr #salvo.erro { color: #E9B9A3; font-weight: 700; }
    .hdr input { padding: 5px 10px; border-radius: 5px; border: none; width: 220px; font-size: 13px; }
    .hdr button { background: #000000; color: #fff; border: none; border-radius: 5px; padding: 5px 14px; cursor: pointer; font-size: 13px; }
    .wrap { padding: 16px 24px; }
    .tabela { overflow-x: auto; background: #fff; border-radius: 8px; box-shadow: 0 1px 4px rgba(0,0,0,.08); }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th { background: #000000; color: #fff; padding: 8px 10px; text-align: left; position: sticky; top: 0; white-space: nowrap; }
    td { padding: 6px 10px; border-bottom: 1px solid #F4F5F5; vertical-align: middle; }
    tr.concluido td { background: #E3F7EE; }
    .mono { font-family: monospace; }
    .nowrap { white-space: nowrap; }
    .atrasado { color: #8A2C0D; font-weight: 700; }
    input.campo { padding: 4px 6px; border: 1px solid #D9DCDC; border-radius: 4px; font: inherit; font-size: 13px; width: 100%; background: #fff; }
    input.campo:disabled { background: transparent; border-color: transparent; color: #1E7A52; }
    input.dm { width: 80px; text-align: center; }
    input.dm.invalido { border-color: #8A2C0D; background: #FFE8D9; }
    input.motivo { min-width: 260px; }
    .ok-badge { color: #1E7A52; font-weight: 700; white-space: nowrap; }
    #vazio { text-align: center; color: #4D5556; padding: 40px; display: none; }
  </style>
  <style>
    /* Design Mubec — mesmos tokens do FlowLog */
    :root { --preto:#000000; --verde:#48D597; --verde-hover:#3BC487; --cinza:#717C7D; --texto2:#4D5556;
            --c1:#F4F5F5; --c2:#E3E6E6; --c3:#D9DCDC; --r-card:0 18px 0 18px; --r-btn:0 10px 0 10px; --r-badge:0 6px 0 6px; }
    body { font-family: "DM Sans", Arial, sans-serif !important; background: #FFFFFF !important; }
    .hdr { background: var(--preto) !important; padding: 16px 28px !important; gap: 18px !important; align-items: center; }
    .hdr .logo { height: 26px; width: auto; display: block; }
    .hdr h1 { font-size: 15px !important; font-weight: 700; color: #FFFFFF; padding-left: 18px; border-left: 1px solid var(--cinza); letter-spacing: .02em; }
    .hdr span { color: #A3ABAC !important; }
    .hdr #salvo.ok { color: var(--verde) !important; }
    .hdr #salvo.erro { color: #E9B9A3 !important; }
    .hdr input { border-radius: var(--r-badge) !important; border: 1px solid var(--cinza) !important; background: var(--preto) !important; color: #FFFFFF !important; padding: 7px 10px !important; }
    .hdr input::placeholder { color: #A3ABAC; }
    .hdr button { background: var(--verde) !important; color: var(--preto) !important; border: none !important; border-radius: var(--r-btn) !important; font-weight: 700 !important; padding: 8px 16px !important; }
    .hdr button:hover { background: var(--verde-hover) !important; }
    .tabela, .card, .search-box, .result-card { border: 1px solid var(--c3); border-radius: var(--r-card) !important; box-shadow: none !important; }
    th { background: var(--preto) !important; color: #FFFFFF !important; font-weight: 700; }
    input.campo, textarea, .search-box input { border-radius: var(--r-badge) !important; }
    .salvar { background: var(--verde) !important; color: var(--preto) !important; border-radius: var(--r-btn) !important; font-weight: 700 !important; }
    .salvar:disabled { background: var(--c2) !important; color: var(--texto2) !important; }
    .modal-overlay { background: rgba(0,0,0,.55) !important; }
    .modal { border-radius: var(--r-card) !important; box-shadow: none !important; }
    .tab.active { border-bottom-color: var(--verde) !important; color: var(--preto) !important; font-weight: 700; }
    .badge { border-radius: var(--r-badge) !important; }
    .badge-a { background: var(--verde) !important; color: var(--preto) !important; }
    .badge-bc { background: var(--c2) !important; color: var(--preto) !important; }
    .aviso-curva-bc { border-radius: var(--r-card) !important; }
    .aviso, .status .warn { border-radius: var(--r-badge) !important; }
  </style>
</head>
<body>
  <div class="hdr">
    <img class="logo" src="__ROOT_PATH__/mubec-horizontal-branco.svg" alt="MUBEC">
    <h1>Follow up de Pedidos</h1>
    <span id="salvo"></span>
    <span id="contagem"></span>
    <input id="busca" placeholder="Buscar..." oninput="render()">
    <button onclick="carregar()">Atualizar</button>
  </div>
  <div class="wrap">
    <div class="tabela">
      <table>
        <thead><tr>
          <th>Pedido</th><th>Cliente</th><th>Data de entrega</th>
          <th>Data prevista</th><th>Data prevista 2</th><th>Motivo</th><th></th>
        </tr></thead>
        <tbody id="corpo"></tbody>
      </table>
      <div id="vazio">Nenhum pedido.</div>
    </div>
  </div>

<script>
const BASE = '__ROOT_PATH__';  // '' na raiz, '/pcp' dentro do FlowLog
let ITENS = [];
const HOJE = new Date().toLocaleDateString('sv-SE'); // YYYY-MM-DD no fuso local

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function fmtData(v) { return v ? v.slice(0, 10).split('-').reverse().join('/') : '—'; }

function avisoSalvo(ok, msg) {
  const el = document.getElementById('salvo');
  el.className = ok ? 'ok' : 'erro';
  el.textContent = ok ? '✓ Salvo às ' + new Date().toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' }) : msg;
}

async function carregar(auto = false) {
  // não derruba o que está sendo digitado numa atualização automática
  if (auto && document.activeElement && document.activeElement.classList.contains('campo')) return;
  try {
    const r = await fetch(BASE + '/api/followup');
    if (!r.ok) throw new Error('Erro ' + r.status);
    ITENS = (await r.json()).itens;
    render();
  } catch (e) {
    if (!auto) document.getElementById('corpo').innerHTML =
      '<tr><td colspan="7" style="color:#8A2C0D">Erro ao carregar: ' + esc(e.message) + '</td></tr>';
  }
}

function render() {
  const f = document.getElementById('busca').value.toLowerCase();
  const lista = ITENS.filter(it => !f ||
    [it.pedido, it.cliente, it.motivo].some(v => String(v ?? '').toLowerCase().includes(f)));
  const ativos = ITENS.filter(it => !it.concluido).length;
  document.getElementById('contagem').textContent = `${ativos} em andamento · ${ITENS.length - ativos} concluídos`;
  document.getElementById('vazio').style.display = lista.length ? 'none' : 'block';
  document.getElementById('corpo').innerHTML = lista.map(it => {
    const dis = it.concluido ? 'disabled' : '';
    const atrasado = !it.concluido && it.data_entrega && it.data_entrega < HOJE;
    return `
    <tr class="${it.concluido ? 'concluido' : ''}">
      <td class="mono">${it.pedido}</td>
      <td>${esc(it.cliente) || '—'}</td>
      <td class="nowrap ${atrasado ? 'atrasado' : ''}">${fmtData(it.data_entrega)}${atrasado ? ' ⚠' : ''}</td>
      <td><input class="campo dm" ${dis} value="${deISO(it.data_prevista)}" placeholder="dd/mm" maxlength="5" inputmode="numeric"
            oninput="mascaraDM(this)" onchange="salvarData(${it.pedido}, 'data_prevista', this)"></td>
      <td><input class="campo dm" ${dis} value="${deISO(it.data_prevista_2)}" placeholder="dd/mm" maxlength="5" inputmode="numeric"
            oninput="mascaraDM(this)" onchange="salvarData(${it.pedido}, 'data_prevista_2', this)"></td>
      <td><input class="campo motivo" ${dis} value="${esc(it.motivo)}" placeholder="motivo..." onchange="salvar(${it.pedido}, 'motivo', this.value)"></td>
      <td>${it.concluido ? '<span class="ok-badge">✓ Concluído</span>' : ''}</td>
    </tr>`;
  }).join('');
}

// Data prevista só com dia/mês: no banco vai a data completa (YYYY-MM-DD).
function deISO(iso) { return iso ? iso.slice(8, 10) + '/' + iso.slice(5, 7) : ''; }

function mascaraDM(el) {
  const d = el.value.replace(/[^0-9]/g, '').slice(0, 4);
  el.value = d.length > 2 ? d.slice(0, 2) + '/' + d.slice(2) : d;
  el.classList.remove('invalido');
}

// "15/12" -> "2026-12-15". Ano: o atual; se a data cair a mais de ~6 meses no passado, o próximo.
function paraISO(txt) {
  const partes = txt.trim().split('/');
  if (partes.length !== 2 || !partes.every(x => x.length >= 1 && x.length <= 2 && !isNaN(x))) return null;
  const dia = +partes[0], mes = +partes[1];
  const hoje = new Date(); hoje.setHours(0, 0, 0, 0);
  let ano = hoje.getFullYear();
  const montar = a => new Date(a, mes - 1, dia);
  let d = montar(ano);
  if (d.getMonth() !== mes - 1 || d.getDate() !== dia) return null;   // 31/02 etc.
  if (hoje - d > 183 * 86400000) { ano++; d = montar(ano); }
  return `${ano}-${String(mes).padStart(2, '0')}-${String(dia).padStart(2, '0')}`;
}

async function salvarData(pedido, campo, el) {
  const txt = el.value.trim();
  const it = ITENS.find(x => x.pedido === pedido);
  if (txt === '') { await salvar(pedido, campo, ''); return; }
  const iso = paraISO(txt);
  if (!iso) {
    el.classList.add('invalido');
    avisoSalvo(false, '⚠ Data inválida — use dia/mês, ex.: 15/12');
    el.value = deISO(it[campo]);   // volta ao valor salvo
    setTimeout(() => el.classList.remove('invalido'), 1500);
    return;
  }
  await salvar(pedido, campo, iso);
  el.value = deISO(iso);
}

async function salvar(pedido, campo, valor) {
  try {
    const r = await fetch(BASE + '/api/followup/' + pedido, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ [campo]: valor }),
    });
    if (!r.ok) throw new Error('Erro ' + r.status);
    const it = ITENS.find(x => x.pedido === pedido);
    it[campo] = valor.trim();
    avisoSalvo(true);
  } catch (e) {
    avisoSalvo(false, '⚠ Não salvou: ' + e.message);
  }
}

carregar();
setInterval(() => carregar(true), 60000);
</script>
</body>
</html>
""")


@app.get("/solicitacoes", response_class=HTMLResponse)
async def solicitacoes_pagina(request: Request):
    """Página standalone das solicitações (Google Forms) — mesma API da aba do PCP."""
    return _pagina_com_base(request, """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Solicitações — MUBEC</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;700;900&display=swap">
  <link rel="icon" href="__ROOT_PATH__/mubec-forma-cor.svg">
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: system-ui, Arial, sans-serif; background: #F4F5F5; color: #000000; }
    .hdr { background: #000000; color: #fff; padding: 12px 24px; display: flex; align-items: center; gap: 16px; flex-wrap: wrap; }
    .hdr h1 { font-size: 17px; flex: 1; }
    .hdr span { font-size: 12px; color: #5C6566; }
    .hdr input { padding: 5px 10px; border-radius: 5px; border: none; width: 220px; font-size: 13px; }
    .hdr button { background: #000000; color: #fff; border: none; border-radius: 5px; padding: 5px 14px; cursor: pointer; font-size: 13px; }
    .wrap { padding: 16px 24px; }
    .aviso { background: #FFE8D9; border: 1px solid #E9B9A3; color: #8A2C0D; padding: 8px 12px; border-radius: 6px; margin-bottom: 12px; font-size: 13px; display: none; }
    .tabela { overflow-x: auto; background: #fff; border-radius: 8px; box-shadow: 0 1px 4px rgba(0,0,0,.08); }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th { background: #000000; color: #fff; padding: 8px 10px; text-align: left; position: sticky; top: 0; white-space: nowrap; }
    td { padding: 8px 10px; border-bottom: 1px solid #F4F5F5; vertical-align: top; }
    tr.pendente td:first-child { box-shadow: inset 4px 0 0 #8A2C0D; }  /* faixa: sem resposta */
    .desc { white-space: pre-wrap; max-width: 340px; }
    .nowrap { white-space: nowrap; }
    .mono { font-family: monospace; }
    .resp { display: flex; gap: 6px; align-items: flex-start; min-width: 300px; }
    textarea { flex: 1; padding: 5px 7px; border: 1px solid #D9DCDC; border-radius: 4px; font: inherit; font-size: 13px; resize: vertical; }
    .salvar { border: none; border-radius: 5px; padding: 5px 12px; font-weight: 600; cursor: pointer; background: #1E7A52; color: #fff; }
    .salvar:disabled { background: #E3E6E6; color: #5C6566; cursor: default; }
    #vazio { text-align: center; color: #4D5556; padding: 40px; display: none; }
  </style>
  <style>
    /* Design Mubec — mesmos tokens do FlowLog */
    :root { --preto:#000000; --verde:#48D597; --verde-hover:#3BC487; --cinza:#717C7D; --texto2:#4D5556;
            --c1:#F4F5F5; --c2:#E3E6E6; --c3:#D9DCDC; --r-card:0 18px 0 18px; --r-btn:0 10px 0 10px; --r-badge:0 6px 0 6px; }
    body { font-family: "DM Sans", Arial, sans-serif !important; background: #FFFFFF !important; }
    .hdr { background: var(--preto) !important; padding: 16px 28px !important; gap: 18px !important; align-items: center; }
    .hdr .logo { height: 26px; width: auto; display: block; }
    .hdr h1 { font-size: 15px !important; font-weight: 700; color: #FFFFFF; padding-left: 18px; border-left: 1px solid var(--cinza); letter-spacing: .02em; }
    .hdr span { color: #A3ABAC !important; }
    .hdr #salvo.ok { color: var(--verde) !important; }
    .hdr #salvo.erro { color: #E9B9A3 !important; }
    .hdr input { border-radius: var(--r-badge) !important; border: 1px solid var(--cinza) !important; background: var(--preto) !important; color: #FFFFFF !important; padding: 7px 10px !important; }
    .hdr input::placeholder { color: #A3ABAC; }
    .hdr button { background: var(--verde) !important; color: var(--preto) !important; border: none !important; border-radius: var(--r-btn) !important; font-weight: 700 !important; padding: 8px 16px !important; }
    .hdr button:hover { background: var(--verde-hover) !important; }
    .tabela, .card, .search-box, .result-card { border: 1px solid var(--c3); border-radius: var(--r-card) !important; box-shadow: none !important; }
    th { background: var(--preto) !important; color: #FFFFFF !important; font-weight: 700; }
    input.campo, textarea, .search-box input { border-radius: var(--r-badge) !important; }
    .salvar { background: var(--verde) !important; color: var(--preto) !important; border-radius: var(--r-btn) !important; font-weight: 700 !important; }
    .salvar:disabled { background: var(--c2) !important; color: var(--texto2) !important; }
    .modal-overlay { background: rgba(0,0,0,.55) !important; }
    .modal { border-radius: var(--r-card) !important; box-shadow: none !important; }
    .tab.active { border-bottom-color: var(--verde) !important; color: var(--preto) !important; font-weight: 700; }
    .badge { border-radius: var(--r-badge) !important; }
    .badge-a { background: var(--verde) !important; color: var(--preto) !important; }
    .badge-bc { background: var(--c2) !important; color: var(--preto) !important; }
    .aviso-curva-bc { border-radius: var(--r-card) !important; }
    .aviso, .status .warn { border-radius: var(--r-badge) !important; }
  </style>
</head>
<body>
  <div class="hdr">
    <img class="logo" src="__ROOT_PATH__/mubec-horizontal-branco.svg" alt="MUBEC">
    <h1>Solicitações</h1>
    <span id="contagem"></span>
    <input id="busca" placeholder="Buscar..." oninput="render()">
    <button id="btn-notif" onclick="ativarNotif()" style="display:none;background:#8A2C0D">Ativar notificações</button>
    <button onclick="carregar()">Atualizar</button>
  </div>
  <div class="wrap">
    <div class="aviso" id="aviso"></div>
    <div class="tabela">
      <table>
        <thead><tr>
          <th>Nome</th><th>Pedido</th><th>Cliente</th><th>Solicitação</th>
          <th>Data da solicitação</th><th>Resposta</th><th>Data da resposta</th>
        </tr></thead>
        <tbody id="corpo"></tbody>
      </table>
      <div id="vazio">Nenhuma solicitação.</div>
    </div>
  </div>

<script>
const BASE = '__ROOT_PATH__';  // '' na raiz, '/pcp' dentro do FlowLog
let ITENS = [];
const DRAFTS = {};            // respostas digitadas e ainda não salvas
const KEY_VISTO = 'solic_ultimo_id';
const INTERVALO_MS = 60000;   // atualização automática: 1 minuto
const TITULO = 'Solicitações — MUBEC';

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function fmtDH(v) {
  if (!v) return '—';
  const d = new Date(String(v).replace(' ', 'T'));
  return isNaN(d) ? esc(v) : d.toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' });
}

// ── Notificações do Windows (via navegador) ──────────────────────────────
function atualizarBotaoNotif() {
  const b = document.getElementById('btn-notif');
  b.style.display = ('Notification' in window && Notification.permission === 'default') ? '' : 'none';
}
async function ativarNotif() {
  if (!('Notification' in window)) { alert('Este navegador não suporta notificações.'); return; }
  await Notification.requestPermission();
  atualizarBotaoNotif();
}
function notificarNovas(novas) {
  if (!novas.length) return;
  document.title = `(${novas.length}) ${TITULO}`;
  if (!('Notification' in window) || Notification.permission !== 'granted') return;
  const n = novas[0];
  const titulo = novas.length === 1 ? 'Nova solicitação' : `${novas.length} novas solicitações`;
  const corpo = novas.length === 1
    ? `${n.nome || '—'} — pedido ${n.pedido || '—'}\n${n.descricao || ''}`
    : `Última de ${n.nome || '—'} (pedido ${n.pedido || '—'})`;
  const notif = new Notification(titulo, { body: corpo.slice(0, 200), tag: 'solicitacao-nova', requireInteraction: true });
  notif.onclick = () => { window.focus(); notif.close(); };
}
window.addEventListener('focus', () => { document.title = TITULO; });

// ── Dados ────────────────────────────────────────────────────────────────
async function carregar(auto = false) {
  if (!auto && !ITENS.length) {
    document.getElementById('corpo').innerHTML = '<tr><td colspan="7" style="text-align:center;color:#5C6566">Carregando...</td></tr>';
  }
  try {
    const r = await fetch(BASE + '/api/solicitacoes');
    if (!r.ok) throw new Error('Erro ' + r.status);
    const d = await r.json();

    // Novas = ids acima do último já visto neste navegador (1ª vez só marca a base)
    const maxId = d.itens.reduce((m, x) => Math.max(m, x.id), 0);
    const visto = localStorage.getItem(KEY_VISTO);
    if (visto === null) {
      localStorage.setItem(KEY_VISTO, String(maxId));
    } else if (maxId > Number(visto)) {
      notificarNovas(d.itens.filter(x => x.id > Number(visto)));
      localStorage.setItem(KEY_VISTO, String(maxId));
    }

    const mudou = JSON.stringify(d.itens) !== JSON.stringify(ITENS);
    ITENS = d.itens;
    const av = document.getElementById('aviso');
    av.textContent = d.aviso || '';
    av.style.display = d.aviso ? 'block' : 'none';
    if (mudou || !auto) render();
  } catch (e) {
    if (!auto) {
      document.getElementById('corpo').innerHTML = '<tr><td colspan="7" style="color:#8A2C0D">Erro ao carregar: ' + esc(e.message) + '</td></tr>';
    }
  }
}

function render() {
  const f = document.getElementById('busca').value.toLowerCase();
  const lista = ITENS.filter(it => !f ||
    [it.nome, it.pedido, it.cliente, it.descricao, it.resposta].some(v => (v || '').toLowerCase().includes(f)));
  const pend = ITENS.filter(it => !it.resposta).length;
  document.getElementById('contagem').textContent = `${ITENS.length} no total · ${pend} sem resposta · atualiza a cada 1 min`;
  document.getElementById('vazio').style.display = lista.length ? 'none' : 'block';
  document.getElementById('corpo').innerHTML = lista.map(it => {
    const texto = DRAFTS[it.id] ?? (it.resposta || '');
    const alterado = texto.trim() !== (it.resposta || '');
    return `
    <tr class="${it.resposta ? '' : 'pendente'}">
      <td>${esc(it.nome) || '—'}</td>
      <td class="mono">${esc(it.pedido) || '—'}</td>
      <td>${esc(it.cliente) || '—'}</td>
      <td class="desc">${esc(it.descricao) || '—'}</td>
      <td class="nowrap">${fmtDH(it.data_solicitacao)}</td>
      <td><div class="resp">
        <textarea rows="2" id="t${it.id}" placeholder="Digite a resposta..."
          oninput="alterou(${it.id})">${esc(texto)}</textarea>
        <button class="salvar" id="b${it.id}" ${alterado ? '' : 'disabled'} onclick="salvar(${it.id})">Salvar</button>
      </div></td>
      <td class="nowrap" id="d${it.id}">${fmtDH(it.data_resposta)}</td>
    </tr>`;
  }).join('');
}

function alterou(id) {
  const it = ITENS.find(x => x.id === id);
  const texto = document.getElementById('t' + id).value;
  if (texto.trim() === (it.resposta || '')) delete DRAFTS[id]; else DRAFTS[id] = texto;
  document.getElementById('b' + id).disabled = !(id in DRAFTS);
}

async function salvar(id) {
  const btn = document.getElementById('b' + id);
  const texto = document.getElementById('t' + id).value;
  btn.disabled = true; btn.textContent = '...';
  try {
    const r = await fetch(BASE + `/api/solicitacoes/${id}/resposta`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ resposta: texto }),
    });
    if (!r.ok) throw new Error('Erro ' + r.status);
    const d = await r.json();
    const it = ITENS.find(x => x.id === id);
    it.resposta = texto.trim() || null;
    it.data_resposta = d.data_resposta;
    delete DRAFTS[id];
    document.getElementById('d' + id).innerHTML = fmtDH(d.data_resposta);
    btn.closest('tr').className = it.resposta ? '' : 'pendente';
    document.getElementById('contagem').textContent =
      `${ITENS.length} no total · ${ITENS.filter(x => !x.resposta).length} sem resposta · atualiza a cada 1 min`;
  } catch (e) {
    alert('Erro ao salvar: ' + e.message);
    btn.disabled = false;
  }
  btn.textContent = 'Salvar';
}

atualizarBotaoNotif();
setInterval(() => carregar(true), INTERVALO_MS);
carregar();
</script>
</body>
</html>""")


@app.put("/api/solicitacoes/{sol_id}/resposta")
async def solicitacao_responder(sol_id: int, payload: dict):
    """Salva a resposta; data_resposta = agora (vazia se a resposta for apagada)."""
    resposta = (payload.get("resposta") or "").strip()
    data = datetime.now().strftime("%Y-%m-%d %H:%M:%S") if resposta else None
    con = connect()
    try:
        cur = con.execute(
            "UPDATE solicitacoes SET resposta=?, data_resposta=? WHERE id=?",
            (resposta or None, data, sol_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Solicitação não encontrada")
        con.commit()
    finally:
        con.close()
    return {"sucesso": True, "data_resposta": data}


@app.delete("/api/ops/{op_id}")
async def excluir_op_endpoint(op_id: int):
    """Exclui uma OP e tudo que depende dela (eventos, datas por etapa,
    destinos de OP combinada). Não dá pra desfazer."""
    con = connect()
    try:
        op = con.execute("SELECT op_id FROM ordens_producao WHERE op_id=?", (op_id,)).fetchone()
        if not op:
            raise HTTPException(status_code=404, detail=f"OP {op_id} não encontrada")
        con.execute("DELETE FROM eventos_etapa WHERE op_id=?", (op_id,))
        con.execute("DELETE FROM op_datas_etapa WHERE op_id=?", (op_id,))
        con.execute("DELETE FROM op_destinos WHERE op_id=?", (op_id,))
        con.execute("DELETE FROM op_pedidos WHERE op_id=?", (op_id,))
        con.execute("DELETE FROM op_maquinas WHERE op_id=?", (op_id,))
        con.execute("DELETE FROM ordens_producao WHERE op_id=?", (op_id,))
        con.commit()
    finally:
        con.close()
    return {"sucesso": True, "op_id": op_id}


# ══════════════════════════════════════════════════════════════════════════════
# FASE 4: VISION (leitura de foto)
# ══════════════════════════════════════════════════════════════════════════════

@app.post("/api/vision/ler-folha")
async def ler_folha(file: UploadFile = File(...)):
    """Recebe foto da folha de rastreio e retorna eventos lidos."""
    from pcp.vision import ler_folha_producao, processar_leitura

    content = await file.read()
    imagem_b64 = base64.b64encode(content).decode()
    media_type = file.content_type or "image/jpeg"

    try:
        resultado_visao = ler_folha_producao(imagem_b64, media_type)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Erro na leitura: {e}")

    con = connect()
    try:
        processado = processar_leitura(con, resultado_visao)
    finally:
        con.close()

    return {
        "leitura": resultado_visao,
        "processamento": processado,
    }


@app.post("/api/vision/validar/{evento_id}")
async def validar_evento(evento_id: int, payload: dict):
    """Aprova ou rejeita evento foto_incerto."""
    from pcp.vision import validar_evento_incerto
    confirmado = payload.get("confirmado", False)
    con = connect()
    try:
        result = validar_evento_incerto(con, evento_id, confirmado)
    finally:
        con.close()
    if "erro" in result:
        raise HTTPException(status_code=400, detail=result["erro"])
    return result


# ══════════════════════════════════════════════════════════════════════════════
# FASE 5: ALERTAS
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/alertas")
async def alertas(tipo: str = None):
    """
    Retorna alertas do sistema.
    ?tipo=esquecimento | fora_seq | travado | atraso (ou vazio = todos)
    """
    from pcp.alerts import (
        esquecimentos, fora_de_sequencia, travadas,
        atrasos_de_carteira, todos_alertas,
    )
    con = connect()
    try:
        if tipo == "esquecimento":
            result = {"esquecimentos": esquecimentos(con)}
        elif tipo == "fora_seq":
            result = {"fora_de_sequencia": fora_de_sequencia(con)}
        elif tipo == "travado":
            result = {"travadas": travadas(con)}
        elif tipo == "atraso":
            result = {"atrasos_carteira": atrasos_de_carteira(con)}
        else:
            result = todos_alertas(con)
    finally:
        con.close()

    # Total de alertas
    total = sum(len(v) for v in result.values())
    return {"total": total, **result}


# ══════════════════════════════════════════════════════════════════════════════
# FILA DE PROCESSOS — OPs agrupadas pela próxima etapa pendente
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/fila-processos")
async def fila_processos():
    """
    Para cada OP ativa, determina a próxima etapa do roteiro e agrupa.
    Retorna: { "Dobra": [{op_id, item, desc, qtd, acabamento, ...}], ... }
    """
    from pcp.production import roteiro_por_item

    con = connect()
    ops = con.execute(
        """SELECT op.op_id, op.item_codigo, i.descricao, op.quantidade,
                  op.acabamento, op.data_criacao, op.origem
           FROM ordens_producao op
           LEFT JOIN itens i ON op.item_codigo = i.codigo
           ORDER BY op.data_criacao"""
    ).fetchall()

    fila: dict[str, list] = {}

    for op_id, item_cod, desc, qtd, acabamento, dt_criacao, origem in ops:
        roteiro = roteiro_por_item(con, item_cod, acabamento or "")
        etapas = [s["etapa"] for s in roteiro]

        # Etapas já com evento de conclusão ou retorno
        concluidas = set()
        for (etapa, sentido) in con.execute(
            "SELECT etapa, sentido FROM eventos_etapa WHERE op_id = ?", (op_id,)
        ):
            if sentido in ("concluido", "retorno"):
                concluidas.add(etapa)

        # Próxima etapa = primeira do roteiro não concluída
        proxima = None
        for etapa in etapas:
            if etapa not in concluidas:
                proxima = etapa
                break

        if proxima is None:
            proxima = "Concluída"

        fila.setdefault(proxima, []).append({
            "op_id":       op_id,
            "item_codigo": item_cod,
            "descricao":   desc or f"[{item_cod}]",
            "quantidade":  qtd,
            "acabamento":  acabamento,
            "data_criacao":_normalizar_data(dt_criacao),
            "origem":      origem,
        })

    con.close()

    # Ordena as etapas na sequência natural do roteiro
    ordem_etapas = ["Laminação", "Dobra", "Zincagem", "Bicro",
                    "Galvanização Fogo", "Finalização", "Concluída"]
    chaves_ordenadas = sorted(
        fila.keys(),
        key=lambda k: ordem_etapas.index(k) if k in ordem_etapas else 99,
    )

    return {
        "fila": {k: fila[k] for k in chaves_ordenadas},
        "totais": {k: len(v) for k, v in fila.items()},
        "total_ops": sum(len(v) for v in fila.values()),
    }


# ══════════════════════════════════════════════════════════════════════════════
# SERVE FRONTEND (React build)
# ══════════════════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════════════════════
# REVENDA — Exportar Excel
# ══════════════════════════════════════════════════════════════════════════════

@app.post("/api/ordens-compra/criar")
async def criar_ordens_compra(payload: dict):
    """
    Cria ordens de compra (revenda) vinculadas a pedidos específicos.
    Body: {"itens": [{pedido, item_codigo, descricao, cliente_nome, quantidade, data_entrega}]}
    """
    from datetime import date as _date
    itens = payload.get("itens", [])
    if not itens:
        raise HTTPException(status_code=400, detail="Nenhum item informado")
    con = connect()
    hoje = _date.today().isoformat()
    criados = 0
    try:
        for item in itens:
            pedido = item.get("pedido") or None
            if pedido is not None:
                try: pedido = int(pedido)
                except: pedido = None
            con.execute(
                "INSERT INTO ordens_compra (pedido, item_codigo, descricao, cliente_nome, quantidade, data_entrega, data_criacao, status) "
                "VALUES (?,?,?,?,?,?,?,'pendente')",
                (pedido, item.get("item_codigo"), item.get("descricao"), item.get("cliente_nome"),
                 item.get("quantidade"), item.get("data_entrega"), hoje),
            )
            criados += 1
        con.commit()
    finally:
        con.close()
    return {"criadas": criados}


@app.get("/api/ordens-compra")
async def listar_ordens_compra(status: str = None):
    """Lista ordens de compra. Filtro opcional: ?status=pendente|exportado|cancelado"""
    con = connect()
    if status:
        rows = con.execute(
            "SELECT oc_id, pedido, item_codigo, descricao, cliente_nome, quantidade, data_entrega, data_criacao, status "
            "FROM ordens_compra WHERE status=? ORDER BY data_criacao DESC, oc_id DESC",
            (status,),
        ).fetchall()
    else:
        rows = con.execute(
            "SELECT oc_id, pedido, item_codigo, descricao, cliente_nome, quantidade, data_entrega, data_criacao, status "
            "FROM ordens_compra ORDER BY data_criacao DESC, oc_id DESC"
        ).fetchall()
    con.close()
    return [
        {"oc_id": r[0], "pedido": r[1], "item_codigo": r[2], "descricao": r[3],
         "cliente_nome": r[4], "quantidade": r[5], "data_entrega": r[6],
         "data_criacao": r[7], "status": r[8]}
        for r in rows
    ]


@app.post("/api/ordens-compra/exportar")
async def exportar_ordens_compra(payload: dict):
    """
    Exporta OCs selecionadas para Excel e marca como 'exportado'.
    Body: {"oc_ids": [1, 2, 3]}
    """
    import io, openpyxl
    from fastapi.responses import StreamingResponse
    from datetime import date as _date

    oc_ids = payload.get("oc_ids", [])
    if not oc_ids:
        raise HTTPException(status_code=400, detail="Nenhuma OC selecionada")

    con = connect()
    ph = ",".join("?" * len(oc_ids))
    rows = con.execute(
        f"SELECT oc_id, pedido, item_codigo, descricao, cliente_nome, quantidade, data_entrega "
        f"FROM ordens_compra WHERE oc_id IN ({ph}) ORDER BY pedido, item_codigo",
        oc_ids,
    ).fetchall()

    # Marca como exportado
    con.execute(f"UPDATE ordens_compra SET status='exportado' WHERE oc_id IN ({ph})", oc_ids)
    con.commit()
    con.close()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Ordens de Compra"

    headers = ["N° Pedido", "Código Item", "Descrição", "Cliente", "Quantidade", "Entrega"]
    for col, h in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=h)
        cell.font = openpyxl.styles.Font(bold=True, color="FFFFFF")
        cell.fill = openpyxl.styles.PatternFill("solid", fgColor="1E40AF")

    for i, r in enumerate(rows, 2):
        ws.cell(row=i, column=1, value=r[1])   # pedido
        ws.cell(row=i, column=2, value=r[2])   # item_codigo
        ws.cell(row=i, column=3, value=r[3])   # descricao
        ws.cell(row=i, column=4, value=r[4])   # cliente_nome
        ws.cell(row=i, column=5, value=r[5])   # quantidade
        ws.cell(row=i, column=6, value=r[6])   # data_entrega

    for col, w in zip(range(1, 7), [14, 14, 40, 30, 14, 14]):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    filename = f"ordens_compra_{_date.today().isoformat()}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.delete("/api/ordens-compra/{oc_id}")
async def cancelar_ordem_compra(oc_id: int):
    """Cancela (marca como cancelado) uma ordem de compra."""
    con = connect()
    r = con.execute("SELECT oc_id FROM ordens_compra WHERE oc_id=?", (oc_id,)).fetchone()
    if not r:
        con.close()
        raise HTTPException(status_code=404, detail="OC não encontrada")
    con.execute("UPDATE ordens_compra SET status='cancelado' WHERE oc_id=?", (oc_id,))
    con.commit()
    con.close()
    return {"sucesso": True}


@app.post("/api/revenda/exportar")
async def exportar_revenda(payload: dict):
    """
    Recebe lista de itens revenda selecionados e gera Excel com:
    tipo_demanda | n_pedido | item_codigo | quantidade
    """
    import io, openpyxl
    from fastapi.responses import StreamingResponse

    itens_payload = payload.get("itens", [])
    if not itens_payload:
        raise HTTPException(status_code=400, detail="Nenhum item informado")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Revenda"

    # Cabeçalho
    headers = ["Origem", "N° Pedido", "Código Item", "Descrição", "Quantidade"]
    for col, h in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=h)
        cell.font = openpyxl.styles.Font(bold=True)
        cell.fill = openpyxl.styles.PatternFill("solid", fgColor="1E40AF")
        cell.font = openpyxl.styles.Font(bold=True, color="FFFFFF")

    row_num = 2
    for item in itens_payload:
        origem   = item.get("tipo_demanda", "")
        n_pedido = item.get("n_pedido", "")
        codigo   = item.get("item_codigo", "")
        descricao = item.get("descricao", "")
        qtd      = item.get("quantidade", 0)
        ws.cell(row=row_num, column=1, value=origem)
        ws.cell(row=row_num, column=2, value=n_pedido)
        ws.cell(row=row_num, column=3, value=codigo)
        ws.cell(row=row_num, column=4, value=descricao)
        ws.cell(row=row_num, column=5, value=qtd)
        row_num += 1

    # Ajusta larguras
    for col, width in zip(range(1, 6), [14, 14, 14, 40, 14]):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = width

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    from datetime import date as _date
    filename = f"revenda_{_date.today().isoformat()}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ══════════════════════════════════════════════════════════════════════════════
# IA SECRETÁRIA
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/ia/sugestoes")
async def ia_sugestoes():
    """
    Usa Claude para analisar o estado atual da produção e gerar sugestões.
    """
    import os, anthropic as _anthropic
    from pcp.calc import calcular_necessidade_liquida
    from datetime import date as _date

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise HTTPException(status_code=503, detail="ANTHROPIC_API_KEY não configurada")

    con = connect()
    hoje = _date.today().isoformat()

    try:
        # Coleta dados relevantes
        necessidade = calcular_necessidade_liquida(con)

        # OPs atrasadas (deveriam ter iniciado, não iniciaram)
        ops_atrasadas = con.execute("""
            SELECT op.op_id, op.item_codigo, i.descricao, op.quantidade,
                   MIN(ode.data_inicio) AS inicio_sugerido
            FROM ordens_producao op
            LEFT JOIN itens i ON i.codigo = op.item_codigo
            LEFT JOIN op_datas_etapa ode ON ode.op_id = op.op_id
            WHERE op.op_id NOT IN (SELECT DISTINCT op_id FROM eventos_etapa)
            GROUP BY op.op_id
            HAVING inicio_sugerido IS NOT NULL AND inicio_sugerido < ?
            ORDER BY inicio_sugerido
            LIMIT 20
        """, (hoje,)).fetchall()

        # OPs travadas (sem evento há mais de 5 dias)
        ops_sem_movimento = con.execute("""
            SELECT op.op_id, op.item_codigo, i.descricao,
                   MAX(ee.data) AS ultimo_evento,
                   julianday(?) - julianday(MAX(ee.data)) AS dias_parada
            FROM ordens_producao op
            JOIN eventos_etapa ee ON ee.op_id = op.op_id
            LEFT JOIN itens i ON i.codigo = op.item_codigo
            WHERE op.op_id NOT IN (
                SELECT DISTINCT op_id FROM eventos_etapa
                WHERE etapa = 'Finalização' AND sentido = 'concluido'
            )
            GROUP BY op.op_id
            HAVING dias_parada > 5
            ORDER BY dias_parada DESC
            LIMIT 10
        """, (hoje,)).fetchall()

        # Itens críticos sem OP
        criticos_sem_op = [
            r for r in necessidade
            if r["status"] == "CRÍTICO" and r.get("em_op", 0) == 0
        ][:15]

        # Itens com lead time possivelmente errado (falta > 0 mas data_inicio já passou)
        possiveis_erros_cadastro = [
            r for r in necessidade
            if r.get("data_inicio_sugerida") and r["data_inicio_sugerida"] < hoje
            and r["falta"] > 0 and r.get("em_op", 0) == 0
        ][:10]

        # Monta contexto para a IA
        contexto = f"""Você é um secretário de PCP (Planejamento e Controle da Produção) de uma fábrica de fixadores (parafusos, porcas, arruelas).
Hoje é {hoje}. Analise os dados abaixo e gere sugestões práticas e diretas.

=== OPs QUE DEVERIAM TER INICIADO MAS NÃO INICIARAM ===
{chr(10).join(f"OP {r[0]} | Item {r[1]} {r[2] or ''} | Qtd {r[3]} | Deveria iniciar: {r[4]}" for r in ops_atrasadas) or "Nenhuma"}

=== OPs PARADAS SEM MOVIMENTO (>5 dias) ===
{chr(10).join(f"OP {r[0]} | Item {r[1]} {r[2] or ''} | Último evento: {r[3]} ({int(r[4])} dias parada)" for r in ops_sem_movimento) or "Nenhuma"}

=== ITENS CRÍTICOS SEM OP PROGRAMADA ===
{chr(10).join(f"Item {r['item_codigo']} {r['descricao']} | Falta: {r['falta']} | Entrega: {r.get('data_entrega','?')}" for r in criticos_sem_op) or "Nenhum"}

=== POSSÍVEIS ERROS DE CADASTRO (data início já passou, sem OP) ===
{chr(10).join(f"Item {r['item_codigo']} {r['descricao']} | Lead time: {r.get('lead_time_dias','?')} dias | Entrega: {r.get('data_entrega','?')}" for r in possiveis_erros_cadastro) or "Nenhum"}

Gere sugestões no formato JSON:
{{
  "sugestoes": [
    {{
      "tipo": "urgente" | "atencao" | "melhoria",
      "titulo": "título curto",
      "mensagem": "descrição clara e acionável",
      "op_ids": [lista de op_ids relevantes, se houver],
      "item_codigos": [lista de códigos, se houver]
    }}
  ],
  "resumo": "frase de resumo geral do estado da produção"
}}
Seja direto. Máximo 8 sugestões. Priorize o que precisa de ação hoje."""

        client = _anthropic.Anthropic(api_key=api_key)
        msg = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=1500,
            messages=[{"role": "user", "content": contexto}],
        )

        raw = msg.content[0].text.strip()
        if raw.startswith("```"):
            lines = raw.split("\n")
            raw = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

        import json as _json
        resultado = _json.loads(raw)
        resultado["gerado_em"] = hoje

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Erro na IA: {e}")
    finally:
        con.close()

    return resultado


@app.get("/")
async def serve_index():
    index = BASE_DIR / "frontend" / "dist" / "index.html"
    if not index.exists():
        return {
            "msg": "Frontend não compilado. Rode: cd frontend && npm install && npm run build"
        }
    return FileResponse(index)


# ══════════════════════════════════════════════════════════════════════════════
# LOTE: atualizar OPs a partir das folhas de produção (fotos conferidas no chão)
# ══════════════════════════════════════════════════════════════════════════════

@app.post("/api/ops/lote-folhas")
async def ops_lote_folhas(payload: dict):
    """Simula (aplicar=false) ou aplica um plano de atualização em lote. Só entram
    eventos novos, marcados com a tag do lote — dá para desfazer."""
    from pcp.lote_folhas import processar
    con = connect()
    try:
        return processar(con, payload, aplicar=bool(payload.get("aplicar")))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        con.close()


@app.post("/api/ops/lote-folhas/desfazer")
async def ops_lote_folhas_desfazer(payload: dict):
    from pcp.lote_folhas import desfazer
    con = connect()
    try:
        return desfazer(con, payload.get("tag", ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        con.close()


@app.post("/api/ops/finalizar-por-status")
async def ops_finalizar_por_status(payload: dict):
    """Simula (aplicar=false) ou aplica a conclusão de todas as OPs que estão em
    determinados status (ex.: 'Em Zincagem'). Eventos novos com tag — desfazível."""
    from pcp.lote_folhas import finalizar_por_status
    con = connect()
    try:
        return finalizar_por_status(con, payload.get("status") or [], payload.get("data"),
                                    payload.get("tag"), aplicar=bool(payload.get("aplicar")))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        con.close()


@app.post("/api/ops/excluir-por-status")
async def ops_excluir_por_status(payload: dict):
    """Simula (aplicar=false) ou exclui as OPs em determinados status. A cópia das OPs
    excluídas fica guardada (lote_backup) e pode ser restaurada."""
    from pcp.lote_folhas import excluir_por_status
    con = connect()
    try:
        return excluir_por_status(con, payload.get("status") or [], payload.get("tag"),
                                  aplicar=bool(payload.get("aplicar")))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        con.close()


@app.post("/api/ops/excluir-por-status/restaurar")
async def ops_excluir_restaurar(payload: dict):
    from pcp.lote_folhas import restaurar_exclusao
    con = connect()
    try:
        return restaurar_exclusao(con, payload.get("tag", ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        con.close()


# ══════════════════════════════════════════════════════════════════════════════
# MÁQUINAS: trefila → cortadoras → laminadoras (vínculo feito ao imprimir a folha)
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/maquinas")
async def maquinas_listar():
    from pcp import maquinas as mq
    con = connect()
    try:
        return mq.listar(con)
    finally:
        con.close()


@app.post("/api/maquinas")
async def maquinas_criar(payload: dict):
    from pcp import maquinas as mq
    con = connect()
    try:
        return mq.criar(con, payload.get("tipo", ""), payload.get("nome", ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        con.close()


@app.put("/api/maquinas/{maquina_id}")
async def maquinas_atualizar(maquina_id: int, payload: dict):
    from pcp import maquinas as mq
    con = connect()
    try:
        mq.atualizar(con, maquina_id, payload.get("nome"), payload.get("ativa"))
        return {"sucesso": True}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        con.close()


@app.get("/api/maquinas/painel")
async def maquinas_painel():
    from pcp import maquinas as mq
    con = connect()
    try:
        return mq.painel(con)
    finally:
        con.close()


@app.post("/api/maquinas/sugestao")
async def maquinas_sugestao(payload: dict):
    """Sugestão equilibrada de cortadora/laminadora para as OPs informadas."""
    from pcp import maquinas as mq
    ids = [int(x) for x in payload.get("op_ids", [])]
    con = connect()
    try:
        return {"maquinas": mq.listar(con, True), "carga": {str(k): v for k, v in mq._carga(con).items()},
                "sugestao": {str(k): v for k, v in mq.sugerir(con, ids).items()}}
    finally:
        con.close()


@app.post("/api/maquinas/atribuir")
async def maquinas_atribuir(payload: dict):
    from pcp import maquinas as mq
    con = connect()
    try:
        return mq.atribuir(con, payload.get("atribuicoes", []))
    except (ValueError, KeyError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        con.close()


@app.get("/api/maquinas/folhas")
async def maquinas_folhas(tipos: str = "cortadora,laminadora"):
    """Um Excel com uma aba por máquina (só as que têm OPs)."""
    from pcp.pdf_op import gerar_folhas_maquinas_xlsx
    from datetime import date as _date
    lista = tuple(t for t in tipos.split(",") if t in ("trefila", "cortadora", "laminadora"))
    con = connect()
    try:
        xlsx = gerar_folhas_maquinas_xlsx(con, lista or ("cortadora", "laminadora"))
    finally:
        con.close()
    return _xlsx_response(xlsx, f"folhas_maquinas_{_date.today().isoformat()}.xlsx")


@app.get("/api/maquinas/{maquina_id}/folha")
async def maquina_folha(maquina_id: int):
    """Folha de OPs de uma máquina, em Excel."""
    from pcp.pdf_op import gerar_folha_maquina_xlsx
    from pcp import maquinas as mq
    from datetime import date as _date
    con = connect()
    try:
        nome = next((m["nome"] for m in mq.listar(con) if m["id"] == maquina_id), None)
        if nome is None:
            raise HTTPException(status_code=404, detail="Máquina não encontrada.")
        xlsx = gerar_folha_maquina_xlsx(con, maquina_id)
    finally:
        con.close()
    slug = "".join(c if (c.isascii() and c.isalnum()) else "_" for c in nome.lower())
    return _xlsx_response(xlsx, f"folha_{slug}_{_date.today().isoformat()}.xlsx")


@app.get("/api/ops/{op_id}/maquinas")
async def op_maquinas_endpoint(op_id: int):
    from pcp import maquinas as mq
    con = connect()
    try:
        return {"op_id": op_id, "maquinas": mq.vinculos_da_op(con, op_id)}
    finally:
        con.close()


@app.get("/api/ops/{op_id}/pedidos")
async def op_pedidos_endpoint(op_id: int):
    """Pedidos vinculados à OP, com cliente, quantidade e data de entrega."""
    from pcp.op_pedidos import pedidos_da_op
    con = connect()
    try:
        return {"op_id": op_id, "pedidos": pedidos_da_op(con, op_id)}
    finally:
        con.close()


@app.get("/finalizar-status", response_class=HTMLResponse)
async def finalizar_status_pagina(request: Request):
    return _pagina_com_base(request, """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Finalizar OPs por situação — MUBEC</title>
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;700;900&display=swap">
  <link rel="icon" href="__ROOT_PATH__/mubec-forma-cor.svg">
  <style>
    :root { --preto:#000; --verde:#48D597; --verde-hover:#3BC487; --cinza:#717C7D; --texto2:#4D5556; --c1:#F4F5F5; --c2:#E3E6E6; --c3:#D9DCDC;
            --alerta:#8A2C0D; --alerta-fundo:#FFE8D9; --r-card:0 18px 0 18px; --r-btn:0 10px 0 10px; --r-badge:0 6px 0 6px; }
    * { box-sizing:border-box; margin:0; padding:0; }
    body { font-family:"DM Sans",Arial,sans-serif; background:#fff; color:var(--preto); font-size:15px; }
    .hdr { background:var(--preto); display:flex; align-items:center; gap:18px; padding:16px 28px; }
    .hdr img { height:26px; }
    .hdr h1 { font-size:15px; color:#fff; padding-left:18px; border-left:1px solid var(--cinza); }
    .wrap { max-width:980px; margin:0 auto; padding:28px; }
    h2 { font-size:22px; margin-bottom:6px; }
    p.sub { color:var(--texto2); margin-bottom:14px; line-height:1.5; }
    .card { border:1px solid var(--c3); border-radius:var(--r-card); padding:22px; margin-bottom:20px; }
    .linha { display:flex; gap:12px; flex-wrap:wrap; align-items:center; margin-top:14px; }
    button { font-family:inherit; font-size:14px; font-weight:700; padding:9px 18px; border-radius:var(--r-btn); cursor:pointer; border:1px solid var(--preto); background:#fff; color:var(--preto); }
    button.p { background:var(--verde); border-color:var(--verde); }
    button.p:hover:not(:disabled) { background:var(--verde-hover); }
    button:disabled { opacity:.45; cursor:default; }
    label.chk { display:flex; gap:10px; align-items:center; margin-top:8px; }
    label.chk input { accent-color:var(--preto); }
    .num { font-size:30px; font-weight:900; }
    .grade { display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin:14px 0; }
    .kpi { background:var(--c1); border-radius:var(--r-btn); padding:14px; }
    table { width:100%; border-collapse:collapse; margin-top:10px; font-size:13px; }
    th { background:var(--preto); color:#fff; text-align:left; padding:8px; }
    td { padding:7px 8px; border-bottom:1px solid var(--c2); }
    .aviso { background:var(--alerta-fundo); color:var(--alerta); padding:12px 14px; border-radius:var(--r-badge); margin-top:12px; }
    .ok { background:#E3F7EE; color:#1E7A52; padding:12px 14px; border-radius:var(--r-badge); margin-top:12px; font-weight:700; }
    details { margin-top:12px; } summary { cursor:pointer; font-weight:700; }
    code { background:var(--c1); padding:1px 6px; border-radius:4px; }
  </style>
</head>
<body>
  <div class="hdr"><img src="__ROOT_PATH__/mubec-horizontal-branco.svg" alt="MUBEC"><h1>Finalizar OPs por situação</h1></div>
  <div class="wrap">
    <div class="card">
      <h2>Quais situações finalizar?</h2>
      <p class="sub">Cada OP marcada tem todas as etapas pendentes concluídas (status “Concluída”). Nada é gravado até você clicar em <b>Aplicar</b>, e dá para desfazer em seguida.</p>
      <label class="chk"><input type="checkbox" class="st" value="Em Zincagem" checked> Em Zincagem</label>
      <label class="chk"><input type="checkbox" class="st" value="Em Bicro" checked> Em Bicro</label>
      <label class="chk"><input type="checkbox" class="st" value="Aguardando Zincagem" checked> Aguardando Zincagem</label>
      <div class="linha"><button id="sim" class="p">Simular</button></div>
    </div>
    <div id="res"></div>
  </div>
<script>
const BASE = '__ROOT_PATH__';
let SIMULADO = null;
const $ = id => document.getElementById(id);
const n = v => Number(v || 0).toLocaleString('pt-BR');
const esc = t => String(t ?? '').replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const escolhidos = () => Array.from(document.querySelectorAll('.st:checked')).map(x => x.value);

async function chamar(url, corpo) {
  const r = await fetch(BASE + url, { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(corpo) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || ('Erro ' + r.status));
  return j;
}

function mostrar(r) {
  let h = '<div class="card"><h2>' + (r.aplicado ? 'Resultado (aplicado)' : 'Simulação — nada foi gravado ainda') + '</h2><div class="grade">' +
    '<div class="kpi"><div class="num">' + n(r.total) + '</div><b>OPs serão finalizadas</b></div>' +
    Object.entries(r.por_status).map(([k, v]) => '<div class="kpi"><div class="num">' + n(v) + '</div><b>' + esc(k) + '</b></div>').join('') + '</div>';
  if (r.aplicado) {
    h += '<div class="ok">Pronto: ' + n(r.eventos_criados) + ' registros criados (lote <code>' + esc(r.tag) + '</code>).</div>' +
         '<div class="linha"><button id="des">Desfazer este lote</button></div>';
  } else {
    h += '<details><summary>Ver as OPs (' + n(Math.min(r.total, r.lista.length)) + ')</summary><table><thead><tr><th>OP</th><th>Item</th><th>Situação hoje</th></tr></thead><tbody>' +
         r.lista.map(x => '<tr><td>' + x.op + '</td><td>' + esc(x.item) + '</td><td>' + esc(x.status) + '</td></tr>').join('') + '</tbody></table></details>' +
         '<div class="linha"><button id="apl" class="p"' + (r.total ? '' : ' disabled') + '>Aplicar</button></div>';
  }
  $('res').innerHTML = h + '</div>';
  if ($('apl')) $('apl').onclick = aplicar;
  if ($('des')) $('des').onclick = desfazer;
}

$('sim').onclick = async () => {
  const st = escolhidos();
  if (!st.length) { $('res').innerHTML = '<div class="aviso">Marque ao menos uma situação.</div>'; return; }
  $('sim').disabled = true; $('res').innerHTML = '<p class="sub">Simulando…</p>';
  try { SIMULADO = await chamar('/api/ops/finalizar-por-status', { status: st }); mostrar(SIMULADO); }
  catch (e) { $('res').innerHTML = '<div class="aviso">' + esc(e.message) + '</div>'; }
  $('sim').disabled = false;
};

async function aplicar() {
  if (!confirm('Finalizar ' + SIMULADO.total + ' OPs?\\n\\nDá para desfazer depois.')) return;
  $('apl').disabled = true;
  try { mostrar(await chamar('/api/ops/finalizar-por-status', { status: escolhidos(), tag: SIMULADO.tag, aplicar: true })); }
  catch (er) { $('res').insertAdjacentHTML('beforeend', '<div class="aviso">' + esc(er.message) + '</div>'); $('apl').disabled = false; }
}

async function desfazer() {
  if (!confirm('Desfazer o lote ' + SIMULADO.tag + '?')) return;
  try { const r = await chamar('/api/ops/lote-folhas/desfazer', { tag: SIMULADO.tag });
    $('res').innerHTML = '<div class="card"><div class="ok">Lote desfeito: ' + n(r.eventos_removidos) + ' registros removidos.</div></div>'; }
  catch (e) { $('res').insertAdjacentHTML('beforeend', '<div class="aviso">' + esc(e.message) + '</div>'); }
}
</script>
</body>
</html>""")


@app.get("/excluir-status", response_class=HTMLResponse)
async def excluir_status_pagina(request: Request):
    return _pagina_com_base(request, """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Excluir OPs por situação — MUBEC</title>
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;700;900&display=swap">
  <link rel="icon" href="__ROOT_PATH__/mubec-forma-cor.svg">
  <style>
    :root { --preto:#000; --verde:#48D597; --verde-hover:#3BC487; --cinza:#717C7D; --texto2:#4D5556; --c1:#F4F5F5; --c2:#E3E6E6; --c3:#D9DCDC;
            --alerta:#8A2C0D; --alerta-fundo:#FFE8D9; --r-card:0 18px 0 18px; --r-btn:0 10px 0 10px; --r-badge:0 6px 0 6px; }
    * { box-sizing:border-box; margin:0; padding:0; }
    body { font-family:"DM Sans",Arial,sans-serif; background:#fff; color:var(--preto); font-size:15px; }
    .hdr { background:var(--preto); display:flex; align-items:center; gap:18px; padding:16px 28px; }
    .hdr img { height:26px; }
    .hdr h1 { font-size:15px; color:#fff; padding-left:18px; border-left:1px solid var(--cinza); }
    .wrap { max-width:980px; margin:0 auto; padding:28px; }
    h2 { font-size:22px; margin-bottom:6px; }
    p.sub { color:var(--texto2); margin-bottom:14px; line-height:1.5; }
    .card { border:1px solid var(--c3); border-radius:var(--r-card); padding:22px; margin-bottom:20px; }
    .linha { display:flex; gap:12px; flex-wrap:wrap; align-items:center; margin-top:14px; }
    button { font-family:inherit; font-size:14px; font-weight:700; padding:9px 18px; border-radius:var(--r-btn); cursor:pointer; border:1px solid var(--preto); background:#fff; color:var(--preto); }
    button.p { background:var(--verde); border-color:var(--verde); }
    button.p:hover:not(:disabled) { background:var(--verde-hover); }
    button:disabled { opacity:.45; cursor:default; }
    label.chk { display:flex; gap:10px; align-items:center; margin-top:8px; }
    label.chk input { accent-color:var(--preto); }
    .num { font-size:30px; font-weight:900; }
    .grade { display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin:14px 0; }
    .kpi { background:var(--c1); border-radius:var(--r-btn); padding:14px; }
    table { width:100%; border-collapse:collapse; margin-top:10px; font-size:13px; }
    th { background:var(--preto); color:#fff; text-align:left; padding:8px; }
    td { padding:7px 8px; border-bottom:1px solid var(--c2); }
    .aviso { background:var(--alerta-fundo); color:var(--alerta); padding:12px 14px; border-radius:var(--r-badge); margin-top:12px; }
    .ok { background:#E3F7EE; color:#1E7A52; padding:12px 14px; border-radius:var(--r-badge); margin-top:12px; font-weight:700; }
    details { margin-top:12px; } summary { cursor:pointer; font-weight:700; }
    code { background:var(--c1); padding:1px 6px; border-radius:4px; }
  </style>
</head>
<body>
  <div class="hdr"><img src="__ROOT_PATH__/mubec-horizontal-branco.svg" alt="MUBEC"><h1>Excluir OPs por situação</h1></div>
  <div class="wrap">
    <div class="card">
      <h2>Quais situações excluir?</h2>
      <p class="sub">As OPs nessa situação serão <b>apagadas</b> do PCP, com seus eventos, datas e vínculos. Nada acontece até você clicar em <b>Excluir</b>. Antes de apagar, o PCP guarda uma cópia e você pode <b>Restaurar</b> em seguida.</p>
      <label class="chk"><input type="checkbox" class="st" value="Em Laminação" checked> Em Laminação</label>
      <div class="linha"><button id="sim" class="p">Simular</button></div>
    </div>
    <div id="res"></div>
  </div>
<script>
const BASE = '__ROOT_PATH__';
let SIMULADO = null;
const $ = id => document.getElementById(id);
const n = v => Number(v || 0).toLocaleString('pt-BR');
const esc = t => String(t ?? '').replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const escolhidos = () => Array.from(document.querySelectorAll('.st:checked')).map(x => x.value);

async function chamar(url, corpo) {
  const r = await fetch(BASE + url, { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(corpo) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || ('Erro ' + r.status));
  return j;
}

function mostrar(r) {
  let h = '<div class="card"><h2>' + (r.aplicado ? 'Resultado (aplicado)' : 'Simulação — nada foi apagado ainda') + '</h2><div class="grade">' +
    '<div class="kpi"><div class="num">' + n(r.total) + '</div><b>OPs serão excluídas</b></div>' +
    '<div class="kpi"><div class="num">' + n(r.com_pedido) + '</div><b>têm pedido vinculado</b></div></div>';
  if (r.aplicado) {
    h += '<div class="ok">Pronto: ' + n(r.excluidas) + ' OPs excluídas (lote <code>' + esc(r.tag) + '</code>). Uma cópia ficou guardada.</div>' +
         '<div class="linha"><button id="des">Restaurar estas OPs</button></div>';
  } else {
    h += '<details><summary>Ver as OPs (' + n(Math.min(r.total, r.lista.length)) + ')</summary><table><thead><tr><th>OP</th><th>Item</th><th>Qtd</th><th>Pedidos</th></tr></thead><tbody>' +
         r.lista.map(x => '<tr><td>' + x.op + '</td><td>' + esc(x.item) + '</td><td>' + n(x.quantidade) + '</td><td>' + esc((x.pedidos || []).join(', ') || '—') + '</td></tr>').join('') + '</tbody></table></details>' +
         '<div class="linha"><button id="apl" class="p"' + (r.total ? '' : ' disabled') + '>Excluir</button></div>';
  }
  $('res').innerHTML = h + '</div>';
  if ($('apl')) $('apl').onclick = aplicar;
  if ($('des')) $('des').onclick = desfazer;
}

$('sim').onclick = async () => {
  const st = escolhidos();
  if (!st.length) { $('res').innerHTML = '<div class="aviso">Marque ao menos uma situação.</div>'; return; }
  $('sim').disabled = true; $('res').innerHTML = '<p class="sub">Simulando…</p>';
  try { SIMULADO = await chamar('/api/ops/excluir-por-status', { status: st }); mostrar(SIMULADO); }
  catch (e) { $('res').innerHTML = '<div class="aviso">' + esc(e.message) + '</div>'; }
  $('sim').disabled = false;
};

async function aplicar() {
  if (!confirm('Excluir ' + SIMULADO.total + ' OPs?\\n\\nUma cópia fica guardada e dá para restaurar.')) return;
  $('apl').disabled = true;
  try { mostrar(await chamar('/api/ops/excluir-por-status', { status: escolhidos(), tag: SIMULADO.tag, aplicar: true })); }
  catch (er) { $('res').insertAdjacentHTML('beforeend', '<div class="aviso">' + esc(er.message) + '</div>'); $('apl').disabled = false; }
}

async function desfazer() {
  if (!confirm('Restaurar as OPs do lote ' + SIMULADO.tag + '?')) return;
  try { const r = await chamar('/api/ops/excluir-por-status/restaurar', { tag: SIMULADO.tag });
    $('res').innerHTML = '<div class="card"><div class="ok">OPs restauradas: ' + n(r.ops_restauradas) + '.</div></div>'; }
  catch (e) { $('res').insertAdjacentHTML('beforeend', '<div class="aviso">' + esc(e.message) + '</div>'); }
}
</script>
</body>
</html>""")


@app.get("/lote-folhas", response_class=HTMLResponse)
async def lote_folhas_pagina(request: Request):
    return _pagina_com_base(request, """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Atualizar OPs pelas folhas — MUBEC</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;700;900&display=swap">
  <link rel="icon" href="__ROOT_PATH__/mubec-forma-cor.svg">
  <style>
    :root { --preto:#000; --verde:#48D597; --verde-hover:#3BC487; --cinza:#717C7D; --texto2:#4D5556; --c1:#F4F5F5; --c2:#E3E6E6; --c3:#D9DCDC;
            --alerta:#8A2C0D; --alerta-fundo:#FFE8D9; --r-card:0 18px 0 18px; --r-btn:0 10px 0 10px; --r-badge:0 6px 0 6px; }
    * { box-sizing:border-box; margin:0; padding:0; }
    body { font-family:"DM Sans",Arial,sans-serif; background:#fff; color:var(--preto); font-size:15px; }
    .hdr { background:var(--preto); display:flex; align-items:center; gap:18px; padding:16px 28px; }
    .hdr img { height:26px; }
    .hdr h1 { font-size:15px; color:#fff; padding-left:18px; border-left:1px solid var(--cinza); }
    .wrap { max-width:980px; margin:0 auto; padding:28px; }
    h2 { font-size:22px; margin-bottom:6px; }
    p.sub { color:var(--texto2); margin-bottom:18px; line-height:1.5; }
    .card { border:1px solid var(--c3); border-radius:var(--r-card); padding:22px; margin-bottom:20px; }
    .linha { display:flex; gap:12px; flex-wrap:wrap; align-items:center; margin-top:12px; }
    button { font-family:inherit; font-size:14px; font-weight:700; padding:9px 18px; border-radius:var(--r-btn); cursor:pointer; border:1px solid var(--preto); background:#fff; color:var(--preto); }
    button.p { background:var(--verde); border-color:var(--verde); }
    button.p:hover:not(:disabled) { background:var(--verde-hover); }
    button:disabled { opacity:.45; cursor:default; }
    label.chk { display:flex; gap:10px; align-items:flex-start; line-height:1.4; margin-top:14px; }
    label.chk input { margin-top:3px; accent-color:var(--preto); }
    .num { font-size:30px; font-weight:900; }
    .grade { display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin:14px 0; }
    .kpi { background:var(--c1); border-radius:var(--r-btn); padding:14px; }
    .kpi small { color:var(--texto2); display:block; margin-top:2px; }
    table { width:100%; border-collapse:collapse; margin-top:10px; font-size:13px; }
    th { background:var(--preto); color:#fff; text-align:left; padding:8px; }
    td { padding:7px 8px; border-bottom:1px solid var(--c2); }
    .aviso { background:var(--alerta-fundo); color:var(--alerta); padding:12px 14px; border-radius:var(--r-badge); margin-top:12px; line-height:1.4; }
    .ok { background:#E3F7EE; color:#1E7A52; padding:12px 14px; border-radius:var(--r-badge); margin-top:12px; font-weight:700; }
    details { margin-top:12px; } summary { cursor:pointer; font-weight:700; }
    code { background:var(--c1); padding:1px 6px; border-radius:4px; }
  </style>
</head>
<body>
  <div class="hdr"><img src="__ROOT_PATH__/mubec-horizontal-branco.svg" alt="MUBEC"><h1>Atualizar OPs pelas folhas</h1></div>
  <div class="wrap">
    <div class="card">
      <h2>1. Plano</h2>
      <p class="sub">Escolha o arquivo do plano (.json) com as OPs lidas das folhas. Nada é gravado até você clicar em <b>Aplicar</b>.</p>
      <input type="file" id="arq" accept=".json,application/json">
      <label class="chk"><input type="checkbox" id="post"><span>Também encerrar as OPs fora das folhas que já passaram da laminação (em Zincagem, Bicro, Galvanização ou Finalização). <b>Desmarcado</b>, elas são mantidas, porque não aparecem numa folha de LAM/DOBRA.</span></label>
      <div class="linha"><button id="sim" class="p" disabled>Simular</button><span id="nome" style="color:var(--texto2)"></span></div>
    </div>
    <div id="res"></div>
  </div>
<script>
const BASE = '__ROOT_PATH__';
let PLANO = null, SIMULADO = null;
const $ = id => document.getElementById(id);
const n = v => Number(v || 0).toLocaleString('pt-BR');
const esc = t => String(t ?? '').replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));

$('arq').addEventListener('change', async e => {
  const f = e.target.files[0]; PLANO = null; SIMULADO = null; $('res').innerHTML = '';
  if (!f) { $('sim').disabled = true; return; }
  try { PLANO = JSON.parse(await f.text()); $('nome').textContent = f.name + ' — ' + n((PLANO.nas_folhas||[]).length) + ' OPs nas folhas, ' + n((PLANO.lam_ok||[]).length) + ' com OK na LAM'; $('sim').disabled = false; }
  catch (err) { $('nome').textContent = 'Arquivo inválido: ' + err.message; $('sim').disabled = true; }
});

async function chamar(url, corpo) {
  const r = await fetch(BASE + url, { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(corpo) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || ('Erro ' + r.status));
  return j;
}
const corpo = (aplicar) => Object.assign({}, PLANO, { incluir_posteriores: $('post').checked, aplicar });

function tabela(lista, cols) {
  if (!lista || !lista.length) return '';
  return '<table><thead><tr>' + cols.map(c => '<th>' + c[1] + '</th>').join('') + '</tr></thead><tbody>' +
    lista.map(x => '<tr>' + cols.map(c => '<td>' + esc(x[c[0]]) + '</td>').join('') + '</tr>').join('') + '</tbody></table>';
}
const resumoStatus = o => Object.entries(o || {}).map(([k, v]) => esc(k) + ': <b>' + n(v) + '</b>').join(' · ') || '—';

function mostrar(r) {
  const e = r.encerrar, p = r.protegidas, a = r.atualizar;
  let h = '<div class="card"><h2>' + (r.aplicado ? 'Resultado (aplicado)' : '2. Simulação — nada foi gravado ainda') + '</h2><div class="grade">' +
    '<div class="kpi"><div class="num">' + n(a.lam_a_lancar) + '</div><b>OPs ganham Laminação concluída</b><small>' + n(a.lam_ja_feitas) + ' já estavam feitas</small></div>' +
    '<div class="kpi"><div class="num">' + n(e.total) + '</div><b>OPs serão encerradas</b><small>fora das folhas</small></div>' +
    '<div class="kpi"><div class="num">' + n(p.total) + '</div><b>OPs mantidas abertas</b><small>já passaram da laminação</small></div>' +
    '<div class="kpi"><div class="num">' + n(r.poupadas_novas) + '</div><b>OPs novas poupadas</b><small>criadas depois das folhas</small></div></div>' +
    '<p class="sub">Encerradas, por situação atual: ' + resumoStatus(e.por_status) + '</p>';
  if (p.total) h += '<p class="sub">Mantidas abertas, por situação: ' + resumoStatus(p.por_status) + '</p>';
  if (r.nao_encontradas && r.nao_encontradas.length) h += '<div class="aviso">OPs das folhas que não existem no PCP (' + r.nao_encontradas.length + '): ' + r.nao_encontradas.join(', ') + '</div>';
  if (a.sem_laminacao_no_roteiro && a.sem_laminacao_no_roteiro.length) h += '<div class="aviso">Sem etapa de Laminação no roteiro (não alteradas): ' + a.sem_laminacao_no_roteiro.join(', ') + '</div>';
  if (r.aplicado) {
    h += '<div class="ok">Pronto: ' + n(r.eventos_criados) + ' registros criados (lote <code>' + esc(r.tag) + '</code>).</div>' +
         '<div class="linha"><button id="des">Desfazer este lote</button></div>';
  } else {
    h += '<details><summary>Ver as ' + n(Math.min(e.total, e.lista.length)) + ' primeiras OPs que serão encerradas</summary>' +
         tabela(e.lista, [['op','OP'],['item','Item'],['status','Situação hoje']]) + '</details>';
    if (p.total) h += '<details><summary>Ver as OPs mantidas abertas</summary>' + tabela(p.lista, [['op','OP'],['item','Item'],['status','Situação hoje']]) + '</details>';
    h += '<div class="linha"><button id="apl" class="p">Aplicar</button><span style="color:var(--texto2)">Só entram registros novos; dá para desfazer em seguida.</span></div>';
  }
  $('res').innerHTML = h + '</div>';
  if ($('apl')) $('apl').onclick = aplicar;
  if ($('des')) $('des').onclick = desfazer;
}

$('sim').onclick = async () => {
  $('sim').disabled = true; $('res').innerHTML = '<p class="sub">Simulando…</p>';
  try { SIMULADO = await chamar('/api/ops/lote-folhas', corpo(false)); mostrar(SIMULADO); }
  catch (e) { $('res').innerHTML = '<div class="aviso">' + esc(e.message) + '</div>'; }
  $('sim').disabled = false;
};

async function aplicar() {
  const e = SIMULADO.encerrar.total, a = SIMULADO.atualizar.lam_a_lancar;
  if (!confirm('Confirma?\\n\\n• ' + a + ' OPs ganham Laminação concluída\\n• ' + e + ' OPs serão encerradas (concluídas)\\n\\nDá para desfazer depois.')) return;
  $('apl').disabled = true;
  try { mostrar(await chamar('/api/ops/lote-folhas', corpo(true))); }
  catch (er) { $('res').insertAdjacentHTML('beforeend', '<div class="aviso">' + esc(er.message) + '</div>'); $('apl').disabled = false; }
}

async function desfazer() {
  if (!confirm('Desfazer o lote ' + SIMULADO.tag + '? Os registros criados por ele serão removidos.')) return;
  try { const r = await chamar('/api/ops/lote-folhas/desfazer', { tag: SIMULADO.tag });
    $('res').innerHTML = '<div class="card"><div class="ok">Lote desfeito: ' + n(r.eventos_removidos) + ' registros removidos.</div></div>'; }
  catch (e) { $('res').insertAdjacentHTML('beforeend', '<div class="aviso">' + esc(e.message) + '</div>'); }
}
</script>
</body>
</html>""")


# ══════════════════════════════════════════════════════════════════════════════
# RELATÓRIO: VENDAS SEMANAIS GE X 3000
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/api/vendas-semanais")
async def vendas_semanais():
    """Última consulta guardada do relatório (GE X 3000). Não chama o MegaERP:
    quem atualiza a cópia é o agendador (pcp/vendas_snapshot.py)."""
    from pcp.vendas_snapshot import ler
    return ler()


@app.get("/relatorio/vendas", response_class=HTMLResponse)
async def relatorio_vendas(request: Request):
    """Página standalone com gráfico de Vendas Semanais GE X 3000."""
    return _pagina_com_base(request, """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Vendas Semanais — GE + BICRO X 3000</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;700;900&display=swap">
  <link rel="icon" href="__ROOT_PATH__/mubec-forma-cor.svg">
  <script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { font-family: Arial, sans-serif; background: #F4F5F5; color: #000000; padding: 24px; }
    h1 { font-size: 20px; margin-bottom: 4px; }
    .sub { color: #4D5556; font-size: 13px; margin-bottom: 24px; }
    .card { background: #fff; border-radius: 10px; box-shadow: 0 1px 4px rgba(0,0,0,.08); padding: 24px; }
    .legenda { display: flex; gap: 20px; flex-wrap: wrap; margin-top: 16px; font-size: 13px; }
    .legenda-item { display: flex; align-items: center; gap: 6px; }
    .legenda-cor { width: 14px; height: 14px; border-radius: 2px; }
    .legenda-meta { border-top: 2px dashed; width: 24px; }
    .dica { color: #5C6566; font-size: 12px; margin-top: 10px; }
    .status { font-size: 12.5px; color: #4D5556; margin: -16px 0 18px; }
    .status .warn { color: #8A2C0D; background: #FFE8D9; border: 1px solid #E9B9A3; border-radius: 4px; padding: 1px 6px; margin-left: 6px; }
    #loading { color: #4D5556; font-size: 14px; text-align: center; padding: 60px 0; }
    #erro { color: #8A2C0D; font-size: 14px; text-align: center; padding: 60px 0; display: none; }

    .modal-overlay {
      display: none; position: fixed; inset: 0; background: rgba(15,23,42,.5);
      align-items: center; justify-content: center; z-index: 1000;
    }
    .modal-overlay.aberto { display: flex; }
    .modal {
      background: #fff; border-radius: 10px; padding: 20px; width: min(600px, 92vw);
      max-height: 80vh; overflow-y: auto; box-shadow: 0 10px 40px rgba(0,0,0,.25);
    }
    .modal-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px; }
    .modal-head h2 { font-size: 16px; margin: 0; }
    .modal-head button { background: none; border: none; font-size: 18px; cursor: pointer; color: #4D5556; }
    .modal-sub { color: #4D5556; font-size: 12.5px; margin-bottom: 12px; }
    .modal table { width: 100%; font-size: 13px; border-collapse: collapse; }
    .modal th { text-align: left; color: #4D5556; border-bottom: 1px solid #E3E6E6; padding: 4px 6px; }
    .modal td { padding: 4px 6px; border-bottom: 1px solid #F4F5F5; }
  </style>
  <style>
    /* Design Mubec — mesmos tokens do FlowLog */
    :root { --preto:#000000; --verde:#48D597; --verde-hover:#3BC487; --cinza:#717C7D; --texto2:#4D5556;
            --c1:#F4F5F5; --c2:#E3E6E6; --c3:#D9DCDC; --r-card:0 18px 0 18px; --r-btn:0 10px 0 10px; --r-badge:0 6px 0 6px; }
    body { font-family: "DM Sans", Arial, sans-serif !important; background: #FFFFFF !important; }
    .hdr { background: var(--preto) !important; padding: 16px 28px !important; gap: 18px !important; align-items: center; }
    .hdr .logo { height: 26px; width: auto; display: block; }
    .hdr h1 { font-size: 15px !important; font-weight: 700; color: #FFFFFF; padding-left: 18px; border-left: 1px solid var(--cinza); letter-spacing: .02em; }
    .hdr span { color: #A3ABAC !important; }
    .hdr #salvo.ok { color: var(--verde) !important; }
    .hdr #salvo.erro { color: #E9B9A3 !important; }
    .hdr input { border-radius: var(--r-badge) !important; border: 1px solid var(--cinza) !important; background: var(--preto) !important; color: #FFFFFF !important; padding: 7px 10px !important; }
    .hdr input::placeholder { color: #A3ABAC; }
    .hdr button { background: var(--verde) !important; color: var(--preto) !important; border: none !important; border-radius: var(--r-btn) !important; font-weight: 700 !important; padding: 8px 16px !important; }
    .hdr button:hover { background: var(--verde-hover) !important; }
    .tabela, .card, .search-box, .result-card { border: 1px solid var(--c3); border-radius: var(--r-card) !important; box-shadow: none !important; }
    th { background: var(--preto) !important; color: #FFFFFF !important; font-weight: 700; }
    input.campo, textarea, .search-box input { border-radius: var(--r-badge) !important; }
    .salvar { background: var(--verde) !important; color: var(--preto) !important; border-radius: var(--r-btn) !important; font-weight: 700 !important; }
    .salvar:disabled { background: var(--c2) !important; color: var(--texto2) !important; }
    .modal-overlay { background: rgba(0,0,0,.55) !important; }
    .modal { border-radius: var(--r-card) !important; box-shadow: none !important; }
    .tab.active { border-bottom-color: var(--verde) !important; color: var(--preto) !important; font-weight: 700; }
    .badge { border-radius: var(--r-badge) !important; }
    .badge-a { background: var(--verde) !important; color: var(--preto) !important; }
    .badge-bc { background: var(--c2) !important; color: var(--preto) !important; }
    .aviso-curva-bc { border-radius: var(--r-card) !important; }
    .aviso, .status .warn { border-radius: var(--r-badge) !important; }
  </style>
  <style>
    body { padding: 0 !important; }
    .hdr { display: flex; color: #FFFFFF; }
    .wrap { padding: 24px 28px; }
    .sub { margin-bottom: 20px !important; }
    .status { margin: -12px 0 18px !important; }
  </style>
</head>
<body>
  <div class="hdr">
    <img class="logo" src="__ROOT_PATH__/mubec-horizontal-branco.svg" alt="MUBEC">
    <h1>Vendas Semanais por Produto</h1>
  </div>
  <div class="wrap">
  <p class="sub">Itens GE e BICRO × 3000 (cada barra soma GE + BICRO do mesmo tamanho) — MegaERP (aberto + aprovado + faturado)</p>
  <p class="status" id="status"></p>

  <div class="card">
    <div id="loading">Carregando...</div>
    <div id="erro"></div>
    <div id="grafico-wrap" style="display:none; position:relative;">
      <canvas id="grafico"></canvas>
    </div>
    <div class="legenda" id="legenda" style="display:none"></div>
    <p class="dica" id="dica" style="display:none">Clique numa barra para ver os pedidos que compõem aquela quantidade.</p>
  </div>
  </div>

  <div class="modal-overlay" id="modal-overlay">
    <div class="modal">
      <div class="modal-head">
        <h2 id="modal-titulo"></h2>
        <button onclick="fecharModal()">✕</button>
      </div>
      <p class="modal-sub" id="modal-sub"></p>
      <table>
        <thead><tr><th>Pedido</th><th>Cliente</th><th>Tipo</th><th>Qtd</th><th>Entrega</th><th>Status</th></tr></thead>
        <tbody id="modal-corpo"></tbody>
      </table>
    </div>
  </div>

<script>
const BASE = '__ROOT_PATH__';  // '' na raiz, '/pcp' dentro do FlowLog
Chart.defaults.font.family = '"DM Sans", Arial, sans-serif';
Chart.defaults.color = '#4D5556';
let DETALHE = {};

function fecharModal() {
  document.getElementById('modal-overlay').classList.remove('aberto');
}
document.getElementById('modal-overlay').addEventListener('click', e => {
  if (e.target.id === 'modal-overlay') fecharModal();
});

const STATUS_LABEL = { aberto: 'Aberto', aprovado: 'Aprovado', faturado: 'Faturado', faturadoParcial: 'Fat. Parcial' };

function abrirModal(semanaKey, semanaLabel, produtoLabel) {
  const lista = DETALHE[`${semanaKey}|${produtoLabel}`] || [];
  document.getElementById('modal-titulo').textContent = produtoLabel;
  const total = lista.reduce((s, x) => s + (x.quantidade || 0), 0);
  document.getElementById('modal-sub').textContent =
    `Semana ${semanaLabel} — ${lista.length} pedido${lista.length !== 1 ? 's' : ''}, total de ${total.toLocaleString('pt-BR')}`;
  const corpo = document.getElementById('modal-corpo');
  corpo.innerHTML = lista.map(p => `
    <tr>
      <td>${p.pedido ?? '—'}</td>
      <td>${p.cliente ?? '—'}</td>
      <td>${p.tipo ?? '—'}</td>
      <td>${(p.quantidade || 0).toLocaleString('pt-BR')}</td>
      <td>${(p.data_entrega || '').split('-').reverse().join('/')}</td>
      <td>${STATUS_LABEL[p.status] || p.status || '—'}</td>
    </tr>`).join('') || '<tr><td colspan="6" style="color:#5C6566">Sem pedidos.</td></tr>';
  document.getElementById('modal-overlay').classList.add('aberto');
}

let CHART = null;
let ULTIMA = null;            // atualizado_em da cópia que está desenhada
const POLL_MS = 60000;        // lê a cópia guardada a cada 1 min (não chama o MegaERP)
const POLL_SEM_DADOS_MS = 10000;

const fmtDH = v => v ? new Date(v.replace(' ', 'T')).toLocaleString('pt-BR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—';
const fmtHora = v => v ? v.slice(11, 16) : '—';

function mostrarStatus(r) {
  const el = document.getElementById('status');
  if (!r.atualizado_em) { el.textContent = ''; return; }
  let t = `Atualizado em ${fmtDH(r.atualizado_em)} · próxima consulta ${fmtDH(r.proxima_consulta)}`;
  let html = t;
  if (r.atualizando) html += ' · atualizando...';
  if (r.ultimo_erro) html += `<span class="warn">⚠A última tentativa de atualizar (${fmtHora(r.erro_em)}) falhou — exibindo a consulta anterior; nova tentativa em instantes.</span>`;
  el.innerHTML = html;
}

function desenhar(semanas, produtos) {
  const labels  = semanas.map(s => s.label);
  const datasets = produtos.map(p => ({
    label: p.label,
    data: semanas.map(s => s[p.label] || 0),
    backgroundColor: p.cor,
    borderColor: p.cor,
    borderWidth: 0,
    borderRadius: 3,
  }));
  const metas = produtos.map(p => ({ label: p.label, valor: p.meta, cor: p.cor }));

  const wrap = document.getElementById('grafico-wrap');
  wrap.style.height = Math.max(500, semanas.length * produtos.length * 60 + 100) + 'px';
  wrap.style.maxWidth = '860px';
  wrap.style.display = 'block';

  const plugin_metas = {
    id: 'metaLines',
    afterDraw(chart) {
      const { ctx: c, chartArea: { top, bottom }, scales: { x } } = chart;
      metas.forEach((m, i) => {
        if (m.valor < x.min || m.valor > x.max) return;
        const px = x.getPixelForValue(m.valor);
        c.save();
        c.setLineDash(i === 0 ? [8,4] : i === 1 ? [5,5] : [3,6]);
        c.strokeStyle = m.cor;
        c.lineWidth = 1.5;
        c.globalAlpha = 0.9;
        c.beginPath();
        c.moveTo(px, top);
        c.lineTo(px, bottom);
        c.stroke();
        c.restore();
      });
    }
  };

  if (CHART) CHART.destroy();
  CHART = new Chart(document.getElementById('grafico'), {
    type: 'bar',
    plugins: [plugin_metas],
    data: { labels, datasets },
    options: {
      indexAxis: 'y',
      responsive: true,
      maintainAspectRatio: false,
      onClick: (evt, elements) => {
        if (!elements.length) return;
        const { datasetIndex, index } = elements[0];
        const semana = semanas[index];
        const produtoLabel = datasets[datasetIndex].label;
        if (!semana[produtoLabel]) return; // barra vazia (0) — nada pra mostrar
        abrirModal(semana.key, semana.label, produtoLabel);
      },
      onHover: (evt, elements) => {
        evt.native.target.style.cursor = elements.length ? 'pointer' : 'default';
      },
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: { label: c => ` ${c.dataset.label}: ${c.parsed.x.toLocaleString('pt-BR')}` } }
      },
      scales: {
        x: { title: { display: true, text: 'Quantidade Vendida', font: { size: 13 } },
             ticks: { callback: v => v.toLocaleString('pt-BR') } },
        y: { title: { display: true, text: 'Semana', font: { size: 13 } } }
      }
    }
  });

  document.getElementById('dica').style.display = 'block';
  const leg = document.getElementById('legenda');
  leg.innerHTML = '';
  leg.style.display = 'flex';
  produtos.forEach(p => {
    const div = document.createElement('div');
    div.className = 'legenda-item';
    div.innerHTML = `<span class="legenda-cor" style="background:${p.cor}"></span> ${p.label}`;
    leg.appendChild(div);
  });
  metas.forEach(m => {
    const div = document.createElement('div');
    div.className = 'legenda-item';
    div.innerHTML = `<span class="legenda-meta" style="border-color:${m.cor}"></span> Meta ${m.label} (${m.valor.toLocaleString('pt-BR')})`;
    leg.appendChild(div);
  });
}

async function carregar() {
  let proximo = POLL_MS;
  const loading = document.getElementById('loading');
  const erro = document.getElementById('erro');
  try {
    const resp = await fetch(BASE + '/api/vendas-semanais');
    if (!resp.ok) throw new Error('Erro ' + resp.status);
    const r = await resp.json();
    mostrarStatus(r);

    if (r.semanas === null) {
      // Primeira consulta ainda não terminou — não há cópia guardada
      loading.style.display = 'block';
      loading.textContent = r.ultimo_erro
        ? 'A primeira consulta ao MegaERP falhou — tentando de novo automaticamente...'
        : 'Fazendo a primeira consulta ao MegaERP, aguarde...';
      proximo = POLL_SEM_DADOS_MS;
    } else if (r.semanas.length === 0) {
      loading.style.display = 'none';
      if (CHART) { CHART.destroy(); CHART = null; }
      document.getElementById('grafico-wrap').style.display = 'none';
      erro.textContent = 'Nenhum pedido encontrado no MegaERP para a semana atual em diante.';
      erro.style.display = 'block';
    } else {
      loading.style.display = 'none';
      erro.style.display = 'none';
      DETALHE = r.detalhe || {};
      // Só redesenha quando chegou uma cópia nova (ou a lista de semanas mudou)
      const chave = r.atualizado_em + '|' + r.semanas.map(s => s.key).join(',');
      if (chave !== ULTIMA) { ULTIMA = chave; desenhar(r.semanas, r.produtos); }
    }
  } catch (e) {
    // Falha ao falar com o PCP: mantém o que já está na tela
    if (!CHART) { loading.style.display = 'none'; erro.textContent = 'Erro ao carregar: ' + e.message; erro.style.display = 'block'; }
  }
  setTimeout(carregar, proximo);
}

carregar();
</script>
</body>
</html>""")


static_dir = BASE_DIR / "frontend" / "dist"
if static_dir.exists():
    app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
