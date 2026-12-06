"""v2 (06/12) — API do MegaERP, etapa 2: a API vira a fonte dos pedidos.

Três grupos, cada um com o seu interruptor (Configurações › API do Mega).
Desligado = nada muda: a API só guarda (etapa 1) e as planilhas mandam.
  2a  campos simples: situação, emissão, cliente, transportadora, vendedor, Estado,
      data de entrega, OE, cancelamento;
  2b  NFs e data de faturamento (a data "Entregue em" é digitada à mão);
  2c  itens do pedido e itens faturados (Dashboard).

Regras que valem para os três:
- nada é apagado; o que a API não traz fica como está;
- o que alguém digitou (nova data, "aguardando cliente", cancelamento manual,
  "Entregue em", canhoto) nunca é sobrescrito;
- com o grupo ligado, as planilhas continuam sendo aceitas, mas só preenchem o que está vazio;
- desligar o interruptor volta as planilhas a mandarem, sem perder nada.
"""
import json
import os
from datetime import date, datetime
from typing import Iterable, Optional

from sqlalchemy import or_
from sqlmodel import Session, select

from .fuso import agora_brasil, hoje_brasil
from .models import (Configuracao, ItemFaturado, MegaAgente, MegaPedido, NotaFiscalPedido, Pedido, PedidoItem)

GRUPOS = ("2a", "2b", "2c", "pcp")
AGENTE_VALIDADE_DIAS = 30
SITUACAO_PLANILHA = {"A": "Aprovado", "B": "Bloqueado", "F": "Faturado total", "C": "Cancelado",
                     "R": "Faturado parcial", "P": "Aberto"}
# O campo "uf" do FlowLog guarda o NOME do estado (como vem do Dashboard de vendas), não a sigla.
UF_DO_IBGE = {"11": "Rondônia", "12": "Acre", "13": "Amazonas", "14": "Roraima", "15": "Pará", "16": "Amapá",
              "17": "Tocantins", "21": "Maranhão", "22": "Piauí", "23": "Ceará", "24": "Rio Grande do Norte",
              "25": "Paraíba", "26": "Pernambuco", "27": "Alagoas", "28": "Sergipe", "29": "Bahia",
              "31": "Minas Gerais", "32": "Espírito Santo", "33": "Rio de Janeiro", "35": "São Paulo",
              "41": "Paraná", "42": "Santa Catarina", "43": "Rio Grande do Sul", "50": "Mato Grosso do Sul",
              "51": "Mato Grosso", "52": "Goiás", "53": "Distrito Federal"}


# ----------------------------------------------------------------------
# Interruptores e CNPJ (ficam no banco; nunca no código)
# ----------------------------------------------------------------------
def _cfg(session: Session, chave: str) -> Optional[str]:
    c = session.get(Configuracao, chave)
    return c.valor if c else None


def _salvar(session: Session, chave: str, valor: Optional[str], por: Optional[str] = None) -> None:
    c = session.get(Configuracao, chave) or Configuracao(chave=chave)
    c.valor, c.atualizado_em, c.atualizado_por = valor, datetime.utcnow(), por
    session.add(c)
    session.commit()


def api_manda(session: Session, grupo: str) -> bool:
    """True se o grupo (2a, 2b, 2c ou pcp) está com a API como fonte."""
    return _cfg(session, f"mega_fonte_{grupo}") == "api"


def fontes(session: Session) -> dict:
    return {g: ("api" if api_manda(session, g) else "planilha") for g in GRUPOS}


def definir_fonte(session: Session, grupo: str, fonte: str, por: Optional[str] = None) -> None:
    if grupo not in GRUPOS or fonte not in ("api", "planilha"):
        raise ValueError("Grupo ou fonte inválidos.")
    _salvar(session, f"mega_fonte_{grupo}", fonte, por)


def cnpj_da_empresa(session: Session) -> Optional[str]:
    """CNPJ da MUBEC (só números) usado nas consultas de cliente, transportadora e vendedor."""
    bruto = _cfg(session, "megaerp_cnpj") or os.environ.get("MEGAERP_CNPJ") or ""
    digitos = "".join(ch for ch in bruto if ch.isdigit())
    return digitos if len(digitos) == 14 else None


