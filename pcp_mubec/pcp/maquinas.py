"""
Máquinas da produção e vínculo das OPs com elas.

Fluxo físico: 1 trefila → 4 cortadoras → 12 laminadoras. Toda a matéria-prima passa pela
trefila (única), então ela entra automaticamente no vínculo; cortadora e laminadora são
escolhidas na hora de imprimir a folha do dia.

"OP na máquina" = OP vinculada que ainda não terminou a Laminação (nem a Finalização).
"""
from __future__ import annotations

from datetime import datetime

TIPOS = ("trefila", "cortadora", "laminadora")
_PLURAL = {"trefila": "Trefila", "cortadora": "Cortadoras", "laminadora": "Laminadoras"}

_ATIVA_SQL = """
    NOT EXISTS (SELECT 1 FROM eventos_etapa e WHERE e.op_id = om.op_id AND e.destino_item_codigo IS NULL
                AND e.etapa = 'Laminação' AND e.sentido = 'concluido')
    AND NOT EXISTS (SELECT 1 FROM eventos_etapa e WHERE e.op_id = om.op_id AND e.destino_item_codigo IS NULL
                AND e.etapa = 'Finalização' AND e.sentido = 'concluido')
"""


def garantir_maquinas(con) -> None:
    """Cria as 17 máquinas na primeira vez (1 trefila, 4 cortadoras, 12 laminadoras)."""
    if con.execute("SELECT 1 FROM maquinas LIMIT 1").fetchone():
        return
    linhas = [("trefila", "Trefila", 1)]
    linhas += [("cortadora", f"Cortadora {i}", i) for i in range(1, 5)]
    linhas += [("laminadora", f"Laminadora {i}", i) for i in range(1, 13)]
    con.executemany("INSERT INTO maquinas (tipo, nome, ativa, ordem) VALUES (?,?,1,?)", linhas)


def listar(con, so_ativas: bool = False) -> list[dict]:
    q = "SELECT id, tipo, nome, ativa, ordem FROM maquinas"
    if so_ativas:
        q += " WHERE ativa=1"
    q += " ORDER BY CASE tipo WHEN 'trefila' THEN 0 WHEN 'cortadora' THEN 1 ELSE 2 END, ordem, id"
    return [{"id": r[0], "tipo": r[1], "nome": r[2], "ativa": bool(r[3]), "ordem": r[4]}
            for r in con.execute(q)]


def criar(con, tipo: str, nome: str) -> dict:
    if tipo not in TIPOS:
        raise ValueError("Tipo inválido.")
    nome = (nome or "").strip()
    if not nome:
        raise ValueError("Informe o nome da máquina.")
    if tipo == "trefila":
        raise ValueError("A produção tem uma única trefila; renomeie a existente.")
    prox = (con.execute("SELECT COALESCE(MAX(ordem),0)+1 FROM maquinas WHERE tipo=?", (tipo,)).fetchone()[0])
    cur = con.execute("INSERT INTO maquinas (tipo, nome, ativa, ordem) VALUES (?,?,1,?)", (tipo, nome, prox))
    con.commit()
    return {"id": cur.lastrowid, "tipo": tipo, "nome": nome, "ativa": True, "ordem": prox}


def atualizar(con, maquina_id: int, nome: str | None = None, ativa: bool | None = None) -> None:
    row = con.execute("SELECT tipo FROM maquinas WHERE id=?", (maquina_id,)).fetchone()
    if not row:
        raise ValueError("Máquina não encontrada.")
    if nome is not None:
        nome = nome.strip()
        if not nome:
            raise ValueError("O nome não pode ficar vazio.")
        con.execute("UPDATE maquinas SET nome=? WHERE id=?", (nome, maquina_id))
    if ativa is not None:
        if row[0] == "trefila" and not ativa:
            raise ValueError("A trefila é única e não pode ser desativada.")
        con.execute("UPDATE maquinas SET ativa=? WHERE id=?", (1 if ativa else 0, maquina_id))
    con.commit()


def _trefila_id(con) -> int | None:
    r = con.execute("SELECT id FROM maquinas WHERE tipo='trefila' AND ativa=1 ORDER BY ordem, id LIMIT 1").fetchone()
    return r[0] if r else None


