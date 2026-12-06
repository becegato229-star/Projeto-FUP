"""Importa as 3 planilhas de alimentação: Carteira, Estoque, Compras.

São snapshots: cada importação LIMPA a tabela e regrava.
Todo código que aparece e ainda não existe em `itens` cai em `cadastro_pendente`.

Em produção, cada feed é um arquivo próprio (export do ERP). Aqui as funções
recebem (caminho, aba), então funcionam tanto lendo as abas do PCP_2_0.xlsx
quanto lendo arquivos separados.
"""
from datetime import date
import openpyxl


def _known_codes(con):
    return {row[0] for row in con.execute("SELECT codigo FROM itens")}


def _queue_unknowns(con, seen, known, origem):
    novos = [(cod, desc, origem) for cod, desc in seen.items() if cod not in known]
    if novos:
        con.executemany(
            "INSERT OR IGNORE INTO cadastro_pendente (codigo, descricao, origem) "
            "VALUES (?,?,?)",
            novos,
        )
    return len(novos)


def import_carteira(con, path, sheet="Carteira", wb=None):
    own = wb is None
    if own:
        wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet] if sheet in wb.sheetnames else wb.worksheets[0]
    known = _known_codes(con)
    seen, rows = {}, []
    # Detecta layout pelo cabeçalho da linha 1
    headers = {ws.cell(1, c).value: c for c in range(1, ws.max_column + 1) if ws.cell(1, c).value}
    # Normaliza para comparação sem acento/maiúscula
    import unicodedata
    def _norm(s): return unicodedata.normalize('NFD', str(s)).encode('ascii','ignore').decode().lower() if s else ''
    h = {_norm(k): v for k, v in headers.items()}
    col_cod   = h.get('codigo do item')    or h.get('c_digo do item')    or 7
    col_desc  = h.get('descricao do item') or h.get('descri_ao do item') or (col_cod + 2)
    col_ped   = h.get('documento de venda') or 3
    col_ag    = h.get('agente') or (col_ped + 1)
    col_fan   = h.get('nome fantasia') or (col_ped + 2)
    col_sit   = h.get('situacao do documento') or h.get('situa_ao do documento') or (col_ped + 3)
    col_qtd   = h.get('quantidade convertida') or (col_cod + 4)
    col_un    = h.get('unidade') or (col_qtd + 1)
    col_dt    = h.get('data de entrega') or (col_cod + 3)

    for r in range(2, ws.max_row + 1):
        cod = ws.cell(r, col_cod).value
        if cod is None:
            continue
        cod = int(cod)
        seen.setdefault(cod, ws.cell(r, col_desc).value)
        rows.append((
            ws.cell(r, col_ped).value,
            cod,
            ws.cell(r, col_ag).value,
            ws.cell(r, col_fan).value,
            ws.cell(r, col_qtd).value,
            ws.cell(r, col_un).value,
            ws.cell(r, col_dt).value,
            ws.cell(r, col_sit).value,
        ))
    con.execute("DELETE FROM carteira")
    con.executemany(
        "INSERT INTO carteira (pedido, item_codigo, cliente_codigo, cliente_nome, "
        "quantidade, unidade, data_entrega, situacao) VALUES (?,?,?,?,?,?,?,?)",
        rows,
    )
    novos = _queue_unknowns(con, seen, known, "carteira")
    con.commit()
    if own:
        wb.close()
    return {"linhas": len(rows), "novos_itens": novos}


def import_estoque(con, path, sheet="Estoque", snapshot=None, wb=None):
    snapshot = snapshot or date.today().isoformat()
    own = wb is None
    if own:
        wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet] if sheet in wb.sheetnames else wb.worksheets[0]
    known = _known_codes(con)
    seen, rows = {}, []
    for r in range(2, ws.max_row + 1):
        cod = ws.cell(r, 5).value          # E código do item
        if cod is None:
            continue
        cod = int(cod)
        seen.setdefault(cod, ws.cell(r, 1).value)   # A descrição
        rows.append((
            cod,
            ws.cell(r, 2).value,           # B quantidade
            ws.cell(r, 4).value,           # D grupo de estoque
            ws.cell(r, 7).value,           # G definição do item
            ws.cell(r, 8).value,           # H unidade
            ws.cell(r, 9).value,           # I valor unitário
            ws.cell(r, 10).value,          # J valor total
            snapshot,
        ))
    con.execute("DELETE FROM estoque")
    con.executemany(
        "INSERT INTO estoque (item_codigo, quantidade, grupo, definicao, unidade, "
        "valor_unit, valor_total, data_snapshot) VALUES (?,?,?,?,?,?,?,?)",
        rows,
    )
    con.commit()
    if own:
        wb.close()
    return {"linhas": len(rows), "novos_itens": 0}


