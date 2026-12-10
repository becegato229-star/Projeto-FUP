import asyncio
import io
import json
import os
import re
import shutil
import time
import uuid
from datetime import date, datetime
from typing import List, Optional

import pandas as pd
from fastapi import FastAPI, UploadFile, File, Form, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse, FileResponse, JSONResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from sqlmodel import Session, select, SQLModel
from sqlalchemy.exc import IntegrityError

from .database import init_db, get_session, engine, DB_PATH
from .models import (
    Pedido, FupRegistro, FupRegistroCreate, MOTIVOS_ATRASO_PADRAO, MotivoFup, MotivoFupCreate,
    AvisoRegistro, AvisoRegistroCreate,
    NotaSaida, NotaSaidaCreate, NotaSaidaEditar, NotaRetorno, NotaRetornoCreate, NotaRetornoEditar,
    NotaItem, ItemAcabamentoPayload, ProdutoCatalogo, NotaPdfPayload, NotaPdfItemPayload,
    Boleto, BoletoEditar, CobrancaRegistro, CobrancaRegistroCreate,
    SnapshotPedidoDiario,
    TransportadoraRegistro, TransportadoraRegistroCreate,
)
from .importer import importar_planilha, recalcular_status_e_atrasos, migrar_nfs_antigas, aplicar_datas_da_carteira
from .fup_lote import importar_fup_em_lote
from .fuso import hoje_brasil
from .snapshot import capturar_snapshot_do_dia, loop_captura_diaria
from .canhotos_drive import loop_sincronizacao, sincronizar_em_segundo_plano
from .megaerp_pedidos import loop_busca as loop_busca_mega
from .terceirizacao import extrair_numero_nota_saida, montar_pares
from .terceirizacao_pdf import parse_danfe_pdf
from .cobranca import importar_boletos
from .configuracoes import semear_feriados, semear_listas, registrar_importacao, conferir_senha, senha_definida, definir_senha
from .rotas_novo import router as router_novo, usuario_atual
from .models import BackupRegistro

app = FastAPI(title="FlowLog (self-hosted)")

# --- Acesso: porteira (login Google / chave de API). Ver app/auth.py ---
from starlette.middleware.sessions import SessionMiddleware  # noqa: E402
from .auth import Porteira, router as router_auth  # noqa: E402
# Ordem importa: a Porteira é adicionada primeiro (fica "por dentro") e a
# SessionMiddleware depois (fica "por fora"), para a sessão já existir quando
# a Porteira conferir o login.
app.add_middleware(Porteira)
app.add_middleware(
    SessionMiddleware,
    secret_key=os.environ.get("SESSION_SECRET", "troque-este-segredo-em-producao"),
    session_cookie="flowlog_sessao",
    max_age=60 * 60 * 24 * 30,  # 30 dias: a pessoa loga uma vez e quase não repete
    same_site="lax",
    https_only=True,
)
app.include_router(router_auth)

app.include_router(router_novo)
from .rotas_pedidos import router as router_pedidos  # noqa: E402
app.include_router(router_pedidos)
from .rotas_avisos import router as router_avisos  # noqa: E402
app.include_router(router_avisos)
from .rotas_cobranca import router as router_cobranca  # noqa: E402
app.include_router(router_cobranca)
from .rotas_terceirizacao import router as router_terceirizacao  # noqa: E402
app.include_router(router_terceirizacao)
from .rotas_posvenda import router as router_posvenda  # noqa: E402
app.include_router(router_posvenda)
from .rotas_dashboard import router as router_dashboard  # noqa: E402
app.include_router(router_dashboard)
from .rotas_canhotos import router as router_canhotos  # noqa: E402
app.include_router(router_canhotos)
from .rotas_mega import router as router_mega  # noqa: E402
app.include_router(router_mega)


from .configuracoes import SenhaBloqueada  # noqa: E402


@app.exception_handler(SenhaBloqueada)
async def senha_bloqueada_handler(request, exc):
    return JSONResponse(status_code=429, content={"detail": "Muitas tentativas de senha errada. Espere 1 minuto e tente de novo."})


@app.exception_handler(Exception)
async def erro_inesperado_handler(request, exc: Exception):
    """Garante que QUALQUER erro inesperado volte como JSON legível pro
    frontend, em vez de uma página de erro em texto puro que quebra o
    'await res.json()' da tela com uma mensagem confusa de 'JSON inválido'."""
    import traceback
    traceback.print_exc()  # traceback completo ainda aparece no log do Railway pra debug

    if isinstance(exc, IntegrityError):
        # pega a causa raiz de verdade (ex: "NOT NULL constraint failed: boleto.x"),
        # sem o SQL inteiro nem a lista de parâmetros, que pode ficar gigante
        causa_raiz = str(getattr(exc, "orig", exc)).split("\n")[0]
        if len(causa_raiz) > 200:
            causa_raiz = causa_raiz[:200] + "…"
        mensagem = (
            "Conflito ao salvar os dados no banco. "
            f"Detalhe técnico: {causa_raiz}"
        )
    else:
        # corta mensagens muito longas (ex: erros de SQL trazem a query inteira)
        texto = str(exc)
        if len(texto) > 200:
            texto = texto[:200] + "…"
        mensagem = f"Erro interno inesperado: {type(exc).__name__}: {texto}"

    return JSONResponse(status_code=500, content={"detail": mensagem})


@app.on_event("startup")
async def on_startup():
    init_db()
    with Session(engine) as session:
        # v2: feriados e listas iniciais, só na primeira vez (tabelas vazias)
        semear_feriados(session)
        semear_listas(session)
        # v2: copia a NF única de cada pedido antigo para a tabela de NFs (uma vez)
        migrar_nfs_antigas(session)
        _apagar_notas_com_cfop_bloqueado(session)
        # 03/12: data de entrega pela Carteira já guardada (sem esperar a próxima importação)
        if aplicar_datas_da_carteira(session):
            session.commit()
        # recalcula status/atraso de todos os pedidos com a lógica mais recente
        # (sem isso, correções de cálculo só apareceriam na próxima importação)
        recalcular_status_e_atrasos(session)

        pedidos_com_fup = session.exec(
            select(FupRegistro.numero_pedido).distinct()
        ).all()
        for numero in pedidos_com_fup:
            _recalcular_motivo_espelhado(numero, session)

        # semeia a lista de motivos personalizável com os padrões, só na primeira vez
        if not session.exec(select(MotivoFup)).first():
            for texto in MOTIVOS_ATRASO_PADRAO:
                session.add(MotivoFup(texto=texto))
            session.commit()

        # rede de segurança: se o servidor reiniciou perto da meia-noite e
        # perdeu o horário de captura de ontem/hoje, tira o retrato agora
        capturar_snapshot_do_dia(session)

    # tarefa em segundo plano que tira o retrato diário sozinha, sem
    # depender de nenhuma ferramenta externa (n8n, cron, etc)
    asyncio.create_task(loop_captura_diaria(engine))
    # v2 (25/11): canhotos da pasta do Google Drive, a cada 3 horas (sem Drive configurado, não faz nada)
    asyncio.create_task(loop_sincronizacao(engine))
    # v2 (04/12): API do MegaERP, etapa 1 (só compara; sem login do Mega, não faz nada)
    asyncio.create_task(loop_busca_mega(engine))
    # PCP montado em /pcp: app montado não dispara o próprio startup, então
    # o FlowLog chama (cria as tabelas do PCP e liga as tarefas dele)
    await pcp_main.startup()


# ---------------------------------------------------------------------
# Import de planilhas
# ---------------------------------------------------------------------
_TIPO_IMPORTACAO = {"follow_up_vendas": "follow", "oe": "oe", "pedidos_mubec": "expedicao", "carteira": "carteira", "vendas": "vendas"}


@app.post("/api/importar")
async def importar(file: UploadFile = File(...), session: Session = Depends(get_session),
                   por: Optional[str] = Depends(usuario_atual)):
    if not file.filename.lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, "Envie um arquivo Excel (.xlsx ou .xls)")
    content = await file.read()
    try:
        resultado = importar_planilha(io.BytesIO(content), session)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except IntegrityError as e1:
        # Desfaz e tenta mais uma vez (cobre o caso raro de condição de corrida).
        session.rollback()
        try:
            resultado = importar_planilha(io.BytesIO(content), session)
        except IntegrityError as e2:
            session.rollback()
            raise HTTPException(409, f"Conflito ao salvar os dados. Detalhe técnico: {_detalhe_integrity_error(e2)}")
    recalcular_status_e_atrasos(session)
    registrar_importacao(
        session, _TIPO_IMPORTACAO.get(resultado.get("tipo_detectado"), resultado.get("tipo_detectado") or "planilha"),
        file.filename, resultado.get("resumo") or f"{resultado.get('registros_processados', 0)} linhas lidas (aba {resultado.get('aba_usada')})",
        resultado.get("avisos"), por,
    )
    if resultado.get("tipo_detectado") == "pedidos_mubec":
        sincronizar_em_segundo_plano(engine, por)  # junto com a importação da expedição
    return resultado


def _detalhe_integrity_error(exc: IntegrityError) -> str:
    """Extrai o máximo de informação útil de um IntegrityError pra facilitar
    o diagnóstico — qual restrição foi violada e com qual(is) valor(es)."""
    causa = str(exc.orig) if getattr(exc, "orig", None) else str(exc)
    valores = ""
    try:
        params = exc.params
        if isinstance(params, list) and params:
            # tenta achar o(s) numero_pedido envolvido(s) nos parâmetros do INSERT
            candidatos = []
            for p in params:
                if isinstance(p, (list, tuple)) and p:
                    candidatos.append(str(p[0]))
                elif isinstance(p, dict) and "numero_pedido" in p:
                    candidatos.append(str(p["numero_pedido"]))
            if candidatos:
                valores = " | pedido(s) envolvido(s): " + ", ".join(candidatos[:10])
    except Exception:
        pass
    return f"{causa}{valores}"


# ---------------------------------------------------------------------
# Listagem de pedidos com filtros
# ---------------------------------------------------------------------
_ultimo_recalculo_ts = 0.0
_RECALCULO_INTERVALO_SEGUNDOS = 60  # evita recalcular a cada requisição; no máximo 1x/minuto


def _recalcular_se_necessario(session: Session):
    """Garante que o atraso reflita o dia de hoje, mesmo sem reimportar
    planilhas — mas sem recalcular a cada request (throttle de 60s)."""
    global _ultimo_recalculo_ts
    agora = time.time()
    if agora - _ultimo_recalculo_ts > _RECALCULO_INTERVALO_SEGUNDOS:
        recalcular_status_e_atrasos(session)
        _ultimo_recalculo_ts = agora


@app.get("/api/pedidos")
def listar_pedidos(
    aba: str = Query("todos", description="reservado para uso futuro; hoje sempre 'todos'"),
    tipo_entrega: Optional[str] = Query(None, description="Entrega,Retira,Transportadora (separados por vírgula)"),
    status: Optional[str] = Query(None, description="Bloqueado,Aprovado,Faturado,Encerrado,Cancelado (separados por vírgula)"),
    apenas_atrasados: bool = False,
    data_de: Optional[date] = None,
    data_ate: Optional[date] = None,
    campo_data: str = Query("entrega", description="qual data usar no filtro data_de/data_ate: entrega | emissao | entrega_efetiva"),
    cliente: Optional[str] = None,
    busca: Optional[str] = Query(None, description="busca livre por pedido, OE, NF ou cliente"),
    session: Session = Depends(get_session),
):
    _recalcular_se_necessario(session)
    query = select(Pedido)
    pedidos = session.exec(query).all()

    status_list = [s.strip() for s in status.split(",")] if status else None
    tipo_list = [t.strip() for t in tipo_entrega.split(",")] if tipo_entrega else None
    busca_norm = busca.strip().lower() if busca else None

    campo_data_map = {
        "entrega": "data_entrega_prevista",
        "emissao": "data_emissao",
        "entrega_efetiva": "data_entrega_real",
        "faturamento": "data_faturamento",
    }
    atributo_data = campo_data_map.get(campo_data, "data_entrega_prevista")

    def bate_filtros(p: Pedido) -> bool:
        if tipo_list and p.tipo_entrega not in tipo_list:
            return False
        if status_list and p.status not in status_list:
            return False
        if apenas_atrasados and not (p.atraso_producao or p.aviso_entrega):
            return False
        valor_data = getattr(p, atributo_data)
        if data_de and (not valor_data or valor_data < data_de):
            return False
        if data_ate and (not valor_data or valor_data > data_ate):
            return False
        if cliente and (not p.nome_cliente or cliente.lower() not in p.nome_cliente.lower()):
            return False
        if busca_norm:
            campos = [
                p.numero_pedido, p.numero_oe, p.nf, p.nome_cliente, p.cod_cliente,
            ]
            if not any(c and busca_norm in str(c).lower() for c in campos):
                return False
        return True

    resultado = [p for p in pedidos if bate_filtros(p)]
    resultado.sort(key=lambda p: p.data_emissao or date.min, reverse=True)
    return resultado


@app.get("/api/pedidos/{numero_pedido}")
def obter_pedido(numero_pedido: str, session: Session = Depends(get_session)):
    pedido = session.get(Pedido, numero_pedido)
    if not pedido:
        raise HTTPException(404, "Pedido não encontrado")
    fups = session.exec(
        select(FupRegistro)
        .where(FupRegistro.numero_pedido == numero_pedido)
        .order_by(FupRegistro.data_referencia.desc())
    ).all()
    avisos = session.exec(
        select(AvisoRegistro)
        .where(AvisoRegistro.numero_pedido == numero_pedido)
        .order_by(AvisoRegistro.data_registro.desc())
    ).all()
    return {"pedido": pedido, "fups": fups, "avisos": avisos}


# ---------------------------------------------------------------------
# Cancelamento manual
# ---------------------------------------------------------------------
@app.post("/api/pedidos/{numero_pedido}/cancelar")
def cancelar_pedido(
    numero_pedido: str,
    motivo: str,
    data_cancelamento: date,
    session: Session = Depends(get_session),
):
    pedido = session.get(Pedido, numero_pedido)
    if not pedido:
        raise HTTPException(404, "Pedido não encontrado")
    pedido.cancelado = True
    pedido.motivo_cancelamento = motivo
    pedido.data_cancelamento = data_cancelamento
    session.add(pedido)
    session.commit()
    recalcular_status_e_atrasos(session)
    return {"ok": True}


# ---------------------------------------------------------------------
# Nova data de entrega (renegociação manual do prazo)
# ---------------------------------------------------------------------
@app.post("/api/pedidos/{numero_pedido}/nova-data-entrega")
def definir_nova_data_entrega(
    numero_pedido: str,
    nova_data: Optional[date] = None,  # omitir ou vazio limpa a renegociação, voltando ao prazo original
    session: Session = Depends(get_session),
):
    pedido = session.get(Pedido, numero_pedido)
    if not pedido:
        raise HTTPException(404, "Pedido não encontrado")
    pedido.nova_data_entrega = nova_data
    session.add(pedido)
    session.commit()
    recalcular_status_e_atrasos(session)
    return {"ok": True}


# ---------------------------------------------------------------------
# FUP (acompanhamento diário manual)
# ---------------------------------------------------------------------
def _texto_motivo_exibicao(motivo: Optional[str], observacao: Optional[str]) -> Optional[str]:
    """Quando o motivo é 'Outro' e existe observação, mostra a observação
    no lugar do texto genérico 'Outro' (na tela e na exportação)."""
    if motivo == "Outro" and observacao:
        return observacao
    return motivo


def _texto_situacao_exibicao(situacao: Optional[str], motivo: Optional[str], observacao: Optional[str]) -> Optional[str]:
    """Texto espelhado no pedido, considerando a situação do FUP. Registros
    antigos (de antes dessa mudança) não têm 'situacao' salva — nesse caso,
    trata como 'atraso', igual já funcionava antes."""
    situacao = situacao or "atraso"
    if situacao == "ok":
        return f"✓ Ok — {observacao}" if observacao else "✓ Ok"
    texto_motivo = _texto_motivo_exibicao(motivo, observacao)
    if situacao == "previsto_atraso":
        return f"⚠ Previsto: {texto_motivo}" if texto_motivo else "⚠ Previsto atraso"
    return texto_motivo  # situacao == "atraso"


def _texto_situacao_excel(situacao: Optional[str], motivo: Optional[str], observacao: Optional[str]) -> Optional[str]:
    """Mesma lógica de _texto_situacao_exibicao, mas com texto simples pra
    planilha (sem os símbolos ✓/⚠ usados só na tela) — inclusive pra manter
    compatível com a própria reimportação de FUP em lote, que reconhece
    'Ok' como texto puro."""
    situacao = situacao or "atraso"
    if situacao == "ok":
        return f"Ok - {observacao}" if observacao else "Ok"
    texto_motivo = _texto_motivo_exibicao(motivo, observacao)
    if situacao == "previsto_atraso":
        return f"Previsto atraso - {texto_motivo}" if texto_motivo else "Previsto atraso"
    return texto_motivo  # situacao == "atraso"


