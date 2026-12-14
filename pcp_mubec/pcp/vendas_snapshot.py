"""
Cópia guardada do relatório de Vendas Semanais (GE X 3000).

A página /relatorio/vendas nunca consulta a API do MegaERP — ela só lê a
última consulta bem-sucedida, guardada no banco (tabela `vendas_snapshot`).
Quem consulta a API é o agendador abaixo, nestes horários (hora local):

    • 08:00 e 18:00, todos os dias;
    • de 20 em 20 minutos entre 08:00 e 17:00.

Se a consulta de um horário falhar (timeout etc.), a cópia antiga continua
sendo exibida e a consulta é repetida a cada minuto até dar certo.
"""
import asyncio
import json
from datetime import datetime, timedelta

from pcp.db import connect

INTERVALO_MIN = 20
JANELA_INI = (8, 0)     # primeira consulta do dia
JANELA_FIM = (17, 0)    # última consulta da janela de 20 em 20 min
CONSULTA_FINAL = (18, 0)
RETRY_SEGUNDOS = 60
TICK_SEGUNDOS = 15

_estado = {"atualizando": False, "proxima_tentativa": None}


def _garantir_tabela(con):
    con.execute(
        """CREATE TABLE IF NOT EXISTS vendas_snapshot (
               id INTEGER PRIMARY KEY CHECK (id = 1),
               dados TEXT, atualizado_em TEXT, slot_coberto TEXT,
               ultimo_erro TEXT, erro_em TEXT)"""
    )


def slots_do_dia(dia: datetime) -> list[datetime]:
    base = dia.replace(hour=0, minute=0, second=0, microsecond=0)
    t = base.replace(hour=JANELA_INI[0], minute=JANELA_INI[1])
    fim = base.replace(hour=JANELA_FIM[0], minute=JANELA_FIM[1])
    slots = []
    while t <= fim:
        slots.append(t)
        t += timedelta(minutes=INTERVALO_MIN)
    slots.append(base.replace(hour=CONSULTA_FINAL[0], minute=CONSULTA_FINAL[1]))
    return slots


def ultimo_slot(agora: datetime) -> datetime:
    """Horário agendado mais recente que já passou (hoje ou ontem)."""
    candidatos = slots_do_dia(agora - timedelta(days=1)) + slots_do_dia(agora)
    return max(s for s in candidatos if s <= agora)


def proximo_slot(agora: datetime) -> datetime:
    candidatos = slots_do_dia(agora) + slots_do_dia(agora + timedelta(days=1))
    return min(s for s in candidatos if s > agora)


def _ler_linha(con):
    _garantir_tabela(con)
    return con.execute(
        "SELECT dados, atualizado_em, slot_coberto, ultimo_erro, erro_em FROM vendas_snapshot WHERE id=1"
    ).fetchone()


def ler(agora: datetime | None = None) -> dict:
    """Resposta da API: cópia guardada (sem consultar o MegaERP)."""
    from pcp.megaerp import PRODUTOS
    agora = agora or datetime.now()
    con = connect()
    try:
        linha = _ler_linha(con)
    finally:
        con.close()

    resp = {
        "produtos": PRODUTOS,
        "semanas": None,
        "detalhe": {},
        "atualizado_em": None,
        "ultimo_erro": None,
        "erro_em": None,
        "atualizando": _estado["atualizando"],
        "proxima_consulta": proximo_slot(agora).strftime("%Y-%m-%d %H:%M"),
    }
    if not linha:
        return resp
    dados, atualizado_em, _slot, erro, erro_em = linha
    resp.update(atualizado_em=atualizado_em, ultimo_erro=erro, erro_em=erro_em)
    if dados:
        d = json.loads(dados)
        # Semanas que já passaram (a cópia pode ser de sexta à noite) saem na hora
        seg_atual = (agora - timedelta(days=agora.weekday())).strftime("%Y-%m-%d")
        # Semanas passadas ficam se a consulta as marcou (têm pedido em aberto, até 4 semanas para trás).
        atrasadas = {x["key"] for x in d["semanas"] if x.get("atrasada")}
        manter = lambda k: k >= seg_atual or k in atrasadas
        resp["semanas"] = [s for s in d["semanas"] if manter(s["key"])]
        resp["detalhe"] = {k: v for k, v in d["detalhe"].items() if manter(k.split("|")[0])}
    return resp


def _assinatura() -> list:
    """Produtos que a cópia guardada cobre; se a lista mudar, a cópia fica defasada."""
    from pcp.megaerp import PRODUTOS
    # A consulta inclui semanas passadas que ainda têm pedido em aberto (com os faturados delas);
    # mudar isto faz o agendador refazer a consulta logo após o deploy.
    return [p["label"] for p in PRODUTOS] + ["+atrasadas-com-aberto"]


def _consultar_e_guardar(slot: datetime) -> bool:
    """Consulta o MegaERP (bloqueante). True se deu certo e a cópia foi trocada."""
    from pcp.megaerp import vendas_semanais
    agora = datetime.now()
    con = connect()
    try:
        _garantir_tabela(con)
        try:
            semanas, detalhe = vendas_semanais(con)
        except Exception as e:
            con.execute(
                "INSERT INTO vendas_snapshot (id, ultimo_erro, erro_em) VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET ultimo_erro=excluded.ultimo_erro, erro_em=excluded.erro_em",
                (str(e)[:500], agora.strftime("%Y-%m-%d %H:%M:%S")),
            )
            con.commit()
            return False
        con.execute(
            "INSERT INTO vendas_snapshot (id, dados, atualizado_em, slot_coberto, ultimo_erro, erro_em) "
            "VALUES (1, ?, ?, ?, NULL, NULL) "
            "ON CONFLICT(id) DO UPDATE SET dados=excluded.dados, atualizado_em=excluded.atualizado_em, "
            "slot_coberto=excluded.slot_coberto, ultimo_erro=NULL, erro_em=NULL",
            (json.dumps({"semanas": semanas, "detalhe": detalhe, "assinatura": _assinatura()}),
             agora.strftime("%Y-%m-%d %H:%M:%S"), slot.strftime("%Y-%m-%d %H:%M")),
        )
        con.commit()
        return True
    finally:
        con.close()


async def agendador():
    """Loop em segundo plano. A cada tick vê se o último horário agendado já
    foi coberto por uma consulta bem-sucedida; se não, consulta (e, em caso
    de falha, tenta de novo em RETRY_SEGUNDOS). Cobre também o caso do
    servidor ter ficado desligado: ao subir, atualiza se estiver defasado."""
    while True:
        try:
            agora = datetime.now()
            slot = ultimo_slot(agora)
            con = connect()
            try:
                linha = _ler_linha(con)
            finally:
                con.close()
            coberto = linha[2] if linha else None
            pendente = coberto is None or coberto < slot.strftime("%Y-%m-%d %H:%M")
            if not pendente:  # mudou a lista de produtos? consulta de novo já
                try:
                    pendente = json.loads(linha[0] or "{}").get("assinatura") != _assinatura()
                except Exception:
                    pendente = True
            prox = _estado["proxima_tentativa"]
            if pendente and (prox is None or agora >= prox):
                _estado["atualizando"] = True
                try:
                    ok = await asyncio.to_thread(_consultar_e_guardar, slot)
                finally:
                    _estado["atualizando"] = False
                _estado["proxima_tentativa"] = None if ok else datetime.now() + timedelta(seconds=RETRY_SEGUNDOS)
        except Exception as e:  # o loop nunca pode morrer
            print(f"[vendas_snapshot] erro no agendador: {e}")
        await asyncio.sleep(TICK_SEGUNDOS)
