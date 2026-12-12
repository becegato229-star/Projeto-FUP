"""v2 (04/12) — API do MegaERP, etapa 1: MODO COMPARAÇÃO.

Busca os pedidos de venda direto no MegaERP, guarda o que veio na tabela
`mega_pedido` e compara com os pedidos que vieram das planilhas. NADA na
tabela `pedido` é alterado aqui: a etapa 1 só mostra as diferenças.

Quando busca (hora de Brasília):
  - 06:00: 50 números à frente do último pedido conhecido;
  - de 30 em 30 min: 10 números à frente;
  - em todo horário: VARREDURA pelas listas do Mega (aberto, aprovado, bloqueado,
    faturado parcial) dos últimos 12 meses: ~10 s para a carteira inteira, acha
    pedido novo sozinho e traz itens, datas e situação. NFs e OE (consulta por
    pedido) só quando o pedido mudou ou está "velho" (2 h, no máximo 30 por rodada);
  - pedido que estava em aberto e sumiu das listas (faturou, cancelou) é
    consultado direto. Se alguma lista falhar, entra o rodízio antigo (~40).
Mesma lógica do Gráfico 3m do PCP: guarda o que deu certo, tenta de novo o que
deu erro e nunca apaga o último dado bom. Número que não existe (404) não é erro.

O login é o guardado em Configurações › Login do MegaERP (nunca no código).
"""
import json
import threading
import time
import traceback
from datetime import date, datetime, timedelta
from typing import Callable, Iterable, Optional

from sqlmodel import Session, select

from .fuso import agora_brasil
from .models import Configuracao, MegaPedido, NotaFiscalPedido, Pedido

A_FRENTE_06H = 50
A_FRENTE_30MIN = 10
RODIZIO = 40
HORA_GRANDE = (6, 0)          # primeira busca do dia (50 à frente)
PRIMEIRO_HORARIO = (6, 0)
ULTIMO_HORARIO = (23, 30)
INTERVALO_MIN = 30
MAX_FAIXA_MANUAL = 300        # botão "Buscar agora" com faixa de números
STATUS_VARREDURA = ("aberto", "aprovado", "bloqueado", "faturadoParcial")
PISO_DIAS = 365               # a varredura olha pedidos emitidos nos últimos 12 meses
ORGANIZACAO_MUBEC = 10        # a lista traz também outras empresas (ex.: 90) com números repetidos
VINCULOS_TTL_MIN = 120        # NFs/OE de pedido que não mudou: reconsulta a cada 2 h
VINCULOS_POR_RODADA = 30
MAX_SAIDOS = 60               # pedidos que sumiram das listas, consultados direto por rodada
_CHAVE_ULTIMA = "mega_busca_ultima"
_CHAVE_SLOT = "mega_busca_slot"
_CHAVE_DIA_GRANDE = "mega_busca_dia_grande"
_trava = threading.Lock()
_estado = {"rodando": False}

SITUACAO_TEXTO = {"A": "Aprovado", "B": "Bloqueado", "F": "Faturado", "C": "Cancelado", "R": "Faturado parcial", "P": "Aberto"}


def _grupo_situacao(texto: Optional[str]) -> str:
    """As planilhas dizem "Faturado total" / "Faturado parcial"; o Mega diz F / R.
    Compara pelo sentido, não pela escrita."""
    t = (texto or "").strip().lower()
    if t.startswith("faturado parcial"):
        return "faturado parcial"
    if t.startswith("faturado"):
        return "faturado"
    return t