def _recalcular_motivo_espelhado(numero_pedido: str, session: Session):
    """Depois de editar/apagar um FUP, atualiza o motivo mais recente
    espelhado no pedido (usado nas colunas/filtros da tela principal)."""
    ultimo = session.exec(
        select(FupRegistro)
        .where(FupRegistro.numero_pedido == numero_pedido)
        .order_by(FupRegistro.data_referencia.desc(), FupRegistro.id.desc())
    ).first()
    pedido = session.get(Pedido, numero_pedido)
    if pedido:
        pedido.motivo_atraso_fup = _texto_situacao_exibicao(ultimo.situacao, ultimo.motivo_atraso, ultimo.observacao) if ultimo else None
        session.add(pedido)
        session.commit()


@app.get("/api/fup/motivos")
def listar_motivos(session: Session = Depends(get_session)):
    motivos = session.exec(select(MotivoFup).order_by(MotivoFup.id)).all()
    # v2: motivo desativado em Configurações › Listas some dos formulários
    return [m for m in motivos if m.ativo is not False]


@app.post("/api/fup/motivos")
def criar_motivo(dados: MotivoFupCreate, session: Session = Depends(get_session)):
    texto = dados.texto.strip()
    if not texto:
        raise HTTPException(400, "Informe o texto do motivo")
    existente = session.exec(select(MotivoFup).where(MotivoFup.texto == texto)).first()
    if existente:
        raise HTTPException(409, f"O motivo '{texto}' já existe")
    motivo = MotivoFup(texto=texto)
    session.add(motivo)
    session.commit()
    session.refresh(motivo)
    return motivo


@app.put("/api/fup/motivos/{motivo_id}")
def editar_motivo(motivo_id: int, dados: MotivoFupCreate, session: Session = Depends(get_session)):
    motivo = session.get(MotivoFup, motivo_id)
    if not motivo:
        raise HTTPException(404, "Motivo não encontrado")
    texto = dados.texto.strip()
    if not texto:
        raise HTTPException(400, "Informe o texto do motivo")
    texto_antigo = motivo.texto
    motivo.texto = texto
    session.add(motivo)
    session.commit()
    # atualiza os registros de FUP já feitos com o texto antigo, pra não
    # ficarem "órfãos" de um motivo que não existe mais na lista
    if texto_antigo != texto:
        afetados = session.exec(select(FupRegistro).where(FupRegistro.motivo_atraso == texto_antigo)).all()
        for fup in afetados:
            fup.motivo_atraso = texto
            session.add(fup)
        session.commit()
    session.refresh(motivo)
    return motivo


@app.delete("/api/fup/motivos/{motivo_id}")
def apagar_motivo(motivo_id: int, session: Session = Depends(get_session)):
    motivo = session.get(MotivoFup, motivo_id)
    if not motivo:
        raise HTTPException(404, "Motivo não encontrado")
    # v2: motivo já usado em FUP não se apaga (some do histórico); só se desativa
    if session.exec(select(FupRegistro).where(FupRegistro.motivo_atraso == motivo.texto)).first():
        raise HTTPException(400, "Este motivo já foi usado em FUPs: desative em /novo › Configurações › Listas em vez de apagar.")
    session.delete(motivo)
    session.commit()
    return {"ok": True}


@app.get("/api/fup")
def listar_fups(session: Session = Depends(get_session)):
    fups = session.exec(select(FupRegistro).order_by(FupRegistro.data_referencia.desc())).all()
    return fups


def _validar_fup(dados: FupRegistroCreate):
    if dados.situacao not in ("ok", "previsto_atraso", "atraso"):
        raise HTTPException(400, "Situação inválida — precisa ser 'ok', 'previsto_atraso' ou 'atraso'")
    if dados.situacao in ("previsto_atraso", "atraso"):
        if not dados.motivo_atraso:
            raise HTTPException(400, "Motivo é obrigatório quando a situação não é 'Ok'")
        if dados.motivo_atraso == "Outro" and not (dados.observacao and dados.observacao.strip()):
            raise HTTPException(400, "Observação é obrigatória quando o motivo é 'Outro'")


@app.post("/api/fup")
def criar_fup(dados: FupRegistroCreate, session: Session = Depends(get_session)):
    if not session.get(Pedido, dados.numero_pedido):
        raise HTTPException(404, "Pedido não encontrado")
    _validar_fup(dados)
    motivo_final = None if dados.situacao == "ok" else dados.motivo_atraso
    fup = FupRegistro(
        numero_pedido=dados.numero_pedido,
        data_referencia=dados.data_referencia,
        situacao=dados.situacao,
        motivo_atraso=motivo_final,
        observacao=dados.observacao,
    )
    session.add(fup)
    session.commit()

    # espelha a situação/motivo mais recente no pedido, para facilitar filtro/exibição
    pedido = session.get(Pedido, fup.numero_pedido)
    pedido.motivo_atraso_fup = _texto_situacao_exibicao(fup.situacao, fup.motivo_atraso, fup.observacao)
    session.add(pedido)
    session.commit()
    session.refresh(fup)  # por último: o commit acima expira os dados do fup, precisa recarregar antes de devolver
    return fup


@app.put("/api/fup/{fup_id}")
def editar_fup(fup_id: int, dados: FupRegistroCreate, session: Session = Depends(get_session)):
    fup = session.get(FupRegistro, fup_id)
    if not fup:
        raise HTTPException(404, "Registro de FUP não encontrado")
    _validar_fup(dados)
    fup.data_referencia = dados.data_referencia
    fup.situacao = dados.situacao
    fup.motivo_atraso = None if dados.situacao == "ok" else dados.motivo_atraso
    fup.observacao = dados.observacao
    session.add(fup)
    session.commit()
    _recalcular_motivo_espelhado(fup.numero_pedido, session)
    session.refresh(fup)  # por último: a linha acima faz commit e expira os dados do fup
    return fup


@app.delete("/api/fup/{fup_id}")
def apagar_fup(fup_id: int, session: Session = Depends(get_session)):
    fup = session.get(FupRegistro, fup_id)
    if not fup:
        raise HTTPException(404, "Registro de FUP não encontrado")
    numero_pedido = fup.numero_pedido
    session.delete(fup)
    session.commit()
    _recalcular_motivo_espelhado(numero_pedido, session)
    return {"ok": True}


# ---------------------------------------------------------------------
# Avisos — pedidos faturados, sem canhoto, além do prazo esperado pro tipo
# de entrega. Separado do FUP (contexto de negócio diferente).
#
# Um pedido com aviso_entrega=True pode estar em 2 estados:
#   - "avisos"   -> ainda sem nenhum registro de investigação, ou o registro
#                   mais recente tem uma "próxima data limite" que já passou
#                   (a soneca expirou e ele volta a pedir atenção)
#   - "tratados" -> tem um registro recente com próxima data limite no
#                   futuro (ou sem data limite nenhuma)
# Quando o canhoto chega, o pedido sai dos dois — mas o histórico de
# registros nunca é apagado, fica disponível pelo detalhe do pedido.
# ---------------------------------------------------------------------
def _estado_aviso(numero_pedido: str, session: Session) -> str:
    ultimo = session.exec(
        select(AvisoRegistro)
        .where(AvisoRegistro.numero_pedido == numero_pedido)
        .order_by(AvisoRegistro.data_registro.desc(), AvisoRegistro.id.desc())
    ).first()
    if ultimo and (ultimo.proxima_data_limite is None or ultimo.proxima_data_limite > hoje_brasil()):
        return "tratado"
    return "aviso"


@app.get("/api/avisos")
def listar_avisos(
    tipo_entrega: Optional[str] = None,
    data_de: Optional[date] = None,
    data_ate: Optional[date] = None,
    campo_data: str = Query("entrega"),
    busca: Optional[str] = None,
    session: Session = Depends(get_session),
):
    _recalcular_se_necessario(session)
    pedidos = listar_pedidos(
        aba="todos", tipo_entrega=tipo_entrega, status=None, apenas_atrasados=False,
        data_de=data_de, data_ate=data_ate, campo_data=campo_data, cliente=None, busca=busca, session=session,
    )  # type: ignore
    pedidos_com_aviso = [p for p in pedidos if p.aviso_entrega]

    avisos, tratados = [], []
    for p in pedidos_com_aviso:
        if _estado_aviso(p.numero_pedido, session) == "tratado":
            tratados.append(p)
        else:
            avisos.append(p)

    # histórico: TODOS os pedidos que já tiveram algum registro de aviso,
    # mesmo depois de Encerrado/Cancelado (sem isso, o pedido some da tela
    # assim que o canhoto chega, perdendo o rastro de que foi acompanhado)
    numeros_com_historico = session.exec(select(AvisoRegistro.numero_pedido).distinct()).all()
    historico = []
    for numero in numeros_com_historico:
        p = session.get(Pedido, numero)
        if p:
            historico.append(p)
    historico.sort(key=lambda p: p.data_emissao or date.min, reverse=True)

    return {"avisos": avisos, "tratados": tratados, "historico": historico}


@app.get("/api/avisos/registros")
def listar_avisos_registros(session: Session = Depends(get_session)):
    return session.exec(select(AvisoRegistro).order_by(AvisoRegistro.data_registro.desc())).all()


@app.post("/api/avisos/registros")
def criar_aviso_registro(dados: AvisoRegistroCreate, session: Session = Depends(get_session)):
    if not session.get(Pedido, dados.numero_pedido):
        raise HTTPException(404, "Pedido não encontrado")
    if not dados.motivo or not dados.motivo.strip():
        raise HTTPException(400, "Motivo é obrigatório")
    registro = AvisoRegistro(**dados.dict())
    session.add(registro)
    session.commit()
    session.refresh(registro)
    return registro


@app.put("/api/avisos/registros/{registro_id}")
def editar_aviso_registro(registro_id: int, dados: AvisoRegistroCreate, session: Session = Depends(get_session)):
    registro = session.get(AvisoRegistro, registro_id)
    if not registro:
        raise HTTPException(404, "Registro de aviso não encontrado")
    if not dados.motivo or not dados.motivo.strip():
        raise HTTPException(400, "Motivo é obrigatório")
    registro.data_registro = dados.data_registro
    registro.motivo = dados.motivo
    registro.proxima_data_limite = dados.proxima_data_limite
    session.add(registro)
    session.commit()
    session.refresh(registro)
    return registro


@app.delete("/api/avisos/registros/{registro_id}")
def apagar_aviso_registro(registro_id: int, session: Session = Depends(get_session)):
    registro = session.get(AvisoRegistro, registro_id)
    if not registro:
        raise HTTPException(404, "Registro de aviso não encontrado")
    session.delete(registro)
    session.commit()
    return {"ok": True}


# ---------------------------------------------------------------------
# Verificação de transportadora — controle independente do Aviso de
# canhoto: assim que um pedido Transportadora vira Faturado, precisa de
# confirmação manual de que a coleta foi chamada, sem esperar dia nenhum.
# Quando o canhoto chega, o pedido já vira Encerrado sozinho (lógica que
# já existe) e sai da lista de "Faturado" — não precisa de nenhuma regra
# extra ligando "tem canhoto" a "foi chamado".
# ---------------------------------------------------------------------
def _transportadora_confirmada(numero_pedido: str, session: Session) -> bool:
    return session.exec(
        select(TransportadoraRegistro)
        .where(TransportadoraRegistro.numero_pedido == numero_pedido, TransportadoraRegistro.chamado == True)  # noqa: E712
    ).first() is not None


@app.get("/api/transportadora")
def listar_transportadora(
    data_de: Optional[date] = None,
    data_ate: Optional[date] = None,
    campo_data: str = Query("entrega"),
    busca: Optional[str] = None,
    session: Session = Depends(get_session),
):
    _recalcular_se_necessario(session)
    pedidos = listar_pedidos(
        aba="todos", tipo_entrega="Transportadora", status="Faturado", apenas_atrasados=False,
        data_de=data_de, data_ate=data_ate, campo_data=campo_data, cliente=None, busca=busca, session=session,
    )  # type: ignore

    pendentes, confirmados = [], []
    for p in pedidos:
        if _transportadora_confirmada(p.numero_pedido, session):
            confirmados.append(p)
        else:
            pendentes.append(p)

    # histórico: todo pedido que já teve algum registro, mesmo depois de
    # virar Encerrado — mesmo espírito do histórico de Avisos
    numeros_com_historico = session.exec(select(TransportadoraRegistro.numero_pedido).distinct()).all()
    historico = []
    for numero in numeros_com_historico:
        p = session.get(Pedido, numero)
        if p:
            historico.append(p)
    historico.sort(key=lambda p: p.data_emissao or date.min, reverse=True)

    return {"pendentes": pendentes, "confirmados": confirmados, "historico": historico}


@app.get("/api/transportadora/registros")
def listar_transportadora_registros(session: Session = Depends(get_session)):
    return session.exec(select(TransportadoraRegistro).order_by(TransportadoraRegistro.data_registro.desc())).all()


@app.post("/api/transportadora/registros")
def criar_transportadora_registro(dados: TransportadoraRegistroCreate, session: Session = Depends(get_session)):
    if not session.get(Pedido, dados.numero_pedido):
        raise HTTPException(404, "Pedido não encontrado")
    registro = TransportadoraRegistro(**dados.dict())
    session.add(registro)
    session.commit()
    session.refresh(registro)
    return registro


@app.put("/api/transportadora/registros/{registro_id}")
def editar_transportadora_registro(registro_id: int, dados: TransportadoraRegistroCreate, session: Session = Depends(get_session)):
    registro = session.get(TransportadoraRegistro, registro_id)
    if not registro:
        raise HTTPException(404, "Registro de transportadora não encontrado")
    registro.data_registro = dados.data_registro
    registro.chamado = dados.chamado
    registro.quem_chamou = dados.quem_chamou
    registro.observacao = dados.observacao
    session.add(registro)
    session.commit()
    session.refresh(registro)
    return registro


@app.delete("/api/transportadora/registros/{registro_id}")
def apagar_transportadora_registro(registro_id: int, session: Session = Depends(get_session)):
    registro = session.get(TransportadoraRegistro, registro_id)
    if not registro:
        raise HTTPException(404, "Registro de transportadora não encontrado")
    session.delete(registro)
    session.commit()
    return {"ok": True}


# ---------------------------------------------------------------------
# Terceirização — lead time de industrialização (ex: zincagem na JJ Leste).
# Totalmente independente do fluxo de Pedidos.
# ---------------------------------------------------------------------
FORNECEDOR_PADRAO = "JJ LESTE GALVANIZACAO LTDA"


@app.get("/api/terceirizacao/fornecedores")
def listar_fornecedores(session: Session = Depends(get_session)):
    """Lista os fornecedores já usados, pra alimentar sugestões na tela
    (além do padrão), preparando pra quando houver mais de um."""
    saidas = session.exec(select(NotaSaida.fornecedor).distinct()).all()
    retornos = session.exec(select(NotaRetorno.fornecedor).distinct()).all()
    fornecedores = sorted(set(saidas) | set(retornos) | {FORNECEDOR_PADRAO})
    return fornecedores


@app.get("/api/terceirizacao/saida/{numero_nota}")
def obter_nota_saida(numero_nota: str, session: Session = Depends(get_session)):
    nota = session.get(NotaSaida, numero_nota)
    if not nota:
        raise HTTPException(404, "Nota de saída não encontrada")
    return nota


@app.get("/api/terceirizacao/retorno/{numero_nota}")
def obter_nota_retorno(numero_nota: str, session: Session = Depends(get_session)):
    nota = session.get(NotaRetorno, numero_nota)
    if not nota:
        raise HTTPException(404, "Nota de retorno não encontrada")
    return nota


@app.get("/api/terceirizacao")
def obter_terceirizacao(
    fornecedor: Optional[str] = None,
    session: Session = Depends(get_session),
):
    dados = montar_pares(session, fornecedor=fornecedor)
    return dados


@app.post("/api/terceirizacao/saida")
def criar_nota_saida(dados: NotaSaidaCreate, session: Session = Depends(get_session)):
    if session.get(NotaSaida, dados.numero_nota):
        raise HTTPException(409, f"Já existe uma nota de saída com o número {dados.numero_nota}")
    nota = NotaSaida(**dados.dict())
    session.add(nota)
    session.commit()
    session.refresh(nota)
    return nota


# ---------------------------------------------------------------------
# PDF original das notas importadas — guardado em arquivo (pasta "pdfs"
# ao lado do banco, ou seja, dentro do volume do Railway), nunca no banco.
# Na pré-visualização o PDF fica numa pasta temporária (token); só vira
# definitivo quando a importação é confirmada.
# ---------------------------------------------------------------------
PASTA_PDFS = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "pdfs")
RE_TOKEN_PDF = re.compile(r"^[0-9a-f]{32}$")


