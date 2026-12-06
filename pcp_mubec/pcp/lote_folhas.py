"""
Atualização de OPs em lote a partir das folhas de produção conferidas no chão.

Plano (JSON), montado a partir das fotos das folhas:
  data                 "AAAA-MM-DD" gravada nos eventos
  tag                  identifica o lote (vira foto_ref dos eventos → dá para desfazer)
  nas_folhas           todas as OPs que aparecem nas folhas
  lam_ok               OPs com "OK" na coluna LAM  → Laminação concluída
  encerrar_demais      OPs que NÃO estão nas folhas → concluídas (todas as etapas)
  corte_id_max         OPs com número maior que este são poupadas (nasceram depois das folhas)
  incluir_posteriores  False (padrão): OPs que já passaram da Laminação/Dobra (em banho
                       ou finalização) não aparecem numa folha de LAM/DOBRA — ficam de fora

Nada é apagado nem alterado: só entram eventos novos (append-only), todos marcados com a
tag, e `desfazer(tag)` remove exatamente esses.
"""
from __future__ import annotations

from datetime import date

from pcp.production import roteiro_por_item

_ETAPAS_DE_FOLHA = {"Laminação", "Dobra"}
_LIMITE_LISTA = 400


def _ultimo(con, op_id: int, etapa: str, destino: int | None = None):
    if destino is None:
        row = con.execute(
            "SELECT sentido FROM eventos_etapa WHERE op_id=? AND etapa=? AND destino_item_codigo IS NULL "
            "ORDER BY rowid DESC LIMIT 1", (op_id, etapa)).fetchone()
    else:
        row = con.execute(
            "SELECT sentido FROM eventos_etapa WHERE op_id=? AND etapa=? AND destino_item_codigo=? "
            "ORDER BY rowid DESC LIMIT 1", (op_id, etapa, destino)).fetchone()
    return row[0] if row else None


def status_listagem(con, op_id: int) -> str:
    """Mesmo status mostrado na aba 'Ordens de Prod.' (GET /api/ops): último evento
    de cada etapa do roteiro; 'Em X' = etapa com evento ainda não concluído;
    'Aguardando X' = primeira etapa sem evento."""
    op = con.execute("SELECT item_codigo, acabamento FROM ordens_producao WHERE op_id=?", (op_id,)).fetchone()
    if not op:
        return ""
    eventos = con.execute("SELECT etapa, sentido FROM eventos_etapa WHERE op_id=? ORDER BY rowid", (op_id,)).fetchall()
    por_etapa = {e: s for e, s in eventos}
    nomes = [e["etapa"] for e in roteiro_por_item(con, op[0], op[1] or "")]
    if not eventos:
        return "Não iniciada"
    if all(por_etapa.get(n) == "concluido" for n in nomes):
        return "Concluída"
    em_andamento = next((n for n in nomes if por_etapa.get(n) not in (None, "concluido")), None)
    if em_andamento:
        return f"Em {em_andamento}"
    prox = next((n for n in nomes if n not in por_etapa), None)
    return f"Aguardando {prox}" if prox else "Em produção"


def _etapa_atual(status_geral: str) -> str | None:
    """'Em Zincagem' / 'Aguardando Finalização' → etapa; 'Não iniciada'/'Concluída' → None."""
    for pref in ("Em ", "Aguardando "):
        if status_geral.startswith(pref):
            return status_geral[len(pref):]
    return None


def _eventos_para_encerrar(con, op_id: int) -> list[tuple]:
    """(etapa, destino) que ainda não estão concluídas, da OP e dos destinos de OP combinada."""
    op = con.execute("SELECT item_codigo, acabamento FROM ordens_producao WHERE op_id=?", (op_id,)).fetchone()
    faltam = []
    for e in roteiro_por_item(con, op[0], op[1]):
        if _ultimo(con, op_id, e["etapa"]) != "concluido":
            faltam.append((e["etapa"], None))
    for (dest,) in con.execute("SELECT item_codigo FROM op_destinos WHERE op_id=?", (op_id,)).fetchall():
        acab = con.execute("SELECT acabamento FROM itens WHERE codigo=?", (dest,)).fetchone()
        for e in roteiro_por_item(con, dest, acab[0] if acab else ""):
            if _ultimo(con, op_id, e["etapa"], dest) != "concluido":
                faltam.append((e["etapa"], dest))
    return faltam


