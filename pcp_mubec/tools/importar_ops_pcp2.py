"""
Importa OPs da planilha PCP 2.0.xlsx (aba "OPs") para o banco novo.
Critério: Data Início >= data de corte (08/06/2026 por padrão).
Preserva o estado real de cada etapa (concluída / enviada / retornada / pendente).
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import openpyxl
from datetime import datetime, date
from pcp.db import connect

CAMINHO_PLANILHA = r"C:\Users\compu\Downloads\PCP 2.0.xlsx"
DATA_CORTE = datetime(2026, 6, 8)

# Colunas (1-indexed) da aba "OPs"
COL_CODIGO          = 1
COL_ACABAMENTO      = 4
COL_QUANTIDADE      = 5
COL_DATA_INICIO     = 6
COL_LAM_DIAS        = 8
COL_DATA_LAM_PREV   = 9
COL_LAM_REALIZADO   = 10
COL_ENVIO_DOBRA     = 14
COL_DOBRA_DIAS      = 17
COL_DATA_DOBRA_PREV = 18
COL_DOBRA_REALIZADO = 19
COL_ENVIO_BANHO     = 23
COL_BANHO_DIAS      = 26
COL_DATA_BANHO_PREV = 27
COL_BANHO_REALIZADO = 28
COL_DATA_FINAL      = 32
COL_FINALIZADO      = 33


def _d(v):
    """Normaliza valor de célula para date (ou None)."""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return None


def limpar_ops_teste(con):
    con.execute("DELETE FROM eventos_etapa")
    con.execute("DELETE FROM op_datas_etapa")
    con.execute("DELETE FROM ordens_producao")
    con.commit()


def importar(con):
    wb = openpyxl.load_workbook(CAMINHO_PLANILHA, data_only=True)
    ws = wb["OPs"]

    criadas = 0
    eventos_criados = 0
    pulados_sem_item = []

    for r in range(2, ws.max_row + 1):
        cod = ws.cell(r, COL_CODIGO).value
        if cod is None:
            continue
        cod = int(cod)

        dt_inicio = _d(ws.cell(r, COL_DATA_INICIO).value)
        if not dt_inicio or dt_inicio < DATA_CORTE.date():
            continue

        # Verifica se o item existe no cadastro
        existe = con.execute("SELECT 1 FROM itens WHERE codigo=?", (cod,)).fetchone()
        if not existe:
            pulados_sem_item.append(cod)
            continue

        qtd = ws.cell(r, COL_QUANTIDADE).value or 0
        acabamento = ws.cell(r, COL_ACABAMENTO).value

        lam_dias   = ws.cell(r, COL_LAM_DIAS).value or 0
        dobra_dias = ws.cell(r, COL_DOBRA_DIAS).value or 0
        banho_dias = ws.cell(r, COL_BANHO_DIAS).value or 0

        data_lam_prev   = _d(ws.cell(r, COL_DATA_LAM_PREV).value)
        lam_realizado   = _d(ws.cell(r, COL_LAM_REALIZADO).value)
        envio_dobra     = _d(ws.cell(r, COL_ENVIO_DOBRA).value)
        data_dobra_prev = _d(ws.cell(r, COL_DATA_DOBRA_PREV).value)
        dobra_realizado = _d(ws.cell(r, COL_DOBRA_REALIZADO).value)
        envio_banho     = _d(ws.cell(r, COL_ENVIO_BANHO).value)
        data_banho_prev = _d(ws.cell(r, COL_DATA_BANHO_PREV).value)
        banho_realizado = _d(ws.cell(r, COL_BANHO_REALIZADO).value)
        data_final      = _d(ws.cell(r, COL_DATA_FINAL).value)
        finalizado_flag = str(ws.cell(r, COL_FINALIZADO).value or "").strip().lower() == "x"

        # ── Cria a OP ────────────────────────────────────────────────────────
        cur = con.execute(
            "INSERT INTO ordens_producao (item_codigo, quantidade, acabamento, data_criacao, origem) "
            "VALUES (?,?,?,?,?)",
            (cod, qtd, acabamento, dt_inicio.isoformat(), "importado_pcp2"),
        )
        op_id = cur.lastrowid
        criadas += 1

        # ── Monta etapas relevantes com datas previstas (schedule) ─────────────
        etapas_datas = []  # (etapa, data_inicio, data_fim)
        cursor_data = dt_inicio

        # Laminação: sempre presente
        fim_lam = data_lam_prev or cursor_data
        etapas_datas.append(("Laminação", cursor_data, fim_lam))
        cursor_data = fim_lam

        # Dobra: só se dobra_dias > 0
        tem_dobra = isinstance(dobra_dias, (int, float)) and dobra_dias > 0
        if tem_dobra:
            ini_dobra = envio_dobra or cursor_data
            fim_dobra = data_dobra_prev or ini_dobra
            etapas_datas.append(("Dobra", ini_dobra, fim_dobra))
            cursor_data = fim_dobra

        # Banho: só se banho_dias > 0 (nome da etapa = acabamento)
        tem_banho = isinstance(banho_dias, (int, float)) and banho_dias > 0
        if tem_banho:
            ini_banho = envio_banho or cursor_data
            fim_banho = data_banho_prev or ini_banho
            etapas_datas.append((acabamento, ini_banho, fim_banho))
            cursor_data = fim_banho

        # Finalização: sempre presente
        fim_final = data_final or cursor_data
        etapas_datas.append(("Finalização", cursor_data, fim_final))

        con.executemany(
            "INSERT INTO op_datas_etapa (op_id, etapa, data_inicio, data_fim) VALUES (?,?,?,?)",
            [(op_id, et, ini.isoformat(), fim.isoformat()) for et, ini, fim in etapas_datas],
        )

        # ── Registra eventos conforme estado real ───────────────────────────────
        eventos = []

        # Laminação concluída?
        if lam_realizado:
            eventos.append(("Laminação", "concluido", lam_realizado))
        elif finalizado_flag:
            # OP totalmente finalizada mas sem data de realizado registrada — assume concluída
            eventos.append(("Laminação", "concluido", data_lam_prev or dt_inicio))

        # Dobra: envio / retorno
        if tem_dobra:
            if envio_dobra:
                eventos.append(("Dobra", "envio", envio_dobra))
            if dobra_realizado:
                eventos.append(("Dobra", "retorno", dobra_realizado))
            elif finalizado_flag and envio_dobra:
                eventos.append(("Dobra", "retorno", data_dobra_prev or envio_dobra))

        # Banho: envio / retorno
        if tem_banho:
            if envio_banho:
                eventos.append((acabamento, "envio", envio_banho))
            if banho_realizado:
                eventos.append((acabamento, "retorno", banho_realizado))
            elif finalizado_flag and envio_banho:
                eventos.append((acabamento, "retorno", data_banho_prev or envio_banho))

        # Finalização concluída?
        if finalizado_flag:
            eventos.append(("Finalização", "concluido", data_final or cursor_data))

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
        "itens_nao_cadastrados": sorted(set(pulados_sem_item)),
    }


if __name__ == "__main__":
    con = connect()
    print("Limpando OPs de teste...")
    limpar_ops_teste(con)
    print("Importando OPs da planilha (Data Início >= 08/06/2026)...")
    resultado = importar(con)
    con.close()
    print(resultado)