# ----------------------------------------------------------------------
# Agentes (nome fantasia e Estado)
# ----------------------------------------------------------------------
def garantir_agentes(session: Session, cliente, cnpj: str, dados: dict, vistos: set) -> None:
    """Consulta (uma vez por rodada e no máximo uma vez por mês) o nome de cliente,
    transportadora e vendedor do pedido. Falha aqui nunca derruba a busca do pedido."""
    for tipo, campo in (("cliente", "cod_cliente"), ("transportadora", "cod_transportadora"),
                        ("representante", "cod_representante")):
        codigo = dados.get(campo)
        if not codigo or (tipo, codigo) in vistos:
            continue
        vistos.add((tipo, codigo))
        try:
            ag = session.get(MegaAgente, (tipo, codigo))
            if ag and ag.atualizado_em and (datetime.utcnow() - ag.atualizado_em).days < AGENTE_VALIDADE_DIAS:
                continue
            info = cliente.agente(tipo, codigo, cnpj)
            if info is None:
                continue
            ag = ag or MegaAgente(tipo=tipo, codigo=codigo)
            ag.nome = info["nome"] or ag.nome
            ag.ibge = info["ibge"] or ag.ibge
            ag.uf = UF_DO_IBGE.get((ag.ibge or "")[:2]) or ag.uf
            ag.atualizado_em = datetime.utcnow()
            session.add(ag)
            session.commit()
        except Exception:
            session.rollback()


def _agentes(session: Session) -> dict:
    return {(a.tipo, a.codigo): a for a in session.exec(select(MegaAgente)).all()}


def _municipio_por_cliente(session: Session) -> dict:
    """Município que o FlowLog já conhece de cada cliente (pedidos e NFs anteriores)."""
    mapa: dict = {}
    for cod, mun in session.exec(select(Pedido.cod_cliente, Pedido.municipio)
                                 .where(Pedido.municipio != None, Pedido.cod_cliente != None)).all():  # noqa: E711
        if cod and mun:
            mapa[str(cod)] = mun
    for cod, mun in session.exec(select(ItemFaturado.cod_cliente, ItemFaturado.municipio)
                                 .where(ItemFaturado.municipio != None, ItemFaturado.cod_cliente != None,  # noqa: E711
                                        or_(ItemFaturado.origem == None, ItemFaturado.origem != "api"))).all():  # noqa: E711
        if cod and mun:
            mapa[str(cod)] = mun
    return mapa


# ----------------------------------------------------------------------
# 2a — campos simples do pedido
# ----------------------------------------------------------------------
def _mudar(obj, campo: str, valor) -> bool:
    if valor is None or getattr(obj, campo) == valor:
        return False
    setattr(obj, campo, valor)
    return True


def _mega_pedidos(session: Session, numeros: Optional[Iterable[str]]) -> list:
    consulta = select(MegaPedido).where(MegaPedido.consultado_em != None)  # noqa: E711
    linhas = session.exec(consulta).all()
    if numeros is not None:
        alvo = set(numeros)
        linhas = [m for m in linhas if m.numero_pedido in alvo]
    return linhas


