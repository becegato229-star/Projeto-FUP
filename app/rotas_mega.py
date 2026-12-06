"""v2 (04/12) — API do MegaERP, etapa 1 (modo comparação): situação, comparação
com as planilhas e botão "Buscar agora" (só com a senha de administrador)."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlmodel import Session

from .database import engine, get_session
from .megaerp_pedidos import (A_FRENTE_30MIN, MAX_FAIXA_MANUAL, RODIZIO, buscar, comparar, situacao)
from .rotas_novo import exigir_senha, usuario_atual

router = APIRouter(prefix="/api/v2/mega")


class BuscaManual(BaseModel):
    de: Optional[int] = None
    ate: Optional[int] = None


@router.get("")
def estado(session: Session = Depends(get_session)):
    return situacao(session)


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
                                                      faixa=faixa, por=por or "botão"))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
