"""
Geração de Folhas de Produção em PDF.

Três tipos de folha:
  1. gerar_folha_principal  — LAM + DOBRA (chão de fábrica interno)
  2. gerar_folha_processo   — uma etapa específica (DOBRA, ZINCAGEM, etc.)
                              Itens entram quando a etapa ANTERIOR está concluída.

Layout fiel ao OP.pdf original:
  Cabeçalho: data no canto superior direito (dd/mmm)
  Tabela: Quantidade | Nome do Item | Data | [colunas de processo]
  Células em branco para marcação manual. ✓ = já concluído. — = não se aplica.
"""
from __future__ import annotations
import re
from io import BytesIO
from datetime import date, datetime
from typing import List, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_CENTER

from pcp.op_pedidos import entrega_da_op, clientes_da_op

# ─── Paleta ──────────────────────────────────────────────────────────────────
COR_HEADER_BG   = colors.HexColor("#1e293b")
COR_HEADER_TEXT = colors.white
COR_LINHA_PAR   = colors.HexColor("#f8fafc")
COR_BORDA       = colors.HexColor("#cbd5e1")
COR_OK          = colors.HexColor("#16a34a")
COR_NA          = colors.HexColor("#94a3b8")

# Abreviações exibidas no cabeçalho das colunas
ABREV = {
    "Laminação":         "LAM",
    "Dobra":             "DOBRA",
    "Finalização":       "FIN",
    "Zincagem":          "ZINC",
    "Bicro":             "BICRO",
    "Galvanização Fogo": "GALV",
    "E & C":             "E & C",
}

# Larguras fixas
LRG_QTD  = 20 * mm
LRG_DATA = 26 * mm
LRG_ENTREGA = 26 * mm
LRG_PROC = 20 * mm
LRG_OP   = 22 * mm
ROW_H    = 8 * mm


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _fmt_data(v) -> str:
    if not v:
        return ""
    s = str(v).split(" ")[0].split("T")[0]
    try:
        return datetime.strptime(s, "%Y-%m-%d").strftime("%d/%m/%Y")
    except Exception:
        return s


def _data_cabecalho(d: date) -> str:
    """Ex: '10/jun'"""
    meses = ["jan","fev","mar","abr","mai","jun",
             "jul","ago","set","out","nov","dez"]
    return f"{d.day}/{meses[d.month - 1]}"


def _etapas_concluidas(con, op_id: int) -> set:
    return {
        etapa for etapa, sentido in con.execute(
            "SELECT etapa, sentido FROM eventos_etapa WHERE op_id=?", (op_id,)
        ) if sentido in ("concluido", "retorno")
    }


def _roteiro(con, item_codigo: int, acabamento: str) -> List[str]:
    from pcp.production import roteiro_por_item
    etapas = roteiro_por_item(con, item_codigo, acabamento)
    return [e["etapa"] for e in etapas]


def _carregar_op(con, op_id: int) -> Optional[dict]:
    row = con.execute(
        """SELECT op.op_id, op.item_codigo, COALESCE(i.descricao,'') as desc,
                  op.quantidade, op.acabamento
           FROM ordens_producao op
           LEFT JOIN itens i ON i.codigo = op.item_codigo
           WHERE op.op_id = ?""",
        (op_id,),
    ).fetchone()
    if not row:
        return None
    op_id_, item_cod, desc, qtd, acabamento = row
    datas_etapa = {
        etapa: data_fim
        for etapa, data_fim in con.execute(
            "SELECT etapa, data_fim FROM op_datas_etapa WHERE op_id=?", (op_id_,)
        )
    }
    qtd_int = int(qtd) if qtd is not None and qtd == int(qtd or 0) else qtd
    return {
        "op_id":      op_id_,
        "descricao":  desc.upper(),
        "quantidade": qtd_int,
        "data_laminacao": datas_etapa.get("Laminação"),
        "datas_etapa": datas_etapa,
        "roteiro":    _roteiro(con, item_cod, acabamento or ""),
        "concluidas": _etapas_concluidas(con, op_id_),
        "acabamento": acabamento or "",
        "entrega":    entrega_da_op(con, op_id_),
    }