def aplicar_2a(session: Session, numeros: Optional[Iterable[str]] = None) -> int:
    """Grava no pedido o que a API trouxe. Devolve quantos pedidos mudaram."""
    from .importer import _tipo_entrega_from_cod
    agentes = _agentes(session)
    municipios = _municipio_por_cliente(session)
    mudaram = 0
    for m in _mega_pedidos(session, numeros):
        p = session.get(Pedido, m.numero_pedido)
        novo = p is None
        if novo:
            p = Pedido(numero_pedido=m.numero_pedido)
        mudou = novo
        mudou |= _mudar(p, "situacao_erp", SITUACAO_PLANILHA.get(m.situacao or ""))
        mudou |= _mudar(p, "data_emissao", m.data_emissao)
        mudou |= _mudar(p, "cod_cliente", m.cod_cliente)
        if m.cod_transportadora:
            mudou |= _mudar(p, "cod_transportadora", m.cod_transportadora)
            mudou |= _mudar(p, "tipo_entrega", _tipo_entrega_from_cod(m.cod_transportadora))
        # OE: se o pedido já tem uma das OEs do Mega, fica; senão, a primeira
        oes = [x for x in (m.oe or "").split(",") if x]
        if oes and p.numero_oe not in oes:
            mudou |= _mudar(p, "numero_oe", oes[0])
        # data de entrega: com item em aberto, a do Mega manda; pedido todo faturado
        # guarda a última data vista (só preenche se estiver vazia)
        if m.data_entrega and (m.situacao in ("A", "B", "P", "R") or p.data_entrega_prevista is None):
            mudou |= _mudar(p, "data_entrega_prevista", m.data_entrega)
        ag_cli = agentes.get(("cliente", m.cod_cliente or ""))
        if ag_cli:
            mudou |= _mudar(p, "nome_cliente", ag_cli.nome)
            mudou |= _mudar(p, "uf", UF_DO_IBGE.get((ag_cli.ibge or "")[:2]) or ag_cli.uf)
        ag_rep = agentes.get(("representante", m.cod_representante or ""))
        if ag_rep:
            mudou |= _mudar(p, "vendedor", ag_rep.nome)
        ag_tr = agentes.get(("transportadora", m.cod_transportadora or ""))
        if ag_tr:
            mudou |= _mudar(p, "transportadora_nome", ag_tr.nome)
        if not p.municipio and m.cod_cliente and municipios.get(m.cod_cliente):
            p.municipio = municipios[m.cod_cliente]
            mudou = True
        # cancelamento: C no Mega cancela (marcado "Mega"); cancelamento manual não é mexido
        if m.situacao == "C" and not p.cancelado:
            p.cancelado, p.cancelado_por = True, "Mega"
            p.motivo_cancelamento = p.motivo_cancelamento or "Cancelado no Mega"
            p.data_cancelamento = p.data_cancelamento or hoje_brasil()
            mudou = True
        elif m.situacao != "C" and p.cancelado and p.cancelado_por == "Mega":
            p.cancelado, p.cancelado_por, p.motivo_cancelamento, p.data_cancelamento = False, None, None, None
            mudou = True
        if mudou:
            p.updated_at = datetime.utcnow()
            session.add(p)
            mudaram += 1
    session.commit()
    return mudaram


# ----------------------------------------------------------------------
# 2b — NFs e faturamento
# ----------------------------------------------------------------------
def _data(texto) -> Optional[date]:
    try:
        return datetime.strptime(str(texto)[:10], "%Y-%m-%d").date() if texto else None
    except ValueError:
        return None


def aplicar_2b(session: Session, numeros: Optional[Iterable[str]] = None) -> int:
    """NFs do pedido pela API. Canhoto e "Entregue em" nunca são mexidos.
    NF que a API deixou de trazer fica marcada "fora" (nunca apagada) — só quando a API
    trouxe pelo menos uma NF, e nunca se a NF já tem canhoto."""
    mudaram = 0
    for m in _mega_pedidos(session, numeros):
        nfs_api = json.loads(m.nfs_json) if m.nfs_json else [{"numero": int(n)} for n in (m.nfs or "").split(",") if n.isdigit()]
        if not nfs_api:
            continue
        existentes = {n.nf: n for n in session.exec(
            select(NotaFiscalPedido).where(NotaFiscalPedido.numero_pedido == m.numero_pedido)).all()}
        vistas = set()
        for nf in nfs_api:
            numero = str(nf["numero"])
            vistas.add(numero)
            fat = _data(nf.get("saida")) or _data(nf.get("emissao"))
            nota = existentes.get(numero)
            if nota is None:
                nota = NotaFiscalPedido(numero_pedido=m.numero_pedido, nf=numero, origem="api")
                session.add(nota)
                mudaram += 1
            if fat and nota.data_faturamento != fat:
                nota.data_faturamento = fat
                mudaram += 1
            if nota.fora_da_planilha:
                nota.fora_da_planilha = False
                mudaram += 1
            nota.atualizado_em = datetime.utcnow()
        for numero, nota in existentes.items():
            if numero not in vistas and not nota.fora_da_planilha and not nota.cancelada and not nota.canhoto:
                nota.fora_da_planilha = True
                nota.atualizado_em = datetime.utcnow()
                session.add(nota)
                mudaram += 1
    session.commit()
    return mudaram


