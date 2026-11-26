"""Semeia os dados-mestre.

seed_from_produtos  — lê o Gd_Produtos.xlsx exportado do ERP.
seed_all            — lê abas internas do PCP_2_0.xlsx (legado).
"""
import openpyxl


def _politica(valor):
    v = (str(valor or "")).strip().lower()
    if v.startswith("estoque"):
        return "estoque"
    if "demanda" in v:
        return "sob_demanda"
    return None


def seed_itens(con, wb):
    ws = wb["Cadastro itens"]
    rows_itens, rows_prazos = [], []
    for r in range(2, ws.max_row + 1):
        cod = ws.cell(r, 1).value
        if cod is None:
            continue
        cod = int(cod)
        prazo_dobra = ws.cell(r, 11).value  # K = Dobra
        tem_dobra = 1 if isinstance(prazo_dobra, (int, float)) and prazo_dobra > 0 else 0

        rows_itens.append((
            cod,
            ws.cell(r, 2).value,              # B descrição
            ws.cell(r, 5).value,              # E tipo
            _politica(ws.cell(r, 6).value),   # F política
            ws.cell(r, 4).value,              # D acabamento
            ws.cell(r, 16).value,             # P peso/m
            tem_dobra,
        ))
        # Prazos por etapa: J=Laminação, K=Dobra, L=Zincagem
        for col, etapa in [(10, "Laminação"), (11, "Dobra"), (12, "Zincagem")]:
            dias = ws.cell(r, col).value
            if isinstance(dias, (int, float)) and dias > 0:
                rows_prazos.append((cod, etapa, float(dias)))

    con.executemany(
        "INSERT OR REPLACE INTO itens "
        "(codigo, descricao, tipo, politica, acabamento, peso_m, tem_dobra) "
        "VALUES (?,?,?,?,?,?,?)",
        rows_itens,
    )
    if rows_prazos:
        con.executemany(
            "INSERT OR REPLACE INTO prazos_etapa (item_codigo, etapa, dias) VALUES (?,?,?)",
            rows_prazos,
        )
    con.commit()
    return len(rows_itens)


def seed_bom(con, wb):
    ws = wb["Kits - Transforma"]
    rows = []
    for r in range(2, ws.max_row + 1):
        kit = ws.cell(r, 1).value
        comp = ws.cell(r, 2).value
        qtd = ws.cell(r, 3).value
        if kit is None or comp is None:
            continue
        rows.append((int(kit), int(comp), qtd))
    con.executemany(
        "INSERT OR REPLACE INTO bom (kit_codigo, componente_codigo, quantidade) "
        "VALUES (?,?,?)",
        rows,
    )
    con.commit()
    return len(rows)


def seed_historico(con, wb):
    ws = wb["Vendas Últ 12 meses"]
    # A linha 1 traz as datas dos meses nas colunas C..N (índices 3..14).
    month_cols = {}
    for c in range(3, 15):
        h = ws.cell(1, c).value
        if hasattr(h, "year"):
            month_cols[c] = f"{h.year:04d}-{h.month:02d}"
    rows = []
    for r in range(2, ws.max_row + 1):
        cod = ws.cell(r, 1).value
        if cod is None:
            continue
        for c, ym in month_cols.items():
            q = ws.cell(r, c).value
            if isinstance(q, (int, float)) and q:
                rows.append((int(cod), ym, q))
    con.executemany(
        "INSERT OR REPLACE INTO historico_vendas (item_codigo, ano_mes, quantidade) "
        "VALUES (?,?,?)",
        rows,
    )
    con.commit()
    return len(rows)


def seed_roteiros(con):
    base = ["Laminação", "Dobra", "{banho}", "Finalização"]
    externo = {"Laminação": 0, "Dobra": 1, "Finalização": 0}
    banhos = {
        "Zincagem": "Zincagem",
        "Bicro": "Bicro",
        "Galvanização Fogo": "Galvanização Fogo",
    }
    rows_rot, rows_praz = [], []
    # Prazos padrão por acabamento/etapa (fallback quando item não tem prazo específico)
    PRAZOS_PADRAO = {
        "Laminação": 1,
        "Dobra": 2,
        "Zincagem": 5,
        "Bicro": 5,
        "Galvanização Fogo": 7,
        "Finalização": 1,
    }
    for acab, banho in banhos.items():
        etapas_resolvidas = [e.replace("{banho}", banho) for e in base]
        for i, etapa in enumerate(etapas_resolvidas, start=1):
            ext = 1 if etapa == banho else externo.get(etapa, 0)
            rows_rot.append((acab, i, etapa, ext))
            dias = PRAZOS_PADRAO.get(etapa, 1)
            rows_praz.append((acab, etapa, dias))
    con.executemany(
        "INSERT OR REPLACE INTO roteiros (acabamento, ordem, etapa, externo) "
        "VALUES (?,?,?,?)",
        rows_rot,
    )
    con.executemany(
        "INSERT OR REPLACE INTO prazos_padrao (acabamento, etapa, dias) VALUES (?,?,?)",
        rows_praz,
    )
    con.commit()
    return len(rows_rot)