def import_compras(con, path, sheet="Compras", wb=None):
    own = wb is None
    if own:
        wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet] if sheet in wb.sheetnames else wb.worksheets[0]
    known = _known_codes(con)
    seen, rows = {}, []
    for r in range(2, ws.max_row + 1):
        cod = ws.cell(r, 12).value         # L cód. item
        if cod is None:
            continue
        cod = int(cod)
        seen.setdefault(cod, ws.cell(r, 14).value)  # N descrição
        rows.append((
            ws.cell(r, 2).value,           # B nr. pedido
            cod,
            ws.cell(r, 7).value,           # G fantasia agente (fornecedor)
            ws.cell(r, 8).value,           # H qtde programada
            ws.cell(r, 10).value,          # J qtde recebida
            ws.cell(r, 11).value,          # K qtde a receber
            ws.cell(r, 4).value,           # D dt. emissão
            ws.cell(r, 5).value,           # E dt. entrega
            ws.cell(r, 1).value,           # A status
            ws.cell(r, 17).value,          # Q situação item
        ))
    con.execute("DELETE FROM compras")
    con.executemany(
        "INSERT INTO compras (pedido, item_codigo, fornecedor, qtd_programada, "
        "qtd_recebida, qtd_receber, data_emissao, data_entrega, status, situacao_item) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        rows,
    )
    con.commit()
    if own:
        wb.close()
    return {"linhas": len(rows), "novos_itens": 0}


# Quem hospeda o PCP (o FlowLog) pode dizer que a Carteira vem da API do Mega: função
# sem argumentos que devolve True. Então a planilha da Carteira não apaga a tabela.
CARTEIRA_PELA_API = None


def _carteira_pela_api() -> bool:
    try:
        return bool(CARTEIRA_PELA_API and CARTEIRA_PELA_API())
    except Exception as e:
        print(f"[import_feeds] não consegui ver a fonte da Carteira: {e}")
        return False


def import_all(con, path, wb=None):
    return {
        "carteira": ({"linhas": 0, "novos_itens": 0, "ignorada": "a Carteira vem da API do Mega"}
                     if _carteira_pela_api() else import_carteira(con, path, wb=wb)),
        "estoque": import_estoque(con, path, wb=wb),
        "compras": import_compras(con, path, wb=wb),
    }


def _data_iso(val):
    """Normaliza célula de data (datetime, date, string ISO ou '') para 'YYYY-MM-DD' ou None."""
    if val is None or val == "":
        return None
    return str(val).split(" ")[0].split("T")[0]