def _nome_seguro(numero_nota: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", numero_nota or "")


def _caminho_pdf(tipo_nota: str, numero_nota: str) -> str:
    return os.path.join(PASTA_PDFS, tipo_nota, _nome_seguro(numero_nota) + ".pdf")


def _guardar_pdf_temporario(conteudo: bytes) -> Optional[str]:
    """Guarda o PDF da pré-visualização e devolve um token. Falha aqui nunca
    atrapalha a importação (o PDF original é um extra) — devolve None."""
    try:
        pasta_tmp = os.path.join(PASTA_PDFS, "tmp")
        os.makedirs(pasta_tmp, exist_ok=True)
        agora = time.time()
        for nome in os.listdir(pasta_tmp):  # limpa temporários com mais de 1 dia
            caminho = os.path.join(pasta_tmp, nome)
            if agora - os.path.getmtime(caminho) > 86400:
                os.remove(caminho)
        token = uuid.uuid4().hex
        with open(os.path.join(pasta_tmp, token + ".pdf"), "wb") as f:
            f.write(conteudo)
        return token
    except OSError:
        return None


def _fixar_pdf(token: Optional[str], tipo_nota: str, numero_nota: str):
    """Move o PDF temporário pro lugar definitivo da nota (substitui o anterior)."""
    if not token or not RE_TOKEN_PDF.match(token):
        return
    origem = os.path.join(PASTA_PDFS, "tmp", token + ".pdf")
    if not os.path.isfile(origem):
        return
    try:
        destino = _caminho_pdf(tipo_nota, numero_nota)
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        shutil.move(origem, destino)
    except OSError:
        pass


def _apagar_pdf_da_nota(tipo_nota: str, numero_nota: str):
    try:
        os.remove(_caminho_pdf(tipo_nota, numero_nota))
    except OSError:
        pass


def _mover_pdf_da_nota(tipo_nota: str, numero_antigo: str, numero_novo: str):
    origem = _caminho_pdf(tipo_nota, numero_antigo)
    if os.path.isfile(origem):
        try:
            shutil.move(origem, _caminho_pdf(tipo_nota, numero_novo))
        except OSError:
            pass


def _apagar_itens_da_nota(tipo_nota: str, numero_nota: str, session: Session):
    itens = session.exec(
        select(NotaItem).where(NotaItem.tipo_nota == tipo_nota, NotaItem.numero_nota == numero_nota)
    ).all()
    for item in itens:
        session.delete(item)


@app.delete("/api/terceirizacao/saida/{numero_nota}")
def apagar_nota_saida(numero_nota: str, session: Session = Depends(get_session)):
    nota = session.get(NotaSaida, numero_nota)
    if not nota:
        raise HTTPException(404, "Nota de saída não encontrada")
    _apagar_itens_da_nota("saida", numero_nota, session)  # senão fica item órfão, igual ao bug do boleto/cobrança
    session.delete(nota)
    session.commit()
    _apagar_pdf_da_nota("saida", numero_nota)
    return {"ok": True}


@app.put("/api/terceirizacao/saida/{numero_nota_atual}")
def editar_nota_saida(numero_nota_atual: str, dados: NotaSaidaEditar, session: Session = Depends(get_session)):
    nota = session.get(NotaSaida, numero_nota_atual)
    if not nota:
        raise HTTPException(404, "Nota de saída não encontrada")

    if dados.numero_nota != numero_nota_atual:
        # Trocou o número (o identificador) — precisa recriar com a nova
        # chave e atualizar os retornos que estavam vinculados à antiga,
        # pra não perder o vínculo.
        if session.get(NotaSaida, dados.numero_nota):
            raise HTTPException(409, f"Já existe uma nota de saída com o número {dados.numero_nota}")
        dados_extras = nota.dict(exclude={"numero_nota", "data_nota", "fornecedor", "created_at"})
        nova = NotaSaida(
            numero_nota=dados.numero_nota,
            data_nota=dados.data_nota,
            fornecedor=dados.fornecedor,
            created_at=nota.created_at,
            **dados_extras,
        )
        session.add(nova)
        retornos_vinculados = session.exec(
            select(NotaRetorno).where(NotaRetorno.numero_nota_saida == numero_nota_atual)
        ).all()
        for r in retornos_vinculados:
            r.numero_nota_saida = dados.numero_nota
            session.add(r)
        itens = session.exec(
            select(NotaItem).where(NotaItem.tipo_nota == "saida", NotaItem.numero_nota == numero_nota_atual)
        ).all()
        for item in itens:
            item.numero_nota = dados.numero_nota
            session.add(item)
        session.delete(nota)
        session.commit()
        session.refresh(nova)
        _mover_pdf_da_nota("saida", numero_nota_atual, dados.numero_nota)
        return nova

    nota.data_nota = dados.data_nota
    nota.fornecedor = dados.fornecedor
    session.add(nota)
    session.commit()
    session.refresh(nota)
    return nota


@app.get("/api/terceirizacao/extrair-vinculo")
def extrair_vinculo(informacoes_adicionais: str = Query(...)):
    """Pré-visualização: extrai o número da nota de saída do texto colado,
    sem salvar nada — usado pra preencher o formulário automaticamente
    antes do usuário confirmar."""
    numero = extrair_numero_nota_saida(informacoes_adicionais)
    return {"numero_nota_saida": numero, "encontrado": numero is not None}


@app.post("/api/terceirizacao/retorno")
def criar_nota_retorno(dados: NotaRetornoCreate, session: Session = Depends(get_session)):
    if session.get(NotaRetorno, dados.numero_nota):
        raise HTTPException(409, f"Já existe uma nota de retorno com o número {dados.numero_nota}")

    numero_saida = dados.numero_nota_saida
    vinculo_manual = bool(numero_saida)
    if not numero_saida and dados.informacoes_adicionais:
        numero_saida = extrair_numero_nota_saida(dados.informacoes_adicionais)
        vinculo_manual = False

    nota = NotaRetorno(
        numero_nota=dados.numero_nota,
        data_nota=dados.data_nota,
        fornecedor=dados.fornecedor,
        numero_nota_saida=numero_saida,
        informacoes_adicionais=dados.informacoes_adicionais,
        vinculo_manual=vinculo_manual,
    )
    session.add(nota)
    session.commit()
    session.refresh(nota)
    return nota


@app.put("/api/terceirizacao/retorno/{numero_nota}/vincular")
def vincular_nota_retorno_manualmente(
    numero_nota: str,
    numero_nota_saida: str = Query(...),
    session: Session = Depends(get_session),
):
    """Permite vincular (ou corrigir o vínculo de) uma nota de retorno
    manualmente, pros casos em que a extração automática não encontrou nada
    ou encontrou errado."""
    nota = session.get(NotaRetorno, numero_nota)
    if not nota:
        raise HTTPException(404, "Nota de retorno não encontrada")
    if not session.get(NotaSaida, numero_nota_saida):
        raise HTTPException(404, f"Nota de saída {numero_nota_saida} não encontrada")
    nota.numero_nota_saida = numero_nota_saida
    nota.vinculo_manual = True
    session.add(nota)
    session.commit()
    return {"ok": True}


@app.delete("/api/terceirizacao/retorno/{numero_nota}")
def apagar_nota_retorno(numero_nota: str, session: Session = Depends(get_session)):
    nota = session.get(NotaRetorno, numero_nota)
    if not nota:
        raise HTTPException(404, "Nota de retorno não encontrada")
    _apagar_itens_da_nota("retorno", numero_nota, session)
    session.delete(nota)
    session.commit()
    _apagar_pdf_da_nota("retorno", numero_nota)
    return {"ok": True}


@app.put("/api/terceirizacao/retorno/{numero_nota_atual}")
def editar_nota_retorno(numero_nota_atual: str, dados: NotaRetornoEditar, session: Session = Depends(get_session)):
    nota = session.get(NotaRetorno, numero_nota_atual)
    if not nota:
        raise HTTPException(404, "Nota de retorno não encontrada")
    if dados.numero_nota_saida and not session.get(NotaSaida, dados.numero_nota_saida):
        raise HTTPException(404, f"Nota de saída {dados.numero_nota_saida} não encontrada")

    if dados.numero_nota != numero_nota_atual:
        if session.get(NotaRetorno, dados.numero_nota):
            raise HTTPException(409, f"Já existe uma nota de retorno com o número {dados.numero_nota}")
        dados_extras = nota.dict(exclude={
            "numero_nota", "data_nota", "fornecedor", "numero_nota_saida",
            "informacoes_adicionais", "vinculo_manual", "created_at",
        })
        nova = NotaRetorno(
            numero_nota=dados.numero_nota,
            data_nota=dados.data_nota,
            fornecedor=dados.fornecedor,
            numero_nota_saida=dados.numero_nota_saida,
            informacoes_adicionais=dados.informacoes_adicionais,
            vinculo_manual=True,
            created_at=nota.created_at,
            **dados_extras,
        )
        session.add(nova)
        itens = session.exec(
            select(NotaItem).where(NotaItem.tipo_nota == "retorno", NotaItem.numero_nota == numero_nota_atual)
        ).all()
        for item in itens:
            item.numero_nota = dados.numero_nota
            session.add(item)
        session.delete(nota)
        session.commit()
        session.refresh(nova)
        _mover_pdf_da_nota("retorno", numero_nota_atual, dados.numero_nota)
        return nova

    nota.data_nota = dados.data_nota
    nota.fornecedor = dados.fornecedor
    nota.numero_nota_saida = dados.numero_nota_saida
    nota.informacoes_adicionais = dados.informacoes_adicionais
    nota.vinculo_manual = True
    session.add(nota)
    session.commit()
    session.refresh(nota)
    return nota


# ---------------------------------------------------------------------
# Importar nota por PDF (DANFE) — fluxo em 2 passos:
#   1) /importar-pdf (preview): lê o PDF, confere duplicidade, NÃO salva
#      nada — devolve os dados pro usuário revisar/corrigir na tela.
#   2) /confirmar-importacao: recebe os dados (já revisados) e só então
#      grava no banco — cria nota nova, OU completa um registro antigo
#      que já existia sem PDF (backfill), OU recusa se já foi importada.
# ---------------------------------------------------------------------
def _status_importacao(Model, numero_nota: Optional[str], chave_acesso: Optional[str], session: Session) -> str:
    """'novo' | 'enriquecer' | 'duplicado' — ver fluxo acima."""
    if chave_acesso:
        existente_por_chave = session.exec(
            select(Model).where(Model.chave_acesso == chave_acesso)
        ).first()
        if existente_por_chave:
            return "duplicado"
    if numero_nota:
        existente_por_numero = session.get(Model, numero_nota)
        if existente_por_numero:
            # já tem chave de acesso própria -> já foi importado por PDF antes
            # (mesmo que uma chave diferente, o que seria uma inconsistência
            # de dado real que merece uma olhada manual, não uma sobrescrita)
            return "duplicado" if existente_por_numero.chave_acesso else "enriquecer"
    return "novo"


def _restaurar_se_apagada(Model, numero_nota: Optional[str], session: Session) -> bool:
    """v2: importar de novo o PDF de uma nota apagada na tela nova traz a nota de volta."""
    nota = session.get(Model, numero_nota) if numero_nota else None
    if nota is not None and getattr(nota, "apagada_em", None):
        nota.apagada_em = None
        nota.apagada_por = None
        session.add(nota)
        session.flush()
        return True
    return False


def _status_importacao_com_pdf(tipo_nota: str, Model, numero_nota: Optional[str], chave_acesso: Optional[str], session: Session) -> str:
    """Igual a _status_importacao, mas separa um caso: a nota JÁ foi importada
    (mesma chave de acesso) só que o PDF original nunca foi guardado — notas
    importadas antes dessa função existir. Aí o status é 'so_pdf': o PDF é
    guardado e os dados da nota (datas editadas, acabamento etc.) não mudam."""
    status = _status_importacao(Model, numero_nota, chave_acesso, session)
    if status == "duplicado" and chave_acesso and numero_nota:
        existente = session.get(Model, numero_nota)
        if existente and existente.chave_acesso == chave_acesso and not os.path.isfile(_caminho_pdf(tipo_nota, numero_nota)):
            return "so_pdf"
    return status


def _resolver_pesos_itens(itens: List[NotaPdfItemPayload], session: Session) -> list:
    """Cruza cada item pelo código com o catálogo de produtos (ProdutoCatalogo)
    e calcula o peso do item na nota (quantidade × peso unitário do catálogo).
    Item sem código correspondente no catálogo fica sem peso — não impede
    nada, só essa linha não entra nas análises de peso."""
    resolvidos = []
    for item in itens:
        produto = session.get(ProdutoCatalogo, item.codigo_produto)
        peso_unitario = produto.peso_liquido if produto else None
        peso_total = (peso_unitario * item.quantidade) if (peso_unitario is not None and item.quantidade is not None) else None
        resolvidos.append({**item.dict(), "peso_unitario": peso_unitario, "peso_total": peso_total})
    return resolvidos


def _recalcular_pesos_itens_existentes(session: Session) -> int:
    """Recalcula peso_unitario/peso_total de TODOS os itens já salvos no
    banco, cruzando de novo com o catálogo atual. Roda automaticamente
    sempre que o catálogo é (re)importado — cobre tanto o caso de notas
    importadas ANTES do catálogo existir (ficaram sem peso) quanto o
    catálogo tendo mudado depois (peso antigo desatualizado). Não precisa
    reimportar PDF nenhum pra isso. Retorna quantos itens mudaram."""
    itens = session.exec(select(NotaItem)).all()
    atualizados = 0
    for item in itens:
        produto = session.get(ProdutoCatalogo, item.codigo_produto)
        peso_unitario = produto.peso_liquido if produto else None
        peso_total = (peso_unitario * item.quantidade) if (peso_unitario is not None and item.quantidade is not None) else None
        if item.peso_unitario != peso_unitario or item.peso_total != peso_total:
            item.peso_unitario = peso_unitario
            item.peso_total = peso_total
            session.add(item)
            atualizados += 1
    session.commit()
    return atualizados


def _salvar_itens_da_nota(tipo_nota: str, numero_nota: str, itens: List[NotaPdfItemPayload], session: Session):
    """Substitui os itens de uma nota pelos novos (apaga os antigos primeiro
    — evita duplicar item se a mesma nota for reimportada pra corrigir algo)."""
    # guarda o acabamento (GE/BICRO) já marcado, por código + ordem dentro do código,
    # pra não perder quando a nota é reimportada
    antigos = session.exec(
        select(NotaItem).where(NotaItem.tipo_nota == tipo_nota, NotaItem.numero_nota == numero_nota).order_by(NotaItem.id)
    ).all()
    acabamentos = {}
    for a in antigos:
        acabamentos.setdefault(a.codigo_produto, []).append(a.acabamento)
    _apagar_itens_da_nota(tipo_nota, numero_nota, session)
    usados = {}
    for item_dados in _resolver_pesos_itens(itens, session):
        cod = item_dados["codigo_produto"]
        pos = usados.get(cod, 0)
        usados[cod] = pos + 1
        lista = acabamentos.get(cod, [])
        item_dados["acabamento"] = lista[pos] if pos < len(lista) else None
        session.add(NotaItem(numero_nota=numero_nota, tipo_nota=tipo_nota, **item_dados))


def _payload_de_dados_pdf(dados: dict) -> dict:
    """Converte o dict cru do parser (app/terceirizacao_pdf.py) pro formato
    do NotaPdfPayload — mapeia nomes (data_emissao -> data_nota, o vínculo
    detectado -> numero_nota_saida inicial) pra já vir pronto pra revisão."""
    return {
        "numero_nota": dados["numero_nota"],
        "data_nota": dados["data_emissao"],
        "fornecedor": dados["fornecedor"],
        "serie": dados["serie"],
        "chave_acesso": dados["chave_acesso"],
        "cnpj_fornecedor": dados["cnpj_fornecedor"],
        "natureza_operacao": dados["natureza_operacao"],
        "protocolo_autorizacao": dados["protocolo_autorizacao"],
        "data_autorizacao": dados["data_autorizacao"],
        "data_saida_entrada": dados["data_saida_entrada"],
        "hora_saida": dados["hora_saida"],
        "peso_bruto": dados["peso_bruto"],
        "peso_liquido": dados["peso_liquido"],
        "valor_total_produtos": dados["valor_total_produtos"],
        "valor_total_nota": dados["valor_total_nota"],
        "valor_frete": dados["valor_frete"],
        "valor_seguro": dados["valor_seguro"],
        "valor_desconto": dados["valor_desconto"],
        "valor_outras_despesas": dados["valor_outras_despesas"],
        "valor_ipi": dados["valor_ipi"],
        "numero_fatura": dados["numero_fatura"],
        "parcelas": dados["parcelas"],
        "transportador_nome": dados["transportador_nome"],
        "transportador_cnpj": dados["transportador_cnpj"],
        "informacoes_complementares": dados["informacoes_complementares"],
        "numero_nota_saida": dados["vinculo_nota_saida"],
        "vinculo_detectado_automaticamente": dados["vinculo_nota_saida"],
        "texto_bruto": dados["texto_bruto"],
        "itens": dados["itens"],
        "pdf_token": None,
    }


@app.post("/api/terceirizacao/catalogo/importar")
async def importar_catalogo_produtos(file: UploadFile = File(...), session: Session = Depends(get_session),
                                     por: Optional[str] = Depends(usuario_atual)):
    """Importa (upsert, nunca duplica) a planilha Gd_Produtos do ERP —
    é dela que vem o peso por unidade de cada código de produto, usado
    pra calcular o peso de cada item das notas de Terceirização."""
    if not file.filename.lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, "Envie um arquivo Excel (.xlsx ou .xls)")
    content = await file.read()
    try:
        df = pd.read_excel(io.BytesIO(content))
    except Exception as e:
        raise HTTPException(400, f"Não consegui ler o Excel: {e}")
    resultado = _importar_catalogo_df(df, session)
    registrar_importacao(session, "catalogo", file.filename, _resumo_catalogo(resultado), resultado["avisos"], por)
    return resultado