def vinculos_da_op(con, op_id: int) -> dict:
    """{'trefila': {'id','nome'}, 'cortadora': {...}, 'laminadora': {...}} (só os existentes)."""
    out = {}
    for tipo, mid, nome, ativa in con.execute(
            "SELECT om.tipo, m.id, m.nome, m.ativa FROM op_maquinas om JOIN maquinas m ON m.id=om.maquina_id "
            "WHERE om.op_id=?", (op_id,)):
        out[tipo] = {"id": mid, "nome": nome, "ativa": bool(ativa)}
    return out


def vinculos_de_varias(con, op_ids: list[int]) -> dict[int, dict]:
    if not op_ids:
        return {}
    marc = ",".join("?" * len(op_ids))
    out: dict[int, dict] = {i: {} for i in op_ids}
    for oid, tipo, mid, nome in con.execute(
            f"SELECT om.op_id, om.tipo, m.id, m.nome FROM op_maquinas om JOIN maquinas m ON m.id=om.maquina_id "
            f"WHERE om.op_id IN ({marc})", list(op_ids)):
        out[oid][tipo] = {"id": mid, "nome": nome}
    return out


def _carga(con) -> dict[int, int]:
    """Quantas OPs 'na máquina' cada máquina tem hoje."""
    return {mid: n for mid, n in con.execute(
        f"SELECT om.maquina_id, COUNT(*) FROM op_maquinas om WHERE {_ATIVA_SQL} GROUP BY om.maquina_id")}


def sugerir(con, op_ids: list[int]) -> dict[int, dict]:
    """Sugestão equilibrada: cada OP sem vínculo vai para a cortadora e a laminadora ativas
    com menos OPs (contando as que já estão sendo sugeridas agora). Vínculos existentes são mantidos."""
    carga = _carga(con)
    existentes = vinculos_de_varias(con, op_ids)
    maqs = {t: [m for m in listar(con, True) if m["tipo"] == t] for t in ("cortadora", "laminadora")}
    trefila = _trefila_id(con)
    # as já vinculadas entre as selecionadas não contam duas vezes: já estão na carga
    resp: dict[int, dict] = {}
    for oid in op_ids:
        atual = existentes.get(oid, {})
        item = {"trefila_id": (atual.get("trefila") or {}).get("id") or trefila}
        for tipo in ("cortadora", "laminadora"):
            if tipo in atual:
                item[tipo + "_id"] = atual[tipo]["id"]
                item[tipo + "_ja_vinculada"] = True
                continue
            lista = maqs[tipo]
            if not lista:
                item[tipo + "_id"] = None
                continue
            escolhida = min(lista, key=lambda m: (carga.get(m["id"], 0), m["ordem"], m["id"]))
            carga[escolhida["id"]] = carga.get(escolhida["id"], 0) + 1
            item[tipo + "_id"] = escolhida["id"]
        resp[oid] = item
    return resp


def atribuir(con, atribuicoes: list[dict]) -> dict:
    """atribuicoes: [{op_id, cortadora_id|None, laminadora_id|None}]. Grava a trefila junto
    sempre que a OP recebe ao menos uma máquina. `None` remove o vínculo daquele tipo."""
    maq = {m["id"]: m for m in listar(con)}
    trefila = _trefila_id(con)
    agora = datetime.now().isoformat(timespec="seconds")
    existentes = {r[0] for r in con.execute("SELECT op_id FROM ordens_producao")}
    gravadas = 0
    try:
        for a in atribuicoes:
            oid = int(a["op_id"])
            if oid not in existentes:
                raise ValueError(f"OP {oid} não existe.")
            algum = False
            for tipo in ("cortadora", "laminadora"):
                if (tipo + "_id") not in a:
                    algum = algum or bool(con.execute(
                        "SELECT 1 FROM op_maquinas WHERE op_id=? AND tipo=?", (oid, tipo)).fetchone())
                    continue
                mid = a[tipo + "_id"]
                if mid in (None, ""):
                    con.execute("DELETE FROM op_maquinas WHERE op_id=? AND tipo=?", (oid, tipo))
                    continue
                mid = int(mid)
                if mid not in maq or maq[mid]["tipo"] != tipo:
                    raise ValueError(f"Máquina {mid} não é uma {tipo}.")
                con.execute("INSERT INTO op_maquinas (op_id, tipo, maquina_id, atribuida_em) VALUES (?,?,?,?) "
                            "ON CONFLICT(op_id, tipo) DO UPDATE SET maquina_id=excluded.maquina_id, atribuida_em=excluded.atribuida_em",
                            (oid, tipo, mid, agora))
                algum = True
                gravadas += 1
            if algum and trefila:
                con.execute("INSERT INTO op_maquinas (op_id, tipo, maquina_id, atribuida_em) VALUES (?,?,?,?) "
                            "ON CONFLICT(op_id, tipo) DO NOTHING", (oid, "trefila", trefila, agora))
            else:
                con.execute("DELETE FROM op_maquinas WHERE op_id=? AND tipo='trefila'", (oid,))
        con.commit()
    except Exception:
        con.rollback()
        raise
    return {"gravadas": gravadas, "ops": len(atribuicoes)}


