"""Cálculo de datas sugeridas por etapa de uma OP.

Regras:
- Conta dias úteis (seg–sex, sem feriados por enquanto).
- Prazo da etapa = prazos_etapa do item, ou fallback prazos_padrao do acabamento.
- data_inicio_sugerida da OP = (entrega − 1 dia) recuada do leadtime_total em dias úteis
  (começa o mais tarde possível: entrega 20/12 e prazo 2 dias → começa 17/12).
- Cada etapa recebe data_inicio e data_fim no encadeamento.
"""
from datetime import date, timedelta
from typing import List, Dict, Optional


def _e_util(d: date) -> bool:
    return d.weekday() < 5  # seg=0 … sex=4


def _adicionar_dias_uteis(inicio: date, dias: float) -> date:
    """Avança `dias` dias úteis a partir de `inicio` (inclusive)."""
    dias_inteiros = max(1, round(dias))
    atual = inicio
    contados = 0
    while contados < dias_inteiros:
        atual += timedelta(days=1)
        if _e_util(atual):
            contados += 1
    return atual


def _subtrair_dias_uteis(base: date, dias: float) -> date:
    """Recua `dias` dias úteis antes de `base`."""
    dias_inteiros = max(1, round(dias))
    atual = base
    contados = 0
    while contados < dias_inteiros:
        atual -= timedelta(days=1)
        if _e_util(atual):
            contados += 1
    return atual


def _inicio_na_hora(data_entrega: date, dias: float) -> date:
    """Início o mais TARDE possível sem estourar a entrega (produção "na hora").

    A produção precisa ficar pronta até 1 dia (corrido) antes da entrega; o início é
    esse dia recuado pelos `dias` úteis de produção. Ex.: entrega 20/12, prazo de 2
    dias → pronto até 19/12 → começa 17/12."""
    return _subtrair_dias_uteis(data_entrega - timedelta(days=1), dias)


def _prazo_etapa(con, item_codigo: int, etapa: str, acabamento: str) -> float:
    """Retorna dias úteis estimados para a etapa: específico do item ou padrão.
    Retorna 0.0 se não há prazo cadastrado (etapa não conta no lead time)."""
    row = con.execute(
        "SELECT dias FROM prazos_etapa WHERE item_codigo=? AND etapa=?",
        (item_codigo, etapa),
    ).fetchone()
    if row:
        return row[0]
    row = con.execute(
        "SELECT dias FROM prazos_padrao WHERE acabamento=? AND etapa=?",
        (acabamento, etapa),
    ).fetchone()
    return row[0] if row else 0.0


def calcular_datas_op(
    con,
    op_id: int,
    item_codigo: int,
    acabamento: str,
    data_entrega: date,
) -> List[Dict]:
    from pcp.production import roteiro_por_item as _roteiro_item
    """
    Calcula data_inicio e data_fim sugeridas para cada etapa da OP.
    Encadeia para trás a partir de data_entrega − 1 dia útil de buffer
    (toda a produção deve terminar 1 dia antes da entrega).

    Retorna lista ordenada:
      [{"etapa": "Laminação", "data_inicio": date, "data_fim": date, "dias": 1}, ...]
    """
    etapas_raw = _roteiro_item(con, item_codigo, acabamento)

    if not etapas_raw:
        return []

    lista = []
    for e in etapas_raw:
        etapa = e["etapa"] if isinstance(e, dict) else e
        dias = _prazo_etapa(con, item_codigo, etapa, acabamento)
        if dias > 0:  # Ignora etapas sem prazo cadastrado
            lista.append({"etapa": etapa, "dias": dias, "externo": e.get("externo", False) if isinstance(e, dict) else False})

    total_dias = sum(e["dias"] for e in lista)

    # produção termina 1 dia antes da entrega e começa o mais tarde possível
    data_inicio_op = _inicio_na_hora(data_entrega, total_dias)

    # Encadeia para frente
    cursor = data_inicio_op
    for e in lista:
        e["data_inicio"] = cursor
        e["data_fim"] = _adicionar_dias_uteis(cursor, e["dias"])
        cursor = e["data_fim"]

    return lista


def salvar_datas_op(con, op_id: int, datas: List[Dict]):
    con.execute("DELETE FROM op_datas_etapa WHERE op_id=?", (op_id,))
    con.executemany(
        "INSERT INTO op_datas_etapa (op_id, etapa, data_inicio, data_fim) VALUES (?,?,?,?)",
        [(op_id, e["etapa"], e["data_inicio"].isoformat(), e["data_fim"].isoformat())
         for e in datas],
    )
    con.commit()


def lead_time_total(con, item_codigo: int, acabamento: str) -> float:
    """Retorna o lead time total em dias úteis para o item (roteiro real, com/sem dobra)."""
    from pcp.production import roteiro_por_item as _roteiro_item
    etapas = _roteiro_item(con, item_codigo, acabamento)
    if not etapas:
        return 0.0
    return sum(
        d for e in etapas
        if (d := _prazo_etapa(con, item_codigo, e["etapa"] if isinstance(e, dict) else e, acabamento)) > 0
    )


def data_inicio_sugerida_op(con, item_codigo: int, acabamento: str, data_entrega: date) -> Optional[date]:
    """Retorna só a data de início da OP (sem salvar). Inclui buffer de 1 dia."""
    total = lead_time_total(con, item_codigo, acabamento)
    if total == 0:
        return data_entrega
    return _inicio_na_hora(data_entrega, total)


def calcular_datas_op_por_inicio(
    con,
    op_id: int,
    item_codigo: int,
    acabamento: str,
    data_inicio: date,
) -> List[Dict]:
    """
    Agenda etapas para FRENTE a partir de data_inicio explícita (definida pelo usuário).
    Diferente de calcular_datas_op que vai para trás a partir da data de entrega.
    """
    from pcp.production import roteiro_por_item as _roteiro_item
    etapas_raw = _roteiro_item(con, item_codigo, acabamento)
    if not etapas_raw:
        return []

    lista = []
    for e in etapas_raw:
        etapa = e["etapa"] if isinstance(e, dict) else e
        dias = _prazo_etapa(con, item_codigo, etapa, acabamento)
        if dias > 0:
            lista.append({"etapa": etapa, "dias": dias, "externo": e.get("externo", False) if isinstance(e, dict) else False})

    if not lista:
        return []

    cursor = data_inicio
    for e in lista:
        e["data_inicio"] = cursor
        e["data_fim"] = _adicionar_dias_uteis(cursor, e["dias"])
        cursor = e["data_fim"]

    return lista


def data_fim_estimada(inicio: date, dias: float) -> date:
    """Retorna a data de término estimada dado um início e lead time em dias úteis."""
    return _adicionar_dias_uteis(inicio, round(dias))