def _resumo_catalogo(r: dict) -> str:
    return f"{r['criados'] + r['atualizados']} produtos · {r['criados']} novos · {r['itens_recalculados']} itens de notas recalculados"


def _importar_catalogo_df(df, session: Session) -> dict:
    colunas = {str(c).strip(): c for c in df.columns}
    col_codigo = colunas.get("Cód.Item")
    if not col_codigo:
        raise HTTPException(400, "Essa planilha não tem a coluna 'Cód.Item' esperada (exporte o Gd_Produtos do ERP)")
    col_desc = colunas.get("Descrição do Grupo")
    col_ncm = colunas.get("Código NCM")
    col_unid = colunas.get("Unid.")
    col_peso_liq = colunas.get("Peso Líquido")
    col_peso_bru = colunas.get("Peso Bruto")

    def _texto(valor):
        return str(valor).strip() if pd.notna(valor) else None

    def _numero(valor):
        return float(valor) if pd.notna(valor) else None

    # Coluna que não veio na planilha não apaga o que já existe no catálogo
    # (ex.: Gd_Produtos exportado sem "Peso Líquido"/"Peso Bruto" apagava
    # o peso de todos os itens da Terceirização). E célula vazia nunca
    # substitui um valor que já existe.
    leitores = {
        "descricao": (col_desc, _texto),
        "ncm": (col_ncm, _texto),
        "unidade": (col_unid, _texto),
        "peso_liquido": (col_peso_liq, _numero),
        "peso_bruto": (col_peso_bru, _numero),
    }
    avisos = []
    if not col_peso_liq and not col_peso_bru:
        avisos.append(
            "A planilha veio sem as colunas \"Peso Líquido\" e \"Peso Bruto\". "
            "Os pesos que o FlowLog já tinha foram mantidos. Para atualizar pesos, "
            "exporte de novo com essas colunas."
        )
    elif not col_peso_liq:
        avisos.append("A planilha veio sem a coluna \"Peso Líquido\" (a que calcula o peso das notas). Os pesos líquidos foram mantidos.")

    criados = atualizados = ignorados = 0
    for _, linha in df.iterrows():
        bruto = linha.get(col_codigo)
        if pd.isna(bruto):
            ignorados += 1
            continue
        codigo = str(int(bruto)) if isinstance(bruto, float) and bruto.is_integer() else str(bruto).strip()
        if not codigo:
            ignorados += 1
            continue

        dados_produto = {
            campo: ler(linha.get(coluna))
            for campo, (coluna, ler) in leitores.items()
            if coluna
        }
        existente = session.get(ProdutoCatalogo, codigo)
        if existente:
            for campo, valor in dados_produto.items():
                if valor is not None:
                    setattr(existente, campo, valor)
            existente.atualizado_em = datetime.utcnow()
            session.add(existente)
            atualizados += 1
        else:
            session.add(ProdutoCatalogo(codigo_item=codigo, atualizado_em=datetime.utcnow(), **dados_produto))
            criados += 1
    session.commit()
    itens_recalculados = _recalcular_pesos_itens_existentes(session) if col_peso_liq else 0
    if ignorados:
        avisos.append(f"{ignorados} linha(s) sem \"Cód.Item\" foram ignoradas.")
    return {
        "ok": True, "criados": criados, "atualizados": atualizados, "ignorados": ignorados,
        "itens_recalculados": itens_recalculados, "avisos": avisos,
    }


@app.post("/api/terceirizacao/saida/importar-pdf")
async def importar_pdf_nota_saida(file: UploadFile = File(...), session: Session = Depends(get_session)):
    conteudo = await file.read()
    try:
        dados = parse_danfe_pdf(conteudo)
    except Exception as e:
        raise HTTPException(400, f"Não consegui ler esse PDF: {e}")

    if not dados["numero_nota"]:
        return {"status": "erro_leitura", "mensagem": "Não consegui identificar o número da nota neste PDF. Preencha manualmente.", "dados": None}

    aviso_direcao = None
    if dados["direcao"] == "retorno":
        aviso_direcao = "Pelo CFOP dos itens, este PDF parece ser uma nota de RETORNO, não de saída. Confira antes de importar."

    status = _status_importacao_com_pdf("saida", NotaSaida, dados["numero_nota"], dados["chave_acesso"], session)
    _existente = session.get(NotaSaida, dados["numero_nota"])
    apagada = bool(_existente is not None and getattr(_existente, "apagada_em", None))
    if status == "duplicado" and apagada:
        status = "restaurada"  # v2: a nota tinha sido apagada; ao gravar, ela volta
    # se o CFOP diz que é do outro tipo, segue o aviso de direção (a tela tenta o outro tipo)
    bloqueio = _cfop_bloqueado("saida", dados.get("cfops")) if dados.get("direcao") in (None, "saida") else None
    if bloqueio:
        return {"status": "bloqueada", "mensagem": bloqueio, "avisos_leitura": [], "aviso_direcao": None, "dados": _payload_de_dados_pdf(dados)}
    payload = _payload_de_dados_pdf(dados)
    if status != "duplicado":
        payload["pdf_token"] = _guardar_pdf_temporario(conteudo)
    return {
        "status": status,
        "aviso_direcao": aviso_direcao,
        "avisos_leitura": _avisos_leitura(dados),
        "apagada": apagada,
        "mensagem": ("Esta nota tinha sido apagada no FlowLog. Ao gravar, ela volta para a lista." if apagada else
                     "Esta nota já foi importada anteriormente." if status == "duplicado" else
                     "Esta nota já foi importada, mas o PDF original não estava guardado. Ao registrar, só o PDF é guardado — os dados da nota não mudam." if status == "so_pdf" else None),
        "dados": payload,
    }


@app.post("/api/terceirizacao/saida/confirmar-importacao")
def confirmar_importacao_nota_saida(payload: NotaPdfPayload, session: Session = Depends(get_session)):
    if not payload.numero_nota or not payload.data_nota:
        raise HTTPException(422, "Número e data da nota são obrigatórios")
    bloqueio = _cfop_bloqueado("saida", [i.cfop for i in payload.itens])
    if bloqueio:
        raise HTTPException(400, bloqueio)
    restaurada = _restaurar_se_apagada(NotaSaida, payload.numero_nota, session)
    status = _status_importacao_com_pdf("saida", NotaSaida, payload.numero_nota, payload.chave_acesso, session)
    if status == "duplicado" and restaurada:
        session.commit()
        return {"status": "restaurada", "nota": session.get(NotaSaida, payload.numero_nota)}
    if status == "duplicado":
        raise HTTPException(409, "Esta nota já foi importada anteriormente.")
    if status == "so_pdf":  # só guarda o PDF; não mexe em nenhum dado da nota
        session.commit()  # grava a volta da nota, se ela tinha sido apagada
        _fixar_pdf(payload.pdf_token, "saida", payload.numero_nota)
        return {"status": "so_pdf", "nota": session.get(NotaSaida, payload.numero_nota)}

    campos = payload.dict(exclude={"numero_nota", "numero_nota_saida", "vinculo_detectado_automaticamente", "itens", "informacoes_complementares", "parcelas", "pdf_token"})
    campos["parcelas_json"] = json.dumps(payload.parcelas, ensure_ascii=False) if payload.parcelas else None

    if status == "enriquecer":
        nota = session.get(NotaSaida, payload.numero_nota)
        for campo, valor in campos.items():
            if campo in ("data_nota", "fornecedor") and getattr(nota, campo):
                continue  # nota lançada à mão: a data e o fornecedor dela valem (o PDF só completa)
            setattr(nota, campo, valor)
        session.add(nota)
    else:
        nota = NotaSaida(numero_nota=payload.numero_nota, **campos)
        session.add(nota)

    _salvar_itens_da_nota("saida", payload.numero_nota, payload.itens, session)
    session.commit()
    session.refresh(nota)
    _fixar_pdf(payload.pdf_token, "saida", payload.numero_nota)
    return {"status": status, "nota": nota}


@app.post("/api/terceirizacao/retorno/importar-pdf")
async def importar_pdf_nota_retorno(file: UploadFile = File(...), session: Session = Depends(get_session)):
    conteudo = await file.read()
    try:
        dados = parse_danfe_pdf(conteudo)
    except Exception as e:
        raise HTTPException(400, f"Não consegui ler esse PDF: {e}")

    if not dados["numero_nota"]:
        return {"status": "erro_leitura", "mensagem": "Não consegui identificar o número da nota neste PDF. Preencha manualmente.", "dados": None}

    aviso_direcao = None
    if dados["direcao"] == "saida":
        aviso_direcao = "Pelo CFOP dos itens, este PDF parece ser uma nota de SAÍDA, não de retorno. Confira antes de importar."

    status = _status_importacao_com_pdf("retorno", NotaRetorno, dados["numero_nota"], dados["chave_acesso"], session)
    _existente = session.get(NotaRetorno, dados["numero_nota"])
    apagada = bool(_existente is not None and getattr(_existente, "apagada_em", None))
    if status == "duplicado" and apagada:
        status = "restaurada"  # v2: a nota tinha sido apagada; ao gravar, ela volta
    # se o CFOP diz que é do outro tipo, segue o aviso de direção (a tela tenta o outro tipo)
    bloqueio = _cfop_bloqueado("retorno", dados.get("cfops")) if dados.get("direcao") in (None, "retorno") else None
    if bloqueio:
        return {"status": "bloqueada", "mensagem": bloqueio, "avisos_leitura": [], "aviso_direcao": None, "dados": _payload_de_dados_pdf(dados)}
    payload = _payload_de_dados_pdf(dados)
    if status != "duplicado":
        payload["pdf_token"] = _guardar_pdf_temporario(conteudo)
    aviso_vinculo = None
    if not payload["numero_nota_saida"]:
        aviso_vinculo = "Não encontrei o vínculo com a nota de saída automaticamente — selecione manualmente antes de confirmar, se souber qual é."
    return {
        "status": status,
        "aviso_direcao": aviso_direcao,
        "aviso_vinculo": aviso_vinculo,
        "avisos_leitura": _avisos_leitura(dados),
        "apagada": apagada,
        "mensagem": ("Esta nota tinha sido apagada no FlowLog. Ao gravar, ela volta para a lista." if apagada else
                     "Esta nota já foi importada anteriormente." if status == "duplicado" else
                     "Esta nota já foi importada, mas o PDF original não estava guardado. Ao registrar, só o PDF é guardado — os dados da nota não mudam." if status == "so_pdf" else None),
        "dados": payload,
    }


@app.post("/api/terceirizacao/retorno/confirmar-importacao")
def confirmar_importacao_nota_retorno(payload: NotaPdfPayload, session: Session = Depends(get_session)):
    if not payload.numero_nota or not payload.data_nota:
        raise HTTPException(422, "Número e data da nota são obrigatórios")
    bloqueio = _cfop_bloqueado("retorno", [i.cfop for i in payload.itens])
    if bloqueio:
        raise HTTPException(400, bloqueio)
    restaurada = _restaurar_se_apagada(NotaRetorno, payload.numero_nota, session)
    status = _status_importacao_com_pdf("retorno", NotaRetorno, payload.numero_nota, payload.chave_acesso, session)
    if status == "duplicado" and restaurada:
        session.commit()
        return {"status": "restaurada", "nota": session.get(NotaRetorno, payload.numero_nota)}
    if status == "duplicado":
        raise HTTPException(409, "Esta nota já foi importada anteriormente.")
    if status == "so_pdf":  # só guarda o PDF; não mexe em nenhum dado da nota
        session.commit()  # grava a volta da nota, se ela tinha sido apagada
        _fixar_pdf(payload.pdf_token, "retorno", payload.numero_nota)
        return {"status": "so_pdf", "nota": session.get(NotaRetorno, payload.numero_nota)}

    vinculo_manual = bool(payload.numero_nota_saida) and (payload.numero_nota_saida != payload.vinculo_detectado_automaticamente)
    campos = payload.dict(exclude={"numero_nota", "numero_nota_saida", "vinculo_detectado_automaticamente", "itens", "informacoes_complementares", "parcelas", "pdf_token"})
    campos["parcelas_json"] = json.dumps(payload.parcelas, ensure_ascii=False) if payload.parcelas else None
    campos["informacoes_adicionais"] = payload.informacoes_complementares

    if status == "enriquecer":
        nota = session.get(NotaRetorno, payload.numero_nota)
        for campo, valor in campos.items():
            if campo in ("data_nota", "fornecedor") and getattr(nota, campo):
                continue  # nota lançada à mão: a data e o fornecedor dela valem (o PDF só completa)
            setattr(nota, campo, valor)
        if payload.numero_nota_saida and not (nota.numero_nota_saida and nota.vinculo_manual):  # ligação escolhida à mão nunca é trocada pelo PDF
            nota.numero_nota_saida = payload.numero_nota_saida
            nota.vinculo_manual = vinculo_manual
        session.add(nota)
    else:
        nota = NotaRetorno(
            numero_nota=payload.numero_nota,
            numero_nota_saida=payload.numero_nota_saida,
            vinculo_manual=vinculo_manual,
            **campos,
        )
        session.add(nota)

    _salvar_itens_da_nota("retorno", payload.numero_nota, payload.itens, session)
    session.commit()
    session.refresh(nota)
    _fixar_pdf(payload.pdf_token, "retorno", payload.numero_nota)
    return {"status": status, "nota": nota}


# Só estes CFOPs entram na Terceirização (decisão de 19/11): saída = remessa para
# industrialização (5901/6901); retorno = retorno de industrialização (5124/6124).
# Qualquer outro (ex.: 5902, entrada no estoque) é bloqueado.
CFOPS_PERMITIDOS = {"saida": {"5901", "6901"}, "retorno": {"5124", "6124"}}


def _apagar_notas_com_cfop_bloqueado(session: Session) -> None:
    """Uma vez só (19/11): notas já lançadas com CFOP que não entra (ex.: retornos 5902)
    saem das listas e do alerta da zincagem. Não apaga de verdade: marca como apagada
    (itens e PDF ficam) e dá para trazer de volta pela tela."""
    from .models import Configuracao
    if session.get(Configuracao, "limpeza_cfop_19_11"):
        return
    cfops_por_nota: dict = {}
    for tipo, numero, cfop in session.exec(select(NotaItem.tipo_nota, NotaItem.numero_nota, NotaItem.cfop)).all():
        if cfop:
            cfops_por_nota.setdefault((tipo, numero), set()).add(cfop)
    apagadas = []
    agora = datetime.utcnow()
    for (tipo, numero), cfops in cfops_por_nota.items():
        Model = NotaSaida if tipo == "saida" else NotaRetorno if tipo == "retorno" else None
        nota = session.get(Model, numero) if Model else None
        if nota is not None and not nota.apagada_em and _cfop_bloqueado(tipo, cfops):
            nota.apagada_em = agora
            nota.apagada_por = "FlowLog (CFOP " + "/".join(sorted(cfops)) + ")"
            session.add(nota)
            apagadas.append(f"{tipo} {numero}")
    session.add(Configuracao(chave="limpeza_cfop_19_11", valor=", ".join(apagadas) or "nenhuma",
                             atualizado_em=agora, atualizado_por="FlowLog"))
    session.commit()


def _cfop_bloqueado(tipo: str, cfops) -> Optional[str]:
    cfops = {str(c).replace(".", "") for c in (cfops or []) if c}
    if not cfops:
        return None  # PDF sem itens lidos: não dá para conferir
    if tipo not in CFOPS_PERMITIDOS:
        return "Não consegui identificar se é saída ou retorno pelo CFOP."
    fora = sorted(cfops - CFOPS_PERMITIDOS[tipo])
    if fora:
        certo = "5124" if tipo == "retorno" else "5901"
        return f"CFOP {', '.join(c[0] + '.' + c[1:] for c in fora)} não entra na Terceirização (só {certo[0]}.{certo[1:]} {'no retorno' if tipo == 'retorno' else 'na saída'})."
    return None


