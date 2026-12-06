"""v2 (04/12) — API do MegaERP, etapa 1 (modo comparação): situação, comparação
com as planilhas e botão "Buscar agora" (só com a senha de administrador)."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlmodel import Session

from .database import engine, get_session
from . import megaerp_aplicar as ap
from .megaerp_pedidos import (A_FRENTE_30MIN, MAX_FAIXA_MANUAL, RODIZIO, buscar, comparar, situacao)
from .rotas_novo import exigir_senha, usuario_atual

router = APIRouter(prefix="/api/v2/mega")


class BuscaManual(BaseModel):
    de: Optional[int] = None
    ate: Optional[int] = None


@router.get("")
def estado(session: Session = Depends(get_session)):
    return situacao(session)


class Fonte(BaseModel):
    fonte: str   # "api" | "planilha"


class Cnpj(BaseModel):
    cnpj: str


@router.put("/fonte/{grupo}", dependencies=[Depends(exigir_senha)])
def mudar_fonte(grupo: str, corpo: Fonte, session: Session = Depends(get_session),
                por: Optional[str] = Depends(usuario_atual)):
    """Liga ou desliga a API como fonte de um grupo (2a, 2b, 2c ou pcp = Carteira do PCP). Ao ligar, aplica na hora
    tudo o que já foi buscado. Desligar volta as planilhas a mandarem, sem perder nada."""
    if grupo not in ap.GRUPOS or corpo.fonte not in ("api", "planilha"):
        raise HTTPException(400, "Grupo ou fonte inválidos.")
    if corpo.fonte == "api" and grupo == "2a" and not ap.cnpj_da_empresa(session):
        raise HTTPException(409, "Informe antes o CNPJ da empresa (só números) para buscar nomes de cliente e vendedor.")
    ap.definir_fonte(session, grupo, corpo.fonte, por)
    if grupo == "pcp":
        aplicado = {}
        if corpo.fonte == "api":
            from . import pcp_carteira
            try:
                aplicado = pcp_carteira.reconstruir(session, forcar=True)
            except Exception as e:      # sem Mega guardado ainda etc.: não liga
                ap.definir_fonte(session, grupo, "planilha", por)
                raise HTTPException(409, str(e))
            pcp_carteira._guardar_ultima(session, dict(aplicado, ok=True, erro=None, por=por or "botão"))
        return {"fontes": ap.fontes(session), "aplicado": {"pcp": aplicado}}
    aplicado = ap.aplicar_fontes(session) if corpo.fonte == "api" else {}
    return {"fontes": ap.fontes(session), "aplicado": aplicado}


@router.put("/cnpj", dependencies=[Depends(exigir_senha)])
def salvar_cnpj(corpo: Cnpj, session: Session = Depends(get_session), por: Optional[str] = Depends(usuario_atual)):
    digitos = "".join(ch for ch in corpo.cnpj if ch.isdigit())
    if len(digitos) != 14:
        raise HTTPException(400, "O CNPJ precisa ter 14 números.")
    ap._salvar(session, "megaerp_cnpj", digitos, por)
    return {"ok": True}


@router.get("/comparacao")
def comparacao(session: Session = Depends(get_session)):
    return comparar(session)


@router.post("/buscar", dependencies=[Depends(exigir_senha)])
async def buscar_agora(corpo: Optional[BuscaManual] = None, por: Optional[str] = Depends(usuario_atual)):
    """Sem faixa: faz uma rodada normal (10 à frente + rodízio). Com `de` e `ate`:
    consulta exatamente essa faixa de números (no máximo 300 por vez)."""
    faixa = None
    if corpo and (corpo.de or corpo.ate):
        if not (corpo.de and corpo.ate and corpo.de <= corpo.ate):
            raise HTTPException(400, "Informe o primeiro e o último número da faixa.")
        if corpo.ate - corpo.de + 1 > MAX_FAIXA_MANUAL:
            raise HTTPException(400, f"A faixa pode ter no máximo {MAX_FAIXA_MANUAL} números por vez.")
        faixa = (corpo.de, corpo.ate)
    try:
        return await run_in_threadpool(lambda: buscar(engine, a_frente=A_FRENTE_30MIN, rodizio=RODIZIO,
                                                      faixa=faixa, por=por or "botão", varredura=True))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
