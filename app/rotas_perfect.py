"""v2 — Perfect Delivery: pontualidade do FATURAMENTO (pede a senha de administrador). Só lê dados.

Compara a data de entrega prometida ao cliente com a data da 1ª NF do pedido.
Regras (definidas pelo Guilherme; contexto "Pedidos atrasados e adiantados"):
  1. Unidade de análise = pedido. Com várias NFs vale a primeira (data mais antiga; empate: menor número de NF).
  2. diferença = data da 1ª NF − data de entrega (dias corridos).
  3. Atrasado: diferença >= 1. Adiantado: diferença <= -2 (a NF até 2 dias antes). No prazo: -1, 0.
  4. Dias úteis = segunda a sexta, sem descontar feriados. Atraso em dias úteis conta (entrega, NF];
     antecedência conta (NF, entrega]. A CLASSIFICAÇÃO é sempre em dias corridos; só a contagem mostrada muda.
  5. Prazo dado ao cliente = data de entrega − data de emissão do pedido.
  6. Clientes agrupados pelo nome (filiais com o mesmo nome contam juntas).
  7. Pedido sem NF (em aberto) fica fora. Pedido cancelado fica fora. NF cancelada ou fora da planilha não conta.
  8. Clientes excluídos: lista editável na tela (chave `perfect_clientes_fora`), por trecho do nome;
   sem lista salva vale o padrão `CLIENTES_FORA_PADRAO`.
A data de entrega é a prometida (`data_entrega_prevista`); a "nova data" negociada depois NÃO entra.
"""
import json
import re
import statistics
import unicodedata
from collections import defaultdict
from datetime import date, datetime
from typing import List, Optional

import numpy as np
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlmodel import Session, select

from .database import get_session
from .models import Configuracao, NotaFiscalPedido, Pedido
from .rotas_dashboard import _inicio_periodo
from .fuso import hoje_brasil
from .rotas_novo import exigir_senha

router = APIRouter(prefix="/api/v2/perfect-delivery")

CHAVE_FORA = "perfect_clientes_fora"
# Pedido do Guilherme (arquivo de contexto): valem enquanto ninguém salvar outra lista na tela.
# São trechos do nome (sem maiúsculas/acentos), não nomes inteiros.
CLIENTES_FORA_PADRAO = ["Kingspan", "Isoeste", "Trael", "Itaipu Transformadores"]
ATRASO_MIN = 1          # diferença >= 1 dia corrido
ADIANTADO_MIN = 2       # diferença <= -2 dias corridos
MIN_PEDIDOS_MES = 10    # mês com menos pedidos fica fora da linha
MIN_PEDIDOS_TRANSP = 15
MAX_TRANSP = 6
FAIXAS_PRAZO = ((0, 3, "até 3 dias"), (4, 7, "4–7 dias"), (8, 14, "8–14 dias"), (15, 21, "15–21 dias"), (22, 10**6, "+21 dias"))


