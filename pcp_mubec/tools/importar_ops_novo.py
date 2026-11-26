"""
Importa OPs do arquivo importarops.xlsx.
Colunas:
  1=OP(ref) 2=ITEM 3=DESCRICAO 4=QTD 5=Acabamento 6=DATA INICIO
  7=Data Laminação(prev) 8=Realizado Laminação
  9=Data Dobra(prev)     10=Realizado Dobra
  11=Data Banho(prev)    12=Realizado Banho
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import openpyxl
from datetime import datetime, date
from pcp.db import connect

CAMINHO = r"C:\Users\compu\Desktop\importarops.xlsx"
HOJE = date.today()


def _d(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return None


def limpar_ops(con):
    con.execute("DELETE FROM eventos_etapa")
    con.execute("DELETE FROM op_datas_etapa")
    con.execute("DELETE FROM ordens_producao")
    con.commit()
    print("OPs limpas.")


def importar(con):
    wb = openpyxl.load_workbook(CAMINHO, data_only=True)
    ws = wb.active

    criadas = 0
    eventos_criados = 0
    pulados = []

    for r in range(2, ws.max_row + 1):
        item_cod = ws.cell(r, 2).value
        if item_cod is None:
            continue
        item_cod = int(item_cod)

        # Verifica se item existe
        if not con.execute("SELECT 1 FROM itens WHERE codigo=?", (item_cod,)).fetchone():
            pulados.append(item_cod)
            continue

        qtd        = ws.cell(r, 4).value or 0
        acabamento = ws.cell(r, 5).value
        dt_inicio  = _d(ws.cell(r, 6).value) or HOJE

        lam_prev  = _d(ws.cell(r, 7).value)
        lam_real  = _d(ws.cell(r, 8).value)
        dobra_prev = _d(ws.cell(r, 9).value)
        dobra_real = _d(ws.cell(r, 10).value)
        banho_prev = _d(ws.cell(r, 11).value)
        banho_real = _d(ws.cell(r, 12).value)

        tem_dobra = dobra_prev is not None
        tem_banho = banho_prev is not None

        # ── Cria OP ──────────────────────────────────────────────────────────
        cur = con.execute(
            "INSERT INTO ordens_producao (item_codigo, quantidade, acabamento, data_criacao, origem) "
            "VALUES (?,?,?,?,?)",
            (item_cod, qtd, acabamento, dt_inicio.isoformat(), "importado"),
        )
        op_id = cur.lastrowid
        criadas += 1

        # ── Datas por etapa (schedule) ────────────────────────────────────────
        etapas_datas = []
        fim_lam  = lam_prev  or dt_inicio
        etapas_datas.append(("Laminação", dt_inicio, fim_lam))

        if tem_dobra:
            ini_dobra = fim_lam
            fim_dobra = dobra_prev
            etapas_datas.append(("Dobra", ini_dobra, fim_dobra))
        else:
            fim_dobra = fim_lam

        if tem_banho:
            ini_banho = dobra_real or dobra_prev or fim_lam
            fim_banho = banho_prev
            etapas_datas.append((acabamento, ini_banho, fim_banho))
        else:
            fim_banho = dobra_real or dobra_prev or fim_lam

        fim_final = banho_real or banho_prev or fim_dobra or fim_lam
        etapas_datas.append(("Finalização", fim_banho, fim_final))

        con.executemany(
            "INSERT INTO op_datas_etapa (op_id, etapa, data_inicio, data_fim) VALUES (?,?,?,?)",
            [(op_id, et, ini.isoformat(), fim.isoformat()) for et, ini, fim in etapas_datas],
        )

        # ── Eventos conforme estado real ──────────────────────────────────────
        eventos = []

        # Regras:
        # col F passou → OP iniciada (Laminação em andamento)
        # col H preenchida → Laminação concluída
        # col J preenchida → Dobra concluída (retorno)
        # col L preenchida → Banho/Zincagem concluído (retorno)

        op_iniciada = dt_inicio < HOJE
        lam_foi_feita = lam_real is not None

        if lam_foi_feita:
            eventos.append(("Laminação", "concluido", lam_real))
        elif op_iniciada:
            eventos.append(("Laminação", "iniciado", dt_inicio))

        # Dobra (externa): só registra se laminação foi concluída E há data de retorno
        if tem_dobra and lam_foi_feita:
            if dobra_real:
                eventos.append(("Dobra", "envio",   lam_real))
                eventos.append(("Dobra", "retorno", dobra_real))

        # Banho (externo): só registra se laminação foi concluída E há data de retorno
        if tem_banho and lam_foi_feita:
            if banho_real:
                ref_envio_banho = dobra_real or lam_real
                eventos.append((acabamento, "envio",   ref_envio_banho))
                eventos.append((acabamento, "retorno", banho_real))

        if eventos:
            con.executemany(
                "INSERT INTO eventos_etapa (op_id, etapa, sentido, data, origem) VALUES (?,?,?,?,?)",
                [(op_id, et, sent, d.isoformat(), "manual") for et, sent, d in eventos],
            )
            eventos_criados += len(eventos)

    con.commit()
    return {
        "ops_criadas": criadas,
        "eventos_criados": eventos_criados,
        "itens_nao_cadastrados": sorted(set(pulados)),
        "total_pulados": len(set(pulados)),
    }


if __name__ == "__main__":
    con = connect()
    limpar_ops(con)
    print("Importando OPs...")
    resultado = importar(con)
    con.close()
    print(resultado)
