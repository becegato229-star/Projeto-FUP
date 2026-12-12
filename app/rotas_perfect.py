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
9. Pedidos à vista ficam fora: a condição de pagamento vem do Mega (`condicaoPagamento`); os códigos tratados
   como à vista são escolhidos na tela (chave `perfect_a_vista`). Pedido sem condição conhecida entra.
10. Filtro de revenda: "item de revenda" = item com tipo Revenda no cadastro de itens do PCP. Os itens de
   cada pedido vêm do Mega, das notas de venda e da carteira. Pedido sem item conhecido só aparece em "todos".
A data de entrega é a prometida (`data_entrega_prevista`); a "nova data" negociada depois NÃO entra.
"""
import json
import re
import statistics
import threading
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import List, Optional

import numpy as np
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlmodel import Session, select

from .database import get_session
from .models import Configuracao, ItemFaturado, MegaPedido, NotaFiscalPedido, Pedido, PedidoItem
from .rotas_dashboard import _inicio_periodo
from .fuso import hoje_brasil
from .rotas_novo import exigir_senha

router = APIRouter(prefix="/api/v2/perfect-delivery")

CHAVE_FORA = "perfect_clientes_fora"
# Pedido do Guilherme (arquivo de contexto): valem enquanto ninguém salvar outra lista na tela.
# São trechos do nome (sem maiúsculas/acentos), não nomes inteiros.
CHAVE_A_VISTA = "perfect_a_vista"          # códigos de condição de pagamento tratados como "à vista"
CHAVE_CONDICOES = "perfect_condicoes_ultima"
JANELA_DIAS = 15
STATUS_FATURADOS = ("faturado", "faturadoParcial")
_estado = {"rodando": False}
_trava = threading.Lock()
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


def _e_texto_a_vista(codigo: str) -> bool:
    n = _norm(codigo)
    return "VISTA" in n or n in ("AV", "A V", "AVT")


def codigos_a_vista(session: Session) -> List[str]:
    """Códigos de condição tratados como à vista. Sem lista salva: os que parecem "à vista" pelo texto."""
    c = session.get(Configuracao, CHAVE_A_VISTA)
    if c is not None and c.valor is not None:
        try:
            return [str(x) for x in json.loads(c.valor)]
        except ValueError:
            return []
    cods = {p.condicao_pagamento for p in session.exec(select(Pedido)).all() if p.condicao_pagamento}
    return sorted(x for x in cods if _e_texto_a_vista(x))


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
            "condicao": (p.condicao_pagamento or "").strip(),
            "nf": primeira.nf, "data_nf": primeira.data_faturamento,
            "outras_nfs": sorted((n.nf for n in lista if n is not primeira), key=_num_nf),
            "transportadora": (p.transportadora_nome or "").strip() or (f"Código {p.cod_transportadora}" if p.cod_transportadora else "Sem transportadora"),
        })
    return out


def codigos_revenda() -> set:
    """Códigos marcados como Revenda no cadastro de itens do PCP. Sem PCP disponível: vazio."""
    try:
        from pcp.db import connect
        con = connect()
        try:
            linhas = con.execute("SELECT codigo FROM itens WHERE LOWER(TRIM(tipo)) = 'revenda'").fetchall()
        finally:
            con.close()
    except Exception:
        return set()
    return {str(linha[0]) for linha in linhas}


def itens_por_pedido(session: Session) -> dict:
    """{número do pedido: códigos dos itens}, juntando tudo o que o FlowLog sabe de cada pedido."""
    out = defaultdict(set)
    for numero, codigos in session.exec(select(Pedido.numero_pedido, Pedido.codigos_itens)).all():
        if codigos:
            out[numero].update(codigos.split(","))
    for numero, texto in session.exec(select(MegaPedido.numero_pedido, MegaPedido.itens_json)).all():
        try:
            out[numero].update(str(i["codigo"]) for i in json.loads(texto or "[]") if i.get("codigo") is not None)
        except (ValueError, TypeError, AttributeError):
            continue
    for numero, codigo in session.exec(select(PedidoItem.numero_pedido, PedidoItem.codigo_item)).all():
        if codigo:
            out[numero].add(str(codigo))
    # notas de venda: a planilha não traz o pedido, liga pela NF (a da API já vem com o pedido)
    da_nf = defaultdict(set)
    for n in session.exec(select(NotaFiscalPedido)).all():
        if not n.cancelada:
            da_nf[str(n.nf).strip()].add(n.numero_pedido)
    for nf, numero, codigo in session.exec(select(ItemFaturado.nf, ItemFaturado.numero_pedido, ItemFaturado.codigo_item)).all():
        if not codigo:
            continue
        for p in ([numero] if numero else da_nf.get(str(nf).strip(), ())):
            out[p].add(str(codigo))
    return {k: v for k, v in out.items() if v}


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


def calcular(session: Session, periodo: str = "tudo", uteis: bool = False, hoje: Optional[date] = None,
             revenda: str = "todos") -> dict:
    hoje = hoje or hoje_brasil()
    fora = [_norm(x) for x in clientes_fora(session)]
    ini = None if periodo == "tudo" else _inicio_periodo(periodo, hoje)
    vista = {_norm(c) for c in codigos_a_vista(session)}
    todos, excluidos, a_vista, sem_condicao, sem_itens = [], 0, 0, 0, 0
    de_revenda, itens = set(), {}
    if revenda in ("com", "sem"):
        de_revenda, itens = codigos_revenda(), itens_por_pedido(session)
    for x in _pedidos_faturados(session):
        if ini and x["entrega"] < ini:
            continue
        if x["condicao"] and _norm(x["condicao"]) in vista:
            a_vista += 1
            continue
        if not x["condicao"]:
            sem_condicao += 1
        nome = _norm(x["cliente"])
        if any(f in nome for f in fora):
            excluidos += 1
            continue
        if revenda in ("com", "sem"):
            codigos = itens.get(x["pedido"])
            if not codigos:
                sem_itens += 1
                continue
            if bool(codigos & de_revenda) != (revenda == "com"):
                continue
        x["grupo"] = nome
        x["tipo"] = classificar(diferenca_corridos(x["entrega"], x["data_nf"]))
        todos.append(x)
    dif = lambda x: diferenca_corridos(x["entrega"], x["data_nf"])  # noqa: E731
    return {
        "pedidos": len(todos), "excluidos": excluidos, "a_vista": a_vista, "sem_condicao": sem_condicao, "periodo": periodo, "uteis": uteis,
        "revenda": revenda, "sem_itens": sem_itens, "itens_revenda": len(de_revenda),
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
    revenda: str = Query("todos"),
    session: Session = Depends(get_session),
    _ok: None = Depends(exigir_senha),
):
    return calcular(session, periodo, uteis, revenda=revenda)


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


# ----------------------------------------------------------------------
# Condição de pagamento: lista, escolha do "à vista" e busca do histórico no Mega
# ----------------------------------------------------------------------
def _status_condicoes(session: Session) -> dict:
    c = session.get(Configuracao, CHAVE_CONDICOES)
    try:
        ultima = json.loads(c.valor) if c and c.valor else None
    except ValueError:
        ultima = None
    return {"rodando": _estado["rodando"], "ultima": ultima}


@router.get("/condicoes")
def condicoes(session: Session = Depends(get_session), _ok: None = Depends(exigir_senha)):
    vista = {_norm(c) for c in codigos_a_vista(session)}
    contagem = defaultdict(int)
    nfs = {n.numero_pedido for n in session.exec(select(NotaFiscalPedido)).all() if not n.cancelada and n.data_faturamento}
    sem = 0
    for p in session.exec(select(Pedido)).all():
        if p.numero_pedido not in nfs:
            continue
        if p.condicao_pagamento:
            contagem[p.condicao_pagamento.strip()] += 1
        else:
            sem += 1
    lista = [{"codigo": k, "pedidos": v, "a_vista": _norm(k) in vista} for k, v in sorted(contagem.items(), key=lambda kv: -kv[1])]
    return {"condicoes": lista, "sem_condicao": sem, **_status_condicoes(session)}


class CondicoesVista(BaseModel):
    codigos: List[str]


@router.put("/a-vista")
def gravar_a_vista(dados: CondicoesVista, session: Session = Depends(get_session), _ok: None = Depends(exigir_senha)):
    limpos = sorted({re.sub(r"\s+", " ", str(x)).strip()[:20] for x in dados.codigos if str(x).strip()})
    c = session.get(Configuracao, CHAVE_A_VISTA) or Configuracao(chave=CHAVE_A_VISTA)
    c.valor, c.atualizado_em = json.dumps(limpos, ensure_ascii=False), datetime.utcnow()
    session.add(c)
    session.commit()
    return {"a_vista": limpos}


def _gravar_progresso(engine, dados: dict) -> None:
    with Session(engine) as s:
        c = s.get(Configuracao, CHAVE_CONDICOES) or Configuracao(chave=CHAVE_CONDICOES)
        c.valor, c.atualizado_em = json.dumps(dados, ensure_ascii=False, default=str), datetime.utcnow()
        s.add(c)
        s.commit()


def preencher_condicoes(engine, cliente=None) -> dict:
    """Lê do Mega, em janelas de 15 dias (por data de emissão), os pedidos faturados e faturados em parte
    e grava a condição de pagamento e os códigos dos itens nos pedidos que o FlowLog já tem. Não cria nem apaga pedido."""
    from .megaerp_pedidos import codigos_dos_itens, resumir
    if cliente is None:
        from .megaerp_pedidos import Cliente
        cliente = Cliente()
    with Session(engine) as s:
        emissoes = [p.data_emissao for p in s.exec(select(Pedido)).all() if p.data_emissao]
    if not emissoes:
        return {"ok": True, "gravados": 0, "janelas": 0, "erros": []}
    ini_total, hoje = min(emissoes), hoje_brasil()
    gravados, janelas, erros = 0, 0, []
    ini = ini_total
    while ini <= hoje:
        fim = min(ini + timedelta(days=JANELA_DIAS - 1), hoje)
        t0 = int(datetime(ini.year, ini.month, ini.day).timestamp())
        t1 = int(datetime(fim.year, fim.month, fim.day, 23, 59, 59).timestamp())
        for status in STATUS_FATURADOS:
            try:
                pedidos = cliente.varrer(status, t0, t1)
            except Exception as e:  # uma janela com problema não derruba as outras
                erros.append(f"{status} {ini:%d/%m/%Y}: {str(e)[:80]}")
                continue
            with Session(engine) as s:
                for pd in pedidos:
                    cond = str(pd.get("condicaoPagamento") or "").strip()[:20]
                    ped = s.get(Pedido, str(pd.get("codigo"))) if pd.get("codigo") is not None else None
                    if ped is None:
                        continue
                    codigos = codigos_dos_itens(json.loads(resumir(pd)["itens_json"]))
                    mudou = False
                    if cond and ped.condicao_pagamento != cond:
                        ped.condicao_pagamento, mudou = cond, True
                    if codigos and ped.codigos_itens != codigos:
                        ped.codigos_itens, mudou = codigos, True
                    if mudou:
                        s.add(ped)
                        gravados += 1
                s.commit()
        janelas += 1
        _gravar_progresso(engine, {"andamento": True, "ate": fim.isoformat(), "gravados": gravados, "erros": erros[-5:]})
        ini = fim + timedelta(days=1)
    return {"ok": not erros, "gravados": gravados, "janelas": janelas, "erros": erros[-5:]}


def _rodar_busca(engine) -> None:
    try:
        r = preencher_condicoes(engine)
    except Exception as e:
        r = {"ok": False, "gravados": 0, "erros": [str(e)[:200]]}
    r.update(andamento=False, quando=datetime.utcnow().strftime("%Y-%m-%dT%H:%M"))
    _gravar_progresso(engine, r)
    _estado["rodando"] = False


@router.post("/condicoes/buscar")
def buscar_condicoes(session: Session = Depends(get_session), _ok: None = Depends(exigir_senha)):
    from .database import engine
    with _trava:
        if _estado["rodando"]:
            return {"iniciou": False, **_status_condicoes(session)}
        _estado["rodando"] = True
    threading.Thread(target=_rodar_busca, args=(engine,), daemon=True).start()
    return {"iniciou": True, **_status_condicoes(session)}
