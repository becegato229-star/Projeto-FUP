"""
FASE 1 — Motor de Necessidade Líquida (Lista de Falta)

Retorna uma linha por fonte de demanda por item:
  tipo='carteira' — pedidos abertos (com breakdown por pedido)
  tipo='estoque'  — média mensal 12m (só politica='estoque')

Prioridade de estoque: carteira consome primeiro, estoque usa o restante.
Quantidades sempre inteiras.
"""
from __future__ import annotations
from typing import List

# Situações de carteira que contam como demanda firme (entram na falta).
# Inclui BLOQUEADO a pedido: pedido bloqueado ainda é demanda real, só não
# pode ser despachado — mas precisa ser produzido igual.
SITUACOES_DEMANDA = ('APROVADO', 'ABERTO', 'EM ABERTO', 'EM PROCESSO', 'LIBERADO', 'BLOQUEADO')


# Token de acabamento que aparece no NOME do item (ex: "SUPORTE RT GE 3/8 X
# 1000" → GE). Usado só pra AGRUPAR itens de política='estoque' que são a
# mesma peça com acabamento diferente — NAT é sempre o item primitivo
# (ver _agrupar_familias_estoque). Mapeia token → acabamento real do
# cadastro, pra confirmar que o token bate com itens.acabamento antes de
# usar (evita casar errado se o nome tiver "GE" por outro motivo).
# INOX fica de fora: é matéria-prima diferente (não um acabamento aplicado
# sobre o mesmo item base), não pode ser combinado na mesma OP do NAT/GE/GF/BICRO.
TOKENS_ACABAMENTO = {
    "NAT": "Natural",
    "GE": "Zincagem",
    "GF": "Galvanização Fogo",
    "BICRO": "Bicro",
}


def _normalizar_familia(descricao: str, acabamento: str) -> str | None:
    """
    Remove o token de acabamento do nome do item (só se ele bater com o
    acabamento real cadastrado) e devolve a chave normalizada pra agrupar
    variantes da mesma peça. Retorna None se não achar o token.
    """
    if not descricao or not acabamento:
        return None
    tokens = descricao.split()
    for i, tok in enumerate(tokens):
        if TOKENS_ACABAMENTO.get(tok) == acabamento:
            return " ".join(tokens[:i] + ["{ACAB}"] + tokens[i + 1:])
    return None


def agrupar_familias_estoque(con) -> dict[int, dict]:
    """
    Detecta, entre os itens de política='estoque', quais são a MESMA peça
    com acabamento diferente (mesmo nome, trocando só o token NAT/GE/GF/
    BICRO/INOX). Só agrupa famílias que tenham uma variante Natural (NAT) —
    ela é sempre o item primitivo, sob o qual a OP combinada é criada.

    Retorna {item_codigo: {"grupo": chave_normalizada, "primitivo": codigo}}
    para todo item que pertence a uma família válida (inclusive o próprio
    primitivo, primitivo == item_codigo nesse caso).
    """
    rows = con.execute(
        "SELECT codigo, descricao, acabamento FROM itens WHERE politica='estoque' "
        "AND COALESCE(producao_continua, 0) = 0"
    ).fetchall()

    grupos: dict[str, list[tuple[int, str]]] = {}
    for cod, desc, acab in rows:
        chave = _normalizar_familia(desc or "", acab or "")
        if chave:
            grupos.setdefault(chave, []).append((cod, acab))

    resultado: dict[int, dict] = {}
    for chave, membros in grupos.items():
        if len(membros) < 2:
            continue
        primitivos = [cod for cod, acab in membros if acab == "Natural"]
        if not primitivos:
            continue
        primitivo = primitivos[0]
        for cod, _acab in membros:
            resultado[cod] = {"grupo": chave, "primitivo": primitivo}
    return resultado


