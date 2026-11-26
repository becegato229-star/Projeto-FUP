"""
FASE 5 — IA de Exceção: Alertas e Avisos

Detecta situações anômalas no chão de fábrica:
  - esquecimentos: OPs enviadas pra terceiro sem retorno por > N dias
  - fora_de_sequencia: etapas fora da ordem do roteiro
  - travadas: OPs paradas acima da média histórica da etapa
  - atrasos_de_carteira: pedidos vencidos ainda em aberto
"""
from __future__ import annotations
from datetime import date, datetime, timedelta
from typing import List


def _dias_entre(data_str: str | None, referencia: date | None = None) -> int:
    """Retorna dias entre data_str e referencia (default: hoje).
    Aceita date, datetime ou string ISO (com ou sem hora)."""
    if not data_str:
        return 0
    ref = referencia or date.today()
    try:
        s = str(data_str).strip()
        # Remove parte de hora se presente
        s = s.split(" ")[0].split("T")[0]
        d = datetime.strptime(s, "%Y-%m-%d").date()
        return (ref - d).days
    except Exception:
        return 0


# ─────────────────────────────────────────────────────────────────────────────
# 1. Esquecimentos
# ─────────────────────────────────────────────────────────────────────────────

def esquecimentos(con, dias_limite: int = 5) -> List[dict]:
    """
    OPs com envio pra etapa externa mas sem retorno correspondente
    há mais de `dias_limite` dias.
    """
    # Etapas externas de cada OP
    rows = con.execute(
        """SELECT e.op_id, e.etapa, e.data, op.item_codigo, i.descricao
           FROM eventos_etapa e
           JOIN ordens_producao op ON op.op_id = e.op_id
           LEFT JOIN itens i ON i.codigo = op.item_codigo
           WHERE e.sentido = 'envio'
           ORDER BY e.op_id, e.etapa, e.rowid"""
    ).fetchall()

    resultado = []
    for op_id, etapa, data_envio, item_cod, desc in rows:
        # Verifica se existe retorno posterior
        retorno = con.execute(
            """SELECT data FROM eventos_etapa
               WHERE op_id = ? AND etapa = ? AND sentido IN ('retorno','concluido')
               ORDER BY rowid DESC LIMIT 1""",
            (op_id, etapa),
        ).fetchone()

        if retorno:
            continue  # já voltou

        dias = _dias_entre(data_envio)
        if dias >= dias_limite:
            resultado.append({
                "tipo": "esquecimento",
                "op_id": op_id,
                "item_codigo": item_cod,
                "descricao": desc or "",
                "etapa": etapa,
                "data_envio": data_envio,
                "dias_sem_retorno": dias,
                "mensagem": (
                    f"OP {op_id} enviada para {etapa} em {data_envio} "
                    f"— sem retorno há {dias} dias."
                ),
            })

    resultado.sort(key=lambda x: -x["dias_sem_retorno"])
    return resultado


# ─────────────────────────────────────────────────────────────────────────────
# 2. Fora de sequência
# ─────────────────────────────────────────────────────────────────────────────

def fora_de_sequencia(con) -> List[dict]:
    """
    OPs onde um evento ocorreu em etapa anterior à que deveria no roteiro.
    Ex: 'Zincagem' antes de 'Dobra'.
    """
    from pcp.production import roteiro_por_acabamento

    ops = con.execute(
        "SELECT op_id, acabamento FROM ordens_producao"
    ).fetchall()

    resultado = []
    for op_id, acabamento in ops:
        roteiro = [s["etapa"] for s in roteiro_por_acabamento(con, acabamento or "")]
        if not roteiro:
            continue

        # Eventos ordenados por rowid (cronológicos)
        eventos = con.execute(
            """SELECT etapa, data FROM eventos_etapa
               WHERE op_id = ? ORDER BY rowid""",
            (op_id,),
        ).fetchall()

        ultima_ordem = -1
        for etapa, data_ev in eventos:
            if etapa not in roteiro:
                continue
            ordem = roteiro.index(etapa)
            if ordem < ultima_ordem:
                resultado.append({
                    "tipo": "fora_de_sequencia",
                    "op_id": op_id,
                    "etapa_fora": etapa,
                    "data": data_ev,
                    "roteiro_esperado": roteiro,
                    "mensagem": (
                        f"OP {op_id}: etapa '{etapa}' registrada fora de ordem "
                        f"(roteiro: {' → '.join(roteiro)})."
                    ),
                })
                break
            ultima_ordem = max(ultima_ordem, ordem)

    return resultado