def _avisos_leitura(dados: dict) -> list:
    """Alertas sobre a leitura do PDF: coisas que o usuário precisa saber
    antes de confiar nos itens (linha não lida, soma que não fecha, nota
    de estoque que não deveria ser lançada)."""
    avisos = []
    itens = dados.get("itens") or []
    nao_lidas = dados.get("linhas_nao_lidas") or []
    if nao_lidas:
        avisos.append(f"{len(nao_lidas)} linha(s) de item do PDF não foram lidas: " + " | ".join(l[:70] for l in nao_lidas[:3]))
    total = dados.get("valor_total_produtos")
    if itens and total is not None:
        soma = sum(i.get("valor_total") or 0 for i in itens)
        if abs(soma - total) > 0.05:
            brl = lambda v: "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
            avisos.append(
                f"A soma dos itens lidos ({brl(soma)}) não bate com o valor dos produtos da nota ({brl(total)}): "
                f"faltam {brl(total - soma)}, algum item pode não ter sido lido."
            )
    return avisos


@app.post("/api/terceirizacao/importar-pdfs-lote")
async def importar_pdfs_em_lote(files: List[UploadFile] = File(...), session: Session = Depends(get_session),
                                por: Optional[str] = Depends(usuario_atual)):
    """Importa vários PDFs de uma vez, sem passo de revisão. Detecta sozinho
    se é saída ou retorno (pelo CFOP). Nota nova é criada; nota que já existia
    só manual é completada SEM mexer em data, fornecedor ou vínculo; nota já
    importada que ficou sem PDF guardado só guarda o PDF; nota já importada
    com PDF e nota de estoque (CFOP 5902) são ignoradas."""
    resultados = []
    for arquivo in files:
        r = {"arquivo": arquivo.filename, "numero_nota": None, "tipo": None, "resultado": "erro", "mensagem": "", "avisos": []}
        resultados.append(r)
        try:
            conteudo = await arquivo.read()
            dados = parse_danfe_pdf(conteudo)
        except Exception as e:
            r["mensagem"] = f"Não consegui ler o PDF: {e}"
            continue
        r["numero_nota"] = dados["numero_nota"]
        r["tipo"] = dados["direcao"]
        if not dados["numero_nota"]:
            r["mensagem"] = "Não identifiquei o número da nota."
            continue
        r["avisos"] = _avisos_leitura(dados)
        bloqueio = _cfop_bloqueado(dados["direcao"], dados.get("cfops")) if dados.get("cfops") else None
        if bloqueio:
            r["resultado"] = "ignorada"
            r["mensagem"] = bloqueio
            continue
        if dados["direcao"] not in ("saida", "retorno"):
            r["mensagem"] = "Não consegui identificar se é saída ou retorno (CFOP dos itens)."
            continue
        if not dados["data_emissao"] or not dados["fornecedor"]:
            r["mensagem"] = "Faltou data de emissão ou fornecedor no PDF — importe esta nota individualmente."
            continue

        tipo = dados["direcao"]
        Model = NotaSaida if tipo == "saida" else NotaRetorno
        voltou = _restaurar_se_apagada(Model, dados["numero_nota"], session)
        if voltou:
            session.commit()
            r["avisos"].append("Esta nota tinha sido apagada no FlowLog e voltou.")
        status = _status_importacao_com_pdf(tipo, Model, dados["numero_nota"], dados["chave_acesso"], session)
        if status == "duplicado" and voltou:
            r["resultado"] = "restaurada"
            r["mensagem"] = "Nota que tinha sido apagada voltou para a lista."
            continue
        if status == "duplicado":
            r["resultado"] = "ignorada"
            r["mensagem"] = "Já importada e com PDF guardado."
            continue

        payload = NotaPdfPayload(**_payload_de_dados_pdf(dados))
        payload.pdf_token = _guardar_pdf_temporario(conteudo)
        existente = session.get(Model, dados["numero_nota"])
        if status == "enriquecer" and existente:
            payload.data_nota = existente.data_nota          # a data pode ter sido ajustada à mão
            payload.fornecedor = existente.fornecedor
            if tipo == "retorno" and existente.numero_nota_saida:
                payload.numero_nota_saida = existente.numero_nota_saida
        try:
            if tipo == "saida":
                confirmar_importacao_nota_saida(payload, session)
            else:
                confirmar_importacao_nota_retorno(payload, session)
        except HTTPException as e:
            session.rollback()
            r["mensagem"] = str(e.detail)
            continue
        r["resultado"] = {"novo": "criada", "enriquecer": "completada", "so_pdf": "pdf_guardado"}[status]
        r["mensagem"] = {
            "novo": "Nota nova registrada.",
            "enriquecer": "Nota que já existia (manual) completada com os dados do PDF.",
            "so_pdf": "Nota já importada: só o PDF foi guardado.",
        }[status]
        if tipo == "retorno":
            nota = session.get(NotaRetorno, dados["numero_nota"])
            r["vinculo"] = nota.numero_nota_saida if nota else None
            if not r["vinculo"]:
                r["avisos"].append("Sem vínculo com nota de saída — vincule manualmente.")
            elif not session.get(NotaSaida, r["vinculo"]):
                r["avisos"].append(f"Vinculada à saída {r['vinculo']}, que ainda não está no FlowLog.")
    contagem = {}
    for r in resultados:
        contagem[r["resultado"]] = contagem.get(r["resultado"], 0) + 1
    registrar_importacao(
        session, "pdfs", f"{len(resultados)} PDF(s)",
        f"{len(resultados)} PDFs · " + " · ".join(f"{n} {k}" for k, n in contagem.items()),
        [f"{r.get('arquivo')}: {r.get('mensagem')}" for r in resultados if r.get("resultado") not in ("importado", "completado")][:20],
        por,
    )
    return {"total": len(resultados), "contagem": contagem, "resultados": resultados}


@app.post("/api/terceirizacao/reprocessar-pdfs")
def reprocessar_pdfs_guardados(session: Session = Depends(get_session)):
    """Relê com o leitor atual todos os PDFs originais guardados e atualiza
    itens e dados fiscais das notas. Não mexe em data, fornecedor nem vínculo
    (podem ter sido ajustados à mão) e mantém o acabamento GE/BICRO marcado."""
    detalhes, reprocessadas, erros = [], 0, 0
    for tipo, Model in (("saida", NotaSaida), ("retorno", NotaRetorno)):
        pasta = os.path.join(PASTA_PDFS, tipo)
        if not os.path.isdir(pasta):
            continue
        for nome in sorted(os.listdir(pasta)):
            if not nome.endswith(".pdf"):
                continue
            numero = nome[:-4]
            nota = session.get(Model, numero)
            if not nota:
                continue
            try:
                with open(os.path.join(pasta, nome), "rb") as f:
                    dados = parse_danfe_pdf(f.read())
                if dados["numero_nota"] != numero:
                    raise ValueError("o número no PDF não bate com o da nota")
                antes = session.exec(select(NotaItem).where(NotaItem.tipo_nota == tipo, NotaItem.numero_nota == numero)).all()
                payload = NotaPdfPayload(**_payload_de_dados_pdf(dados))
                campos = payload.dict(exclude={"numero_nota", "numero_nota_saida", "vinculo_detectado_automaticamente", "itens", "informacoes_complementares", "parcelas", "pdf_token", "data_nota", "fornecedor"})
                campos["parcelas_json"] = json.dumps(payload.parcelas, ensure_ascii=False) if payload.parcelas else None
                if tipo == "retorno":
                    campos["informacoes_adicionais"] = payload.informacoes_complementares
                for campo, valor in campos.items():
                    setattr(nota, campo, valor)
                session.add(nota)
                _salvar_itens_da_nota(tipo, numero, payload.itens, session)
                session.commit()
                reprocessadas += 1
                if len(antes) != len(payload.itens):
                    detalhes.append({"tipo": tipo, "numero_nota": numero, "itens_antes": len(antes), "itens_depois": len(payload.itens)})
            except Exception as e:
                session.rollback()
                erros += 1
                detalhes.append({"tipo": tipo, "numero_nota": numero, "erro": str(e)})
    return {"reprocessadas": reprocessadas, "erros": erros, "detalhes": detalhes}


@app.put("/api/terceirizacao/item/{item_id}/acabamento")
def definir_acabamento_item(item_id: int, dados: ItemAcabamentoPayload, session: Session = Depends(get_session)):
    """Marca como o item de uma nota de SAÍDA deve voltar da galvanização:
    GE (padrão) ou BICRO. Cada linha da nota é um item — se o mesmo código
    vai metade GE e metade BICRO, a nota já tem duas linhas."""
    acabamento = (dados.acabamento or "").strip().upper()
    if acabamento not in ("GE", "BICRO"):
        raise HTTPException(400, "Acabamento deve ser GE ou BICRO")
    item = session.get(NotaItem, item_id)
    if not item or item.tipo_nota != "saida":
        raise HTTPException(404, "Item de nota de saída não encontrado")
    item.acabamento = acabamento
    session.add(item)
    session.commit()
    session.refresh(item)
    return item


def _modelo_da_nota(tipo: str):
    if tipo == "saida":
        return NotaSaida
    if tipo == "retorno":
        return NotaRetorno
    raise HTTPException(404, "Tipo de nota inválido")


def _cfop_da_nota(tipo_nota: str, numero_nota: str, session: Session) -> Optional[str]:
    cfops = session.exec(
        select(NotaItem.cfop).where(NotaItem.tipo_nota == tipo_nota, NotaItem.numero_nota == numero_nota, NotaItem.cfop != None).distinct()  # noqa: E711
    ).all()
    return "/".join(sorted(cfops)) or None


@app.get("/api/terceirizacao/{tipo}/{numero_nota}/detalhe")
def detalhe_nota_terceirizacao(tipo: str, numero_nota: str, session: Session = Depends(get_session)):
    """Tudo de uma nota pra tela de detalhe: dados do cabeçalho, itens com
    peso/valor e a conferência da soma dos itens contra os totais da nota."""
    Model = _modelo_da_nota(tipo)
    nota = session.get(Model, numero_nota)
    if not nota:
        raise HTTPException(404, "Nota não encontrada")

    itens = session.exec(
        select(NotaItem).where(NotaItem.tipo_nota == tipo, NotaItem.numero_nota == numero_nota).order_by(NotaItem.id)
    ).all()
    soma_peso = sum(i.peso_total for i in itens if i.peso_total is not None)
    soma_valor = sum(i.valor_total for i in itens if i.valor_total is not None)
    itens_sem_peso = sum(1 for i in itens if i.peso_total is None)

    peso_nota = nota.peso_bruto
    peso_diverge = False
    if itens and peso_nota is not None and itens_sem_peso == 0:
        peso_diverge = abs(soma_peso - peso_nota) > max(1.0, 0.005 * peso_nota)
    valor_diverge = False
    if itens and nota.valor_total_produtos is not None:
        valor_diverge = abs(soma_valor - nota.valor_total_produtos) > 0.05

    dados = nota.dict(exclude={"texto_bruto", "parcelas_json"})
    try:
        parcelas = json.loads(nota.parcelas_json) if nota.parcelas_json else []
    except ValueError:
        parcelas = []

    extra = {}
    if tipo == "saida":
        retornos = session.exec(select(NotaRetorno).where(NotaRetorno.numero_nota_saida == numero_nota, NotaRetorno.apagada_em == None)).all()  # noqa: E711
        extra["retornos_vinculados"] = [
            {"numero_nota": r.numero_nota, "data_nota": r.data_nota, "dias_lead_time": (r.data_nota - nota.data_nota).days,
             "com_pdf": bool(r.chave_acesso), "cfop": _cfop_da_nota("retorno", r.numero_nota, session)}
            for r in sorted(retornos, key=lambda r: r.numero_nota)
        ]
    else:
        saida = session.get(NotaSaida, nota.numero_nota_saida) if nota.numero_nota_saida else None
        if saida is not None and getattr(saida, "apagada_em", None):
            saida = None  # v2: saída apagada conta como não lançada
        esperado = {}
        if nota.numero_nota_saida:
            itens_saida = session.exec(
                select(NotaItem).where(NotaItem.tipo_nota == "saida", NotaItem.numero_nota == nota.numero_nota_saida).order_by(NotaItem.id)
            ).all()
            for it in itens_saida:
                esperado.setdefault(it.codigo_produto, []).append(
                    {"acabamento": it.acabamento or "GE", "quantidade": it.quantidade}
                )
        extra["acabamento_esperado"] = esperado
        extra["saida_vinculada"] = (
            {"numero_nota": saida.numero_nota, "data_nota": saida.data_nota, "dias_lead_time": (nota.data_nota - saida.data_nota).days}
            if saida else None
        )

    return {
        "tipo": tipo,
        "nota": dados,
        "cfop": "/".join(sorted({i.cfop for i in itens if i.cfop})) or None,
        "com_pdf": bool(nota.chave_acesso),
        "pdf_disponivel": os.path.isfile(_caminho_pdf(tipo, numero_nota)),
        "parcelas": parcelas,
        "itens": [i.dict() for i in itens],
        "conferencia": {
            "soma_peso_itens": round(soma_peso, 3),
            "peso_bruto_nota": peso_nota,
            "itens_sem_peso": itens_sem_peso,
            "peso_calculado_pelos_itens": bool(itens) and peso_nota is None and soma_peso > 0,
            "peso_diverge": peso_diverge,
            "soma_valor_itens": round(soma_valor, 2),
            "valor_total_produtos": nota.valor_total_produtos,
            "valor_diverge": valor_diverge,
        },
        **extra,
    }


@app.get("/api/terceirizacao/{tipo}/{numero_nota}/pdf")
def baixar_pdf_original_nota(tipo: str, numero_nota: str):
    _modelo_da_nota(tipo)
    caminho = _caminho_pdf(tipo, numero_nota)
    if not os.path.isfile(caminho):
        raise HTTPException(404, "Esta nota não tem PDF original guardado — reimporte o PDF para guardá-lo.")
    return FileResponse(
        caminho, media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="NF_{_nome_seguro(numero_nota)}.pdf"'},
    )


def _fmt_data(d):
    return d.strftime("%d/%m/%Y") if d else ""


