"""
FASE 3 — Ordens de Produção e Rastreio de Chão de Fábrica

Status de OP é SEMPRE derivado dos eventos — nunca coluna de status.
Roteiro: Laminação → Dobra → {banho} → Finalização
"""
from __future__ import annotations
from typing import List
from datetime import date


# ─────────────────────────────────────────────────────────────────────────────
# Roteiro
# ─────────────────────────────────────────────────────────────────────────────

def roteiro_por_acabamento(con, acabamento: str) -> List[dict]:
    """Retorna todas as etapas do roteiro do acabamento (sem filtro por item)."""
    rows = con.execute(
        "SELECT etapa, externo FROM roteiros WHERE acabamento=? ORDER BY ordem",
        (acabamento,),
    ).fetchall()
    if rows:
        return [{"etapa": r[0], "externo": bool(r[1])} for r in rows]
    banho = acabamento if acabamento else "Acabamento"
    return [
        {"etapa": "Laminação",   "externo": False},
        {"etapa": "Dobra",       "externo": True},
        {"etapa": banho,         "externo": True},
        {"etapa": "Finalização", "externo": False},
    ]


def roteiro_por_item(con, item_codigo: int, acabamento: str) -> List[dict]:
    """
    Roteiro real do item: igual ao do acabamento, mas pula 'Dobra'
    se o item não tem tem_dobra=1.
    É esta função que deve ser usada para OPs e PDFs.
    """
    etapas = roteiro_por_acabamento(con, acabamento)
    row = con.execute(
        "SELECT tem_dobra FROM itens WHERE codigo=?", (item_codigo,)
    ).fetchone()
    tem_dobra = bool(row[0]) if row else False
    if not tem_dobra:
        etapas = [e for e in etapas if e["etapa"] != "Dobra"]
    return etapas


# ─────────────────────────────────────────────────────────────────────────────
# Geração de OPs
# ─────────────────────────────────────────────────────────────────────────────

def gerar_ops(con, necessidade_liquida: List[dict]) -> List[int]:
    """
    Para cada item com falta > 0, insere em ordens_producao e calcula
    datas sugeridas por etapa via scheduling.calcular_datas_op.
    Retorna lista de op_id criados.
    """
    from pcp.scheduling import calcular_datas_op, salvar_datas_op
    hoje = date.today()
    criados = []

    for item in necessidade_liquida:
        if item.get("falta", 0) <= 0:
            continue
        cod = item["item_codigo"]

        row = con.execute(
            "SELECT acabamento FROM itens WHERE codigo = ?", (cod,)
        ).fetchone()
        acabamento = row[0] if row else None

        # Data de entrega mais cedo entre os pedidos que geraram essa demanda
        from pcp.calc import SITUACOES_DEMANDA
        ph = ",".join("?" * len(SITUACOES_DEMANDA))
        data_entrega_row = con.execute(
            f"SELECT MIN(data_entrega) FROM carteira WHERE item_codigo=? "
            f"AND UPPER(TRIM(situacao)) IN ({ph})",
            (cod, *SITUACOES_DEMANDA),
        ).fetchone()
        if data_entrega_row and data_entrega_row[0]:
            s = str(data_entrega_row[0]).split(" ")[0]
            from datetime import datetime
            data_entrega = datetime.strptime(s, "%Y-%m-%d").date()
        else:
            data_entrega = hoje

        cur = con.execute(
            """INSERT INTO ordens_producao
               (item_codigo, quantidade, acabamento, data_criacao, origem)
               VALUES (?,?,?,?,?)""",
            (cod, item["falta"], acabamento, hoje.isoformat(), "demanda"),
        )
        op_id = cur.lastrowid
        criados.append(op_id)

        # Calcula e salva datas sugeridas por etapa
        if acabamento:
            datas = calcular_datas_op(con, op_id, cod, acabamento, data_entrega)
            if datas:
                salvar_datas_op(con, op_id, datas)

    con.commit()
    return criados


# ─────────────────────────────────────────────────────────────────────────────
# Status de OP (derivado dos eventos)
# ─────────────────────────────────────────────────────────────────────────────