def processar(con, plano: dict, aplicar: bool = False) -> dict:
    data = plano.get("data") or date.today().isoformat()
    tag = plano.get("tag") or f"lote-folhas-{data}"
    if not tag.startswith("lote-"):
        tag = "lote-" + tag
    nas_folhas = {int(x) for x in plano.get("nas_folhas", [])}
    lam_ok = {int(x) for x in plano.get("lam_ok", [])}
    nas_folhas |= lam_ok
    corte = plano.get("corte_id_max")
    corte = int(corte) if corte not in (None, "") else None
    encerrar_demais = bool(plano.get("encerrar_demais", True))
    incluir_post = bool(plano.get("incluir_posteriores", False))

    ids = [r[0] for r in con.execute("SELECT op_id FROM ordens_producao ORDER BY op_id")]
    existentes = set(ids)
    desc = {r[0]: r[1] for r in con.execute(
        "SELECT op.op_id, i.descricao FROM ordens_producao op LEFT JOIN itens i ON i.codigo=op.item_codigo")}

    # ---- A) OPs com OK na LAM → Laminação concluída
    a_lancar, ja_feitas, sem_etapa = [], [], []
    nao_encontradas = sorted(o for o in nas_folhas if o not in existentes)
    for oid in sorted(lam_ok & existentes):
        op = con.execute("SELECT item_codigo, acabamento FROM ordens_producao WHERE op_id=?", (oid,)).fetchone()
        if "Laminação" not in [e["etapa"] for e in roteiro_por_item(con, op[0], op[1])]:
            sem_etapa.append(oid)
        elif _ultimo(con, oid, "Laminação") == "concluido":
            ja_feitas.append(oid)
        else:
            a_lancar.append(oid)

    # ---- B) OPs fora das folhas → concluídas
    a_encerrar, protegidas, poupadas_novas, ja_concluidas = [], [], [], 0
    if encerrar_demais:
        for oid in ids:
            if oid in nas_folhas:
                continue
            if corte is not None and oid > corte:
                poupadas_novas.append(oid)
                continue
            st = status_listagem(con, oid)
            if st == "Concluída":
                ja_concluidas += 1
                continue
            linha = {"op": oid, "item": desc.get(oid), "status": st}
            etapa = _etapa_atual(st)
            if etapa is not None and etapa not in _ETAPAS_DE_FOLHA and not incluir_post:
                protegidas.append(linha)
            else:
                a_encerrar.append(linha)

    def por_status(lista):
        d: dict[str, int] = {}
        for x in lista:
            d[x["status"]] = d.get(x["status"], 0) + 1
        return dict(sorted(d.items(), key=lambda kv: -kv[1]))

    resp = {
        "aplicado": False, "tag": tag, "data": data,
        "atualizar": {"lam_a_lancar": len(a_lancar), "lam_ja_feitas": len(ja_feitas),
                      "ops": a_lancar[:_LIMITE_LISTA], "sem_laminacao_no_roteiro": sem_etapa},
        "nao_encontradas": nao_encontradas,
        "encerrar": {"total": len(a_encerrar), "por_status": por_status(a_encerrar),
                     "lista": a_encerrar[:_LIMITE_LISTA],
                     "mais_recentes": [x for x in a_encerrar if corte is not None and x["op"] > corte - 100][:_LIMITE_LISTA]},
        "protegidas": {"total": len(protegidas), "por_status": por_status(protegidas), "lista": protegidas[:_LIMITE_LISTA]},
        "poupadas_novas": len(poupadas_novas),
        "ja_concluidas": ja_concluidas,
        "nas_folhas": len(nas_folhas),
    }
    if not aplicar:
        return resp

    # ---- aplicação (uma transação só: ou entra tudo ou nada)
    if con.execute("SELECT 1 FROM eventos_etapa WHERE foto_ref=? LIMIT 1", (tag,)).fetchone():
        raise ValueError(f"O lote '{tag}' já foi aplicado. Desfaça-o antes de aplicar de novo.")
    criados = 0
    try:
        for oid in a_lancar:
            con.execute("INSERT INTO eventos_etapa (op_id, etapa, sentido, data, origem, foto_ref) "
                        "VALUES (?,?,?,?,?,?)", (oid, "Laminação", "concluido", data, "foto", tag))
            criados += 1
        for linha in a_encerrar:
            for etapa, dest in _eventos_para_encerrar(con, linha["op"]):
                con.execute("INSERT INTO eventos_etapa (op_id, etapa, sentido, data, origem, foto_ref, destino_item_codigo) "
                            "VALUES (?,?,?,?,?,?,?)", (linha["op"], etapa, "concluido", data, "manual", tag, dest))
                criados += 1
        con.commit()
    except Exception:
        con.rollback()
        raise
    resp.update(aplicado=True, eventos_criados=criados)
    return resp