def ops_da_maquina(con, maquina_id: int) -> list[int]:
    """OPs que estão na máquina agora (Laminação não concluída), pela entrega mais próxima."""
    from pcp.op_pedidos import entrega_da_op
    ids = [r[0] for r in con.execute(
        f"SELECT om.op_id FROM op_maquinas om WHERE om.maquina_id=? AND {_ATIVA_SQL} "
        "ORDER BY om.atribuida_em, om.op_id", (maquina_id,))]
    ent = {i: entrega_da_op(con, i) for i in ids}
    return sorted(ids, key=lambda i: (ent[i] is None, ent[i] or "", i))


def painel(con) -> dict:
    """Dados do dashboard: máquinas com as OPs que estão nelas e as OPs iniciadas sem máquina."""
    from pcp.op_pedidos import entrega_da_op

    maquinas = listar(con)
    por_maq: dict[int, list[dict]] = {m["id"]: [] for m in maquinas}
    rows = con.execute(f"""
        SELECT om.maquina_id, op.op_id, COALESCE(i.descricao,''), op.quantidade, op.acabamento, om.atribuida_em, op.item_codigo,
               (SELECT sentido FROM eventos_etapa e WHERE e.op_id=op.op_id AND e.etapa='Laminação'
                  AND e.destino_item_codigo IS NULL ORDER BY e.rowid DESC LIMIT 1)
        FROM op_maquinas om
        JOIN ordens_producao op ON op.op_id = om.op_id
        LEFT JOIN itens i ON i.codigo = op.item_codigo
        WHERE {_ATIVA_SQL}
        ORDER BY om.atribuida_em, op.op_id""").fetchall()
    entregas: dict[int, str | None] = {}
    for mid, oid, desc, qtd, acab, quando, item, lam in rows:
        if oid not in entregas:
            entregas[oid] = entrega_da_op(con, oid)
        por_maq[mid].append({"op_id": oid, "item_codigo": item, "descricao": desc, "quantidade": qtd, "acabamento": acab,
                             "atribuida_em": quando, "entrega": entregas[oid],
                             "laminacao_iniciada": lam == "iniciado"})
    saida = []
    for m in maquinas:
        ops = por_maq[m["id"]]
        saida.append(dict(m, ops=ops, total_ops=len(ops),
                          total_quantidade=sum((o["quantidade"] or 0) for o in ops)))

    # OPs que já começaram a Laminação (folha impressa) mas ficaram sem laminadora
    sem = []
    for oid, desc, qtd, acab in con.execute("""
            SELECT op.op_id, COALESCE(i.descricao,''), op.quantidade, op.acabamento
            FROM ordens_producao op LEFT JOIN itens i ON i.codigo = op.item_codigo
            WHERE EXISTS (SELECT 1 FROM eventos_etapa e WHERE e.op_id=op.op_id AND e.etapa='Laminação'
                          AND e.destino_item_codigo IS NULL AND e.sentido='iniciado')
              AND NOT EXISTS (SELECT 1 FROM eventos_etapa e WHERE e.op_id=op.op_id AND e.etapa='Laminação'
                          AND e.destino_item_codigo IS NULL AND e.sentido='concluido')
              AND NOT EXISTS (SELECT 1 FROM op_maquinas om WHERE om.op_id=op.op_id AND om.tipo='laminadora')
            ORDER BY op.op_id"""):
        sem.append({"op_id": oid, "descricao": desc, "quantidade": qtd, "acabamento": acab,
                    "entrega": entrega_da_op(con, oid)})
    vinc = vinculos_de_varias(con, [o["op_id"] for o in sem])
    for o in sem:
        o["cortadora_id"] = (vinc.get(o["op_id"], {}).get("cortadora") or {}).get("id")
    return {"maquinas": saida, "sem_maquina": sem,
            "totais": {"ops_em_maquina": len(entregas), "sem_maquina": len(sem)}}