def agrupar_para_falta_estoque(con) -> dict[int, dict]:
    """
    Agrupamento usado SÓ pra exibir a Falta de Estoque: a demanda de GE/GF/BICRO
    de uma peça sempre aparece sob o NAT dela. Diferente de
    agrupar_familias_estoque, o NAT (primitivo) pode ter qualquer política
    (ex.: sob_demanda) e a família pode ter um membro só — basta o item NAT da
    mesma peça existir no cadastro. Não afeta a carteira nem a OP combinada.

    Retorna {item_codigo: {"grupo": chave_normalizada, "primitivo": codigo_NAT}}.
    """
    rows = con.execute(
        "SELECT codigo, descricao, acabamento, politica FROM itens "
        "WHERE acabamento IN ('Natural','Zincagem','Galvanização Fogo','Bicro')"
    ).fetchall()

    naturais: dict[str, int] = {}  # chave -> código NAT (prefere política 'estoque', depois menor código)
    for cod, desc, acab, pol in sorted(rows, key=lambda r: (r[3] != 'estoque', r[0])):
        if acab == 'Natural':
            chave = _normalizar_familia(desc or "", acab)
            if chave:
                naturais.setdefault(chave, cod)

    resultado: dict[int, dict] = {}
    for cod, desc, acab, _pol in rows:
        chave = _normalizar_familia(desc or "", acab or "")
        if chave and chave in naturais:
            resultado[cod] = {"grupo": chave, "primitivo": naturais[chave]}
    return resultado


def _explode_bom(con, item_codigo: int, qtd: float, depth: int = 0) -> dict[int, float]:
    if depth > 10:
        return {item_codigo: qtd}
    filhos = con.execute(
        "SELECT componente_codigo, quantidade FROM bom WHERE kit_codigo = ?",
        (item_codigo,),
    ).fetchall()
    if not filhos:
        return {item_codigo: qtd}
    resultado: dict[int, float] = {}
    for comp_cod, comp_qtd in filhos:
        sub = _explode_bom(con, comp_cod, qtd * (comp_qtd or 1), depth + 1)
        for cod, q in sub.items():
            resultado[cod] = resultado.get(cod, 0) + q
    return resultado


