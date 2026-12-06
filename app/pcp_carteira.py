"""Etapa 3 (API do Mega) — Carteira do PCP pela API.

O PCP calcula falta, OPs e alertas em cima da tabela `carteira` do `pcp.db`
(pedido, item, cliente, quantidade, unidade, data de entrega, situação), que hoje
é apagada e recarregada a cada planilha da Carteira. Com o interruptor
`mega_fonte_pcp` = "api", ela é reconstruída aqui, a partir do que o FlowLog já
buscou no Mega (`mega_pedido`), às 06:00, 12:30 e 17:00.

Só a `carteira` é tocada. Ordens de produção, vínculos OP↔pedido (`ordens_producao`,
`op_pedidos`), eventos, estoque e cadastro ficam como estão: o vínculo é pelo par
(número do pedido, código do item), que continua igual.

Regras (as da Carteira de hoje):
  - entram pedidos Aprovado (A), Bloqueado (B) e Faturado parcial (R, como "Aprovado");
    Aberto (P) fica de fora, como a planilha faz;
  - pedido Encerrado ou Cancelado no FlowLog (inclusive à mão) fica de fora;
  - item faturado (F) ou cancelado (C) sai; do item parcial vale o que falta faturar
    (quantidade − faturada);
  - data de entrega = a do item.
Segurança: se a carteira nova vier vazia ou com menos da metade das linhas da atual,
a atual é mantida (a menos que alguém peça à mão com o botão).
"""
import json
from datetime import datetime
from typing import Optional

from sqlmodel import Session, select

from .fuso import agora_brasil
from .models import MegaAgente, MegaPedido, Pedido

HORARIOS = ((6, 0), (12, 30), (17, 0))
_CHAVE_SLOT = "pcp_carteira_slot"
_CHAVE_ULTIMA = "pcp_carteira_ultima"
SITUACAO_PCP = {"A": "Aprovado", "B": "Bloqueado", "R": "Aprovado"}
MINIMO_RELATIVO = 0.5
MINIMO_LINHAS_PARA_PROTEGER = 20


def slots_do_dia(dia: datetime) -> list:
    return [dia.replace(hour=h, minute=m, second=0, microsecond=0) for h, m in HORARIOS]


def ultimo_slot(agora: datetime) -> Optional[datetime]:
    passados = [s for s in slots_do_dia(agora) if s <= agora]
    return max(passados) if passados else None


def proximo_slot(agora: datetime) -> datetime:
    from datetime import timedelta
    return min(s for s in slots_do_dia(agora) + slots_do_dia(agora + timedelta(days=1)) if s > agora)


def _inteiro(texto) -> Optional[int]:
    t = str(texto or "").strip().split(".")[0]
    return int(t) if t.isdigit() else None


def montar_linhas(session: Session) -> tuple:
    """(linhas para a `carteira`, {código do item: descrição}) a partir do Mega guardado."""
    nomes = {a.codigo: a.nome for a in session.exec(select(MegaAgente).where(MegaAgente.tipo == "cliente")).all() if a.nome}
    pedidos = session.exec(select(Pedido)).all()
    do_pedido = {p.numero_pedido: p.nome_cliente for p in pedidos if p.nome_cliente}
    # Pedido que o FlowLog já deu por Encerrado (saldo de faturado parcial abandonado) ou Cancelado
    # não é demanda: a planilha da Carteira nunca os trazia.
    fora = {p.numero_pedido for p in pedidos if p.status in ("Encerrado", "Cancelado") or p.cancelado}
    linhas, vistos = [], {}
    for m in session.exec(select(MegaPedido).where(MegaPedido.situacao.in_(list(SITUACAO_PCP)))).all():
        numero = _inteiro(m.numero_pedido)
        if numero is None or m.numero_pedido in fora:
            continue
        try:
            itens = json.loads(m.itens_json or "[]")
        except ValueError:
            continue
        nome = nomes.get(m.cod_cliente) or do_pedido.get(m.numero_pedido)
        for it in itens:
            codigo = _inteiro(it.get("codigo"))
            if codigo is None or it.get("situacao") in ("F", "C"):
                continue
            falta = round(float(it.get("qtd") or 0) - float(it.get("faturada") or 0), 4)
            if falta <= 0:
                continue
            vistos.setdefault(codigo, it.get("descricao"))
            entrega = it.get("entrega")
            linhas.append((numero, codigo, _inteiro(m.cod_cliente), nome, falta, it.get("unidade"),
                           f"{entrega} 00:00:00" if entrega else None, SITUACAO_PCP[m.situacao]))
    linhas.sort(key=lambda l: (l[6] or "9999", l[0], l[1]))
    return linhas, vistos