@app.get("/api/terceirizacao/exportar")
def exportar_terceirizacao(
    fornecedor: Optional[str] = None,
    session: Session = Depends(get_session),
):
    """Exporta tudo da Terceirização pra um Excel com 5 abas: pares
    vinculados, notas de saída, notas de retorno, itens detalhados de cada
    nota, e um resumo por item × fornecedor (lead time médio, mínimo,
    máximo e ponderado por peso) — a aba pensada pra responder "quais
    itens demoram mais, com qual fornecedor". Respeita o filtro de
    fornecedor ativo na tela, igual à exportação de Pedidos."""
    query_saida = select(NotaSaida).where(NotaSaida.apagada_em == None)  # noqa: E711
    query_retorno = select(NotaRetorno).where(NotaRetorno.apagada_em == None)  # noqa: E711
    if fornecedor:
        query_saida = query_saida.where(NotaSaida.fornecedor == fornecedor)
        query_retorno = query_retorno.where(NotaRetorno.fornecedor == fornecedor)
    saidas = session.exec(query_saida).all()
    retornos = session.exec(query_retorno).all()
    saidas_por_numero = {s.numero_nota: s for s in saidas}

    pares = []  # (nota_saida, nota_retorno, dias_lead_time)
    for r in retornos:
        if r.numero_nota_saida and r.numero_nota_saida in saidas_por_numero:
            s = saidas_por_numero[r.numero_nota_saida]
            pares.append((s, r, (r.data_nota - s.data_nota).days))

    todos_itens = session.exec(select(NotaItem)).all()
    itens_por_nota = {}  # (tipo_nota, numero_nota) -> [NotaItem]
    for item in todos_itens:
        itens_por_nota.setdefault((item.tipo_nota, item.numero_nota), []).append(item)
    # restringe aos itens das notas que sobreviveram ao filtro de fornecedor
    numeros_saida_filtrados = set(saidas_por_numero)
    numeros_retorno_filtrados = {r.numero_nota for r in retornos}

    df_pares = pd.DataFrame([
        {
            "Nota de saída": s.numero_nota,
            "Data de saída": _fmt_data(s.data_nota),
            "Peso bruto saída (kg)": s.peso_bruto,
            "Nota de retorno": r.numero_nota,
            "Data de retorno": _fmt_data(r.data_nota),
            "Peso bruto retorno (kg)": r.peso_bruto,
            "Lead time (dias)": dias,
            "Fornecedor": r.fornecedor,
            "Valor nota de saída": s.valor_total_nota,
            "Valor nota de retorno": r.valor_total_nota,
            "Origem saída": "PDF" if s.chave_acesso else "Manual",
            "Origem retorno": "PDF" if r.chave_acesso else "Manual",
        }
        for s, r, dias in pares
    ])

    df_saida = pd.DataFrame([
        {
            "Nota de saída": s.numero_nota,
            "Data": _fmt_data(s.data_nota),
            "Fornecedor": s.fornecedor,
            "Chave de acesso": s.chave_acesso,
            "Peso bruto (kg)": s.peso_bruto,
            "Peso líquido (kg)": s.peso_liquido,
            "Valor total dos produtos": s.valor_total_produtos,
            "Valor total da nota": s.valor_total_nota,
            "Qtd. de itens": len(itens_por_nota.get(("saida", s.numero_nota), [])),
            "Origem": "PDF" if s.chave_acesso else "Manual",
        }
        for s in saidas
    ])

    df_retorno = pd.DataFrame([
        {
            "Nota de retorno": r.numero_nota,
            "Data": _fmt_data(r.data_nota),
            "Fornecedor": r.fornecedor,
            "Nota de saída vinculada": r.numero_nota_saida or "",
            "Lead time (dias)": (r.data_nota - saidas_por_numero[r.numero_nota_saida].data_nota).days
                if r.numero_nota_saida in saidas_por_numero else "",
            "Chave de acesso": r.chave_acesso,
            "Peso bruto (kg)": r.peso_bruto,
            "Peso líquido (kg)": r.peso_liquido,
            "Valor total dos produtos": r.valor_total_produtos,
            "Valor total da nota": r.valor_total_nota,
            "Qtd. de itens": len(itens_por_nota.get(("retorno", r.numero_nota), [])),
            "Origem": "PDF" if r.chave_acesso else "Manual",
        }
        for r in retornos
    ])

    linhas_itens = []
    for (tipo_nota, numero_nota), itens in itens_por_nota.items():
        if tipo_nota == "saida":
            if numero_nota not in numeros_saida_filtrados:
                continue
            nota_ref = saidas_por_numero[numero_nota]
        else:
            if numero_nota not in numeros_retorno_filtrados:
                continue
            nota_ref = next((r for r in retornos if r.numero_nota == numero_nota), None)
            if nota_ref is None:
                continue
        for item in itens:
            linhas_itens.append({
                "Tipo": "Saída" if tipo_nota == "saida" else "Retorno",
                "Nota": numero_nota,
                "Data": _fmt_data(nota_ref.data_nota),
                "Fornecedor": nota_ref.fornecedor,
                "Código do produto": item.codigo_produto,
                "Descrição": item.descricao,
                "Quantidade": item.quantidade,
                "Unidade": item.unidade,
                "Peso unitário (kg)": item.peso_unitario,
                "Peso total do item (kg)": item.peso_total,
                "Valor unitário": item.valor_unitario,
                "Valor total": item.valor_total,
            })
    df_itens = pd.DataFrame(linhas_itens)

    # Resumo por item x fornecedor: pra cada par vinculado (lead time
    # conhecido), explode os itens da nota de saída — o lead time do par
    # vale pra cada item que viajou dentro dele.
    agregados = {}
    for s, r, dias in pares:
        for item in itens_por_nota.get(("saida", s.numero_nota), []):
            chave = (item.codigo_produto, s.fornecedor)
            agg = agregados.setdefault(chave, {"descricao": item.descricao, "pares": 0, "peso_total": 0.0, "dias_lista": [], "peso_dias_soma": 0.0})
            peso = item.peso_total or 0.0
            agg["pares"] += 1
            agg["peso_total"] += peso
            agg["dias_lista"].append(dias)
            agg["peso_dias_soma"] += peso * dias

    linhas_resumo = []
    for (codigo, fornecedor_item), agg in agregados.items():
        dias_lista = agg["dias_lista"]
        lead_medio = sum(dias_lista) / len(dias_lista) if dias_lista else None
        lead_ponderado = (agg["peso_dias_soma"] / agg["peso_total"]) if agg["peso_total"] else None
        linhas_resumo.append({
            "Código do produto": codigo,
            "Descrição": agg["descricao"],
            "Fornecedor": fornecedor_item,
            "Nº de remessas (pares)": agg["pares"],
            "Peso total movimentado (kg)": round(agg["peso_total"], 3) if agg["peso_total"] else None,
            "Lead time médio (dias)": round(lead_medio, 1) if lead_medio is not None else None,
            "Lead time mínimo (dias)": min(dias_lista) if dias_lista else None,
            "Lead time máximo (dias)": max(dias_lista) if dias_lista else None,
            "Lead time médio ponderado por peso (dias)": round(lead_ponderado, 1) if lead_ponderado is not None else None,
        })
    df_resumo = pd.DataFrame(linhas_resumo)
    if not df_resumo.empty:
        df_resumo.sort_values("Lead time médio (dias)", ascending=False, inplace=True)

    colunas_vazias = {
        "pares": ["Nota de saída", "Data de saída", "Peso bruto saída (kg)", "Nota de retorno", "Data de retorno", "Peso bruto retorno (kg)", "Lead time (dias)", "Fornecedor", "Valor nota de saída", "Valor nota de retorno", "Origem saída", "Origem retorno"],
        "saida": ["Nota de saída", "Data", "Fornecedor", "Chave de acesso", "Peso bruto (kg)", "Peso líquido (kg)", "Valor total dos produtos", "Valor total da nota", "Qtd. de itens", "Origem"],
        "retorno": ["Nota de retorno", "Data", "Fornecedor", "Nota de saída vinculada", "Lead time (dias)", "Chave de acesso", "Peso bruto (kg)", "Peso líquido (kg)", "Valor total dos produtos", "Valor total da nota", "Qtd. de itens", "Origem"],
        "itens": ["Tipo", "Nota", "Data", "Fornecedor", "Código do produto", "Descrição", "Quantidade", "Unidade", "Peso unitário (kg)", "Peso total do item (kg)", "Valor unitário", "Valor total"],
        "resumo": ["Código do produto", "Descrição", "Fornecedor", "Nº de remessas (pares)", "Peso total movimentado (kg)", "Lead time médio (dias)", "Lead time mínimo (dias)", "Lead time máximo (dias)", "Lead time médio ponderado por peso (dias)"],
    }

    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        (df_pares if not df_pares.empty else pd.DataFrame(columns=colunas_vazias["pares"])).to_excel(writer, index=False, sheet_name="Pares vinculados")
        (df_saida if not df_saida.empty else pd.DataFrame(columns=colunas_vazias["saida"])).to_excel(writer, index=False, sheet_name="Notas de saída")
        (df_retorno if not df_retorno.empty else pd.DataFrame(columns=colunas_vazias["retorno"])).to_excel(writer, index=False, sheet_name="Notas de retorno")
        (df_itens if not df_itens.empty else pd.DataFrame(columns=colunas_vazias["itens"])).to_excel(writer, index=False, sheet_name="Itens por nota")
        (df_resumo if not df_resumo.empty else pd.DataFrame(columns=colunas_vazias["resumo"])).to_excel(writer, index=False, sheet_name="Resumo por item e fornecedor")
    buffer.seek(0)

    filename = f"flowlog_terceirizacao_{hoje_brasil().isoformat()}.xlsx"
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ---------------------------------------------------------------------
# Importação em lote de FUP — reimporta a planilha exportada e preenchida
# (colunas "Situação FUP" / "FUP" / "Nova Data de Entrega"), criando os
# registros de uma vez. Nunca mexe em campos que vêm do ERP.
# ---------------------------------------------------------------------
@app.post("/api/importar-fup-lote")
async def importar_fup_lote_endpoint(file: UploadFile = File(...), session: Session = Depends(get_session),
                                     por: Optional[str] = Depends(usuario_atual)):
    if not file.filename.lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, "Envie um arquivo Excel (.xlsx ou .xls)")
    content = await file.read()
    try:
        resultado = importar_fup_em_lote(io.BytesIO(content), session, por)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            409,
            "Conflito ao salvar os dados — provavelmente duas ações "
            "aconteceram ao mesmo tempo. Aguarde um instante e tente de novo.",
        )
    for numero in resultado.get("pedidos_com_fup_novo", []):
        _recalcular_motivo_espelhado(numero, session)
    registrar_importacao(session, "fup", file.filename,
                         f"{resultado['fups_criados']} FUPs · {resultado['datas_atualizadas']} datas mudadas",
                         [f"Pedidos não encontrados: {', '.join(resultado['pedidos_nao_encontrados'][:20])}"] if resultado["pedidos_nao_encontrados"] else None, por)
    return resultado


# ---------------------------------------------------------------------
# Exportação para Excel — exporta exatamente o que está filtrado na tela,
# com colunas de FUP dinâmicas (FUP 1, FUP 2, ...) quando houver histórico
# ---------------------------------------------------------------------
@app.get("/api/exportar")
def exportar_excel(
    aba: str = Query("todos"),
    tipo_entrega: Optional[str] = None,
    status: Optional[str] = None,
    apenas_atrasados: bool = False,
    data_de: Optional[date] = None,
    data_ate: Optional[date] = None,
    campo_data: str = Query("entrega"),
    cliente: Optional[str] = None,
    busca: Optional[str] = None,
    session: Session = Depends(get_session),
):
    pedidos = listar_pedidos(
        aba=aba, tipo_entrega=tipo_entrega, status=status, apenas_atrasados=apenas_atrasados,
        data_de=data_de, data_ate=data_ate, campo_data=campo_data, cliente=cliente, busca=busca, session=session,
    )  # type: ignore

    # busca todos os FUPs dos pedidos filtrados de uma vez, ordenados por data (mais antigo primeiro)
    numeros = [p.numero_pedido for p in pedidos]
    fups_todos = session.exec(
        select(FupRegistro)
        .where(FupRegistro.numero_pedido.in_(numeros))
        .order_by(FupRegistro.data_referencia.asc(), FupRegistro.id.asc())
    ).all() if numeros else []

    fups_por_pedido: dict = {}
    for f in fups_todos:
        fups_por_pedido.setdefault(f.numero_pedido, []).append(f)

    max_fups = max((len(v) for v in fups_por_pedido.values()), default=0)

    linhas = []
    for p in pedidos:
        linha = {
            "Número do Pedido": p.numero_pedido,
            "Cliente": p.nome_cliente,
            "Data de Entrega Original": p.data_entrega_prevista.strftime("%d/%m/%Y") if p.data_entrega_prevista else "",
            "Nova Data de Entrega": p.nova_data_entrega.strftime("%d/%m/%Y") if p.nova_data_entrega else "",
            "Data Efetiva de Entrega": p.data_entrega_real.strftime("%d/%m/%Y") if p.data_entrega_real else "",
            "OE": p.numero_oe,
            "Status": p.status,
            "Tipo": p.tipo_entrega,
        }
        fups_desse_pedido = fups_por_pedido.get(p.numero_pedido, [])
        for i in range(max_fups):
            coluna = f"FUP {i+1}"
            linha[coluna] = _texto_situacao_excel(fups_desse_pedido[i].situacao, fups_desse_pedido[i].motivo_atraso, fups_desse_pedido[i].observacao) if i < len(fups_desse_pedido) else ""
        # Colunas em branco, propositalmente — preencha e reimporte pela tela
        # (botão "Importar FUP em lote") pra criar um novo registro de FUP
        # pra cada pedido de uma vez, sem precisar fazer um por um.
        linha["Situação FUP"] = ""
        linha["FUP"] = ""
        linhas.append(linha)

    df = pd.DataFrame(linhas)
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Pedidos")
    buffer.seek(0)
    filename = f"flowlog_{aba}_{hoje_brasil().isoformat()}.xlsx"
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ---------------------------------------------------------------------
# Dashboard — momento atual (foto de agora, sem filtro)
# ---------------------------------------------------------------------
@app.get("/api/dashboard/atual")
def dashboard_atual(session: Session = Depends(get_session)):
    _recalcular_se_necessario(session)
    pedidos = session.exec(select(Pedido)).all()

    status_count: dict = {}
    for p in pedidos:
        status_count[p.status or "Indefinido"] = status_count.get(p.status or "Indefinido", 0) + 1

    aviso_por_tipo: dict = {}
    for p in pedidos:
        if p.aviso_entrega:
            k = p.tipo_entrega or "Desconhecido"
            aviso_por_tipo[k] = aviso_por_tipo.get(k, 0) + 1

    atraso_producao_n = sum(1 for p in pedidos if p.atraso_producao)
    aviso_entrega_n = sum(1 for p in pedidos if p.aviso_entrega)

    dias_prod = [p.dias_atraso_producao for p in pedidos if p.atraso_producao]
    dias_aviso = [p.dias_uteis_desde_faturamento for p in pedidos if p.aviso_entrega]
    media_atraso_producao = round(sum(dias_prod) / len(dias_prod), 1) if dias_prod else 0
    media_dias_aviso = round(sum(dias_aviso) / len(dias_aviso), 1) if dias_aviso else 0

    atraso_por_cliente: dict = {}
    for p in pedidos:
        if p.atraso_producao or p.aviso_entrega:
            k = p.nome_cliente or "Desconhecido"
            atraso_por_cliente[k] = atraso_por_cliente.get(k, 0) + 1
    top_clientes = sorted(atraso_por_cliente.items(), key=lambda x: x[1], reverse=True)[:8]

    return {
        "status_count": status_count,
        "aviso_por_tipo": aviso_por_tipo,
        "atraso_producao_n": atraso_producao_n,
        "aviso_entrega_n": aviso_entrega_n,
        "media_atraso_producao": media_atraso_producao,
        "media_dias_aviso": media_dias_aviso,
        "top_clientes_atraso": top_clientes,
        "total_pedidos": len(pedidos),
    }


# ---------------------------------------------------------------------
# Snapshot diário — diagnóstico, pra conferir se a captura automática
# está funcionando sem precisar esperar meses de dado acumulado.
# ---------------------------------------------------------------------
@app.get("/api/snapshot/status")
def snapshot_status(session: Session = Depends(get_session)):
    dias = session.exec(
        select(SnapshotPedidoDiario.data).distinct().order_by(SnapshotPedidoDiario.data.desc())
    ).all()
    hoje = hoje_brasil()
    total_hoje = len(session.exec(
        select(SnapshotPedidoDiario).where(SnapshotPedidoDiario.data == hoje)
    ).all()) if dias and dias[0] == hoje else 0
    return {
        "hoje_no_fuso_brasil": hoje.isoformat(),
        "capturado_hoje": bool(dias and dias[0] == hoje),
        "total_pedidos_capturados_hoje": total_hoje,
        "dias_com_captura": [d.isoformat() for d in dias],
        "proximo_horario_captura_agendado": "23:50 (horário de Brasília), todo dia",
    }


# ---------------------------------------------------------------------
# Dashboard — histórico permanente (nunca perde dado, aceita filtro de data)
# ---------------------------------------------------------------------
@app.get("/api/dashboard/historico")
def dashboard_historico(
    data_de: Optional[date] = None,
    data_ate: Optional[date] = None,
    agrupar_outros: bool = True,
    session: Session = Depends(get_session),
):
    fups = session.exec(select(FupRegistro)).all()
    if data_de:
        fups = [f for f in fups if f.data_referencia >= data_de]
    if data_ate:
        fups = [f for f in fups if f.data_referencia <= data_ate]

    def situacao_de(f) -> str:
        return f.situacao or "atraso"  # registros antigos sem situação = trata como atraso

    def label_motivo(f) -> Optional[str]:
        if not f.motivo_atraso:
            return None
        if f.motivo_atraso == "Outro" and not agrupar_outros and f.observacao:
            return f.observacao
        return f.motivo_atraso

    fups_problema = [f for f in fups if situacao_de(f) in ("atraso", "previsto_atraso")]

    motivos_count: dict = {}
    for f in fups_problema:
        label = label_motivo(f)
        if label:
            motivos_count[label] = motivos_count.get(label, 0) + 1
    motivos_ordenados = sorted(motivos_count.items(), key=lambda x: x[1], reverse=True)

    fup_por_data: dict = {}
    for f in fups:
        k = f.data_referencia.isoformat()
        fup_por_data[k] = fup_por_data.get(k, 0) + 1
    fup_timeline = sorted(fup_por_data.items())

    # Distribuição por situação (Ok / Previsto atraso / Atraso)
    distribuicao_situacao: dict = {"ok": 0, "previsto_atraso": 0, "atraso": 0}
    for f in fups:
        distribuicao_situacao[situacao_de(f)] = distribuicao_situacao.get(situacao_de(f), 0) + 1

    # Clientes com mais atraso — histórico completo (não é uma foto do momento)
    cliente_por_pedido = {
        p.numero_pedido: p.nome_cliente
        for p in session.exec(select(Pedido)).all()
    }
    atraso_por_cliente: dict = {}
    for f in fups_problema:
        nome = cliente_por_pedido.get(f.numero_pedido) or "Desconhecido"
        atraso_por_cliente[nome] = atraso_por_cliente.get(nome, 0) + 1
    top_clientes_historico = sorted(atraso_por_cliente.items(), key=lambda x: x[1], reverse=True)[:8]

    # Taxa de acerto do "Previsto atraso": de todos os pedidos que alguém
    # marcou como "vou atrasar", quantos realmente confirmaram o atraso
    # depois (um FUP de 'atraso' posterior, ou o pedido seguir atrasado hoje)?
    pedidos_previstos = {f.numero_pedido for f in fups if situacao_de(f) == "previsto_atraso"}
    pedidos_confirmados = set()
    for numero in pedidos_previstos:
        fups_do_pedido = sorted(
            [f for f in fups if f.numero_pedido == numero],
            key=lambda f: (f.data_referencia, f.id or 0),
        )
        teve_atraso_depois = any(situacao_de(f) == "atraso" for f in fups_do_pedido)
        pedido = session.get(Pedido, numero)
        ainda_atrasado = bool(pedido and pedido.atraso_producao)
        if teve_atraso_depois or ainda_atrasado:
            pedidos_confirmados.add(numero)
    taxa_acerto_previsto = (
        round(100 * len(pedidos_confirmados) / len(pedidos_previstos), 1) if pedidos_previstos else None
    )

    return {
        "motivos_atraso": motivos_ordenados,
        "fup_timeline": fup_timeline,
        "total_fups": len(fups),
        "distribuicao_situacao": distribuicao_situacao,
        "top_clientes_atraso_historico": top_clientes_historico,
        "taxa_acerto_previsto": {
            "percentual": taxa_acerto_previsto,
            "total_previstos": len(pedidos_previstos),
            "total_confirmados": len(pedidos_confirmados),
        },
    }