def _carregar_destino(con, op_id: int, item_codigo: int) -> Optional[dict]:
    """Equivalente a _carregar_op(), mas pra um DESTINO de OP combinada —
    usa a quantidade/acabamento/roteiro do destino, não da OP "pai"
    (que é sempre o item primitivo/Natural)."""
    row = con.execute(
        """SELECT od.quantidade, COALESCE(i.descricao,''), i.acabamento,
                  od.quantidade_pedido, od.quantidade_estoque
           FROM op_destinos od LEFT JOIN itens i ON i.codigo = od.item_codigo
           WHERE od.op_id=? AND od.item_codigo=?""",
        (op_id, item_codigo),
    ).fetchone()
    if not row:
        return None
    qtd, desc, acabamento, qtd_pedido, qtd_estoque = row
    datas_etapa = {
        etapa: data_fim
        for etapa, data_fim in con.execute(
            "SELECT etapa, data_fim FROM op_datas_etapa WHERE op_id=?", (op_id,)
        )
    }
    concluidas_op = {
        etapa for etapa, sentido in con.execute(
            "SELECT etapa, sentido FROM eventos_etapa WHERE op_id=? AND destino_item_codigo IS NULL",
            (op_id,),
        ) if sentido in ("concluido", "retorno")
    }
    concluidas_destino = {
        etapa for etapa, sentido in con.execute(
            "SELECT etapa, sentido FROM eventos_etapa WHERE op_id=? AND destino_item_codigo=?",
            (op_id, item_codigo),
        ) if sentido in ("concluido", "retorno")
    }
    qtd_int = int(qtd) if qtd is not None and qtd == int(qtd or 0) else qtd
    return {
        "op_id":      op_id,
        "descricao":  desc.upper(),
        "quantidade": qtd_int,
        "data_laminacao": datas_etapa.get("Laminação"),
        "datas_etapa": datas_etapa,
        "roteiro":    _roteiro(con, item_codigo, acabamento or ""),
        "concluidas": concluidas_op | concluidas_destino,
        "acabamento": acabamento or "",
        "quantidade_pedido": qtd_pedido,
        "quantidade_estoque": qtd_estoque,
        "entrega": entrega_da_op(con, op_id),
    }


# ─── Construção de PDF genérico ───────────────────────────────────────────────