def reconstruir(session: Session, con=None, forcar: bool = False) -> dict:
    """Troca o conteúdo da `carteira` do PCP. Levanta ValueError se a proteção segurar."""
    from pcp.db import connect
    from pcp.import_feeds import _known_codes, _queue_unknowns
    linhas, vistos = montar_linhas(session)
    proprio = con is None
    con = con or connect()
    try:
        antes = con.execute("SELECT COUNT(*) FROM carteira").fetchone()[0]
        if not linhas:
            raise ValueError("O Mega guardado não tem nenhum item em aberto; a carteira do PCP foi mantida.")
        if not forcar and antes >= MINIMO_LINHAS_PARA_PROTEGER and len(linhas) < antes * MINIMO_RELATIVO:
            raise ValueError(f"A carteira nova teria {len(linhas)} linhas contra {antes} de agora; mantida a atual por segurança.")
        known = _known_codes(con)
        con.execute("DELETE FROM carteira")
        con.executemany("INSERT INTO carteira (pedido, item_codigo, cliente_codigo, cliente_nome, quantidade, "
                        "unidade, data_entrega, situacao) VALUES (?,?,?,?,?,?,?,?)", linhas)
        novos = _queue_unknowns(con, vistos, known, "carteira")
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        if proprio:
            con.close()
    return {"linhas": len(linhas), "pedidos": len({l[0] for l in linhas}), "antes": antes, "novos_itens": novos}


def _cfg(session: Session, chave: str) -> Optional[str]:
    from .megaerp_pedidos import _ler_cfg
    return _ler_cfg(session, chave)


def _guardar_ultima(session: Session, dados: dict) -> None:
    from .megaerp_pedidos import _salvar_cfg
    dados["quando"] = agora_brasil().strftime("%Y-%m-%dT%H:%M")
    _salvar_cfg(session, _CHAVE_ULTIMA, json.dumps(dados, ensure_ascii=False))


def ultima(session: Session) -> Optional[dict]:
    texto = _cfg(session, _CHAVE_ULTIMA)
    return json.loads(texto) if texto else None


def rodada_do_horario(engine, agora: Optional[datetime] = None, con=None) -> Optional[dict]:
    """Roda se a fonte for a API, se o último horário (06:00, 12:30, 17:00) ainda não foi coberto
    e se já houve uma busca do Mega bem-sucedida depois dele."""
    from . import megaerp_aplicar as ap
    agora = agora or agora_brasil().replace(tzinfo=None)
    slot = ultimo_slot(agora)
    if slot is None:
        return None
    marca = slot.strftime("%Y-%m-%d %H:%M")
    with Session(engine) as session:
        if not ap.api_manda(session, "pcp") or (_cfg(session, _CHAVE_SLOT) or "") >= marca:
            return None
        try:
            busca = json.loads(_cfg(session, "mega_busca_ultima") or "{}")
        except ValueError:
            busca = {}
        if not busca.get("ok") or (busca.get("quando") or "") < slot.strftime("%Y-%m-%dT%H:%M"):
            return None            # espera a busca do Mega deste horário terminar
        try:
            dados = dict(reconstruir(session, con), ok=True, erro=None, por="automático")
        except Exception as e:
            dados = {"ok": False, "erro": str(e)[:300], "por": "automático"}
        _guardar_ultima(session, dados)
        if dados["ok"]:
            from .megaerp_pedidos import _salvar_cfg
            _salvar_cfg(session, _CHAVE_SLOT, marca)
        return dados