# ---------------------------------------------------------------------
# Cobrança — boletos vencidos, importados diariamente do relatório do banco.
# Totalmente independente do fluxo de Pedidos/Avisos/FUP.
# ---------------------------------------------------------------------
@app.post("/api/cobranca/importar")
async def importar_cobranca(file: UploadFile = File(...), session: Session = Depends(get_session),
                            por: Optional[str] = Depends(usuario_atual)):
    if not file.filename.lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, "Envie um arquivo Excel (.xlsx ou .xls)")
    content = await file.read()
    try:
        resultado = importar_boletos(io.BytesIO(content), session)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            409,
            "Conflito ao salvar os dados — provavelmente duas importações "
            "aconteceram ao mesmo tempo. Aguarde um instante e tente de novo.",
        )
    registrar_importacao(session, "boletos", file.filename, _resumo_boletos(resultado), None, por)
    return resultado


def _resumo_boletos(r: dict) -> str:
    partes = []
    for chave, rotulo in (("registros_processados", "boletos"), ("novos", "novos"), ("marcados_pagos", "viraram Pago"),
                          ("reapareceram", "voltaram a aparecer")):
        if isinstance(r.get(chave), int):
            partes.append(f"{r[chave]} {rotulo}")
    return " · ".join(partes) or "importado"


@app.get("/api/cobranca")
def listar_cobranca(session: Session = Depends(get_session)):
    # v2: boleto apagado na tela nova some daqui também; "Negociado" conta como em aberto
    boletos = [b for b in session.exec(select(Boleto)).all() if not b.apagado_em]
    em_aberto = sorted(
        [b for b in boletos if b.status != "Pago"],
        key=lambda b: b.data_vencimento or date.max,
    )
    pagos = sorted(
        [b for b in boletos if b.status == "Pago"],
        key=lambda b: b.data_vencimento or date.max,
    )
    valor_em_aberto = sum(b.valor_titulo or 0 for b in em_aberto)
    valor_pago = sum(b.valor_titulo or 0 for b in pagos)
    stats = {
        "total_em_aberto": len(em_aberto),
        "total_pago": len(pagos),
        "valor_em_aberto": round(valor_em_aberto, 2),
        "valor_pago": round(valor_pago, 2),
        "reapareceram_n": sum(1 for b in em_aberto if b.reapareceu),
    }
    return {"em_aberto": em_aberto, "pago": pagos, "stats": stats}


@app.get("/api/cobranca/pendentes-contagem")
def contar_cobrancas_pendentes(session: Session = Depends(get_session)):
    """Quantos boletos em aberto já chegaram (ou passaram) da data marcada
    pra ligar de novo — usado pro sininho/contador na aba. Precisa vir
    ANTES da rota /api/cobranca/{seu_numero} nesse arquivo, senão
    "pendentes-contagem" seria interpretado como um número de boleto."""
    hoje = hoje_brasil()
    boletos = session.exec(select(Boleto).where(Boleto.status != "Pago")).all()
    pendentes = sum(1 for b in boletos if not b.apagado_em and b.proxima_cobranca and b.proxima_cobranca <= hoje)
    return {"pendentes": pendentes}


@app.get("/api/cobranca/{seu_numero}")
def obter_boleto(seu_numero: str, session: Session = Depends(get_session)):
    boleto = session.get(Boleto, seu_numero)
    if not boleto:
        raise HTTPException(404, "Boleto não encontrado")
    registros = session.exec(
        select(CobrancaRegistro)
        .where(CobrancaRegistro.seu_numero == seu_numero)
        .order_by(CobrancaRegistro.data_registro.desc())
    ).all()
    return {"boleto": boleto, "registros": registros}


@app.put("/api/cobranca/{seu_numero}")
def editar_boleto(seu_numero: str, dados: BoletoEditar, session: Session = Depends(get_session)):
    boleto = session.get(Boleto, seu_numero)
    if not boleto:
        raise HTTPException(404, "Boleto não encontrado")
    if dados.status not in ("Em aberto", "Negociado", "Pago"):
        raise HTTPException(400, "Status inválido (use Em aberto, Negociado ou Pago)")
    boleto.status = dados.status
    if dados.data_vencimento is not None:
        boleto.data_vencimento = dados.data_vencimento
    if dados.valor_titulo is not None:
        boleto.valor_titulo = dados.valor_titulo
    if dados.valor_pago is not None:
        boleto.valor_pago = dados.valor_pago
    if dados.status == "Pago":
        boleto.data_pago_sistema = dados.data_pago_sistema or boleto.data_pago_sistema or hoje_brasil()
        boleto.reapareceu = False
    else:
        boleto.data_pago_sistema = None
    session.add(boleto)
    session.commit()
    return {"ok": True}


@app.delete("/api/cobranca/{seu_numero}")
def apagar_boleto(seu_numero: str, session: Session = Depends(get_session)):
    boleto = session.get(Boleto, seu_numero)
    if not boleto:
        raise HTTPException(404, "Boleto não encontrado")
    # apaga o histórico de cobrança junto — senão fica órfão, apontando pra
    # um "Seu Número" que pode um dia ser reaproveitado por outro boleto
    registros = session.exec(select(CobrancaRegistro).where(CobrancaRegistro.seu_numero == seu_numero)).all()
    for registro in registros:
        session.delete(registro)
    session.delete(boleto)
    session.commit()
    return {"ok": True}


def _recalcular_motivo_cobranca_espelhado(seu_numero: str, session: Session):
    ultimo = session.exec(
        select(CobrancaRegistro)
        .where(CobrancaRegistro.seu_numero == seu_numero)
        .order_by(CobrancaRegistro.data_registro.desc(), CobrancaRegistro.id.desc())
    ).first()
    boleto = session.get(Boleto, seu_numero)
    if boleto:
        boleto.motivo_cobranca_recente = ultimo.motivo if ultimo else None
        boleto.proxima_cobranca = ultimo.proxima_data_cobranca if ultimo else None
        session.add(boleto)
        session.commit()


@app.get("/api/cobranca-registros")
def listar_cobranca_registros(session: Session = Depends(get_session)):
    return session.exec(select(CobrancaRegistro).order_by(CobrancaRegistro.data_registro.desc())).all()


@app.post("/api/cobranca-registros")
def criar_cobranca_registro(dados: CobrancaRegistroCreate, session: Session = Depends(get_session)):
    if not session.get(Boleto, dados.seu_numero):
        raise HTTPException(404, "Boleto não encontrado")
    if not dados.motivo or not dados.motivo.strip():
        raise HTTPException(400, "Motivo é obrigatório")
    registro = CobrancaRegistro(**dados.dict())
    session.add(registro)
    session.commit()
    _recalcular_motivo_cobranca_espelhado(dados.seu_numero, session)
    session.refresh(registro)  # por último: a linha acima faz commit e expira os dados do registro
    return registro


@app.put("/api/cobranca-registros/{registro_id}")
def editar_cobranca_registro(registro_id: int, dados: CobrancaRegistroCreate, session: Session = Depends(get_session)):
    registro = session.get(CobrancaRegistro, registro_id)
    if not registro:
        raise HTTPException(404, "Registro de cobrança não encontrado")
    if not dados.motivo or not dados.motivo.strip():
        raise HTTPException(400, "Motivo é obrigatório")
    registro.data_registro = dados.data_registro
    registro.motivo = dados.motivo
    registro.proxima_data_cobranca = dados.proxima_data_cobranca
    session.add(registro)
    session.commit()
    _recalcular_motivo_cobranca_espelhado(registro.seu_numero, session)
    session.refresh(registro)  # por último: a linha acima faz commit e expira os dados do registro
    return registro


@app.delete("/api/cobranca-registros/{registro_id}")
def apagar_cobranca_registro(registro_id: int, session: Session = Depends(get_session)):
    registro = session.get(CobrancaRegistro, registro_id)
    if not registro:
        raise HTTPException(404, "Registro de cobrança não encontrado")
    seu_numero = registro.seu_numero
    session.delete(registro)
    session.commit()
    _recalcular_motivo_cobranca_espelhado(seu_numero, session)
    return {"ok": True}


# ---------------------------------------------------------------------
# Diagnóstico (temporário) — só leitura, não altera nada no banco.
# Mostra a estrutura real de cada tabela, pra investigar problemas de
# schema sem precisar adivinhar. Pode ser removido depois de resolvido.
# ---------------------------------------------------------------------
@app.get("/api/debug/schema")
def debug_schema(session: Session = Depends(get_session)):
    from sqlmodel import SQLModel
    from sqlalchemy import text as sql_text

    resultado = {}
    with engine.connect() as conn:
        for nome_tabela, tabela in SQLModel.metadata.tables.items():
            existe = conn.execute(
                sql_text("SELECT name FROM sqlite_master WHERE type='table' AND name=:n"),
                {"n": nome_tabela},
            ).fetchone()
            if not existe:
                resultado[nome_tabela] = {"existe": False}
                continue
            info = list(conn.execute(sql_text(f"PRAGMA table_info({nome_tabela})")))
            colunas_banco = [row[1] for row in info]
            pk_banco = [row[1] for row in info if row[5] > 0]
            colunas_model = [c.name for c in tabela.columns]
            pk_model = [c.name for c in tabela.columns if c.primary_key]
            total_linhas = conn.execute(sql_text(f"SELECT COUNT(*) FROM {nome_tabela}")).scalar()
            resultado[nome_tabela] = {
                "existe": True,
                "total_linhas": total_linhas,
                "colunas_banco": colunas_banco,
                "colunas_model": colunas_model,
                "colunas_sobrando_no_banco": list(set(colunas_banco) - set(colunas_model)),
                "colunas_faltando_no_banco": list(set(colunas_model) - set(colunas_banco)),
                "pk_banco": pk_banco,
                "pk_model": pk_model,
                "estrutura_bate": set(colunas_banco) == set(colunas_model) and set(pk_banco) == set(pk_model),
            }
    return resultado


# ---------------------------------------------------------------------
# Backup — só leitura, não altera nada no banco nem nos PDFs.
# Gera um .zip com uma cópia consistente do banco do FlowLog e do banco do PCP
# (pcp.db) (API de backup do SQLite, segura mesmo com o sistema em uso) + todos os PDFs guardados
# (menos os temporários de prévia). O zip é montado numa pasta temporária
# fora do volume /data e apagado logo depois do download.
# ---------------------------------------------------------------------
def _apagar_pasta_temporaria(pasta: str):
    shutil.rmtree(pasta, ignore_errors=True)