# ----------------------------------------------------------------------
# Consulta à API (a única parte que fala com a internet; os testes trocam)
# ----------------------------------------------------------------------
class Cliente:
    """Consulta o Mega com o login das Configurações. Um login por rodada."""

    def __init__(self):
        import pcp.megaerp as m
        self._m = m
        self._token = m._autenticar()

    def _get(self, caminho: str, timeout: int = 40):
        import requests
        m = self._m
        for tentativa in (1, 2):
            r = requests.get(f"{m._BASE_URL}{caminho}", timeout=timeout,
                             headers={"Authorization": f"Bearer {self._token}", "tenantid": m._TENANT_ID})
            if r.status_code == 401 and tentativa == 1:
                self._token = m._autenticar()   # token venceu no meio da rodada
                continue
            return r

    def agente(self, tipo: str, codigo: str, cnpj: str) -> Optional[dict]:
        """Nome fantasia e código IBGE de cliente / transportadora / representante."""
        r = self._get(f"/api/globalagente/Agente{tipo.capitalize()}/codigo{tipo}/{cnpj}/{codigo}")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        j = r.json()
        return {"nome": (j.get("nomeFantasia") or j.get("nomeAgente") or "").strip() or None,
                "ibge": str(j["codigoIbge"]) if j.get("codigoIbge") else None}

    def pedido(self, numero: int) -> Optional[dict]:
        """Dados resumidos do pedido, ou None se o número não existe (404)."""
        r = self._get(f"/api/pedidovenda/OrcamentoVenda/10/PD/{numero}")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return resumir(r.json(), self.vinculados(numero))

    def vinculados(self, numero: int) -> dict:
        """OE e NFs do pedido (consulta própria; 404 = nada vinculado)."""
        v = self._get(f"/api/documentosvinculados/DocumentosVinculados/100/{numero}/PD")
        if v.status_code == 404:
            return {}
        v.raise_for_status()
        return v.json()

    def varrer(self, status: str, ini: int, fin: int) -> list:
        """Lista de pedidos da empresa naquela situação, emitidos entre ini e fin
        (segundos). Uma chamada só, pedido completo (sem OE/NFs)."""
        r = self._get(f"/api/pedidovenda/PedidoVenda/status/{status}/{ini}/{fin}", timeout=120)
        r.raise_for_status()
        return [p for p in r.json() if (p.get("organizacao") or {}).get("id") == ORGANIZACAO_MUBEC]


