"""
Importa OPs já em andamento do arquivo opsprontas.xlsx.

Colunas da planilha:
  1=Codigo do Item  2=Nome do Item     3=Quantidade
  4=Data Inicio      5=Data Laminacao(prev)  6=Realizado (Laminacao)
  7=Data Dobra(prev) 8=Realizado (Dobra)
  9=Data Banho(prev) 10=Realizado (Banho)
  11=Finalizacao

Lógica de etapa atual (baseada no que já foi realizado):
  - Realizado Laminação (col F/6) preenchido  -> Laminação concluída,
    aguardando Dobra (se o item tiver dobra) ou Banho.
  - Realizado Dobra (col H/8) preenchido      -> Dobra concluída,
    aguardando Banho (se o item tiver banho) ou Finalização.
  - Realizado Banho (col J/10) preenchido     -> Banho concluído,
    aguardando apenas Finalização.

tem_dobra / tem_banho são derivados do cadastro do item (itens.tem_dobra e
itens.acabamento, mesma regra usada pelo app em main.py: SEM_BANHO = Natural/Inox).
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import openpyxl
from datetime import datetime, date
from pcp.db import connect

CAMINHO = r"C:\Users\caleb\Downloads\opsprontas.xlsx"
HOJE = date.today()
SEM_BANHO = {"Natural", "Inox"}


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
        tem_dobra_cad = bool(tem_dobra_cad)

        qtd       = ws.cell(r, 3).value or 0
        dt_inicio = _d(ws.cell(r, 4).value) or HOJE

        lam_prev   = _d(ws.cell(r, 5).value)
        lam_real   = _d(ws.cell(r, 6).value)
        dobra_prev = _d(ws.cell(r, 7).value)
        dobra_real = _d(ws.cell(r, 8).value)
        banho_prev = _d(ws.cell(r, 9).value)
        banho_real = _d(ws.cell(r, 10).value)
        finalizacao = _d(ws.cell(r, 11).value)

        tem_dobra = tem_dobra_cad and dobra_prev is not None
        tem_banho = (acabamento not in SEM_BANHO) and banho_prev is not None

        # ── Cria OP ──────────────────────────────────────────────────────
        cur = con.execute(
            "INSERT INTO ordens_producao (item_codigo, quantidade, acabamento, data_criacao, origem) "
            "VALUES (?,?,?,?,?)",
            (item_cod, qtd, acabamento, dt_inicio.isoformat(), "importado"),
        )
        op_id = cur.lastrowid
        criadas += 1

        # ── Datas por etapa (schedule sugerido) ─────────────────────────
        etapas_datas = []
        fim_lam = lam_prev or dt_inicio
        etapas_datas.append(("Laminação", dt_inicio, fim_lam))

        ponto = fim_lam
        if tem_dobra:
            fim_dobra = dobra_prev or fim_lam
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

        # ── Eventos: avança o "ponteiro" de etapa conforme o que já foi
        #    realizado. O ÚLTIMO evento inserido é o que define o status
        #    atual da OP no app (main.py:_status_rapido). ─────────────────
        eventos = []

        if lam_real:
            eventos.append(("Laminação", "concluido", lam_real))
        elif dt_inicio < HOJE:
            eventos.append(("Laminação", "iniciado", dt_inicio))

        if tem_dobra and lam_real:
            if dobra_real:
                eventos.append(("Dobra", "concluido", dobra_real))
            else:
                eventos.append(("Dobra", "envio", lam_real))

        dobra_pronta = (not tem_dobra and lam_real) or (tem_dobra and dobra_real)
        if tem_banho and dobra_pronta:
            ref_envio = dobra_real or lam_real
            if banho_real:
                eventos.append((acabamento, "concluido", banho_real))
            else:
                eventos.append((acabamento, "envio", ref_envio))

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