def status_op(con, op_id: int) -> dict:
    """
    Deriva o status da OP a partir dos eventos_etapa.
    Retorna dict com status_por_etapa e status_geral.
    """
    op = con.execute(
        """SELECT op.op_id, op.item_codigo, i.descricao,
                  op.quantidade, op.acabamento, op.data_criacao, op.origem
           FROM ordens_producao op
           LEFT JOIN itens i ON op.item_codigo = i.codigo
           WHERE op.op_id = ?""",
        (op_id,),
    ).fetchone()

    if not op:
        return {"erro": f"OP {op_id} não encontrada"}

    roteiro = roteiro_por_item(con, op[1], op[4])  # op[1]=item_codigo, op[4]=acabamento

    # Último evento por etapa (só os da OP inteira — destino_item_codigo IS NULL)
    eventos_raw = con.execute(
        """SELECT evento_id, etapa, sentido, data, origem
           FROM eventos_etapa
           WHERE op_id = ? AND destino_item_codigo IS NULL
           ORDER BY rowid""",
        (op_id,),
    ).fetchall()

    # Consolida: para cada etapa, guarda o estado mais recente
    por_etapa: dict[str, dict] = {}
    for evento_id, etapa, sentido, data, origem in eventos_raw:
        por_etapa[etapa] = {"sentido": sentido, "data": data, "origem": origem, "evento_id": evento_id}

    # Constrói visão do roteiro com status de cada etapa
    status_por_etapa = {}
    etapa_em_andamento = None  # tem iniciado/envio/retorno
    for step in roteiro:
        nome = step["etapa"]
        ev = por_etapa.get(nome, {})
        status_por_etapa[nome] = ev
        if ev and ev.get("sentido") not in ("concluido",):
            etapa_em_andamento = nome

    # Status geral
    todas_concluidas = all(
        status_por_etapa.get(s["etapa"], {}).get("sentido") == "concluido"
        for s in roteiro
    )
    tem_algum_evento = bool(eventos_raw)
    if todas_concluidas:
        status_geral = "Concluída"
    elif etapa_em_andamento:
        status_geral = f"Em {etapa_em_andamento}"
    elif tem_algum_evento:
        # Tem eventos mas todos concluidos (exceto etapas finais pendentes)
        proxima = next(
            (s["etapa"] for s in roteiro if not status_por_etapa.get(s["etapa"], {}).get("sentido")),
            None,
        )
        status_geral = f"Aguardando {proxima}" if proxima else "Em produção"
    else:
        status_geral = "Não iniciada"

    return {
        "op_id": op[0],
        "item_codigo": op[1],
        "descricao": op[2],
        "quantidade": op[3],
        "acabamento": op[4],
        "data_criacao": op[5],
        "origem": op[6],
        "roteiro": [{"etapa": s["etapa"], "externo": s["externo"]} for s in roteiro],
        "status_por_etapa": status_por_etapa,
        "status_geral": status_geral,
        "eventos": [
            {"evento_id": eid, "etapa": et, "sentido": s, "data": d, "origem": o}
            for eid, et, s, d, o in eventos_raw
        ],
    }


# ─────────────────────────────────────────────────────────────────────────────
# Adicionar evento
# ─────────────────────────────────────────────────────────────────────────────

SENTIDOS_VALIDOS = {"iniciado", "envio", "retorno", "concluido"}
ORIGENS_VALIDAS  = {"manual", "foto", "foto_incerto"}


def adicionar_evento(
    con,
    op_id: int,
    etapa: str,
    sentido: str,
    data: str,
    origem: str = "manual",
    foto_ref: str = None,
    destino_item_codigo: int = None,
) -> int:
    """
    Insere evento em eventos_etapa.
    Valida que a etapa pertence ao roteiro da OP — ou, se `destino_item_codigo`
    for informado (OP combinada, ver op_destinos), ao roteiro DESSE destino.
    Retorna evento_id.
    """
    if sentido not in SENTIDOS_VALIDOS:
        raise ValueError(f"sentido inválido: {sentido}. Use: {SENTIDOS_VALIDOS}")
    if origem not in ORIGENS_VALIDAS:
        raise ValueError(f"origem inválida: {origem}. Use: {ORIGENS_VALIDAS}")

    op = con.execute(
        "SELECT item_codigo, acabamento FROM ordens_producao WHERE op_id = ?", (op_id,)
    ).fetchone()
    if not op:
        raise ValueError(f"OP {op_id} não encontrada")

    if destino_item_codigo:
        destino = con.execute(
            "SELECT 1 FROM op_destinos WHERE op_id=? AND item_codigo=?",
            (op_id, destino_item_codigo),
        ).fetchone()
        if not destino:
            raise ValueError(f"Item {destino_item_codigo} não é destino da OP {op_id}")
        acab_destino = con.execute(
            "SELECT acabamento FROM itens WHERE codigo=?", (destino_item_codigo,)
        ).fetchone()
        roteiro = roteiro_por_item(con, destino_item_codigo, acab_destino[0] if acab_destino else "")
    else:
        roteiro = roteiro_por_item(con, op[0], op[1])

    etapas_roteiro = [s["etapa"] for s in roteiro]
    if etapa not in etapas_roteiro:
        raise ValueError(
            f"Etapa '{etapa}' não pertence ao roteiro: {etapas_roteiro}"
        )

    cur = con.execute(
        """INSERT INTO eventos_etapa
           (op_id, etapa, sentido, data, origem, foto_ref, destino_item_codigo)
           VALUES (?,?,?,?,?,?,?)""",
        (op_id, etapa, sentido, data, origem, foto_ref, destino_item_codigo),
    )
    con.commit()
    return cur.lastrowid