def report_bom_orphans(con):
    """Itens referenciados pelo BOM que não existem em `itens`.
    Vão para a fila de cadastro com origem 'bom'."""
    known = {row[0] for row in con.execute("SELECT codigo FROM itens")}
    refs = set()
    for kit, comp in con.execute("SELECT kit_codigo, componente_codigo FROM bom"):
        refs.add(kit)
        refs.add(comp)
    orphans = sorted(c for c in refs if c not in known)
    con.executemany(
        "INSERT OR IGNORE INTO cadastro_pendente (codigo, descricao, origem) "
        "VALUES (?,?,?)",
        [(c, None, "bom") for c in orphans],
    )
    con.commit()
    return len(orphans)


def seed_from_produtos(con, path: str) -> dict:
    """
    Semeia itens e prazos_etapa a partir do Gd_Produtos.xlsx.

    Colunas esperadas (linha 1 = cabeçalho, dados a partir da linha 2):
      A=codigo  B=descricao  C=descricao_nat  D=acabamento
      E=tipo    F=politica   G=bitola         H=comprimento
      I=especial/normal      J=lam_dias       K=dobra_dias  L=banho_dias

    Após re-seed:
      - Remove de cadastro_pendente itens que agora estão em itens.
      - Adiciona a cadastro_pendente itens da carteira que continuem ausentes.
    """
    BANHO_ETAPA = {"Zincagem", "Bicro", "Galvanização Fogo"}

    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.worksheets[0]

    con.execute("PRAGMA foreign_keys = OFF")
    con.execute("DELETE FROM prazos_etapa")
    con.execute("DELETE FROM itens")

    rows_itens, rows_prazos = [], []

    for r in range(2, ws.max_row + 1):
        cod = ws.cell(r, 1).value
        if cod is None:
            continue
        cod = int(cod)

        descricao  = ws.cell(r, 2).value
        acabamento = ws.cell(r, 4).value
        tipo       = ws.cell(r, 5).value
        politica   = _politica(ws.cell(r, 6).value)

        lam_dias   = ws.cell(r, 10).value
        dobra_dias = ws.cell(r, 11).value
        banho_dias = ws.cell(r, 12).value

        tem_dobra = 1 if isinstance(dobra_dias, (int, float)) and dobra_dias > 0 else 0

        rows_itens.append((cod, descricao, tipo, politica, acabamento, None, tem_dobra))

        if tipo and "rodu" in str(tipo).lower():
            if isinstance(lam_dias, (int, float)) and lam_dias > 0:
                rows_prazos.append((cod, "Laminação", float(lam_dias)))
            if isinstance(dobra_dias, (int, float)) and dobra_dias > 0:
                rows_prazos.append((cod, "Dobra", float(dobra_dias)))
            if isinstance(banho_dias, (int, float)) and banho_dias > 0 and acabamento in BANHO_ETAPA:
                rows_prazos.append((cod, acabamento, float(banho_dias)))

    con.executemany(
        "INSERT OR REPLACE INTO itens "
        "(codigo, descricao, tipo, politica, acabamento, peso_m, tem_dobra) "
        "VALUES (?,?,?,?,?,?,?)",
        rows_itens,
    )
    if rows_prazos:
        con.executemany(
            "INSERT OR REPLACE INTO prazos_etapa (item_codigo, etapa, dias) VALUES (?,?,?)",
            rows_prazos,
        )

    # Recalcula cadastro_pendente do zero: apenas itens da carteira ausentes do catálogo
    con.execute("DELETE FROM cadastro_pendente")
    con.execute(
        """
        INSERT OR IGNORE INTO cadastro_pendente (codigo, descricao, origem)
        SELECT DISTINCT c.item_codigo, NULL, 'carteira'
        FROM carteira c
        WHERE c.item_codigo NOT IN (SELECT codigo FROM itens)
        """
    )

    con.execute("PRAGMA foreign_keys = ON")
    con.commit()
    wb.close()

    pendentes = con.execute("SELECT count(*) FROM cadastro_pendente").fetchone()[0]
    return {
        "itens": len(rows_itens),
        "prazos": len(rows_prazos),
        "cadastro_pendente": pendentes,
    }


def seed_all(con, workbook_path, wb=None):
    own = wb is None
    if own:
        wb = openpyxl.load_workbook(workbook_path, data_only=True)
    # Migração de dados sujos: carrega tudo, valida depois.
    con.execute("PRAGMA foreign_keys = OFF")
    n = {
        "itens": seed_itens(con, wb),
        "bom": seed_bom(con, wb),
        "historico_vendas": seed_historico(con, wb),
        "roteiros": seed_roteiros(con),
    }
    n["bom_orfaos"] = report_bom_orphans(con)
    con.execute("PRAGMA foreign_keys = ON")
    if own:
        wb.close()
    return n