# ----------------------------------------------------------------------
# Leitura da resposta (função pura, testada com respostas de mentira)
# ----------------------------------------------------------------------
def _data(texto) -> Optional[date]:
    if not texto:
        return None
    try:
        return datetime.strptime(str(texto)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _codigo(obj) -> Optional[str]:
    cod = (obj or {}).get("codigo") if isinstance(obj, dict) else None
    return str(cod) if cod not in (None, "") else None


def resumir(pedido: dict, vinculados: Optional[dict] = None) -> dict:
    itens = []
    for it in pedido.get("itens") or []:
        entregas = [_data(p.get("dataEntrega")) for p in (it.get("programacaoEntregas") or [])]
        entregas = [d for d in entregas if d]
        produto = it.get("produto") or {}
        itens.append({
            "seq": it.get("sequencia"), "codigo": produto.get("codigo"),
            "descricao": produto.get("descricao"), "unidade": (produto.get("unidade") or {}).get("codigo"),
            "valor_unit": it.get("valorUnitario") or 0, "valor_total_item": it.get("valorTotal") or 0,
            "qtd": it.get("quantidade") or 0, "faturada": it.get("quantidadeFaturada") or 0,
            "entregue": it.get("quantidadeEntregue") or 0, "situacao": it.get("situacao"),
            "entrega": min(entregas).isoformat() if entregas else None,
        })
    # data de entrega do pedido = menor data dos itens que ainda não foram faturados
    # (igual à Carteira, que só tem item em aberto); se todos já faturaram, a menor de todas
    abertos = [i["entrega"] for i in itens if i["entrega"] and i["situacao"] not in ("F", "C")]
    todas = [i["entrega"] for i in itens if i["entrega"]]
    entrega = min(abertos or todas) if (abertos or todas) else None
    aprovado = None
    for oc in pedido.get("ocorrencias") or []:
        if "aprovado" in str(oc.get("observacao") or "").lower():
            d = oc.get("dataOcorrencia")
            if d and (aprovado is None or d > aprovado):
                aprovado = d
    vinculados = vinculados or {}
    return {
        "situacao": pedido.get("status"),
        "condicao_pagamento": str(pedido.get("condicaoPagamento") or "").strip()[:20] or None,
        "data_emissao": _data(pedido.get("dataEmissao")),
        "cod_cliente": _codigo(pedido.get("cliente")),
        "cod_transportadora": _codigo(pedido.get("transportadora")),
        "cod_representante": _codigo(pedido.get("representante")),
        "data_entrega": _data(entrega),
        "oe": ",".join(sorted({str(o["codigo"]) for o in vinculados.get("ordemExpedicao") or [] if o.get("codigo") is not None})) or None,
        "nfs": ",".join(sorted({str(n["numero"]) for n in vinculados.get("notaFiscal") or [] if n.get("numero") is not None})) or None,
        "itens_json": json.dumps(itens, ensure_ascii=False),
        "nfs_json": json.dumps([{"numero": n["numero"], "serie": n.get("serie"), "emissao": str(n.get("dataEmissao") or "")[:10] or None,
                                 "saida": str(n.get("dataSaida") or "")[:10] or None}
                                for n in vinculados.get("notaFiscal") or [] if n.get("numero") is not None]),
        "aprovado_em": datetime.strptime(aprovado[:19], "%Y-%m-%dT%H:%M:%S") if aprovado else None,
    }


# ----------------------------------------------------------------------
# Busca e guarda
# ----------------------------------------------------------------------
def _num(texto) -> Optional[int]:
    t = str(texto or "").strip().split(".")[0]
    return int(t) if t.isdigit() else None


def ultimo_numero_conhecido(session: Session) -> int:
    """Maior número de pedido já visto: no Mega ou nas planilhas."""
    nums = [_num(n) for n in session.exec(select(MegaPedido.numero_pedido)).all()]
    nums += [_num(n) for n in session.exec(select(Pedido.numero_pedido)).all()]
    return max([n for n in nums if n] or [0])


def codigos_dos_itens(itens: list) -> Optional[str]:
    """Códigos dos itens (formato de `resumir`), sem repetir, separados por vírgula."""
    return ",".join(sorted({str(i["codigo"]) for i in itens if i.get("codigo") is not None})) or None


def _guardar(session: Session, numero: int, dados: Optional[dict], erro: Optional[str]) -> str:
    """Devolve 'ok', 'inexistente' ou 'erro'. Erro nunca apaga o último dado bom."""
    agora = datetime.utcnow()
    chave = str(numero)
    linha = session.get(MegaPedido, chave)
    if erro:
        linha = linha or MegaPedido(numero_pedido=chave)
        linha.erro, linha.erro_em = erro[:300], agora
        session.add(linha)
        session.commit()
        return "erro"
    if dados is None:
        if linha is not None:   # existia e sumiu (404): guarda o aviso, mantém o dado
            linha.erro, linha.erro_em = "O Mega não encontrou mais este pedido.", agora
            session.add(linha)
            session.commit()
        return "inexistente"
    linha = linha or MegaPedido(numero_pedido=chave)
    for campo, valor in dados.items():
        setattr(linha, campo, valor)
    linha.consultado_em, linha.erro, linha.erro_em = agora, None, None
    session.add(linha)
    ped = session.get(Pedido, chave)   # Perfect Delivery: a condição de pagamento acompanha o pedido
    if ped is not None:
        if dados.get("condicao_pagamento") and ped.condicao_pagamento != dados["condicao_pagamento"]:
            ped.condicao_pagamento = dados["condicao_pagamento"]
            session.add(ped)
        codigos = codigos_dos_itens(json.loads(dados.get("itens_json") or "[]"))   # filtro de revenda
        if codigos and ped.codigos_itens != codigos:
            ped.codigos_itens = codigos
            session.add(ped)
    session.commit()
    return "ok"


def _fila_rodizio(session: Session, limite: int) -> list:
    """Pedidos em aberto, os nunca consultados e os consultados há mais tempo primeiro.
    Entram: abertos do Mega (A/B), pedidos das planilhas ainda em aberto e os que deram erro."""
    # em aberto = ainda pode mudar: Aprovado, Bloqueado, Aberto (vai ser aprovado) e Faturado parcial (tem item na carteira)
    em_aberto = {p for p in session.exec(
        select(Pedido.numero_pedido).where(
            Pedido.status.in_(["Aprovado", "Bloqueado"]) | Pedido.situacao_erp.in_(["Aberto", "Faturado parcial"]))).all() if _num(p)}
    mega = {m.numero_pedido: m for m in session.exec(select(MegaPedido)).all()}
    candidatos = set(em_aberto)
    candidatos |= {n for n, m in mega.items() if m.situacao in ("A", "B", "P", "R", None) or m.erro}
    def ordem(n):
        m = mega.get(n)
        consultado = m.consultado_em if m and m.consultado_em else datetime.min
        return (0 if (m and m.erro) else 1, consultado, _num(n))
    return [int(n) for n in sorted(candidatos, key=ordem)[:limite]]


def _faturada_total(itens_json: Optional[str]) -> float:
    try:
        return round(sum(float(i.get("faturada") or 0) for i in json.loads(itens_json or "[]")), 4)
    except (ValueError, TypeError):
        return 0.0


def _varrer(session: Session, cliente, cnpj, agentes_vistos: set, tocados: list, contagem: dict) -> dict:
    """Varre as listas do Mega e guarda cada pedido. Devolve vistos, completa (todas
    as listas vieram) e erro. Lista que falha não apaga nada; pedido que sumiu da
    lista só é tratado se TODAS vieram (quem trata é o chamador)."""
    from . import megaerp_aplicar as ap
    fin = int(time.time())
    ini = fin - PISO_DIAS * 86400
    pedidos, completa, erro = [], True, None
    for st in STATUS_VARREDURA:
        try:
            pedidos += cliente.varrer(st, ini, fin)
        except Exception as e:
            completa, erro = False, f"Lista {st}: {type(e).__name__}: {str(e)[:150]}"
    antigos = {m.numero_pedido: m for m in session.exec(select(MegaPedido)).all()}
    agora = datetime.utcnow()
    limite_velho = agora - timedelta(minutes=VINCULOS_TTL_MIN)
    linhas, mudou, velhos = [], set(), []
    for p in pedidos:
        n = _num(p.get("codigo"))
        if n is None:
            continue
        dados = resumir(p)
        old = antigos.get(str(n))
        if old is None or old.erro or old.situacao != dados["situacao"] \
                or _faturada_total(old.itens_json) != _faturada_total(dados["itens_json"]):
            mudou.add(n)
        elif old.vinculos_em is None or old.vinculos_em < limite_velho:
            velhos.append((old.vinculos_em or datetime.min, n))
        linhas.append((n, p, dados, old))
    buscar_vinc = mudou | {n for _, n in sorted(velhos)[:VINCULOS_POR_RODADA]}
    vistos = set()
    for n, p, dados, old in linhas:
        try:
            if n in buscar_vinc:
                try:
                    dados = resumir(p, cliente.vinculados(n))
                    dados["vinculos_em"] = agora
                except Exception as e:   # NFs/OE falharam: guarda o resto, mantém o que já tinha
                    erro = f"Pedido {n} (NFs/OE): {type(e).__name__}: {str(e)[:150]}"
                    completa = False
                    if old is not None:
                        dados.update(oe=old.oe, nfs=old.nfs, nfs_json=old.nfs_json)
            elif old is not None:
                dados.update(oe=old.oe, nfs=old.nfs, nfs_json=old.nfs_json)
            _guardar(session, n, dados, None)
            contagem["encontrados"] += 1
            vistos.add(n)
            tocados.append(str(n))
            if cnpj and hasattr(cliente, "agente"):
                ap.garantir_agentes(session, cliente, cnpj, dados, agentes_vistos)
        except Exception as e:
            session.rollback()
            erro = f"Pedido {n}: {type(e).__name__}: {str(e)[:150]}"
            completa = False
            _guardar(session, n, None, erro)
            contagem["erros"] += 1
    return {"vistos": vistos, "completa": completa, "erro": erro, "lidos": len(linhas)}


def buscar(engine, *, a_frente: int = 0, rodizio: int = 0, faixa: Optional[tuple] = None,
           por: Optional[str] = None, cliente=None, varredura: bool = False) -> dict:
    """Uma rodada de busca. `varredura` liga a varredura por listas (rodadas automáticas
    e botão sem faixa). `cliente` só é passado nos testes."""
    if not _trava.acquire(blocking=False):
        raise RuntimeError("Já tem uma busca em andamento. Espere um pouco.")
    _estado["rodando"] = True
    inicio = time.time()
    contagem = {"encontrados": 0, "inexistentes": 0, "erros": 0}
    nome_contagem = {"ok": "encontrados", "inexistente": "inexistentes", "erro": "erros"}
    ultimo_erro = None
    try:
        with Session(engine) as session:
            try:
                cliente = cliente or Cliente()
                from . import megaerp_aplicar as ap
                cnpj = ap.cnpj_da_empresa(session)
                agentes_vistos: set = set()
                tocados = []
                varrido = None
                if faixa:
                    numeros = list(range(faixa[0], faixa[1] + 1))
                else:
                    if varredura:
                        varrido = _varrer(session, cliente, cnpj, agentes_vistos, tocados, contagem)
                    base = ultimo_numero_conhecido(session)
                    numeros = list(range(base + 1, base + 1 + a_frente))
                    if varrido and varrido["completa"]:
                        # em aberto antes e fora das listas agora: faturou, cancelou ou saiu
                        # (quem o Mega já deu como Faturado/Cancelado sem erro não precisa voltar)
                        encerrados = {int(m.numero_pedido) for m in session.exec(select(MegaPedido)).all()
                                      if m.situacao in ("F", "C") and not m.erro and _num(m.numero_pedido)}
                        fila = _fila_rodizio(session, 10 ** 6)
                        numeros += [n for n in fila if n not in varrido["vistos"] and n not in encerrados][:MAX_SAIDOS]
                    else:
                        numeros += [n for n in _fila_rodizio(session, rodizio) if n not in numeros]
                for n in numeros:
                    try:
                        dados_n = cliente.pedido(n)
                        if dados_n is not None:
                            dados_n = dict(dados_n, vinculos_em=datetime.utcnow())
                        resultado = _guardar(session, n, dados_n, None)
                        if dados_n is not None and cnpj and hasattr(cliente, "agente"):
                            ap.garantir_agentes(session, cliente, cnpj, dados_n, agentes_vistos)
                        if dados_n is not None:
                            tocados.append(str(n))
                    except Exception as e:
                        session.rollback()
                        ultimo_erro = f"Pedido {n}: {type(e).__name__}: {str(e)[:150]}"
                        resultado = _guardar(session, n, None, ultimo_erro)
                    contagem[nome_contagem[resultado]] += 1
                aplicados = ap.aplicar_fontes(session, tocados)
                dados = dict(consultados=len(numeros), ok=True, erro=None, aplicados=aplicados, **contagem)
                if varrido is not None:
                    dados.update(varridos=varrido["lidos"], consultados=len(numeros) + varrido["lidos"])
                    if not varrido["completa"]:
                        dados.update(ok=False, erro=varrido["erro"])
                if contagem["erros"] and not dados["erro"]:
                    dados["erro"] = ultimo_erro
            except Exception as e:  # login errado, internet fora...
                session.rollback()
                traceback.print_exc()
                dados = dict(consultados=sum(contagem.values()), ok=False, erro=str(e)[:300], **contagem)
            dados.update(quando=agora_brasil().strftime("%Y-%m-%dT%H:%M"), por=por,
                         segundos=round(time.time() - inicio, 1))
            _salvar_cfg(session, _CHAVE_ULTIMA, json.dumps(dados, ensure_ascii=False))
            return dados
    finally:
        _estado["rodando"] = False
        _trava.release()


def _salvar_cfg(session: Session, chave: str, valor: str) -> None:
    cfg = session.get(Configuracao, chave) or Configuracao(chave=chave)
    cfg.valor, cfg.atualizado_em = valor, datetime.utcnow()
    session.add(cfg)
    session.commit()


def _ler_cfg(session: Session, chave: str) -> Optional[str]:
    cfg = session.get(Configuracao, chave)
    return cfg.valor if cfg else None


# ----------------------------------------------------------------------
# Horários
# ----------------------------------------------------------------------
def slots_do_dia(dia: datetime) -> list:
    t = dia.replace(hour=PRIMEIRO_HORARIO[0], minute=PRIMEIRO_HORARIO[1], second=0, microsecond=0)
    fim = dia.replace(hour=ULTIMO_HORARIO[0], minute=ULTIMO_HORARIO[1], second=0, microsecond=0)
    slots = []
    while t <= fim:
        slots.append(t)
        t += timedelta(minutes=INTERVALO_MIN)
    return slots


def ultimo_slot(agora: datetime) -> Optional[datetime]:
    passados = [s for s in slots_do_dia(agora) if s <= agora]
    return max(passados) if passados else None


def proximo_slot(agora: datetime) -> datetime:
    return min(s for s in slots_do_dia(agora) + slots_do_dia(agora + timedelta(days=1)) if s > agora)


def login_configurado() -> bool:
    try:
        import pcp.megaerp as m
        u, s = m._credenciais()
        return bool(u and s)
    except Exception:
        return False


def rodada_do_horario(engine, agora: Optional[datetime] = None, cliente=None) -> Optional[dict]:
    """Roda se o último horário agendado ainda não foi coberto. A primeira rodada
    do dia (a partir das 06:00) é a de 50 números; as outras, de 10."""
    agora = agora or agora_brasil().replace(tzinfo=None)
    slot = ultimo_slot(agora)
    if slot is None:
        return None
    marca = slot.strftime("%Y-%m-%d %H:%M")
    with Session(engine) as session:
        if (_ler_cfg(session, _CHAVE_SLOT) or "") >= marca:
            return None
        grande = _ler_cfg(session, _CHAVE_DIA_GRANDE) != agora.strftime("%Y-%m-%d")
    dados = buscar(engine, a_frente=A_FRENTE_06H if grande else A_FRENTE_30MIN,
                   rodizio=RODIZIO, por="automático", cliente=cliente, varredura=True)
    if dados["ok"]:
        with Session(engine) as session:
            _salvar_cfg(session, _CHAVE_SLOT, marca)
            if grande:
                _salvar_cfg(session, _CHAVE_DIA_GRANDE, agora.strftime("%Y-%m-%d"))
    return dados


async def loop_busca(engine):
    """Em segundo plano, junto com o servidor. Sem login do Mega, não faz nada.
    Se uma rodada falha, tenta de novo em 5 minutos."""
    import asyncio
    await asyncio.sleep(180)
    while True:
        espera = 60
        try:
            if login_configurado():
                dados = await asyncio.to_thread(rodada_do_horario, engine)
                if dados is not None and not dados["ok"]:
                    espera = 300
                from . import pcp_carteira
                await asyncio.to_thread(pcp_carteira.rodada_do_horario, engine)
        except Exception:
            traceback.print_exc()
        await asyncio.sleep(espera)


# ----------------------------------------------------------------------
# Comparação com as planilhas (só leitura)
# ----------------------------------------------------------------------
def _txt_data(d: Optional[date]) -> str:
    return d.strftime("%d/%m/%Y") if d else "—"


def _lista(texto: Optional[str]) -> set:
    return {x for x in (texto or "").split(",") if x}


def comparar(session: Session, limite: int = 300) -> dict:
    """Pedidos que o Mega e as planilhas contam de jeito diferente. Não grava nada."""
    megas = {m.numero_pedido: m for m in session.exec(select(MegaPedido)).all() if m.consultado_em}
    pedidos = {p.numero_pedido: p for p in session.exec(select(Pedido)).all()}
    nfs: dict = {}
    for n in session.exec(select(NotaFiscalPedido)).all():
        if not n.cancelada and not n.fora_da_planilha:
            nfs.setdefault(n.numero_pedido, set()).add(str(n.nf).lstrip("0"))
    diferencas, so_mega, iguais = [], [], 0
    for numero, m in sorted(megas.items(), key=lambda kv: -(_num(kv[0]) or 0)):
        p = pedidos.get(numero)
        if p is None:
            so_mega.append(numero)
            continue
        difs = []
        esperado = SITUACAO_TEXTO.get(m.situacao or "", m.situacao)
        if p.cancelado:
            atual = "Cancelado"
        else:
            sit = (p.situacao_erp or "").strip()
            atual = sit or p.status
        if _grupo_situacao(esperado) != _grupo_situacao(atual):
            difs.append(("Situação", f"Mega: {esperado or '—'} · planilhas: {atual or '—'}"))
        if m.data_emissao and p.data_emissao and m.data_emissao != p.data_emissao:
            difs.append(("Emissão", f"Mega: {_txt_data(m.data_emissao)} · planilhas: {_txt_data(p.data_emissao)}"))
        if m.cod_cliente and p.cod_cliente and m.cod_cliente != p.cod_cliente:
            difs.append(("Cliente", f"Mega: {m.cod_cliente} · planilhas: {p.cod_cliente}"))
        if m.cod_transportadora and p.cod_transportadora and m.cod_transportadora != p.cod_transportadora:
            difs.append(("Transportadora", f"Mega: {m.cod_transportadora} · planilhas: {p.cod_transportadora}"))
        if m.situacao in ("A", "B") and m.data_entrega != p.data_entrega_prevista and (m.data_entrega or p.data_entrega_prevista):
            difs.append(("Data de entrega", f"Mega: {_txt_data(m.data_entrega)} · planilhas: {_txt_data(p.data_entrega_prevista)}"))
        if m.oe and p.numero_oe and p.numero_oe not in _lista(m.oe):
            difs.append(("OE", f"Mega: {m.oe} · planilhas: {p.numero_oe}"))
        nf_mega, nf_plan = {x.lstrip("0") for x in _lista(m.nfs)}, nfs.get(numero, set())
        if nf_mega != nf_plan:
            difs.append(("NFs", f"Mega: {', '.join(sorted(nf_mega)) or '—'} · planilhas: {', '.join(sorted(nf_plan)) or '—'}"))
        if difs:
            diferencas.append({"pedido": numero, "cliente": p.nome_cliente, "diferencas": [{"campo": c, "texto": t} for c, t in difs]})
        else:
            iguais += 1
    so_planilha_na_faixa = []
    if megas:
        menor = min(_num(n) or 0 for n in megas)
        so_planilha_na_faixa = sorted(n for n, p in pedidos.items()
                                      if (_num(n) or 0) >= menor and n not in megas and p.status not in ("Encerrado",))
    return {
        "conferidos": len(megas), "iguais": iguais, "com_diferenca": len(diferencas),
        "diferencas": diferencas[:limite], "so_no_mega": so_mega[:limite], "qtd_so_no_mega": len(so_mega),
        "qtd_so_nas_planilhas": len(so_planilha_na_faixa), "so_nas_planilhas": so_planilha_na_faixa[:limite],
    }


def _pcp_ultima(session: Session):
    from . import pcp_carteira
    return pcp_carteira.ultima(session)


def _pcp_proxima(agora) -> str:
    from . import pcp_carteira
    return pcp_carteira.proximo_slot(agora).strftime("%Y-%m-%dT%H:%M")


def situacao(session: Session) -> dict:
    ultima = None
    bruto = _ler_cfg(session, _CHAVE_ULTIMA)
    if bruto:
        try:
            ultima = json.loads(bruto)
        except ValueError:
            pass
    agora = agora_brasil().replace(tzinfo=None)
    com_erro = session.exec(select(MegaPedido).where(MegaPedido.erro != None)).all()  # noqa: E711
    from . import megaerp_aplicar as ap
    return {
        "fontes": ap.fontes(session), "cnpj_configurado": bool(ap.cnpj_da_empresa(session)),
        "login_configurado": login_configurado(), "rodando": _estado["rodando"], "ultima": ultima,
        "proxima": proximo_slot(agora).strftime("%Y-%m-%dT%H:%M"),
        "guardados": len(session.exec(select(MegaPedido.numero_pedido)).all()),
        "pcp_carteira": {"ultima": _pcp_ultima(session), "proxima": _pcp_proxima(agora)},
        "com_erro": len(com_erro), "erros": [{"pedido": m.numero_pedido, "erro": m.erro} for m in com_erro[:20]],
    }