def _build_pdf(linhas_dados: list, colunas_proc: list, data_ref: date, titulo: str = "") -> bytes:
    """
    Recebe linhas já montadas (cada linha = [qtd, nome, data, ...celulas_proc])
    e gera o PDF.
    """
    buf = BytesIO()
    page_w, page_h = landscape(A4)
    margin = 10 * mm

    doc = SimpleDocTemplate(
        buf, pagesize=landscape(A4),
        leftMargin=margin, rightMargin=margin,
        topMargin=14 * mm, bottomMargin=10 * mm,
    )

    s_hdr = ParagraphStyle("hdr", fontName="Helvetica-Bold",
                           fontSize=8, alignment=TA_CENTER, textColor=COR_HEADER_TEXT)
    s_item = ParagraphStyle("item", fontName="Helvetica",
                            fontSize=9.5, leading=11, alignment=TA_CENTER)
    s_qtd  = ParagraphStyle("qtd",  fontName="Helvetica-Bold",
                            fontSize=8, alignment=TA_CENTER)
    s_dt   = ParagraphStyle("dt",   fontName="Helvetica", fontSize=8, alignment=TA_CENTER)
    s_dt_b = ParagraphStyle("dtb",  fontName="Helvetica-Bold", fontSize=8, alignment=TA_CENTER)
    s_ok   = ParagraphStyle("ok",   fontName="Helvetica-Bold",
                            fontSize=9, alignment=TA_CENTER, textColor=COR_OK)
    s_na   = ParagraphStyle("na",   fontName="Helvetica",
                            fontSize=8, alignment=TA_CENTER, textColor=COR_NA)
    s_op   = ParagraphStyle("op",   fontName="Helvetica-Bold",
                            fontSize=8, alignment=TA_CENTER)

    n_proc = len(colunas_proc)
    largura_util = page_w - 2 * margin
    largura_item = largura_util - LRG_QTD - LRG_DATA - LRG_ENTREGA - LRG_PROC * n_proc - LRG_OP

    # Cabeçalho da tabela
    cab = (
        [Paragraph("Quantidade", s_hdr),
         Paragraph("Nome do Item", s_hdr),
         Paragraph("Data", s_hdr),
         Paragraph("Entrega<br/>do pedido", s_hdr)]
        + [Paragraph(ABREV.get(p, p), s_hdr) for p in colunas_proc]
        + [Paragraph("OP", s_hdr)]
    )

    # Monta linhas com estilos
    tabela_linhas = [cab]
    for linha in linhas_dados:
        qtd, nome, data_str, celulas_proc_raw, op_id = linha[:5]
        qtd_pedido, qtd_estoque = (linha[5:7] + (None, None))[:2]
        entrega = linha[7] if len(linha) > 7 else None
        cells_proc = []
        for estado in celulas_proc_raw:
            if estado == "concluida":
                cells_proc.append(Paragraph("✓", s_ok))
            elif estado == "vazio":
                cells_proc.append("")
            else:  # "na"
                cells_proc.append(Paragraph("—", s_na))

        qtd_html = str(qtd)
        if qtd_pedido or qtd_estoque:
            partes = []
            if qtd_pedido:
                partes.append(f"{int(qtd_pedido)} pedido")
            if qtd_estoque:
                partes.append(f"{int(qtd_estoque)} estoque")
            qtd_html += f"<br/><font size=6 color='#64748b'>{' + '.join(partes)}</font>"

        tabela_linhas.append([
            Paragraph(qtd_html, s_qtd),
            Paragraph(str(nome), s_item),
            Paragraph(data_str, s_dt),
            Paragraph(_fmt_data(entrega) or "—", s_dt_b),
        ] + cells_proc + [Paragraph(str(op_id), s_op)])

    col_widths = [LRG_QTD, largura_item, LRG_DATA, LRG_ENTREGA] + [LRG_PROC] * n_proc + [LRG_OP]

    estilo = [
        ("BACKGROUND",   (0, 0), (-1, 0), COR_HEADER_BG),
        ("GRID",         (0, 0), (-1, -1), 0.5, COR_BORDA),
        ("LINEBELOW",    (0, 0), (-1, 0),  1.0, colors.HexColor("#334155")),
        ("VALIGN",       (0, 0), (-1, -1), "MIDDLE"),
        ("ROWHEIGHT",    (0, 0), (-1, -1), ROW_H),
        ("ROWHEIGHT",    (0, 0), (-1, 0),  9 * mm),
        ("TOPPADDING",   (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING",(0, 0), (-1, -1), 2),
        ("LEFTPADDING",  (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        *[("ROWBACKGROUND", (0, i), (-1, i), COR_LINHA_PAR)
          for i in range(2, len(tabela_linhas), 2)],
    ]

    tabela = Table(tabela_linhas, colWidths=col_widths, repeatRows=1)
    tabela.setStyle(TableStyle(estilo))

    data_cab_str = _data_cabecalho(data_ref)

    def _header(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 14)
        canvas.setFillColor(colors.HexColor("#1e293b"))
        canvas.drawRightString(page_w - margin, page_h - 10 * mm, data_cab_str)
        if titulo:
            canvas.setFont("Helvetica-Bold", 11)
            canvas.drawString(margin, page_h - 10 * mm, titulo)
        canvas.setStrokeColor(COR_BORDA)
        canvas.setLineWidth(0.5)
        canvas.line(margin, page_h - 13 * mm, page_w - margin, page_h - 13 * mm)
        canvas.restoreState()

    doc.build([tabela], onFirstPage=_header, onLaterPages=_header)
    return buf.getvalue()


# ─── 1. Folha Principal (LAM + DOBRA) ────────────────────────────────────────

COLUNAS_PRINCIPAL = ["Laminação", "Dobra"]

def gerar_folha_principal(con, op_ids: List[int], data_ref: date = None) -> bytes:
    """
    Folha principal do chão de fábrica.
    Colunas: Qtd | Nome do Item | Data | LAM | DOBRA
    """
    data_ref = data_ref or date.today()
    linhas = []
    for op_id in op_ids:
        op = _carregar_op(con, op_id)
        if not op:
            continue
        celulas = []
        for etapa in COLUNAS_PRINCIPAL:
            if etapa in op["concluidas"]:
                celulas.append("concluida")
            elif etapa in op["roteiro"]:
                celulas.append("vazio")
            else:
                celulas.append("na")
        linhas.append((op["quantidade"], op["descricao"],
                       _fmt_data(op["data_laminacao"]), celulas, op["op_id"],
                       None, None, op.get("entrega")))
    return _build_pdf(linhas, COLUNAS_PRINCIPAL, data_ref)


# ─── 2. Folha de Processo Externo ────────────────────────────────────────────

# Fallback quando `processo` é a primeira etapa do roteiro do item (sem
# etapa anterior). Na prática o gatilho real é calculado dinamicamente em
# ops_prontas_para_processo a partir do roteiro de cada item.
GATILHO = {
    "Dobra":             "Laminação",
    "Zincagem":          "Dobra",
    "Bicro":             "Dobra",
    "Galvanização Fogo": "Dobra",
    "Finalização":       None,   # qualquer banho
}

def ops_prontas_para_processo(con, processo: str) -> List[int]:
    """
    Retorna op_ids onde:
    - O item tem o processo no SEU roteiro (roteiro_por_item)
    - A etapa anterior (gatilho) está concluída
    - O próprio processo ainda não foi iniciado
    """
    from pcp.production import roteiro_por_item

    # Candidatos: todas as OPs ativas
    candidatos = con.execute(
        "SELECT op_id, item_codigo, acabamento FROM ordens_producao"
    ).fetchall()

    resultado = []
    for op_id, item_cod, acabamento in candidatos:
        # Verifica se o processo está no roteiro DESTE item
        roteiro = _roteiro(con, item_cod, acabamento or "")
        if processo not in roteiro:
            continue

        # Gatilho dinâmico: etapa imediatamente anterior a `processo`
        # NO ROTEIRO DESTE item (ex: para item sem dobra, vira "Laminação"
        # em vez do "Dobra" fixo do GATILHO).
        idx = roteiro.index(processo)
        etapa_gatilho = roteiro[idx - 1] if idx > 0 else GATILHO.get(processo)

        concluidas = _etapas_concluidas(con, op_id)

        # Processo já iniciado?
        if processo in concluidas:
            continue
        if con.execute(
            "SELECT 1 FROM eventos_etapa WHERE op_id=? AND etapa=? LIMIT 1",
            (op_id, processo),
        ).fetchone():
            continue

        # Gatilho concluído?
        if etapa_gatilho and etapa_gatilho not in concluidas:
            continue

        resultado.append(op_id)

    return resultado


def destinos_prontos_para_processo(con, processo: str) -> List[dict]:
    """
    Versão de ops_prontas_para_processo() pra destinos de OPs combinadas
    (op_destinos) — cada destino tem seu próprio acabamento e quantidade,
    diferente da OP "pai" (que é sempre Natural). Um destino entra na fila
    quando as etapas compartilhadas da OP (Laminação/Dobra) já concluíram e
    o próprio destino ainda não foi enviado pro processo.
    """
    candidatos = con.execute(
        """SELECT od.op_id, od.item_codigo, od.quantidade, i.acabamento,
                  od.quantidade_pedido, od.quantidade_estoque
           FROM op_destinos od
           JOIN itens i ON i.codigo = od.item_codigo
           WHERE i.acabamento = ?""",
        (processo,),
    ).fetchall()

    resultado = []
    for op_id, item_cod, qtd, acabamento, qtd_pedido, qtd_estoque in candidatos:
        # Já enviado/concluído esse destino?
        if con.execute(
            "SELECT 1 FROM eventos_etapa WHERE op_id=? AND destino_item_codigo=? AND etapa=? LIMIT 1",
            (op_id, item_cod, processo),
        ).fetchone():
            continue

        # Etapas compartilhadas (Laminação + Dobra, se houver) concluídas?
        etapas_compartilhadas = [
            row[0] for row in con.execute(
                "SELECT DISTINCT etapa FROM op_datas_etapa WHERE op_id=? AND etapa IN ('Laminação','Dobra')",
                (op_id,),
            )
        ]
        concluidas_op = {
            etapa for etapa, sentido in con.execute(
                "SELECT etapa, sentido FROM eventos_etapa WHERE op_id=? AND destino_item_codigo IS NULL",
                (op_id,),
            ) if sentido in ("concluido", "retorno")
        }
        if any(et not in concluidas_op for et in etapas_compartilhadas):
            continue

        resultado.append({
            "op_id": op_id, "item_codigo": item_cod, "quantidade": qtd, "acabamento": acabamento,
            "quantidade_pedido": qtd_pedido, "quantidade_estoque": qtd_estoque,
        })

    return resultado


def ops_prontas_para_processos(con, processos: List[str]) -> List[int]:
    """Une as filas de vários processos (ex: Zincagem + Bicro saem juntos
    porque, na prática, são banhos despachados ao mesmo terceiro/fila)."""
    vistos = set()
    resultado = []
    for processo in processos:
        for op_id in ops_prontas_para_processo(con, processo):
            if op_id not in vistos:
                vistos.add(op_id)
                resultado.append(op_id)
    return resultado


def destinos_prontos_para_processos(con, processos: List[str]) -> List[dict]:
    """Versão de ops_prontas_para_processos() pra destinos de OPs combinadas."""
    vistos = set()
    resultado = []
    for processo in processos:
        for d in destinos_prontos_para_processo(con, processo):
            chave = (d["op_id"], d["item_codigo"])
            if chave not in vistos:
                vistos.add(chave)
                resultado.append(d)
    return resultado


def _carregar_linha(con, op_id: int, item_codigo: Optional[int]) -> Optional[dict]:
    """Carrega os dados de UMA linha da folha: se `item_codigo` for
    informado, é um destino específico de OP combinada (op_destinos) — sem
    ambiguidade. Senão, é a OP simples. Quem decide qual destino é a UI
    (cada linha da fila já vem com seu próprio item_codigo), não esta função."""
    if item_codigo is not None:
        return _carregar_destino(con, op_id, item_codigo)
    return _carregar_op(con, op_id)


def _entradas_automaticas(con, processos: List[str]) -> List[tuple]:
    """Fila automática (quando a folha não veio com seleção explícita):
    OPs simples (item_codigo=None) + destinos de OPs combinadas (item_codigo
    do destino) prontos para os processos informados."""
    entradas = [(op_id, None) for op_id in ops_prontas_para_processos(con, processos)]
    entradas += [(d["op_id"], d["item_codigo"]) for d in destinos_prontos_para_processos(con, processos)]
    return entradas


def gerar_folha_processo(con, processos, data_ref: date = None,
                         entradas: List[tuple] = None) -> bytes:
    """
    Folha para processo(s) externo(s) (Dobra, Zincagem, Bicro, Galvanização Fogo).
    `processos` pode ser uma string (1 processo) ou lista (ex: Zincagem + Bicro
    saem juntos, mesma folha). `entradas` é uma lista de (op_id, item_codigo) —
    item_codigo é o destino específico (None pra OP simples); evita ambiguidade
    quando uma mesma OP combinada tem destinos em mais de um dos `processos`.
    Se não informado, usa a fila automática.
    Colunas: Qtd | Pedido | Estoque | Nome do Item | Data (retorno previsto) | [processo(s)]
    A data exibida é a do PRÓPRIO processo (quando ele deve voltar do terceiro),
    nunca a de laminação — que só faz sentido na folha interna.
    """
    data_ref = data_ref or date.today()
    if isinstance(processos, str):
        processos = [processos]
    if entradas is None:
        entradas = _entradas_automaticas(con, processos)

    linhas = []
    for op_id, item_codigo in entradas:
        op = _carregar_linha(con, op_id, item_codigo)
        if not op:
            continue
        relevante = False
        celulas = []
        data_retorno = None
        for processo in processos:
            if processo in op["roteiro"]:
                relevante = True
                celulas.append("concluida" if processo in op["concluidas"] else "vazio")
                data_retorno = data_retorno or op["datas_etapa"].get(processo)
            else:
                celulas.append("na")
        if not relevante:
            continue
        linhas.append((op["quantidade"], op["descricao"], _fmt_data(data_retorno), celulas,
                       op["op_id"], op.get("quantidade_pedido"), op.get("quantidade_estoque"),
                       op.get("entrega")))

    titulo = f"FOLHA DE {' / '.join(p.upper() for p in processos)}"
    return _build_pdf(linhas, processos, data_ref, titulo=titulo)


# ─── Legado: gerar_folha_pdf (compatibilidade) ───────────────────────────────

def gerar_folha_pdf(con, op_ids: List[int], data_ref: date = None) -> bytes:
    """Alias para gerar_folha_principal (compatibilidade com código existente)."""
    return gerar_folha_principal(con, op_ids, data_ref)


# ─── Construção de Excel genérico ────────────────────────────────────────────

def _build_xlsx(linhas_dados: list, colunas_proc: list, data_ref: date, titulo: str = "",
                com_maquinas: bool = False, com_cliente: bool = False) -> bytes:
    """
    Recebe linhas já montadas (cada linha = [qtd, nome, data, ...celulas_proc, op_id])
    e gera um .xlsx equivalente à folha em papel.
    """
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    _escrever_aba(ws, linhas_dados, colunas_proc, data_ref, titulo, com_maquinas, com_cliente)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _nome_aba(titulo: str) -> str:
    # Caracteres inválidos em nome de aba do Excel: / \ ? * [ ] :
    return (re.sub(r'[\\/\?\*\[\]:]', '-', titulo) if titulo else "Folha")[:31]


def _escrever_aba(ws, linhas_dados: list, colunas_proc: list, data_ref: date, titulo: str = "",
                  com_maquinas: bool = False, com_cliente: bool = False) -> None:
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    ws.title = _nome_aba(titulo)

    fill_header = PatternFill("solid", fgColor="1E293B")
    font_header = Font(bold=True, color="FFFFFF", size=10)
    font_ok     = Font(bold=True, color="16A34A", size=11)
    font_na     = Font(color="94A3B8", size=10)
    align_center = Alignment(horizontal="center", vertical="center")
    borda = Border(*[Side(style="thin", color="CBD5E1")] * 4)

    linha_atual = 1
    if titulo:
        ws.cell(row=1, column=1, value=titulo).font = Font(bold=True, size=13)
        ws.cell(row=2, column=1, value=_data_cabecalho(data_ref)).font = Font(size=10, color="64748B")
        linha_atual = 4

    cabecalho = (["Quantidade", "Nome do Item"] + (["Cliente"] if com_cliente else [])
                 + ["Data", "Entrega do pedido"]
                 + (["Trefila", "Cortadora", "Laminadora"] if com_maquinas else [])) + [ABREV.get(p, p) for p in colunas_proc] + ["OP"]
    for col, titulo_col in enumerate(cabecalho, 1):
        cell = ws.cell(row=linha_atual, column=col, value=titulo_col)
        cell.font = font_header
        cell.fill = fill_header
        cell.alignment = align_center
        cell.border = borda

    linha_inicio_dados = linha_atual + 1
    for i, linha_dados in enumerate(linhas_dados):
        qtd, nome, data_str, celulas_proc_raw, op_id = linha_dados[:5]
        qtd_pedido, qtd_estoque = (linha_dados[5:7] + (None, None))[:2]
        entrega = linha_dados[7] if len(linha_dados) > 7 else None
        maq = (linha_dados[8] if len(linha_dados) > 8 else None) or {}
        cliente = (linha_dados[9] if len(linha_dados) > 9 else None) or ""
        linha = linha_inicio_dados + i

        qtd_valor = qtd
        if qtd_pedido or qtd_estoque:
            partes = []
            if qtd_pedido:
                partes.append(f"{int(qtd_pedido)} pedido")
            if qtd_estoque:
                partes.append(f"{int(qtd_estoque)} estoque")
            qtd_valor = f"{qtd}\n({' + '.join(partes)})"

        cell_qtd = ws.cell(row=linha, column=1, value=qtd_valor)
        cell_qtd.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.cell(row=linha, column=2, value=nome)
        col = 3
        if com_cliente:
            ws.cell(row=linha, column=col, value=cliente or "—").alignment = Alignment(vertical="center", wrap_text=True)
            col += 1
        ws.cell(row=linha, column=col, value=data_str).alignment = align_center
        cell_ent = ws.cell(row=linha, column=col + 1, value=_fmt_data(entrega) or "—")
        cell_ent.alignment = align_center
        cell_ent.font = Font(bold=True, size=10)
        col += 2
        if com_maquinas:
            for tipo in ("trefila", "cortadora", "laminadora"):
                cm = ws.cell(row=linha, column=col, value=(maq.get(tipo) or {}).get("nome") or "—")
                cm.alignment = align_center
                cm.font = Font(bold=True, size=10)
                col += 1
        for estado in celulas_proc_raw:
            cell = ws.cell(row=linha, column=col)
            if estado == "concluida":
                cell.value = "✓"
                cell.font = font_ok
            elif estado == "na":
                cell.value = "—"
                cell.font = font_na
            else:
                cell.value = None
            cell.alignment = align_center
            col += 1

        cell_op = ws.cell(row=linha, column=col, value=op_id)
        cell_op.alignment = align_center
        cell_op.font = Font(bold=True, size=9)

        for c in range(1, col + 1):
            ws.cell(row=linha, column=c).border = borda
        if i % 2 == 1:
            for c in range(1, col + 1):
                ws.cell(row=linha, column=c).fill = PatternFill("solid", fgColor="F8FAFC")

    # Larguras de coluna
    larguras = [12, 50] + ([32] if com_cliente else []) + [14, 16] + ([14, 14, 14] if com_maquinas else []) + [10] * len(colunas_proc) + [10]
    for col, largura in enumerate(larguras, 1):
        ws.column_dimensions[get_column_letter(col)].width = largura

    ws.freeze_panes = f"A{linha_inicio_dados}"


def gerar_folha_principal_xlsx(con, op_ids: List[int], data_ref: date = None) -> bytes:
    """Versão Excel da folha principal (LAM + DOBRA), com as máquinas vinculadas à OP."""
    data_ref = data_ref or date.today()
    linhas = _linhas_principal(con, list(op_ids))
    return _build_xlsx(linhas, COLUNAS_PRINCIPAL, data_ref, titulo="FOLHA DE PRODUÇÃO",
                       com_maquinas=True, com_cliente=True)


def _linhas_principal(con, op_ids: List[int]) -> list:
    """Linhas da folha principal (LAM + DOBRA) com as máquinas de cada OP."""
    from pcp.maquinas import vinculos_de_varias
    vinculos = vinculos_de_varias(con, list(op_ids))
    linhas = []
    for op_id in op_ids:
        op = _carregar_op(con, op_id)
        if not op:
            continue
        celulas = []
        for etapa in COLUNAS_PRINCIPAL:
            if etapa in op["concluidas"]:
                celulas.append("concluida")
            elif etapa in op["roteiro"]:
                celulas.append("vazio")
            else:
                celulas.append("na")
        linhas.append((op["quantidade"], op["descricao"],
                       _fmt_data(op["data_laminacao"]), celulas, op["op_id"],
                       None, None, op.get("entrega"), vinculos.get(op["op_id"], {}),
                       clientes_da_op(con, op["op_id"])))
    return linhas


def gerar_folha_maquina_xlsx(con, maquina_id: int, data_ref: date = None) -> bytes:
    """Folha com as OPs que estão na máquina (cortadora, laminadora ou trefila)."""
    from pcp.maquinas import listar, ops_da_maquina
    maq = next((m for m in listar(con) if m["id"] == maquina_id), None)
    if not maq:
        raise ValueError("Máquina não encontrada.")
    data_ref = data_ref or date.today()
    linhas = _linhas_principal(con, ops_da_maquina(con, maquina_id))
    return _build_xlsx(linhas, COLUNAS_PRINCIPAL, data_ref, titulo=f"FOLHA - {maq['nome'].upper()}",
                       com_maquinas=True, com_cliente=True)


def gerar_folhas_maquinas_xlsx(con, tipos=("cortadora", "laminadora"), data_ref: date = None) -> bytes:
    """Um arquivo com uma aba por máquina ativa dos tipos informados (só as que têm OPs)."""
    import openpyxl
    from pcp.maquinas import listar, ops_da_maquina
    data_ref = data_ref or date.today()
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    usados: set[str] = set()
    for m in listar(con):
        if m["tipo"] not in tipos:
            continue
        ops = ops_da_maquina(con, m["id"])
        if not ops:
            continue
        titulo = f"FOLHA - {m['nome'].upper()}"
        nome = _nome_aba(m["nome"])
        n = 2
        while nome.lower() in usados:
            nome = f"{_nome_aba(m['nome'])[:28]} {n}"
            n += 1
        usados.add(nome.lower())
        ws = wb.create_sheet()
        _escrever_aba(ws, _linhas_principal(con, ops), COLUNAS_PRINCIPAL, data_ref, titulo, True, True)
        ws.title = nome
    if not wb.sheetnames:
        ws = wb.create_sheet("Sem OPs")
        ws["A1"] = "Nenhuma OP vinculada a máquinas no momento."
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def gerar_folha_processo_xlsx(con, processos, data_ref: date = None,
                               entradas: List[tuple] = None) -> bytes:
    """Versão Excel da folha de processo(s) externo(s) (Dobra, Zincagem, Bicro,
    Galvanização Fogo). `processos` pode ser string ou lista (Zincagem+Bicro
    saem juntos na mesma folha). `entradas` é uma lista de (op_id, item_codigo)
    — item_codigo é o destino específico (None pra OP simples), pra não ter
    ambiguidade quando uma OP combinada tem destinos em mais de 1 processo
    pedido junto. Data exibida = retorno previsto do processo."""
    data_ref = data_ref or date.today()
    if isinstance(processos, str):
        processos = [processos]
    if entradas is None:
        entradas = _entradas_automaticas(con, processos)

    linhas = []
    for op_id, item_codigo in entradas:
        op = _carregar_linha(con, op_id, item_codigo)
        if not op:
            continue
        relevante = False
        celulas = []
        data_retorno = None
        for processo in processos:
            if processo in op["roteiro"]:
                relevante = True
                celulas.append("concluida" if processo in op["concluidas"] else "vazio")
                data_retorno = data_retorno or op["datas_etapa"].get(processo)
            else:
                celulas.append("na")
        if not relevante:
            continue
        linhas.append((op["quantidade"], op["descricao"], _fmt_data(data_retorno), celulas,
                       op["op_id"], op.get("quantidade_pedido"), op.get("quantidade_estoque"),
                       op.get("entrega")))

    titulo = f"FOLHA DE {' / '.join(p.upper() for p in processos)}"
    return _build_xlsx(linhas, processos, data_ref, titulo=titulo)
