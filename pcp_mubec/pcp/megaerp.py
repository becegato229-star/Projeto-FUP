"""
Integração ao vivo com a API do MegaERP — usada pelo relatório de Vendas
Semanais GE X 3000 (/relatorio/vendas). Busca pedidos de venda diretamente
na API (não usa a tabela local `carteira`, que só é atualizada por
importação de planilha) e agrupa por semana de entrega.

Credenciais vêm de variáveis de ambiente (MEGAERP_USER / MEGAERP_PASS) —
nunca hardcoded aqui. Configure-as antes de rodar o servidor, ex.:

    set MEGAERP_USER=calebe.gabino
    set MEGAERP_PASS=********

Baseado no script stream.py fornecido pelo usuário.
"""
import os
import time
from datetime import datetime, timezone, timedelta

import requests

# API REST nova do MegaERP (antes: http://apimubec.megaerp.online:6718).
# Toda requisição leva o cabeçalho "tenantid" da MUBEC.
_BASE_URL = os.environ.get("MEGAERP_URL", "https://rest.megaerp.online").rstrip("/")
_TENANT_ID = os.environ.get("MEGAERP_TENANT", "2cd019d0-0386-11ed-9028-19d88715bfbb")

_STATUSES = ["aberto", "aprovado", "faturado", "faturadoParcial"]

PRODUTOS = [
    # Cada barra soma os itens GE e BICRO (bicromatizado) do mesmo tamanho; "padroes"
    # são os trechos da descrição do produto no MegaERP que entram na barra.
    {"label": "GE + BICRO 1/4 X 3000",  "cor": "#48D597", "meta": 25000,
     "padroes": ["GE 1/4 X 3000", "BICRO 1/4 X 3000"]},
    {"label": "GE + BICRO 3/8 X 3000",  "cor": "#000000", "meta": 8000,
     "padroes": ["GE 3/8 X 3000", "BICRO 3/8 X 3000"]},
    {"label": "GE + BICRO 5/16 X 3000", "cor": "#717C7D", "meta": 6000,
     "padroes": ["GE 5/16 X 3000", "BICRO 5/16 X 3000"]},
]


def _classificar(desc: str):
    """(rótulo da barra, tipo 'GE'|'BICRO') do item, ou (None, None) se não for 3 m."""
    for p in PRODUTOS:
        for pad in p["padroes"]:
            if pad in desc:
                return p["label"], pad.split(" ")[0]
    return None, None

# Cache curto em memória — evita autenticar + varrer 4 status na API a cada
# refresh da página; os dados de venda não mudam segundo a segundo.
_CACHE_TTL = 300  # 5 minutos
_cache = {"ts": 0.0, "data": None}

# Quem hospeda o PCP (o FlowLog) pode entregar o login guardado nas
# Configurações: função que devolve (usuario, senha). Sem ela, ou se ela não
# tiver login, valem as variáveis de ambiente MEGAERP_USER / MEGAERP_PASS.
CREDENCIAIS = None


def _credenciais() -> tuple:
    if CREDENCIAIS:
        try:
            usuario, senha = CREDENCIAIS() or (None, None)
            if usuario and senha:
                return usuario, senha
        except Exception as e:
            print(f"[megaerp] não li o login das Configurações: {e}")
    return os.environ.get("MEGAERP_USER"), os.environ.get("MEGAERP_PASS")


def _autenticar() -> str:
    user, senha = _credenciais()
    if not user or not senha:
        raise RuntimeError(
            "Login do MegaERP não configurado — cadastre em FlowLog › Configurações › "
            "Backup › Login do MegaERP (ou nas variáveis MEGAERP_USER / MEGAERP_PASS)."
        )
    r = requests.post(
        f"{_BASE_URL}/api/Auth/SignIn",
        json={"userName": user, "password": senha},
        headers={"tenantid": _TENANT_ID},
        timeout=20,
    )
    if r.status_code == 401:
        raise RuntimeError("MegaERP recusou o login (usuário ou senha inválidos) — confira "
                           "o Login do MegaERP nas Configurações do FlowLog.")
    r.raise_for_status()
    token = r.json().get("accessToken")
    if not token:
        raise RuntimeError("MegaERP não retornou accessToken")
    return token


def _buscar_pedidos(token: str, status: str, ini: int, fin: int) -> list:
    url = f"{_BASE_URL}/api/pedidovenda/PedidoVenda/status/{status}/{ini}/{fin}"
    r = requests.get(url, headers={"Authorization": f"Bearer {token}", "tenantid": _TENANT_ID}, timeout=60)
    r.raise_for_status()
    return r.json()


def _buscar_itens_ge_3000(dias: int = 45) -> list[dict]:
    """Varre pedidos abertos/aprovados/faturados dos últimos `dias` dias na
    API do MegaERP e devolve só os itens GE X 3000 (1/4, 3/8, 5/16)."""
    token = _autenticar()

    data_fin = datetime.now(timezone.utc)
    data_ini = data_fin - timedelta(days=dias)
    ini = int(data_ini.timestamp())
    fin = int(data_fin.timestamp())

    itens: list[dict] = []
    for status in _STATUSES:
        for p in _buscar_pedidos(token, status, ini, fin):
            cliente = p.get("cliente") or {}
            for j in (p.get("itens") or []):
                produto = j.get("produto") or {}
                desc = produto.get("descricao") or ""
                label, tipo = _classificar(desc)
                if not label:
                    continue
                entregas = j.get("programacaoEntregas") or []
                data_entrega = entregas[0].get("dataEntrega") if entregas else None
                if not data_entrega:
                    continue
                itens.append({
                    "produto":        label,
                    "tipo":           tipo,
                    "descricao":      desc,
                    "item_codigo":    produto.get("codigo"),
                    "quantidade":     j.get("quantidade") or 0,
                    "pedido":         p.get("codigo"),
                    "cliente_codigo": cliente.get("codigo"),
                    "data_entrega":   data_entrega,
                    "status_pedido":  status,
                })
    return itens