def _norm(texto) -> str:
    t = unicodedata.normalize("NFD", str(texto or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", t).strip().upper()


def _num_nf(nf) -> int:
    d = re.sub(r"\D", "", str(nf or ""))
    return int(d) if d else 10**12


def diferenca_corridos(entrega: date, nf: date) -> int:
    return (nf - entrega).days


def classificar(diferenca: int) -> str:
    if diferenca >= ATRASO_MIN:
        return "atrasado"
    if diferenca <= -ADIANTADO_MIN:
        return "adiantado"
    return "no_prazo"


def _busday(inicio: date, fim: date) -> int:
    """Dias úteis (seg–sex, sem feriados) em (inicio, fim]; zero se fim <= inicio."""
    if fim <= inicio:
        return 0
    return int(np.busday_count(np.datetime64(inicio) + 1, np.datetime64(fim) + 1))


def dias_mostrados(tipo: str, entrega: date, nf: date, uteis: bool) -> int:
    """Atraso (tipo=atrasado) ou antecedência (adiantado), em dias corridos ou úteis."""
    if tipo == "atrasado":
        return _busday(entrega, nf) if uteis else (nf - entrega).days
    return _busday(nf, entrega) if uteis else (entrega - nf).days


def clientes_fora(session: Session) -> List[str]:
    c = session.get(Configuracao, CHAVE_FORA)
    if c is None or c.valor is None:
        return list(CLIENTES_FORA_PADRAO)
    try:
        lista = json.loads(c.valor) if c and c.valor else []
    except ValueError:
        lista = []
    return [str(x) for x in lista if str(x).strip()]


def _pedidos_faturados(session: Session) -> list:
    """Um dict por pedido faturado: entrega prometida, emissão, 1ª NF e dados de agrupamento."""
    nfs = defaultdict(list)
    for n in session.exec(select(NotaFiscalPedido)).all():
        if n.cancelada or n.fora_da_planilha or not n.data_faturamento:
            continue
        nfs[n.numero_pedido].append(n)
    out = []
    for p in session.exec(select(Pedido)).all():
        if p.cancelado or p.status == "Cancelado" or not p.data_entrega_prevista:
            continue
        lista = nfs.get(p.numero_pedido)
        if not lista:
            continue
        primeira = min(lista, key=lambda n: (n.data_faturamento, _num_nf(n.nf)))
        out.append({
            "pedido": p.numero_pedido, "cliente": (p.nome_cliente or "").strip() or f"Cliente {p.cod_cliente or '?'}",
            "emissao": p.data_emissao, "entrega": p.data_entrega_prevista,
            "nf": primeira.nf, "data_nf": primeira.data_faturamento,
            "outras_nfs": sorted((n.nf for n in lista if n is not primeira), key=_num_nf),
            "transportadora": (p.transportadora_nome or "").strip() or (f"Código {p.cod_transportadora}" if p.cod_transportadora else "Sem transportadora"),
        })
    return out


def _faixa(valor: int, faixas) -> str:
    for ini, fim, nome in faixas:
        if ini <= valor <= fim:
            return nome
    return faixas[-1][2]


FAIXAS_ATRASO = ((-10**6, 1, "1"), (2, 3, "2–3"), (4, 7, "4–7"), (8, 10**6, "8+"))
FAIXAS_ADIANT = ((-10**6, 2, "2"), (3, 3, "3"), (4, 7, "4–7"), (8, 10**6, "8+"))


def _bloco(tipo: str, todos: list, uteis: bool) -> dict:
    """Resultados de uma aba (atrasados ou adiantados) em cima de todos os pedidos faturados."""
    total = len(todos)
    casos = [x for x in todos if x["tipo"] == tipo]
    for x in casos:
        x["dias"] = dias_mostrados(tipo, x["entrega"], x["data_nf"], uteis)
    dias = [x["dias"] for x in casos]
    faixas_dias = FAIXAS_ATRASO if tipo == "atrasado" else FAIXAS_ADIANT

    por_cliente = defaultdict(lambda: {"total": 0, "casos": []})
    for x in todos:
        por_cliente[x["grupo"]]["total"] += 1
        por_cliente[x["grupo"]].setdefault("nome", x["cliente"])
    for x in casos:
        por_cliente[x["grupo"]]["casos"].append(x)
    clientes = []
    for g, c in por_cliente.items():
        if not c["casos"]:
            continue
        ds = [x["dias"] for x in c["casos"]]
        clientes.append({
            "nome": c["nome"], "qtd": len(c["casos"]), "total": c["total"],
            "pct": round(100 * len(c["casos"]) / c["total"], 1),
            "media": round(sum(ds) / len(ds), 1), "maximo": max(ds),
            "pedidos": sorted(({"pedido": x["pedido"], "nf": x["nf"], "outras_nfs": x["outras_nfs"], "emissao": x["emissao"],
                                "entrega": x["entrega"], "data_nf": x["data_nf"], "dias": x["dias"],
                                "prazo": (x["entrega"] - x["emissao"]).days if x["emissao"] else None,
                                "transportadora": x["transportadora"]} for x in c["casos"]),
                              key=lambda p: (-p["dias"], p["pedido"])),
        })
    clientes.sort(key=lambda c: (-c["qtd"], -c["pct"], c["nome"]))

    por_mes = defaultdict(lambda: [0, 0])
    for x in todos:
        m = por_mes[x["entrega"].strftime("%Y-%m")]
        m[1] += 1
        m[0] += 1 if x["tipo"] == tipo else 0
    meses = [{"mes": k, "pct": round(100 * v[0] / v[1], 1), "qtd": v[0], "total": v[1]} for k, v in sorted(por_mes.items()) if v[1] >= MIN_PEDIDOS_MES]

    por_prazo = []
    for ini, fim, nome in FAIXAS_PRAZO:
        grupo = [x for x in todos if x["emissao"] and ini <= (x["entrega"] - x["emissao"]).days <= fim]
        if grupo:
            q = sum(1 for x in grupo if x["tipo"] == tipo)
            por_prazo.append({"faixa": nome, "pct": round(100 * q / len(grupo), 1), "qtd": q, "total": len(grupo)})

    transp = defaultdict(lambda: [0, 0])
    for x in todos:
        t = transp[x["transportadora"]]
        t[1] += 1
        t[0] += 1 if x["tipo"] == tipo else 0
    grandes = sorted(((k, v) for k, v in transp.items() if v[1] >= MIN_PEDIDOS_TRANSP), key=lambda kv: -kv[1][1])[:MAX_TRANSP]
    nomes_grandes = {k for k, _ in grandes}
    resto = [v for k, v in transp.items() if k not in nomes_grandes]
    por_transp = [{"nome": k, "pct": round(100 * v[0] / v[1], 1), "qtd": v[0], "total": v[1]} for k, v in grandes]
    if resto and sum(v[1] for v in resto):
        q, t = sum(v[0] for v in resto), sum(v[1] for v in resto)
        por_transp.append({"nome": "Outras", "pct": round(100 * q / t, 1), "qtd": q, "total": t})
    por_transp.sort(key=lambda r: -r["pct"])

    maior = max(casos, key=lambda x: (x["dias"], x["pedido"]), default=None)
    topo = clientes[0] if clientes else None
    return {
        "qtd": len(casos),
        "pct": round(100 * len(casos) / total, 1) if total else None,
        "pct_fora": round(100 - 100 * len(casos) / total, 1) if total else None,
        "media": round(sum(dias) / len(dias), 1) if dias else None,
        "mediana": round(statistics.median(dias), 1) if dias else None,
        "maior": {"dias": maior["dias"], "pedido": maior["pedido"], "cliente": maior["cliente"]} if maior else None,
        "cliente_top": {"nome": topo["nome"], "qtd": topo["qtd"], "total": topo["total"]} if topo else None,
        "por_mes": meses,
        "faixas": [{"faixa": n, "qtd": sum(1 for d in dias if ini <= d <= fim)} for ini, fim, n in faixas_dias],
        "por_prazo": por_prazo,
        "por_transportadora": por_transp,
        "top_clientes": [{"nome": c["nome"], "qtd": c["qtd"], "total": c["total"]} for c in clientes[:15]],
        "clientes": clientes,
    }


def calcular(session: Session, periodo: str = "tudo", uteis: bool = False, hoje: Optional[date] = None) -> dict:
    hoje = hoje or hoje_brasil()
    fora = [_norm(x) for x in clientes_fora(session)]
    ini = None if periodo == "tudo" else _inicio_periodo(periodo, hoje)
    todos, excluidos = [], 0
    for x in _pedidos_faturados(session):
        if ini and x["entrega"] < ini:
            continue
        nome = _norm(x["cliente"])
        if any(f in nome for f in fora):
            excluidos += 1
            continue
        x["grupo"] = nome
        x["tipo"] = classificar(diferenca_corridos(x["entrega"], x["data_nf"]))
        todos.append(x)
    dif = lambda x: diferenca_corridos(x["entrega"], x["data_nf"])  # noqa: E731
    return {
        "pedidos": len(todos), "excluidos": excluidos, "periodo": periodo, "uteis": uteis,
        "no_prazo": sum(1 for x in todos if x["tipo"] == "no_prazo"),
        "no_dia": sum(1 for x in todos if dif(x) == 0),
        "um_dia_antes": sum(1 for x in todos if dif(x) == -1),
        "de": min((x["entrega"] for x in todos), default=None),
        "ate": max((x["entrega"] for x in todos), default=None),
        "atrasados": _bloco("atrasado", todos, uteis),
        "adiantados": _bloco("adiantado", todos, uteis),
        "clientes_fora": clientes_fora(session),
    }


@router.get("")
def perfect_delivery(
    periodo: str = Query("tudo"),
    uteis: bool = Query(False),
    session: Session = Depends(get_session),
    _ok: None = Depends(exigir_senha),
):
    return calcular(session, periodo, uteis)


class ClientesFora(BaseModel):
    nomes: List[str]


@router.put("/clientes-fora")
def gravar_clientes_fora(dados: ClientesFora, session: Session = Depends(get_session), _ok: None = Depends(exigir_senha)):
    limpos, vistos = [], set()
    for n in dados.nomes:
        n = re.sub(r"\s+", " ", str(n)).strip()[:80]
        if n and _norm(n) not in vistos:
            vistos.add(_norm(n))
            limpos.append(n)
    c = session.get(Configuracao, CHAVE_FORA) or Configuracao(chave=CHAVE_FORA)
    c.valor, c.atualizado_em = json.dumps(limpos, ensure_ascii=False), datetime.utcnow()
    session.add(c)
    session.commit()
    return {"clientes_fora": limpos}