def _gerar_backup_zip():
    """Monta o zip (cópia consistente do banco + PDFs guardados, sem os
    temporários) numa pasta temporária fora do volume /data. Só lê."""
    import sqlite3
    import tempfile
    import zipfile
    from .fuso import agora_brasil

    pasta_tmp = tempfile.mkdtemp(prefix="flowlog_backup_")
    try:
        copia_banco = os.path.join(pasta_tmp, "flowlog.db")
        # Abre o banco real só para leitura.
        origem = sqlite3.connect(f"file:{os.path.abspath(DB_PATH)}?mode=ro", uri=True, timeout=30)
        destino = sqlite3.connect(copia_banco)
        try:
            origem.backup(destino)
            # o backup sai sem a senha do MegaERP (o .zip é baixado e guardado fora)
            destino.execute("DELETE FROM configuracao WHERE chave = 'megaerp_senha'")
            destino.commit()
        finally:
            destino.close()
            origem.close()

        # Banco do PCP (pcp.db): mesma técnica, só leitura + API de backup do SQLite.
        # Não guarda senha nem login (a do MegaERP fica no banco do FlowLog). Se a cópia
        # falhar, o backup inteiro falha de propósito: melhor um erro visível do que um
        # .zip que parece completo e não traz o PCP.
        copia_pcp = None
        origem_pcp = os.path.abspath(str(pcp_main.DB_PATH))
        if os.path.exists(origem_pcp):
            copia_pcp = os.path.join(pasta_tmp, "pcp.db")
            o = sqlite3.connect(f"file:{origem_pcp}?mode=ro", uri=True, timeout=30)
            d = sqlite3.connect(copia_pcp)
            try:
                o.backup(d)
                if d.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("A cópia do banco do PCP não passou na verificação de integridade.")
            finally:
                d.close()
                o.close()

        carimbo = agora_brasil().strftime("%Y-%m-%d_%H%M")
        nome_zip = f"flowlog_backup_{carimbo}.zip"
        caminho_zip = os.path.join(pasta_tmp, nome_zip)
        with zipfile.ZipFile(caminho_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(copia_banco, "flowlog.db")
            if copia_pcp:
                zf.write(copia_pcp, "pcp.db")
            if os.path.isdir(PASTA_PDFS):
                for raiz, pastas, arquivos in os.walk(PASTA_PDFS):
                    pastas[:] = [p for p in pastas if not (raiz == PASTA_PDFS and p == "tmp")]
                    for arquivo in arquivos:
                        completo = os.path.join(raiz, arquivo)
                        zf.write(completo, os.path.join("pdfs", os.path.relpath(completo, PASTA_PDFS)))
        os.remove(copia_banco)
        if copia_pcp:
            os.remove(copia_pcp)
    except Exception:
        _apagar_pasta_temporaria(pasta_tmp)
        raise
    return pasta_tmp, caminho_zip, nome_zip


@app.get("/api/backup/senha")
def backup_senha_definida(session: Session = Depends(get_session)):
    """Mesma janela de backup da tela antiga que foi ao ar em 18/11 (passo 1)."""
    return {"definida": senha_definida(session)}


@app.post("/api/backup/senha")
def backup_definir_senha(nova: str = Form(""), atual: str = Form(""), session: Session = Depends(get_session),
                         por: Optional[str] = Depends(usuario_atual)):
    """Primeira vez: define a senha. Depois: só troca quem sabe a atual."""
    if senha_definida(session) and not conferir_senha(session, atual):
        raise HTTPException(401, "Senha atual errada.")
    try:
        definir_senha(session, nova, por)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/backup")
def baixar_backup(senha: str = Form(""), session: Session = Depends(get_session),
                  por: Optional[str] = Depends(usuario_atual)):
    """Backup protegido pela senha de administrador (sem login, qualquer
    pessoa com o link baixaria os dados da empresa)."""
    from starlette.background import BackgroundTask
    from .configuracoes import agora_brasil as agora_local

    if not senha_definida(session):
        raise HTTPException(403, "Defina a senha de administrador primeiro (Configurações › Backup).")
    if not conferir_senha(session, senha):
        raise HTTPException(401, "Senha errada. Nada foi baixado.")
    pasta_tmp, caminho_zip, nome_zip = _gerar_backup_zip()
    try:
        session.add(BackupRegistro(quando=agora_local(), por=por, arquivo=nome_zip,
                                   tamanho_bytes=os.path.getsize(caminho_zip)))
        session.commit()
    except Exception:
        session.rollback()  # o histórico nunca impede o backup
    return FileResponse(
        caminho_zip,
        media_type="application/zip",
        filename=nome_zip,
        background=BackgroundTask(_apagar_pasta_temporaria, pasta_tmp),
    )


# ---------------------------------------------------------------------
# PCP — restaurar o banco (levar o pcp.db de um computador para o servidor)
# ---------------------------------------------------------------------
@app.post("/api/pcp/restaurar-banco")
async def pcp_restaurar_banco(arquivo: UploadFile = File(...), senha: str = Form(""),
                              session: Session = Depends(get_session)):
    """Troca o banco do PCP pelo arquivo enviado. Exige a senha de
    administrador e guarda uma cópia do banco atual antes de trocar."""
    import sqlite3
    import tempfile

    if not senha_definida(session):
        raise HTTPException(403, "Defina a senha de administrador primeiro (Configurações › Backup).")
    if not conferir_senha(session, senha):
        raise HTTPException(401, "Senha errada. Nada foi alterado.")
    conteudo = await arquivo.read()
    if not conteudo.startswith(b"SQLite format 3\x00"):
        raise HTTPException(400, "Esse arquivo não é um banco do PCP (pcp.db). Nada foi alterado.")

    destino = str(pcp_main.DB_PATH)
    with tempfile.TemporaryDirectory() as tmp:
        caminho_novo = os.path.join(tmp, "novo.db")
        with open(caminho_novo, "wb") as f:
            f.write(conteudo)
        novo = sqlite3.connect(caminho_novo)
        try:
            tabelas = {r[0] for r in novo.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            faltam = {"itens", "carteira", "ordens_producao"} - tabelas
            if faltam:
                raise HTTPException(400, "Esse arquivo não parece ser o banco do PCP "
                                         f"(faltam as tabelas: {', '.join(sorted(faltam))}). Nada foi alterado.")
            copia = None
            if os.path.exists(destino):
                copia = f"{destino}.antes-restauracao-{datetime.now():%Y%m%d-%H%M%S}"
                atual, bkp = sqlite3.connect(destino), sqlite3.connect(copia)
                try:
                    atual.backup(bkp)
                finally:
                    bkp.close()
                    atual.close()
            dst = sqlite3.connect(destino)
            try:
                novo.backup(dst)
                contagem = {t: dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                            for t in ("itens", "carteira", "ordens_producao")}
            finally:
                dst.close()
        finally:
            novo.close()

    # tabelas que o PCP criou depois que esse banco foi gerado
    con = pcp_main.connect()
    try:
        pcp_main.create_schema(con)
    finally:
        con.close()
    return {"sucesso": True, "contagem": contagem,
            "copia_anterior": os.path.basename(copia) if copia else None}


@app.get("/restaurar-pcp")
def tela_restaurar_pcp():
    return HTMLResponse("""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Restaurar banco do PCP</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;700;900&display=swap">
<link rel="icon" href="/static/mubec-logo.svg">
<style>
  :root { --verde:#48D597; --verde-hover:#3BC487; --cinza:#717C7D; --c3:#D9DCDC; --r-card:0 18px 0 18px; --r-btn:0 10px 0 10px; --r-badge:0 6px 0 6px; }
  body { font-family: "DM Sans", Arial, sans-serif; background: #000000; color: #000000; margin: 0; padding: 56px 16px; }
  .marca { display: block; margin: 0 auto 28px; height: 34px; }
  .card { margin: 0 auto; background: #FFFFFF; border-radius: var(--r-card); padding: 28px; }
  h1 { font-size: 22px; font-weight: 700; margin: 0 0 6px; } p { font-size: 13px; color: #4D5556; line-height: 1.5; }
  label { display: block; font-size: 13px; font-weight: 700; margin: 14px 0 6px; }
  input { width: 100%; box-sizing: border-box; padding: 10px; border: 1px solid var(--c3); border-radius: var(--r-badge); font: inherit; font-size: 14px; }
  button { margin-top: 18px; width: 100%; min-height: 44px; border: none; border-radius: var(--r-btn); background: var(--verde); color: #000000; font: inherit; font-size: 14px; font-weight: 700; cursor: pointer; }
  button:hover { background: var(--verde-hover); } button:disabled { opacity: .6; cursor: default; }
  :focus-visible { outline: 2px solid #000000; outline-offset: 2px; }
  .card { max-width: 480px; }
  #res { margin-top: 14px; font-size: 13px; } .ok { color: #1E7A52; font-weight: 700; } .erro { color: #8A2C0D; font-weight: 700; }
</style></head><body>
<img class="marca" src="/static/mubec-logo.svg" alt="MUBEC">
<div class="card">
  <h1>Restaurar banco do PCP</h1>
  <p>Envia um arquivo <b>pcp.db</b> e troca todos os dados do PCP neste servidor por ele.
     O banco atual é guardado antes, como cópia de segurança.</p>
  <form id="f">
    <label for="arq">Arquivo pcp.db</label><input id="arq" name="arquivo" type="file" accept=".db" required>
    <label for="senha">Senha de administrador do FlowLog</label><input id="senha" name="senha" type="password" required>
    <button id="btn" type="submit">Restaurar</button>
  </form>
  <div id="res"></div>
</div>
<script>
document.getElementById('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const btn = document.getElementById('btn'), res = document.getElementById('res');
  btn.disabled = true; btn.textContent = 'Enviando...'; res.textContent = '';
  try {
    const r = await fetch('/api/pcp/restaurar-banco', { method: 'POST', body: new FormData(e.target) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || ('Erro ' + r.status));
    res.className = 'ok';
    res.textContent = `Pronto! ${d.contagem.itens} itens, ${d.contagem.carteira} linhas de carteira e ${d.contagem.ordens_producao} OPs agora no PCP.`;
  } catch (err) { res.className = 'erro'; res.textContent = err.message; }
  btn.disabled = false; btn.textContent = 'Restaurar';
});
</script></body></html>""")


# ---------------------------------------------------------------------
# v2 — importar "qualquer planilha": reconhece o tipo pelas colunas
# ---------------------------------------------------------------------
def _parece_boletos(conteudo: bytes) -> bool:
    try:
        bruto = pd.read_excel(io.BytesIO(conteudo), header=None, nrows=15)
    except Exception:
        return False
    return any(str(v).strip() == "Pagador" for v in bruto.values.flatten())


def _parece_catalogo(conteudo: bytes) -> bool:
    try:
        cab = pd.read_excel(io.BytesIO(conteudo), nrows=0)
    except Exception:
        return False
    return "Cód.Item" in {str(c).strip() for c in cab.columns}


@app.post("/api/v2/importar")
async def importar_qualquer_planilha(files: List[UploadFile] = File(...), session: Session = Depends(get_session),
                                     por: Optional[str] = Depends(usuario_atual)):
    """Uma ou várias planilhas de uma vez. Cada uma é reconhecida pelas
    colunas e importada pelo mesmo código da tela antiga. Uma planilha com
    problema não impede as outras."""
    resultados = []
    for f in files:
        nome = f.filename or "planilha"
        conteudo = await f.read()
        item = {"arquivo": nome}
        try:
            if not nome.lower().endswith((".xlsx", ".xls")):
                raise ValueError("Não é uma planilha Excel (.xlsx ou .xls).")
            if _parece_catalogo(conteudo):
                df = pd.read_excel(io.BytesIO(conteudo))
                r = _importar_catalogo_df(df, session)
                registrar_importacao(session, "catalogo", nome, _resumo_catalogo(r), r["avisos"], por)
                item.update(tipo="catalogo", resumo=_resumo_catalogo(r), avisos=r["avisos"], ok=True)
            elif _parece_boletos(conteudo):
                r = importar_boletos(io.BytesIO(conteudo), session)
                registrar_importacao(session, "boletos", nome, _resumo_boletos(r), None, por)
                item.update(tipo="boletos", resumo=_resumo_boletos(r), avisos=[], ok=True)
            else:
                r = importar_planilha(io.BytesIO(conteudo), session)
                recalcular_status_e_atrasos(session)
                tipo = _TIPO_IMPORTACAO.get(r.get("tipo_detectado"), r.get("tipo_detectado") or "planilha")
                resumo = r.get("resumo") or f"{r.get('registros_processados', 0)} linhas lidas (aba {r.get('aba_usada')})"
                registrar_importacao(session, tipo, nome, resumo, r.get("avisos"), por)
                item.update(tipo=tipo, resumo=resumo, avisos=r.get("avisos") or [], ok=True)
                if tipo == "expedicao":
                    sincronizar_em_segundo_plano(engine, por)  # canhotos do Drive junto com a expedição
        except HTTPException as e:
            session.rollback()
            item.update(ok=False, erro=str(e.detail))
        except (ValueError, IntegrityError) as e:
            session.rollback()
            item.update(ok=False, erro=str(e)[:300])
        except Exception as e:  # uma planilha com problema não derruba as outras
            import traceback
            traceback.print_exc()
            session.rollback()
            item.update(ok=False, erro=f"Erro inesperado ao ler esta planilha: {type(e).__name__}: {str(e)[:200]}")
        resultados.append(item)
    return {"resultados": resultados}


# ---------------------------------------------------------------------
# Frontend estático
# ---------------------------------------------------------------------
app.mount("/static", StaticFiles(directory="static"), name="static")


# ---------------------------------------------------------------------
# PCP — app próprio (pasta pcp_mubec/, banco próprio pcp.db) montado em /pcp
# ---------------------------------------------------------------------
import importlib.util
import sys
from pathlib import Path as _Path

_PCP_DIR = _Path(__file__).resolve().parent.parent / "pcp_mubec"
sys.path.append(str(_PCP_DIR))  # o PCP importa o próprio pacote como "pcp"
# Banco do PCP na mesma pasta do banco do FlowLog (no Railway, o volume — senão
# some a cada deploy), a menos que PCP_DB_PATH diga outro lugar.
os.environ.setdefault("PCP_DB_PATH", os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "pcp.db"))
_spec = importlib.util.spec_from_file_location("pcp_main", _PCP_DIR / "main.py")
pcp_main = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pcp_main)
app.mount("/pcp", pcp_main.app)

import pcp.megaerp as _pcp_megaerp  # mesmo módulo que o PCP usa


def _login_megaerp():
    """Login do MegaERP salvo em Configurações (fica no banco, fora do GitHub)."""
    from .models import Configuracao as _Cfg
    with Session(engine) as s:
        u, p = s.get(_Cfg, "megaerp_usuario"), s.get(_Cfg, "megaerp_senha")
        return (u.valor if u else None), (p.valor if p else None)


_pcp_megaerp.CREDENCIAIS = _login_megaerp


def _carteira_pcp_pela_api() -> bool:
    from .megaerp_aplicar import api_manda
    with Session(engine) as s:
        return api_manda(s, "pcp")


import pcp.import_feeds as _pcp_import_feeds  # noqa: E402
_pcp_import_feeds.CARTEIRA_PELA_API = _carteira_pcp_pela_api


# --- Senha do PCP ----------------------------------------------------
# Conferida NO SERVIDOR: sem o cookie de acesso, nada em /pcp é entregue (nem
# página nem dado). A senha é a "senha de tela" do PCP (Configurações, guardada
# com hash no banco — nunca no código) ou a de administrador.
import hmac as _hmac
import time as _time
from urllib.parse import quote as _quote
from fastapi.responses import RedirectResponse
from .configuracoes import conferir_senha_tela
from .models import Configuracao

_PCP_COOKIE = "pcp_acesso"
_PCP_VALIDADE_SEG = 12 * 3600


def _pcp_chave(session: Session) -> bytes:
    """Segredo que assina o cookie (gerado uma vez, fica no banco). Inclui o
    hash da senha do PCP: trocar a senha derruba todos os acessos já dados."""
    cfg = session.get(Configuracao, "pcp_cookie_segredo")
    if not cfg or not cfg.valor:
        cfg = cfg or Configuracao(chave="pcp_cookie_segredo")
        cfg.valor = os.urandom(32).hex()
        session.add(cfg)
        session.commit()
    senha = session.get(Configuracao, "senha_tela_pcp")
    return f"{cfg.valor}|{(senha.valor if senha else '') or ''}".encode()


def _pcp_assinar(session: Session, expira: int) -> str:
    assinatura = _hmac.new(_pcp_chave(session), str(expira).encode(), "sha256").hexdigest()
    return f"{expira}.{assinatura}"


def _pcp_cookie_valido(valor: Optional[str]) -> bool:
    expira, _, _ = (valor or "").partition(".")
    if not expira.isdigit() or int(expira) < _time.time():
        return False
    with Session(engine) as session:
        return _hmac.compare_digest(valor, _pcp_assinar(session, int(expira)))


# Telas avulsas do PCP abertas sem senha (Gráfico 3m, Solicitações, Consulta
# de Estoque) — só as páginas, os logos e exatamente as APIs que elas chamam.
_PCP_LIVRE = [
    ("GET", re.compile(r"/pcp/(relatorio/vendas|solicitacoes|estoque-view)/?")),
    ("GET", re.compile(r"/pcp/(mubec-forma-cor|mubec-horizontal-branco)\.svg")),
    ("GET", re.compile(r"/pcp/api/vendas-semanais")),
    ("GET", re.compile(r"/pcp/api/solicitacoes")),
    ("PUT", re.compile(r"/pcp/api/solicitacoes/\d+/resposta")),
    ("GET", re.compile(r"/pcp/api/estoque/consulta/[^/]+")),
]


def _pcp_rota_livre(metodo: str, caminho: str) -> bool:
    return any(metodo == m and r.fullmatch(caminho) for m, r in _PCP_LIVRE)


@app.middleware("http")
async def _portao_pcp(request, call_next):
    caminho = request.url.path
    if (caminho == "/pcp" or caminho.startswith("/pcp/")) \
            and not _pcp_rota_livre(request.method, caminho) \
            and not _pcp_cookie_valido(request.cookies.get(_PCP_COOKIE)):
        if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
            return RedirectResponse(f"/pcp-entrar?volta={_quote(caminho)}", status_code=303)
        return JSONResponse(status_code=401, content={"detail": "Entre no PCP com a senha."})
    return await call_next(request)


@app.post("/api/pcp/entrar")
def pcp_entrar(request: Request, senha: str = Form(""), session: Session = Depends(get_session)):
    if not conferir_senha_tela(session, "pcp", senha):
        raise HTTPException(401, "Senha errada.")
    resp = JSONResponse({"ok": True})
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    resp.set_cookie(_PCP_COOKIE, _pcp_assinar(session, int(_time.time()) + _PCP_VALIDADE_SEG),
                    httponly=True, samesite="lax", secure=https, path="/pcp")
    return resp


@app.get("/pcp-entrar")
def tela_entrar_pcp():
    return HTMLResponse("""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Entrar no PCP</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;700;900&display=swap">
<link rel="icon" href="/static/mubec-logo.svg">
<style>
  :root { --verde:#48D597; --verde-hover:#3BC487; --cinza:#717C7D; --c3:#D9DCDC; --r-card:0 18px 0 18px; --r-btn:0 10px 0 10px; --r-badge:0 6px 0 6px; }
  body { font-family: "DM Sans", Arial, sans-serif; background: #000000; color: #000000; margin: 0; padding: 56px 16px; }
  .marca { display: block; margin: 0 auto 28px; height: 34px; }
  .card { margin: 0 auto; background: #FFFFFF; border-radius: var(--r-card); padding: 28px; }
  h1 { font-size: 22px; font-weight: 700; margin: 0 0 6px; } p { font-size: 13px; color: #4D5556; line-height: 1.5; }
  label { display: block; font-size: 13px; font-weight: 700; margin: 14px 0 6px; }
  input { width: 100%; box-sizing: border-box; padding: 10px; border: 1px solid var(--c3); border-radius: var(--r-badge); font: inherit; font-size: 14px; }
  button { margin-top: 18px; width: 100%; min-height: 44px; border: none; border-radius: var(--r-btn); background: var(--verde); color: #000000; font: inherit; font-size: 14px; font-weight: 700; cursor: pointer; }
  button:hover { background: var(--verde-hover); } button:disabled { opacity: .6; cursor: default; }
  :focus-visible { outline: 2px solid #000000; outline-offset: 2px; }
  .card { max-width: 340px; }
  #senha { font-size: 20px; letter-spacing: 6px; text-align: center; }
  #erro { color: #8A2C0D; font-size: 13px; font-weight: 700; margin-top: 10px; min-height: 18px; }
  .volta { display: block; text-align: center; margin-top: 18px; font-size: 13px; color: #4D5556; }
</style></head><body>
<img class="marca" src="/static/mubec-logo.svg" alt="MUBEC">
<div class="card">
  <h1>PCP</h1>
  <p>Digite a senha para entrar.</p>
  <form id="f">
    <input id="senha" name="senha" type="password" inputmode="numeric" autocomplete="current-password" autofocus required>
    <button id="btn" type="submit">Entrar</button>
  </form>
  <div id="erro"></div>
  <a class="volta" href="/novo">← Voltar ao FlowLog</a>
</div>
<script>
const volta = new URLSearchParams(location.search).get('volta') || '';
const destino = volta === '/pcp' || volta.startsWith('/pcp/') ? volta : '/pcp/';
document.getElementById('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const btn = document.getElementById('btn'), erro = document.getElementById('erro');
  btn.disabled = true; erro.textContent = '';
  try {
    const r = await fetch('/api/pcp/entrar', { method: 'POST', body: new FormData(e.target) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || ('Erro ' + r.status));
    location.href = destino;
  } catch (err) {
    erro.textContent = err.message;
    document.getElementById('senha').select();
  }
  btn.disabled = false;
});
</script></body></html>""")


@app.get("/novo")
def tela_nova():
    return FileResponse(
        "static/novo/index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/")
def index():
    # 03/12: a tela antiga foi apagada; o endereço sem /novo abre a tela nova
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/novo", status_code=302)