def desfazer(con, tag: str) -> dict:
    if not tag or not tag.startswith("lote-"):
        raise ValueError("Tag de lote inválida.")
    n = con.execute("DELETE FROM eventos_etapa WHERE foto_ref=?", (tag,)).rowcount
    con.commit()
    return {"tag": tag, "eventos_removidos": n}


# ───────────────────────── finalizar por status ─────────────────────────

STATUS_FINALIZAVEIS = ("Em Zincagem", "Em Bicro", "Aguardando Zincagem")


def finalizar_por_status(con, status: list[str], data: str | None = None,
                         tag: str | None = None, aplicar: bool = False) -> dict:
    """Conclui todas as etapas pendentes das OPs cujo status (o da aba Ordens de Prod.)
    está em `status`. Só entram eventos novos marcados com a tag (desfazível)."""
    status = [s.strip() for s in status if s and s.strip()]
    if not status:
        raise ValueError("Informe ao menos um status.")
    data = data or date.today().isoformat()
    tag = tag or f"lote-finalizar-{data}"
    if not tag.startswith("lote-"):
        tag = "lote-" + tag

    desc = {r[0]: r[1] for r in con.execute(
        "SELECT op.op_id, i.descricao FROM ordens_producao op LEFT JOIN itens i ON i.codigo=op.item_codigo")}
    alvo = []
    for (oid,) in con.execute("SELECT op_id FROM ordens_producao ORDER BY op_id").fetchall():
        st = status_listagem(con, oid)
        if st in status:
            alvo.append({"op": oid, "item": desc.get(oid), "status": st})

    por_status: dict[str, int] = {}
    for x in alvo:
        por_status[x["status"]] = por_status.get(x["status"], 0) + 1
    resp = {"aplicado": False, "tag": tag, "data": data, "total": len(alvo),
            "por_status": por_status, "lista": alvo[:_LIMITE_LISTA]}
    if not aplicar:
        return resp

    if con.execute("SELECT 1 FROM eventos_etapa WHERE foto_ref=? LIMIT 1", (tag,)).fetchone():
        raise ValueError(f"O lote '{tag}' já foi aplicado. Desfaça-o antes de aplicar de novo.")
    criados = 0
    try:
        for x in alvo:
            for etapa, dest in _eventos_para_encerrar(con, x["op"]):
                con.execute("INSERT INTO eventos_etapa (op_id, etapa, sentido, data, origem, foto_ref, destino_item_codigo) "
                            "VALUES (?,?,?,?,?,?,?)", (x["op"], etapa, "concluido", data, "manual", tag, dest))
                criados += 1
        con.commit()
    except Exception:
        con.rollback()
        raise
    resp.update(aplicado=True, eventos_criados=criados)
    return resp


# ───────────────────────── excluir por status (com cópia para restaurar) ─────────────────────────

_TABELAS_OP = ("ordens_producao", "eventos_etapa", "op_datas_etapa", "op_destinos", "op_pedidos", "op_maquinas")