def registrar_entrega(session: Session, numero_pedido: str, nf: str, quando: Optional[date], por: Optional[str]) -> NotaFiscalPedido:
    """"Entregue em" digitado no detalhe do pedido, em cada NF. Vazio = limpa."""
    nota = session.exec(select(NotaFiscalPedido).where(
        NotaFiscalPedido.numero_pedido == numero_pedido, NotaFiscalPedido.nf == nf)).first()
    if nota is None:
        raise LookupError("NF não encontrada neste pedido.")
    nota.data_entrega = quando
    nota.entregue_por = por if quando else None
    nota.entregue_registro_em = datetime.utcnow() if quando else None
    nota.atualizado_em = datetime.utcnow()
    session.add(nota)
    session.commit()
    return nota


# ----------------------------------------------------------------------
# 2c — itens do pedido e itens faturados
# ----------------------------------------------------------------------
def aplicar_2c(session: Session, numeros: Optional[Iterable[str]] = None) -> int:
    agentes = _agentes(session)
    municipios = _municipio_por_cliente(session)
    mudaram = 0
    for m in _mega_pedidos(session, numeros):
        itens = json.loads(m.itens_json) if m.itens_json else []
        if not itens:
            continue
        # --- itens do pedido (origem "api"); o que sumiu da API fica guardado, fora da carteira
        antigos = {i.linha: i for i in session.exec(select(PedidoItem).where(
            PedidoItem.numero_pedido == m.numero_pedido, PedidoItem.origem == "api")).all()}
        vistos = set()
        for it in itens:
            linha = int(it.get("seq") or 0)
            vistos.add(linha)
            item = antigos.get(linha) or PedidoItem(numero_pedido=m.numero_pedido, origem="api", linha=linha)
            item.codigo_item = str(it["codigo"]) if it.get("codigo") is not None else None
            item.descricao = it.get("descricao") or item.descricao
            item.unidade = it.get("unidade") or item.unidade
            item.quantidade = it.get("qtd")
            item.data_entrega = _data(it.get("entrega"))
            item.situacao_item = it.get("situacao")
            item.na_carteira = it.get("situacao") not in ("F", "C") and m.situacao != "C"
            item.atualizado_em = datetime.utcnow()
            session.add(item)
            mudaram += 1
        for linha, item in antigos.items():
            if linha not in vistos and item.na_carteira:
                item.na_carteira = False
                session.add(item)
        # --- itens faturados: total do pedido, sem separar por NF
        nfs = json.loads(m.nfs_json) if m.nfs_json else []
        datas = sorted(d for d in (_data(n.get("saida")) or _data(n.get("emissao")) for n in nfs) if d)
        if not nfs or not datas:
            continue
        nf_ref = str(sorted(nfs, key=lambda n: (_data(n.get("saida")) or _data(n.get("emissao")) or date.max))[0]["numero"])
        cli = agentes.get(("cliente", m.cod_cliente or ""))
        rep = agentes.get(("representante", m.cod_representante or ""))
        for it in itens:
            seq = 1000 + int(it.get("seq") or 0)       # não colide com as linhas da planilha (NF + seq)
            fat = it.get("faturada") or 0
            linha_f = session.exec(select(ItemFaturado).where(ItemFaturado.nf == nf_ref, ItemFaturado.seq == seq)).first()
            if linha_f is None and not fat:
                continue
            linha_f = linha_f or ItemFaturado(nf=nf_ref, seq=seq)
            linha_f.origem, linha_f.numero_pedido = "api", m.numero_pedido
            linha_f.data_emissao = datas[0]
            linha_f.codigo_item = str(it["codigo"]) if it.get("codigo") is not None else None
            linha_f.descricao, linha_f.unidade = it.get("descricao"), it.get("unidade")
            linha_f.quantidade = fat
            linha_f.valor_unitario = it.get("valor_unit") or 0
            # valor igual ao do Dashboard de vendas (com impostos, como a planilha traz): o total do item
            # no Mega proporcional ao que já foi faturado; sem ele, quantidade faturada x valor unitário
            if it.get("valor_total_item") and it.get("qtd"):
                linha_f.valor_total = round(it["valor_total_item"] * fat / it["qtd"], 2)
            else:
                linha_f.valor_total = round(fat * (it.get("valor_unit") or 0), 2)
            linha_f.cod_cliente, linha_f.nome_cliente = m.cod_cliente, (cli.nome if cli else None)
            linha_f.cod_representante, linha_f.nome_representante = m.cod_representante, (rep.nome if rep else None)
            linha_f.uf = (UF_DO_IBGE.get((cli.ibge or "")[:2]) or cli.uf) if cli else None
            linha_f.municipio = municipios.get(m.cod_cliente or "")
            linha_f.atualizado_em = datetime.utcnow()
            session.add(linha_f)
            mudaram += 1
    session.commit()
    return mudaram