def import_ops(con, path, sheet=None, wb=None, assumir_iniciada=False, forcar_pendente_hoje=False):
    """
    Importa OPs de um controle legado em Excel.

    Colunas (linha 1 = cabeçalho, dados a partir da linha 2):
      A=item_codigo  B=nome_item (ignorado, só referência)  C=quantidade
      D=data_início   E=data_laminação      F=realizado_laminação
      G=data_dobra     H=realizado_dobra      I=data_banho
      J=realizado_banho K=finalização (data esperada)

    Regras:
      - Colunas "data_X" vazias significam que a etapa X não se aplica a
        esse item (ex: sem dobra, sem banho).
      - "realizado_X" preenchido = etapa concluída naquela data (gera evento
        'concluido'). Vazio = etapa ainda não alcançada.
      - Se a planilha indica Dobra/Banho mas o cadastro do item (`tem_dobra`)
        não reflete isso, o cadastro é corrigido automaticamente.
      - As datas planejadas também alimentam `op_datas_etapa` (usada nas
        telas de Fila/OPs de Hoje).

    `assumir_iniciada`:
      - False (default): a primeira etapa sem 'realizado' NÃO recebe evento —
        fica pendente/aguardando. Sem nenhum evento = "Não iniciada", e a OP
        continua aparecendo em "OPs de Hoje" até ser iniciada manualmente.
        Use para OPs cujo andamento real é incerto (ex: pode não ter começado).
      - True: a primeira etapa sem 'realizado' recebe evento 'iniciado'
        (data = data_início) — MAS só se for etapa interna (Laminação ou
        Finalização). Etapas externas (Dobra, Banho) NUNCA recebem 'iniciado'
        automático, mesmo com assumir_iniciada=True: ficam sem evento,
        "aguardando envio", e aparecem na fila de Proc. Externos pra
        imprimir a folha e enviar pro terceiro.

    `forcar_pendente_hoje`: ignora TODAS as colunas "realizado" (nenhum
    evento é criado, mesmo que preenchidas) e força a data de início de
    cada OP para hoje. Usado quando se quer que todas as OPs da planilha
    apareçam em "OPs de Hoje", independente do que está nas datas/realizado
    da planilha. Tem prioridade sobre `assumir_iniciada`.
    """
    own = wb is None
    if own:
        wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet] if sheet and sheet in wb.sheetnames else wb.worksheets[0]

    known_itens = {}
    for cod, acabamento, tem_dobra in con.execute("SELECT codigo, acabamento, tem_dobra FROM itens"):
        known_itens[cod] = {"acabamento": acabamento, "tem_dobra": bool(tem_dobra)}

    criados, erros, itens_nao_cadastrados, itens_corrigidos = [], [], set(), set()
    empty_streak = 0

    for r in range(2, ws.max_row + 1):
        cod_raw = ws.cell(r, 1).value
        if cod_raw is None:
            empty_streak += 1
            if empty_streak > 10:
                break
            continue
        empty_streak = 0

        try:
            cod = int(cod_raw)
            quantidade = ws.cell(r, 3).value
            if quantidade is None:
                raise ValueError("quantidade vazia")

            info = known_itens.get(cod)
            if not info:
                itens_nao_cadastrados.add(cod)
                raise ValueError(f"item {cod} não cadastrado")
            acabamento = info["acabamento"]

            data_inicio = _data_iso(ws.cell(r, 4).value)
            data_lam, real_lam = _data_iso(ws.cell(r, 5).value), _data_iso(ws.cell(r, 6).value)
            data_dobra, real_dobra = _data_iso(ws.cell(r, 7).value), _data_iso(ws.cell(r, 8).value)
            data_banho, real_banho = _data_iso(ws.cell(r, 9).value), _data_iso(ws.cell(r, 10).value)
            data_final = _data_iso(ws.cell(r, 11).value)

            if forcar_pendente_hoje:
                from datetime import date
                data_inicio = date.today().isoformat()
                real_lam = real_dobra = real_banho = None
            elif data_inicio is None:
                from datetime import date
                data_inicio = date.today().isoformat()

            tem_dobra_planilha = data_dobra is not None
            if tem_dobra_planilha and not info["tem_dobra"]:
                con.execute("UPDATE itens SET tem_dobra=1 WHERE codigo=?", (cod,))
                known_itens[cod]["tem_dobra"] = True
                itens_corrigidos.add(cod)

            # externo=True => etapa feita por terceiro (Dobra, Banho). Essas
            # NUNCA recebem 'iniciado' automático: sem evento, ficam como
            # "aguardando envio" e aparecem na fila de Proc. Externos pra
            # imprimir a folha e enviar. Só etapas internas (Laminação,
            # Finalização) podem ser marcadas como iniciadas automaticamente.
            etapas = [("Laminação", data_lam, real_lam, False)]
            if tem_dobra_planilha:
                etapas.append(("Dobra", data_dobra, real_dobra, True))
            if data_banho is not None and acabamento:
                etapas.append((acabamento, data_banho, real_banho, True))
            etapas.append(("Finalização", data_final, None, False))

            cur = con.execute(
                "INSERT INTO ordens_producao (item_codigo, quantidade, acabamento, data_criacao, origem) "
                "VALUES (?,?,?,?,?)",
                (cod, quantidade, acabamento, data_inicio, "importado"),
            )
            op_id = cur.lastrowid
            criados.append(op_id)

            # Eventos: 'concluido' para etapas com data de realizado.
            # A primeira etapa sem 'realizado' fica pendente (sem evento) —
            # ou recebe 'iniciado' se assumir_iniciada=True E for etapa interna.
            for nome, _planejado, realizado, externo in etapas[:-1]:
                if realizado:
                    con.execute(
                        "INSERT INTO eventos_etapa (op_id, etapa, sentido, data, origem) VALUES (?,?,?,?,?)",
                        (op_id, nome, "concluido", realizado, "importado"),
                    )
                else:
                    if assumir_iniciada and not externo:
                        con.execute(
                            "INSERT INTO eventos_etapa (op_id, etapa, sentido, data, origem) VALUES (?,?,?,?,?)",
                            (op_id, nome, "iniciado", data_inicio, "importado"),
                        )
                    break
            else:
                # Todas as etapas de processo concluídas: se assumida em
                # andamento, está agora em Finalização.
                if assumir_iniciada:
                    con.execute(
                        "INSERT INTO eventos_etapa (op_id, etapa, sentido, data, origem) VALUES (?,?,?,?,?)",
                        (op_id, "Finalização", "iniciado", data_inicio, "importado"),
                    )

            # Datas planejadas por etapa, pra Fila / OPs de Hoje
            prev_fim = data_inicio
            for nome, planejado, _real, _externo in etapas:
                fim = planejado or prev_fim
                con.execute(
                    "INSERT OR REPLACE INTO op_datas_etapa (op_id, etapa, data_inicio, data_fim) VALUES (?,?,?,?)",
                    (op_id, nome, prev_fim, fim),
                )
                prev_fim = fim

        except Exception as e:
            erros.append({"linha": r, "item_codigo": cod_raw, "erro": str(e)})

    con.commit()
    if own:
        wb.close()
    return {
        "ops_criadas": len(criados),
        "op_ids": criados,
        "erros": erros,
        "itens_nao_cadastrados": sorted(itens_nao_cadastrados),
        "itens_corrigidos_tem_dobra": sorted(itens_corrigidos),
    }
