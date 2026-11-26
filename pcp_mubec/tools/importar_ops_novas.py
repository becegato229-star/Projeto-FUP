"""
Importa OPs ainda NÃO iniciadas a partir de ops.xlsx.

Mesmo layout de colunas dos outros arquivos de OP:
  1=Codigo do Item  2=Nome do Item     3=Quantidade
  4=Data Inicio      5=Data Laminacao(prev)  6=Realizado (Laminacao)
  7=Data Dobra(prev) 8=Realizado (Dobra)
  9=Data Banho(prev) 10=Realizado (Banho)
  11=Finalizacao

Diferença em relação a importar_opsprontas.py: aqui NENHUMA OP foi aberta
ainda, então nenhum evento é criado (mesmo que alguma coluna "Realizado"
venha preenchida por engano na planilha — ela é ignorada). Isso faz com
que cada OP apareça em "OPs de Hoje" exatamente quando sua data de início
chegar (regra já implementada em /api/ops/hoje: sem nenhum evento +
data_inicio da primeira etapa <= data de referência).

NÃO limpa OPs existentes — apenas adiciona as novas.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import openpyxl
from datetime import datetime, date
from pcp.db import connect

CAMINHO = r"C:\Users\caleb\Downloads\ops.xlsx"
HOJE = date.today()


def _d(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return None


def importar(con):
    wb = openpyxl.load_workbook(CAMINHO, data_only=True)
    ws = wb.active

    criadas = 0
    pulados = []

    for r in range(2, ws.max_row + 1):
        item_cod = ws.cell(r, 1).value
        if item_cod is None:
            continue
        item_cod = int(item_cod)

        item = con.execute(
            "SELECT acabamento, tem_dobra FROM itens WHERE codigo=?", (item_cod,)
        ).fetchone()
        if not item:
            pulados.append(item_cod)
            continue
        acabamento, tem_dobra_cad = item

        qtd       = ws.cell(r, 3).value or 0
        dt_inicio = _d(ws.cell(r, 4).value) or HOJE

        lam_prev   = _d(ws.cell(r, 5).value)
        dobra_prev = _d(ws.cell(r, 7).value)
        banho_prev = _d(ws.cell(r, 9).value)
        finalizacao = _d(ws.cell(r, 11).value)

        tem_dobra = dobra_prev is not None
        if tem_dobra and not tem_dobra_cad:
            con.execute("UPDATE itens SET tem_dobra=1 WHERE codigo=?", (item_cod,))

        tem_banho = banho_prev is not None and bool(acabamento)

        # ── Cria OP (sem nenhum evento — ainda não iniciada) ────────────
        cur = con.execute(
            "INSERT INTO ordens_producao (item_codigo, quantidade, acabamento, data_criacao, origem) "
            "VALUES (?,?,?,?,?)",
            (item_cod, qtd, acabamento, dt_inicio.isoformat(), "importado"),
        )
        op_id = cur.lastrowid
        criadas += 1

        # ── Datas planejadas por etapa (usadas por Fila / OPs de Hoje) ──
        etapas_datas = []
        ponto = dt_inicio
        fim_lam = lam_prev or ponto
        etapas_datas.append(("Laminação", ponto, fim_lam))
        ponto = fim_lam

        if tem_dobra:
            fim_dobra = dobra_prev or ponto
            etapas_datas.append(("Dobra", ponto, fim_dobra))
            ponto = fim_dobra

        if tem_banho:
            fim_banho = banho_prev or ponto
            etapas_datas.append((acabamento, ponto, fim_banho))
            ponto = fim_banho

        fim_final = finalizacao or ponto
        etapas_datas.append(("Finalização", ponto, fim_final))

        con.executemany(
            "INSERT INTO op_datas_etapa (op_id, etapa, data_inicio, data_fim) VALUES (?,?,?,?)",
            [(op_id, et, ini.isoformat(), fim.isoformat()) for et, ini, fim in etapas_datas],
        )

    con.commit()
    return {
        "ops_criadas": criadas,
        "itens_nao_cadastrados": sorted(set(pulados)),
        "total_pulados": len(set(pulados)),
    }


if __name__ == "__main__":
    con = connect()
    print("Importando OPs novas (não iniciadas)...")
    resultado = importar(con)
    con.close()
    print(resultado)