def nfs_cobertas_pela_api(session: Session) -> set:
    """Com o 2c ligado: NFs de pedidos cujos itens faturados vêm da API. As linhas da
    planilha dessas NFs não entram nas telas (senão contava duas vezes)."""
    if not api_manda(session, "2c"):
        return set()
    pedidos = {p for p in session.exec(select(ItemFaturado.numero_pedido).where(ItemFaturado.origem == "api")).all() if p}
    if not pedidos:
        return set()
    return {n.nf for n in session.exec(select(NotaFiscalPedido).where(NotaFiscalPedido.numero_pedido.in_(list(pedidos)))).all()}


def pedidos_com_itens_api(session: Session) -> set:
    """Com o 2c ligado: pedidos cujos itens vêm da API. Os itens da Carteira desses pedidos
    não valem (a API é a fonte). Desligado: conjunto vazio."""
    if not api_manda(session, "2c"):
        return set()
    return set(session.exec(select(PedidoItem.numero_pedido).where(PedidoItem.origem == "api")).all())


def itens_validos(session: Session, itens: list) -> list:
    """Tira da lista os itens que não devem aparecer: os "api" quando o 2c está desligado e
    os da Carteira dos pedidos que já têm itens da API."""
    ligado = api_manda(session, "2c")
    api = pedidos_com_itens_api(session) if ligado else set()
    return [i for i in itens if (i.origem == "api" and ligado) or (i.origem != "api" and i.numero_pedido not in api)]


def itens_faturados_validos(session: Session, nfs: Optional[Iterable[str]] = None) -> list:
    """Itens faturados para as telas: no lugar das linhas da planilha de uma NF coberta
    pela API entram as linhas da API (total do pedido)."""
    consulta = select(ItemFaturado)
    if nfs is not None:
        consulta = consulta.where(ItemFaturado.nf.in_(list(nfs)))
    todos = session.exec(consulta).all()
    cobertas = nfs_cobertas_pela_api(session)
    if not cobertas:
        return [i for i in todos if i.origem != "api" or api_manda(session, "2c")]
    return [i for i in todos if i.origem == "api" or i.nf not in cobertas]


# ----------------------------------------------------------------------
# Chamado depois de cada rodada de busca e ao ligar um interruptor
# ----------------------------------------------------------------------
def aplicar_fontes(session: Session, numeros: Optional[Iterable[str]] = None) -> dict:
    """Aplica os grupos ligados e recalcula status e atrasos. Grupos desligados não fazem nada."""
    from .importer import recalcular_status_e_atrasos
    numeros = list(numeros) if numeros is not None else None
    resultado = {}
    if api_manda(session, "2a"):
        resultado["2a"] = aplicar_2a(session, numeros)
    if api_manda(session, "2b"):
        resultado["2b"] = aplicar_2b(session, numeros)
    if api_manda(session, "2c"):
        resultado["2c"] = aplicar_2c(session, numeros)
    if any(resultado.values()):
        recalcular_status_e_atrasos(session)
    return resultado