def _nomes_clientes(con, codigos: set[int]) -> dict[int, str]:
    """Best-effort: resolve nome do cliente a partir da tabela local
    `carteira` (só é usada pra exibição no drill-down, não afeta a
    quantidade/agrupamento, que vem 100% ao vivo da API)."""
    if not codigos:
        return {}
    ph = ",".join("?" * len(codigos))
    rows = con.execute(
        f"SELECT DISTINCT cliente_codigo, cliente_nome FROM carteira "
        f"WHERE cliente_codigo IN ({ph}) AND cliente_nome IS NOT NULL",
        tuple(codigos),
    ).fetchall()
    return {cod: nome for cod, nome in rows if nome}


# Quantas semanas já passadas ainda podem aparecer no gráfico (só se tiverem pedido em aberto;
# aí aparecem com todos os pedidos, inclusive os faturados).
SEMANAS_ATRASADAS = 4


def vendas_semanais(con, dias: int = 45) -> tuple[list[dict], dict[str, list[dict]]]:
    """Agrupa os itens buscados AO VIVO na API por semana de entrega
    (segunda–sexta): semana atual em diante + semanas passadas que ainda têm pedido
    em aberto (com todos os pedidos dela, inclusive faturados), marcadas "(atrasada)". Retorna
    (semanas, detalhe) — `detalhe["<segunda-YYYY-MM-DD>|<produto>"]` traz a
    lista de pedidos que compõem aquela barra, para o drill-down no front."""
    itens = _buscar_itens_ge_3000(dias)

    hoje = datetime.now()
    inicio_semana_atual = (hoje - timedelta(days=hoje.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    semanas: dict[str, dict] = {}
    detalhe: dict[str, list] = {}

    for it in itens:
        try:
            dt = datetime.strptime(it["data_entrega"].split(".")[0], "%Y-%m-%dT%H:%M:%S")
        except Exception:
            continue
        inicio = (dt - timedelta(days=dt.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        atrasada = inicio < inicio_semana_atual
        if atrasada:
            # Semana que já passou (até SEMANAS_ATRASADAS para trás): entram todos os pedidos,
            # faturados ou não; depois, a semana só fica se tiver pelo menos um pedido em aberto.
            if inicio < inicio_semana_atual - timedelta(weeks=SEMANAS_ATRASADAS):
                continue
        fim = inicio + timedelta(days=4)
        key = inicio.strftime("%Y-%m-%d")

        if key not in semanas:
            semanas[key] = {
                "key": key,
                "label": f"{inicio.strftime('%d/%m')}-{fim.strftime('%d/%m')}" + (" (atrasada)" if atrasada else ""),
                "ordem": key,
                "atrasada": atrasada,
            }
        semanas[key][it["produto"]] = semanas[key].get(it["produto"], 0) + (it["quantidade"] or 0)

        detalhe.setdefault(f"{key}|{it['produto']}", []).append({
            "pedido":         it["pedido"],
            "cliente_codigo": it["cliente_codigo"],
            "quantidade":     it["quantidade"],
            "data_entrega":   it["data_entrega"].split("T")[0],
            "status":         it["status_pedido"],
            "tipo":           it["tipo"],
        })

    # Semana passada sem nenhum pedido em aberto (tudo faturado) sai do gráfico.
    for key in [k for k, v in semanas.items() if v.get("atrasada")]:
        abertos = any(d["status"] != "faturado"
                      for dk, lista in detalhe.items() if dk.split("|")[0] == key for d in lista)
        if not abertos:
            del semanas[key]
            for dk in [dk for dk in detalhe if dk.split("|")[0] == key]:
                del detalhe[dk]

    nomes = _nomes_clientes(con, {v["cliente_codigo"] for v in itens if v["cliente_codigo"]})
    for lista in detalhe.values():
        for d in lista:
            d["cliente"] = nomes.get(d["cliente_codigo"]) or f"Cliente {d['cliente_codigo']}"

    lista_semanas = sorted(semanas.values(), key=lambda x: x["ordem"])
    for s in lista_semanas:
        for p in PRODUTOS:
            s[p["label"]] = round(s.get(p["label"], 0))

    return lista_semanas, detalhe


def vendas_semanais_cached(con, dias: int = 45):
    """Mesma coisa que vendas_semanais, mas guarda o resultado por até
    5 minutos — evita autenticar + varrer a API do MegaERP a cada F5."""
    now = time.time()
    if _cache["data"] is not None and now - _cache["ts"] < _CACHE_TTL:
        return _cache["data"]
    data = vendas_semanais(con, dias)
    _cache["ts"] = now
    _cache["data"] = data
    return data
