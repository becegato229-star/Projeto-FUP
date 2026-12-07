"""
Pedidos vinculados a uma OP e data de entrega.

O vínculo vem de duas fontes:
  - ordens_producao.pedido   (1 OP = 1 pedido, itens sob demanda)
  - op_pedidos               (1 OP atende vários pedidos)
A data de entrega fica na carteira (pedido + item). Para OP combinada, o item do
pedido pode ser um dos destinos, então a busca considera o item da OP e os destinos.
"""
from __future__ import annotations

from datetime import datetime


def _data_iso(v) -> str | None:
    if not v:
        return None
    s = str(v).split(" ")[0].split("T")[0]
    try:
        return datetime.strptime(s, "%Y-%m-%d").strftime("%Y-%m-%d")
    except Exception:
        return None


def pedidos_da_op(con, op_id: int) -> list[dict]:
    """Lista de pedidos vinculados à OP, ordenada pela data de entrega (sem data por último)."""
    op = con.execute("SELECT item_codigo, pedido FROM ordens_producao WHERE op_id=?", (op_id,)).fetchone()
    if not op:
        return []
    numeros: list[int] = []
    if op[1] is not None:
        numeros.append(int(op[1]))
    for (p,) in con.execute("SELECT pedido FROM op_pedidos WHERE op_id=? ORDER BY pedido", (op_id,)):
        if p is not None and int(p) not in numeros:
            numeros.append(int(p))
    if not numeros:
        return []

    itens = {op[0]} if op[0] is not None else set()
    itens |= {r[0] for r in con.execute("SELECT item_codigo FROM op_destinos WHERE op_id=?", (op_id,))}

    saida = []
    for ped in numeros:
        rows = con.execute(
            "SELECT item_codigo, cliente_codigo, cliente_nome, quantidade, unidade, data_entrega, situacao "
            "FROM carteira WHERE pedido=?", (ped,)).fetchall()
        proprias = [r for r in rows if r[0] in itens] or rows
        if not proprias:
            saida.append({"pedido": ped, "cliente": None, "quantidade": None, "unidade": None,
                          "data_entrega": None, "situacao": None, "na_carteira": False})
            continue
        datas = sorted(d for d in (_data_iso(r[5]) for r in proprias) if d)
        r0 = proprias[0]
        saida.append({
            "pedido": ped,
            "cliente": r0[2],
            "quantidade": sum((r[3] or 0) for r in proprias),
            "unidade": r0[4],
            "data_entrega": datas[0] if datas else None,
            "situacao": r0[6],
            "na_carteira": True,
        })
    saida.sort(key=lambda x: (x["data_entrega"] is None, x["data_entrega"] or "", x["pedido"]))
    return saida


def entrega_da_op(con, op_id: int) -> str | None:
    """Menor data de entrega (AAAA-MM-DD) entre os pedidos vinculados; None se não houver."""
    for p in pedidos_da_op(con, op_id):
        if p["data_entrega"]:
            return p["data_entrega"]
    return None


def clientes_da_op(con, op_id: int) -> str:
    """Nome(s) do cliente dos pedidos vinculados, sem repetição, na ordem de entrega."""
    nomes: list[str] = []
    for p in pedidos_da_op(con, op_id):
        n = (p.get("cliente") or "").strip()
        if n and n not in nomes:
            nomes.append(n)
    return " / ".join(nomes)