# ─────────────────────────────────────────────────────────────────────────────
# 3. Travadas
# ─────────────────────────────────────────────────────────────────────────────

def travadas(con) -> List[dict]:
    """
    OPs paradas numa etapa por mais que a média histórica de tempo nessa etapa.
    Usa envio→retorno como medida de tempo na etapa.
    """
    # Calcula média histórica de dias por etapa (envio → retorno)
    pares = con.execute(
        """SELECT e.op_id, e.etapa, e.data as data_envio, r.data as data_retorno
           FROM eventos_etapa e
           JOIN eventos_etapa r
             ON r.op_id = e.op_id AND r.etapa = e.etapa
             AND r.sentido IN ('retorno','concluido')
             AND r.rowid > e.rowid
           WHERE e.sentido = 'envio'"""
    ).fetchall()

    medias: dict[str, float] = {}
    contagens: dict[str, list] = {}
    for _, etapa, d_env, d_ret in pares:
        dias = _dias_entre(d_env, datetime.fromisoformat(str(d_ret)).date() if d_ret else None)
        if dias > 0:
            contagens.setdefault(etapa, []).append(dias)

    for etapa, vals in contagens.items():
        medias[etapa] = sum(vals) / len(vals)

    # OPs em envio sem retorno
    enviadas = con.execute(
        """SELECT e.op_id, e.etapa, e.data, op.item_codigo, i.descricao
           FROM eventos_etapa e
           JOIN ordens_producao op ON op.op_id = e.op_id
           LEFT JOIN itens i ON i.codigo = op.item_codigo
           WHERE e.sentido = 'envio'"""
    ).fetchall()

    resultado = []
    for op_id, etapa, data_env, item_cod, desc in enviadas:
        retorno = con.execute(
            """SELECT evento_id FROM eventos_etapa
               WHERE op_id=? AND etapa=? AND sentido IN ('retorno','concluido')""",
            (op_id, etapa),
        ).fetchone()
        if retorno:
            continue

        dias_atual = _dias_entre(data_env)
        media = medias.get(etapa, 3)  # default 3 dias se sem histórico

        if dias_atual > media * 1.5:
            resultado.append({
                "tipo": "travada",
                "op_id": op_id,
                "item_codigo": item_cod,
                "descricao": desc or "",
                "etapa": etapa,
                "data_envio": data_env,
                "dias_atual": dias_atual,
                "media_historica": round(media, 1),
                "mensagem": (
                    f"OP {op_id} está em {etapa} há {dias_atual} dias "
                    f"(média histórica: {round(media,1)} dias)."
                ),
            })

    resultado.sort(key=lambda x: -x["dias_atual"])
    return resultado


# ─────────────────────────────────────────────────────────────────────────────
# 4. Atrasos de carteira
# ─────────────────────────────────────────────────────────────────────────────

def atrasos_de_carteira(con) -> List[dict]:
    """
    Pedidos com data_entrega no passado e situacao ainda em aberto.
    """
    hoje = date.today().isoformat()

    rows = con.execute(
        """SELECT pedido, item_codigo, cliente_nome, quantidade,
                  data_entrega, situacao
           FROM carteira
           WHERE data_entrega < ?
             AND UPPER(TRIM(situacao)) IN (
                 'ABERTO','EM ABERTO','APROVADO','LIBERADO','EM PROCESSO'
             )
           ORDER BY data_entrega""",
        (hoje,),
    ).fetchall()

    resultado = []
    for pedido, item_cod, cliente, qtd, dt_ent, situacao in rows:
        dias = _dias_entre(dt_ent)
        resultado.append({
            "tipo": "atraso_carteira",
            "pedido": pedido,
            "item_codigo": item_cod,
            "cliente": cliente or "",
            "quantidade": qtd,
            "data_entrega": dt_ent,
            "situacao": situacao,
            "dias_atraso": dias,
            "mensagem": (
                f"Pedido {pedido} ({cliente}) vencido em {dt_ent} "
                f"— {dias} dias de atraso, situação: {situacao}."
            ),
        })

    return resultado


# ─────────────────────────────────────────────────────────────────────────────
# Dispatcher
# ─────────────────────────────────────────────────────────────────────────────

def todos_alertas(con) -> dict:
    """Retorna todos os tipos de alerta consolidados."""
    return {
        "esquecimentos": esquecimentos(con),
        "fora_de_sequencia": fora_de_sequencia(con),
        "travadas": travadas(con),
        "atrasos_carteira": atrasos_de_carteira(con),
    }
