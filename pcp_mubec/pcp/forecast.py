"""
FASE 2 — Reposição de Estoque

Previsão = (mês_recente + mês_recente + média_12m + média_12m) / 4
= exatamente como o Excel: dois termos recentes + dois termos de média.
(É o blend (C+C+E+E)/4 = (C+E)/2 do Excel, dois termos caem no mesmo mês.)

Gera OPs de reposição para itens com politica='estoque' quando
  (previsao * dias_cobertura/30) > estoque_atual.
"""
from __future__ import annotations
from typing import List
from datetime import date


def _media_12m(vendas: list[float]) -> float:
    """Média dos últimos 12 meses (ignora zeros se lista menor)."""
    vals = [v for v in vendas if v and v > 0]
    if not vals:
        return 0.0
    return sum(vals) / len(vals)


def _mes_recente(vendas: list[float]) -> float:
    """Último mês com valor > 0, ou 0."""
    for v in reversed(vendas):
        if v and v > 0:
            return v
    return 0.0


def prever_reposicao(con, dias_cobertura: int = 30) -> List[dict]:
    """
    Para cada item com politica='estoque':
      - Calcula blend de previsão mensal
      - Se demanda_cobertura > estoque_atual → gera OP de reposição

    Retorna lista de dicts com o resultado por item.
    """
    itens_estoque = con.execute(
        "SELECT codigo, descricao, acabamento FROM itens WHERE politica='estoque'"
    ).fetchall()

    estoque_map: dict[int, float] = {}
    for cod, qtd in con.execute("SELECT item_codigo, SUM(quantidade) FROM estoque GROUP BY item_codigo"):
        estoque_map[cod] = qtd or 0

    hoje = date.today().isoformat()
    resultado = []

    for cod, desc, acabamento in itens_estoque:
        # Histórico dos últimos 12 meses ordenado
        hist = con.execute(
            """SELECT quantidade FROM historico_vendas
               WHERE item_codigo = ?
               ORDER BY ano_mes DESC LIMIT 12""",
            (cod,),
        ).fetchall()
        vendas = [row[0] for row in hist]

        # Blend exatamente como Excel: (C + C + E + E) / 4 = (C + E) / 2
        recente = _mes_recente(vendas)
        media = _media_12m(vendas)
        previsao = (recente + recente + media + media) / 4  # = (recente + media) / 2

        estoque_atual = estoque_map.get(cod, 0)
        demanda_cobertura = previsao * dias_cobertura / 30
        repor = max(0, demanda_cobertura - estoque_atual)

        op_id = None
        criado = False
        if repor > 0:
            cur = con.execute(
                """INSERT INTO ordens_producao
                   (item_codigo, quantidade, acabamento, data_criacao, origem)
                   VALUES (?,?,?,?,?)""",
                (cod, round(repor, 2), acabamento, hoje, "reposicao"),
            )
            op_id = cur.lastrowid
            criado = True

        resultado.append({
            "item_codigo": cod,
            "descricao": desc or "",
            "previsao_mensal": round(previsao, 2),
            "cobertura_dias": dias_cobertura,
            "estoque_atual": round(estoque_atual, 2),
            "demanda_cobertura": round(demanda_cobertura, 2),
            "demanda_reposicao": round(repor, 2),
            "criado": criado,
            "op_id": op_id,
        })

    con.commit()
    resultado.sort(key=lambda x: -x["demanda_reposicao"])
    return resultado