def calcular_necessidade_liquida(con) -> List[dict]:
    """
    Retorna lista de linhas de demanda, uma por (item, tipo).
    Cada linha tem todos os campos necessários para a UI.
    """
    SITUACOES = SITUACOES_DEMANDA
    ph = ','.join('?' * len(SITUACOES))

    # Itens de produção contínua (ex: 4635, 4636) não entram na Lista de
    # Falta — não há "falta" pra planejar, são produzidos sem parar.
    itens_continuos = {
        r[0] for r in con.execute(
            "SELECT codigo FROM itens WHERE COALESCE(producao_continua, 0) = 1"
        )
    }

    # ── 1. Pedidos abertos da carteira ───────────────────────────────────────

    # Quantidade já coberta por OP ou OC vinculada, por (pedido, item_codigo).
    # Diferente de em_op (que some quando a OP é concluída), esta cobertura
    # é permanente — garante que o pedido não reapareça na falta após a OP
    # ser finalizada mas antes do estoque ser atualizado no sistema.
    # cobertura_por_par: marca pedidos específicos como cobertos (badge ✅ na UI).
    # Só conta quando o par (pedido, item) está explicitamente vinculado.
    cobertura_por_par: dict = {}   # (pedido, item_cod) -> qtd coberta
    for pedido, item_cod, qtd in con.execute(
        "SELECT pedido, item_codigo, quantidade FROM ordens_producao "
        "WHERE pedido IS NOT NULL AND item_codigo IS NOT NULL"
    ):
        k = (pedido, item_cod)
        cobertura_por_par[k] = cobertura_por_par.get(k, 0) + (qtd or 0)
    # OPs combinadas (política='estoque'): 1 OP atende vários pedidos ao mesmo
    # tempo (op_pedidos), diferente da coluna ordens_producao.pedido (1:1,
    # usada em sob_demanda). Cada pedido vinculado conta coberto pela sua
    # própria quantidade na carteira — a OP em si já soma tudo.
    for op_id, pedido in con.execute("SELECT op_id, pedido FROM op_pedidos"):
        row = con.execute(
            "SELECT item_codigo FROM ordens_producao WHERE op_id=?", (op_id,)
        ).fetchone()
        if not row:
            continue
        item_cod = row[0]
        qtd_pedido = con.execute(
            "SELECT quantidade FROM carteira WHERE pedido=? AND item_codigo=?",
            (pedido, item_cod),
        ).fetchone()
        k = (pedido, item_cod)
        cobertura_por_par[k] = cobertura_por_par.get(k, 0) + (qtd_pedido[0] if qtd_pedido else 0)
    for pedido, item_cod, qtd in con.execute(
        "SELECT pedido, item_codigo, quantidade FROM ordens_compra "
        "WHERE pedido IS NOT NULL AND item_codigo IS NOT NULL AND status != 'cancelado'"
    ):
        k = (pedido, item_cod)
        cobertura_por_par[k] = cobertura_por_par.get(k, 0) + (qtd or 0)

    pedidos_raw = con.execute(
        f"""SELECT pedido, item_codigo, cliente_nome, quantidade, data_entrega
            FROM carteira
            WHERE UPPER(TRIM(situacao)) IN ({ph})
            ORDER BY data_entrega""",
        SITUACOES,
    ).fetchall()

    # pedidos ainda abertos na carteira — usado abaixo pra não deixar a
    # cobertura de um pedido antigo (já faturado/removido da carteira)
    # abater pra sempre a falta de pedidos novos e sem relação nenhuma com
    # a OP/OC original (ver cobertura_por_item).
    pedidos_abertos = {p for p, *_ in pedidos_raw}

    # cobertura_por_item: reduz a falta do item — inclui as OCs/OPs vinculadas
    # a pedidos AINDA abertos na carteira, com ou sem pedido. Uma OC de 700
    # pra item 109 sem pedido ainda cobre 700 unidades da falta, mesmo sem
    # rastreabilidade de pedido. Já a cobertura de um pedido que não existe
    # mais na carteira (entregue/faturado) não conta — senão o crédito de
    # uma OP antiga fica abatendo pra sempre a falta de pedidos futuros sem
    # nenhuma relação com aquela produção.
    cobertura_por_item: dict[int, float] = {}
    for (pedido, item_cod), qtd in cobertura_por_par.items():
        if pedido not in pedidos_abertos:
            continue
        cobertura_por_item[item_cod] = cobertura_por_item.get(item_cod, 0) + qtd
    # OCs sem pedido: somam na cobertura do item mesmo sem vínculo de pedido
    for item_cod, qtd in con.execute(
        "SELECT item_codigo, SUM(quantidade) FROM ordens_compra "
        "WHERE pedido IS NULL AND item_codigo IS NOT NULL AND status != 'cancelado' "
        "GROUP BY item_codigo"
    ):
        cobertura_por_item[item_cod] = cobertura_por_item.get(item_cod, 0) + (qtd or 0)

    # dem_carteira[item] = soma de qtd (após explosão BOM)
    dem_carteira: dict[int, float] = {}
    # pedidos_por_item[item] = lista de pedidos brutos (sem explosão — para exibição)
    pedidos_por_item: dict[int, list] = {}

    for pedido, item_cod, cliente, qtd, dt_ent in pedidos_raw:
        if item_cod in itens_continuos:
            continue
        qtd = qtd or 0
        dt_str = str(dt_ent).split(' ')[0].split('T')[0] if dt_ent else None

        # Verifica se esse par (pedido, item) já tem OP/OC vinculada
        coberto = (pedido, item_cod) in cobertura_por_par

        # Pedidos de exibição: armazena no item original (sem explosão)
        if item_cod not in pedidos_por_item:
            pedidos_por_item[item_cod] = []
        pedidos_por_item[item_cod].append({
            "pedido":       pedido,
            "cliente":      cliente or "",
            "quantidade":   round(qtd),
            "data_entrega": dt_str,
            "coberto":      coberto,   # indica se já tem OP/OC vinculada
        })

        # Pedidos cobertos ainda entram na demanda — a cobertura é descontada
        # separadamente (cobertura_por_item), garantindo que apareçam na lista
        # com falta=0 em vez de sumirem.
        for cod, q in _explode_bom(con, item_cod, qtd).items():
            dem_carteira[cod] = dem_carteira.get(cod, 0) + q
            # Componente de kit (cod != item_cod): sem isso ele aparecia na
            # falta sem saber de qual pedido veio — sem data de entrega, sem
            # lead time/início sugerido e sem nunca ficar "coberto" mesmo com
            # OP vinculada (pedidos_por_item[cod] ficava vazio). Herda o
            # pedido/cliente/data do pedido do kit que o originou.
            if cod != item_cod:
                if cod not in pedidos_por_item:
                    pedidos_por_item[cod] = []
                pedidos_por_item[cod].append({
                    "pedido":       pedido,
                    "cliente":      cliente or "",
                    "quantidade":   round(q),
                    "data_entrega": dt_str,
                    "coberto":      (pedido, cod) in cobertura_por_par,
                })

    # ── 2. Demanda de estoque: média mensal 12m (só politica='estoque') ──────
    politica_estoque = {
        r[0] for r in con.execute("SELECT codigo FROM itens WHERE politica = 'estoque'")
    }
    dem_estoque: dict[int, float] = {}
    for cod, total, n_meses in con.execute(
        "SELECT item_codigo, SUM(quantidade), COUNT(DISTINCT ano_mes) FROM historico_vendas GROUP BY item_codigo"
    ):
        if cod in itens_continuos:
            continue
        if cod in politica_estoque and (n_meses or 0) > 0:
            dem_estoque[cod] = (total or 0) / n_meses

    # Tira também o que tiver chegado a um item contínuo por explosão de BOM
    # (kit que contém 4635/4636 como componente) — produção contínua não
    # entra na Lista de Falta de jeito nenhum.
    for cod in itens_continuos:
        dem_carteira.pop(cod, None)
        dem_estoque.pop(cod, None)

    # ── 3. Estoque físico ────────────────────────────────────────────────────
    estoque: dict[int, float] = {}
    for cod, qtd in con.execute("SELECT item_codigo, quantidade FROM estoque"):
        estoque[cod] = estoque.get(cod, 0) + (qtd or 0)

    # ── 4. Em compra ─────────────────────────────────────────────────────────
    em_compra: dict[int, float] = {}
    for cod, prog, receb in con.execute(
        """SELECT item_codigo,
                  SUM(COALESCE(qtd_programada,0)),
                  SUM(COALESCE(qtd_recebida,0))
           FROM compras
           WHERE UPPER(TRIM(status)) NOT IN ('CANCELADO','ENCERRADO','FECHADO')
           GROUP BY item_codigo"""
    ):
        em_compra[cod] = max(0, (prog or 0) - (receb or 0))

    # ── 4b. OPs em aberto (não concluídas) ───────────────────────────────────
    from datetime import date as _date
    hoje_str = _date.today().isoformat()

    # OPs não concluídas: não têm evento 'concluido' na última etapa.
    # OPs combinadas (com linhas em op_destinos) são tratadas separadamente
    # abaixo, por destino — cada destino fecha (Finalização) num momento
    # diferente, não dá pra julgar a OP toda de uma vez.
    ops_abertas_rows = con.execute("""
        SELECT op.op_id, op.item_codigo, op.quantidade,
               MIN(ode.data_inicio) AS data_inicio_sugerida
        FROM ordens_producao op
        LEFT JOIN op_datas_etapa ode ON ode.op_id = op.op_id
        WHERE op.op_id NOT IN (
            -- Toda OP termina em 'Finalização' (ver roteiro_por_acabamento) — usar
            -- isso direto evita o caso de empate de data_fim entre a última etapa
            -- de banho e a Finalização (mesma data), que fazia o 'concluido' do
            -- banho ser confundido com a OP inteira já finalizada.
            SELECT DISTINCT op_id FROM eventos_etapa
            WHERE etapa = 'Finalização' AND sentido = 'concluido'
        )
        AND op.op_id NOT IN (SELECT DISTINCT op_id FROM op_destinos)
        GROUP BY op.op_id
    """).fetchall()

    # em_op[cod] = qtd total em OPs abertas
    em_op: dict[int, float] = {}
    # ops_atrasadas[cod] = lista de op_ids que deveriam ter iniciado mas não iniciaram
    ops_atrasadas: dict[int, list] = {}

    for op_id, item_cod, qtd, dt_inicio in ops_abertas_rows:
        em_op[item_cod] = em_op.get(item_cod, 0) + (qtd or 0)
        # Verifica se está atrasada: data_inicio_sugerida < hoje e não tem nenhum evento
        if dt_inicio and str(dt_inicio) < hoje_str:
            ja_iniciada = con.execute(
                "SELECT 1 FROM eventos_etapa WHERE op_id=? LIMIT 1", (op_id,)
            ).fetchone()
            if not ja_iniciada:
                if item_cod not in ops_atrasadas:
                    ops_atrasadas[item_cod] = []
                ops_atrasadas[item_cod].append(op_id)

    # OPs combinadas: cada destino conta pro em_op do SEU item, não do
    # primitivo — e fecha (sai do em_op) quando o destino tem evento
    # 'concluido' de Finalização registrado pra ele (destino_item_codigo).
    destinos_rows = con.execute(
        "SELECT op_id, item_codigo, quantidade FROM op_destinos"
    ).fetchall()
    for op_id, item_cod, qtd in destinos_rows:
        concluido = con.execute(
            """SELECT 1 FROM eventos_etapa
               WHERE op_id=? AND destino_item_codigo=? AND etapa='Finalização' AND sentido='concluido'
               LIMIT 1""",
            (op_id, item_cod),
        ).fetchone()
        if not concluido:
            em_op[item_cod] = em_op.get(item_cod, 0) + (qtd or 0)

    # ── 5. Info dos itens ────────────────────────────────────────────────────
    item_info: dict[int, tuple] = {}  # cod -> (desc, acabamento, tipo, politica)
    for cod, desc, acab, tipo, politica in con.execute(
        "SELECT codigo, descricao, acabamento, tipo, politica FROM itens"
    ):
        item_info[cod] = (desc or "", acab or "", tipo or "", politica or "")

    # ── 6. Data mais cedo por item (carteira) ────────────────────────────────
    # Deriva de pedidos_por_item (não direto da tabela carteira) porque esse
    # dict já inclui, pra componente de kit, a data herdada do pedido do kit
    # que originou a demanda — a tabela carteira não tem linha nenhuma pro
    # componente em si.
    datas_entrega: dict[int, str] = {}
    for cod, pedidos in pedidos_por_item.items():
        datas = [p["data_entrega"] for p in pedidos if p["data_entrega"]]
        if datas:
            datas_entrega[cod] = min(datas)

    # ── 7. Lead times ────────────────────────────────────────────────────────
    from pcp.scheduling import data_inicio_sugerida_op, lead_time_total
    from datetime import datetime

    def _inicio(cod: int, dt_str: str | None):
        info = item_info.get(cod)
        if not info or not info[1] or not dt_str:
            return None, 0
        try:
            dt = datetime.strptime(dt_str, "%Y-%m-%d").date()
            lt = lead_time_total(con, cod, info[1])
            inicio = data_inicio_sugerida_op(con, cod, info[1], dt)
            return (inicio.isoformat() if inicio else None), round(lt)
        except Exception:
            return None, 0

    # ── 8. Monta linhas de demanda ───────────────────────────────────────────
    familias = agrupar_familias_estoque(con)
    familias_merge = agrupar_para_falta_estoque(con)
    linhas: List[dict] = []
    todos = set(dem_carteira) | set(dem_estoque)

    for cod in sorted(todos):
        desc, acab, tipo_item, politica_item = item_info.get(cod, (f"[{cod}]", "", "", ""))
        est  = round(estoque.get(cod, 0))
        comp = round(em_compra.get(cod, 0))
        op   = round(em_op.get(cod, 0))
        d_c  = round(dem_carteira.get(cod, 0))
        d_e  = round(dem_estoque.get(cod, 0))
        atrasadas = ops_atrasadas.get(cod, [])

        is_revenda = tipo_item.lower() == "revenda" if tipo_item else False
        is_sob_demanda = politica_item == "sob_demanda"

        # Para itens sob_demanda: cobertura válida = apenas OPs/OCs vinculadas
        # diretamente a pedidos da carteira ATUAL desse item. OPs de pedidos
        # diferentes (ou concluídas sem vínculo) NÃO contam — cada pedido
        # precisa ter sua própria OP para aparecer como ATENDIDO.
        if is_sob_demanda:
            cob = round(sum(
                cobertura_por_par.get((p["pedido"], cod), 0)
                for p in pedidos_por_item.get(cod, [])
            ))
            falta_c = max(0, d_c - cob)
            if atrasadas:
                falta_c = max(0, d_c - cob)
        else:
            cob = round(cobertura_por_item.get(cod, 0))
            # Prioridade: carteira consome estoque + compras + OPs + cobertura vinculada
            falta_c = max(0, d_c - est - comp - op - cob)
            # OPs atrasadas (não iniciadas no prazo) devolvem a falta
            if atrasadas:
                falta_c = max(0, d_c - est - comp - cob)  # remove cobertura das OPs atrasadas

        stock_sobra = max(0, est + comp + op - d_c)
        falta_e = max(0, d_e - stock_sobra)

        dt_entrega = datas_entrega.get(cod)
        data_inicio, lt_dias = _inicio(cod, dt_entrega)
        info_familia = familias.get(cod)
        grupo_familia = info_familia["grupo"] if info_familia else None
        item_primitivo = info_familia["primitivo"] if info_familia else None

        # Linha de carteira (se há demanda)
        if d_c > 0:
            if atrasadas:
                status_c = "OP ATRASADA"
            elif falta_c > d_c * 0.5:
                status_c = "CRÍTICO"
            elif falta_c > 0:
                status_c = "ATENÇÃO"
            elif op > 0:
                status_c = "EM PRODUÇÃO"
            elif cob > 0:
                status_c = "ATENDIDO"
            else:
                status_c = "OK"
            linhas.append({
                "id":                   f"{cod}-carteira",
                "tipo":                 "carteira",
                "item_codigo":          cod,
                "descricao":            desc,
                "acabamento":           acab,
                "demanda":              d_c,
                "estoque":              est,
                "em_compra":            comp,
                "em_op":                op,
                "cobertura":            cob,
                "falta":                falta_c,
                "status":               status_c,
                "ops_atrasadas":        atrasadas,
                "is_revenda":           is_revenda,
                "politica":             politica_item,
                "data_entrega":         dt_entrega,
                "data_inicio_sugerida": data_inicio,
                "lead_time_dias":       lt_dias,
                "pedidos":              pedidos_por_item.get(cod, []),
                "grupo_familia":        grupo_familia,
                "item_primitivo":       item_primitivo,
            })

        # Linha de estoque (se há demanda)
        if d_e > 0:
            status_e = "OP ATRASADA" if atrasadas else ("ATENÇÃO" if falta_e > 0 else ("EM PRODUÇÃO" if op > 0 else "OK"))
            linhas.append({
                "id":                   f"{cod}-estoque",
                "tipo":                 "estoque",
                "item_codigo":          cod,
                "descricao":            desc,
                "acabamento":           acab,
                "demanda":              d_e,
                # Estoque físico total é `est`, mas a carteira consome primeiro
                # (ver falta_e acima) — mostrar aqui o que de fato sobrou pra
                # reposição evita a linha parecer contraditória (ex: "estoque
                # 4200, falta = demanda cheia" sem explicação visível).
                "estoque":              stock_sobra,
                "estoque_fisico":       est,
                "em_compra":            comp,
                "em_op":                op,
                "falta":                falta_e,
                "status":               status_e,
                "ops_atrasadas":        atrasadas,
                "is_revenda":           is_revenda,
                "data_entrega":         None,
                "data_inicio_sugerida": None,
                "lead_time_dias":       lt_dias,
                "pedidos":              None,
                "grupo_familia":        grupo_familia,
                "item_primitivo":       item_primitivo,
                # só pra juntar GE/NAT na tela da Falta de Estoque (ver agrupar_para_falta_estoque)
                "grupo_merge":          (familias_merge.get(cod) or {}).get("grupo"),
                "primitivo_merge":      (familias_merge.get(cod) or {}).get("primitivo"),
            })

    # Ordena: OP atrasada e crítico primeiro
    def _sort_key(x):
        tipo_ord = 0 if x["tipo"] == "carteira" else 1
        crit_ord = (0 if x["status"] == "OP ATRASADA"
                    else 1 if x["status"] == "CRÍTICO"
                    else 2 if x["status"] == "ATENÇÃO"
                    else 3 if x["status"] == "EM PRODUÇÃO"
                    else 4 if x["status"] == "OK"
                    else 5)  # ATENDIDO vai por último
        return (crit_ord, tipo_ord, -x["falta"])

    linhas.sort(key=_sort_key)
    return linhas