def _linhas(con, tabela: str, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    marc = ",".join("?" * len(ids))
    cur = con.execute(f"SELECT * FROM {tabela} WHERE op_id IN ({marc})", ids)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def excluir_por_status(con, status: list[str], tag: str | None = None, aplicar: bool = False) -> dict:
    """Exclui as OPs cujo status (o da aba Ordens de Prod.) está em `status`.
    Antes de apagar, guarda uma cópia completa (OP, eventos, datas, destinos, pedidos)
    na tabela lote_backup sob a tag — `restaurar_exclusao(tag)` devolve tudo."""
    import json
    from datetime import datetime
    status = [s.strip() for s in status if s and s.strip()]
    if not status:
        raise ValueError("Informe ao menos um status.")
    tag = tag or f"lote-excluir-{date.today().isoformat()}"
    if not tag.startswith("lote-"):
        tag = "lote-" + tag

    desc = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT op.op_id, i.descricao, op.quantidade FROM ordens_producao op LEFT JOIN itens i ON i.codigo=op.item_codigo")}
    alvo = []
    for (oid,) in con.execute("SELECT op_id FROM ordens_producao ORDER BY op_id").fetchall():
        st = status_listagem(con, oid)
        if st in status:
            d = desc.get(oid, (None, None))
            alvo.append({"op": oid, "item": d[0], "quantidade": d[1], "status": st,
                         "pedidos": [p["pedido"] for p in _pedidos(con, oid)]})
    com_pedido = sum(1 for x in alvo if x["pedidos"])
    resp = {"aplicado": False, "tag": tag, "total": len(alvo), "com_pedido": com_pedido,
            "lista": alvo[:_LIMITE_LISTA]}
    if not aplicar:
        return resp

    con.execute("CREATE TABLE IF NOT EXISTS lote_backup (tag TEXT PRIMARY KEY, criado_em TEXT, dados TEXT)")
    if con.execute("SELECT 1 FROM lote_backup WHERE tag=?", (tag,)).fetchone():
        raise ValueError(f"O lote '{tag}' já foi aplicado. Restaure-o antes de aplicar de novo.")
    ids = [x["op"] for x in alvo]
    try:
        dados = {t: _linhas(con, t, ids) for t in _TABELAS_OP}
        con.execute("INSERT INTO lote_backup (tag, criado_em, dados) VALUES (?,?,?)",
                    (tag, datetime.now().isoformat(timespec="seconds"), json.dumps(dados, default=str)))
        for t in ("eventos_etapa", "op_datas_etapa", "op_destinos", "op_pedidos", "op_maquinas", "ordens_producao"):
            for i in range(0, len(ids), 500):
                lote = ids[i:i + 500]
                con.execute(f"DELETE FROM {t} WHERE op_id IN ({','.join('?' * len(lote))})", lote)
        con.commit()
    except Exception:
        con.rollback()
        raise
    resp.update(aplicado=True, excluidas=len(ids))
    return resp


def _pedidos(con, oid: int) -> list[dict]:
    from pcp.op_pedidos import pedidos_da_op
    return pedidos_da_op(con, oid)


def restaurar_exclusao(con, tag: str) -> dict:
    import json
    if not tag or not tag.startswith("lote-"):
        raise ValueError("Tag de lote inválida.")
    con.execute("CREATE TABLE IF NOT EXISTS lote_backup (tag TEXT PRIMARY KEY, criado_em TEXT, dados TEXT)")
    row = con.execute("SELECT dados FROM lote_backup WHERE tag=?", (tag,)).fetchone()
    if not row:
        raise ValueError(f"Não há cópia guardada para o lote '{tag}'.")
    dados = json.loads(row[0])
    ja = {r[0] for r in con.execute("SELECT op_id FROM ordens_producao")}
    conflito = [l["op_id"] for l in dados["ordens_producao"] if l["op_id"] in ja]
    if conflito:
        raise ValueError(f"OPs já existem de novo no PCP, nada foi restaurado: {conflito[:10]}")
    try:
        for t in _TABELAS_OP:
            for l in dados.get(t, []):
                cols = list(l.keys())
                con.execute(f"INSERT INTO {t} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                            [l[c] for c in cols])
        con.execute("DELETE FROM lote_backup WHERE tag=?", (tag,))
        con.commit()
    except Exception:
        con.rollback()
        raise
    return {"tag": tag, "ops_restauradas": len(dados["ordens_producao"])}
