"""
FASE 4 — Leitura de Foto (Vision + IA)

Usa Claude Vision para ler folhas de rastreio de produção.
Cada linha da folha contém: código da OP + células OK/vazio por etapa.
"""
from __future__ import annotations
import base64
import json
import os
from datetime import datetime
from typing import Optional


ETAPAS_PADRAO = ["laminacao", "dobra", "zincagem", "bicro", "galvanizacao_fogo", "finalizacao"]

# As folhas impressas pelo app (pcp/pdf_op.py:ABREV) usam cabeçalhos abreviados
# (LAM, DOBRA, ZINC, BICRO, GALV, FIN, E & C). O Vision às vezes devolve o que
# está escrito na foto (a abreviação) em vez do nome completo pedido no prompt.
# Sem essa normalização, o evento é gravado com uma etapa que nunca bate com o
# roteiro real (ex: "LAM" nunca é igual a "Laminação"), fica "invisível" para
# o cálculo de status e ainda pode virar o evento mais recente da OP, fazendo
# o status mostrado cair no genérico "Em andamento".
_ABREV_PARA_ETAPA = {
    "LAM": "Laminação", "DOBRA": "Dobra", "FIN": "Finalização",
    "ZINC": "Zincagem", "BICRO": "Bicro", "GALV": "Galvanização Fogo",
}


def _normalizar_etapa(etapa: str) -> str:
    chave = (etapa or "").strip().upper().replace(" ", "")
    return _ABREV_PARA_ETAPA.get(chave, etapa)

PROMPT_VISAO = """Você está lendo uma folha de rastreio de produção industrial.

A folha tem:
- Coluna à esquerda: CÓDIGO NUMÉRICO da OP (ordem de produção)
- Colunas ao centro/direita: ETAPAS DE PRODUÇÃO nomeadas no cabeçalho
  (ex: Laminação, Dobra, Zincagem, Bicro, Galvanização Fogo, Finalização)
- Cada célula pode conter "OK", marca ✓, "X", ou estar vazia

Regras ESTRITAS:
1. Nunca adivinhe um código ilegível — use "?" e confianca="baixa"
2. Só marque "ok" se a célula tem marcação clara (OK, ✓, X preenchido)
3. Se a linha está vazia ou ilegível, não a inclua

Retorne APENAS JSON válido, sem explicações, sem markdown:
{
  "linhas": [
    {
      "codigo": "716",
      "etapas": {
        "Laminação": "ok",
        "Dobra": "ok",
        "Zincagem": "",
        "Finalização": ""
      },
      "confianca": "alta"
    }
  ],
  "observacoes": "texto livre sobre qualidade da imagem, linhas ilegíveis, etc"
}

Níveis de confiança:
- "alta": código e marcações claras
- "media": código legível mas algumas células duvidosas
- "baixa": código ilegível ou imagem muito ruim"""


def ler_folha_producao(imagem_base64: str, media_type: str = "image/jpeg") -> dict:
    """
    Envia imagem para Claude Vision e retorna estrutura de leitura.

    Args:
        imagem_base64: imagem codificada em base64
        media_type: "image/jpeg" | "image/png" | "image/webp"

    Returns:
        {"linhas": [...], "timestamp": "...", "observacoes": "..."}
    """
    try:
        import anthropic
    except ImportError:
        raise RuntimeError(
            "Pacote 'anthropic' não instalado. "
            "Adicione 'anthropic>=0.25' ao requirements.txt"
        )

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY não configurada")

    client = anthropic.Anthropic(api_key=api_key)

    message = client.messages.create(
        model="claude-opus-4-5",
        max_tokens=2048,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": imagem_base64,
                        },
                    },
                    {
                        "type": "text",
                        "text": PROMPT_VISAO,
                    },
                ],
            }
        ],
    )

    raw = message.content[0].text.strip()

    # Remove markdown code fences se presentes
    if raw.startswith("```"):
        lines = raw.split("\n")
        raw = "\n".join(lines[1:-1] if lines[-1] == "```" else lines[1:])

    parsed = json.loads(raw)

    return {
        "linhas": parsed.get("linhas", []),
        "timestamp": datetime.now().isoformat(),
        "observacoes": parsed.get("observacoes", ""),
    }


def processar_leitura(con, resultado_visao: dict) -> dict:
    """
    Persiste eventos a partir do resultado da visão.

    - confianca="alta" → origem="foto" (confirmado)
    - confianca="media"/"baixa" → origem="foto_incerto" (pendente validação)

    Retorna {"criados": int, "pendentes": int, "erros": [...]}
    """
    from datetime import date

    criados = 0
    pendentes = 0
    erros = []
    data_hoje = date.today().isoformat()

    for linha in resultado_visao.get("linhas", []):
        cod_raw = str(linha.get("codigo", "")).strip()
        confianca = linha.get("confianca", "baixa")
        etapas = linha.get("etapas", {})

        if cod_raw == "?" or not cod_raw.isdigit():
            erros.append({"codigo": cod_raw, "erro": "código ilegível"})
            continue

        op_id = int(cod_raw)

        # Verifica se OP existe
        op = con.execute(
            "SELECT op_id FROM ordens_producao WHERE op_id = ?", (op_id,)
        ).fetchone()
        if not op:
            erros.append({"codigo": op_id, "erro": "OP não encontrada"})
            continue

        origem = "foto" if confianca == "alta" else "foto_incerto"

        for etapa_lida, valor in etapas.items():
            if not valor or str(valor).strip().lower() not in ("ok", "x", "✓", "sim", "s"):
                continue

            etapa = _normalizar_etapa(etapa_lida)

            # Sentido: se etapa externa, marca como 'retorno' (voltou); senão 'concluido'
            row_etapa = con.execute(
                """SELECT externo FROM roteiros r
                   JOIN ordens_producao op ON op.acabamento = r.acabamento
                   WHERE op.op_id = ? AND r.etapa = ?""",
                (op_id, etapa),
            ).fetchone()
            externo = row_etapa[0] if row_etapa else 0
            sentido = "retorno" if externo else "concluido"

            con.execute(
                """INSERT INTO eventos_etapa
                   (op_id, etapa, sentido, data, origem)
                   VALUES (?,?,?,?,?)""",
                (op_id, etapa, sentido, data_hoje, origem),
            )

            if confianca == "alta":
                criados += 1
            else:
                pendentes += 1

    con.commit()
    return {"criados": criados, "pendentes": pendentes, "erros": erros}


def validar_evento_incerto(con, evento_id: int, confirmado: bool) -> dict:
    """
    Aprova ou rejeita evento marcado como foto_incerto.
    - confirmado=True → muda origem para 'foto'
    - confirmado=False → deleta o evento
    """
    ev = con.execute(
        "SELECT evento_id, origem FROM eventos_etapa WHERE evento_id = ?",
        (evento_id,),
    ).fetchone()

    if not ev:
        return {"erro": f"Evento {evento_id} não encontrado"}

    if ev[1] != "foto_incerto":
        return {"erro": f"Evento {evento_id} não é foto_incerto (origem: {ev[1]})"}

    if confirmado:
        con.execute(
            "UPDATE eventos_etapa SET origem='foto' WHERE evento_id = ?",
            (evento_id,),
        )
        con.commit()
        return {"acao": "confirmado", "evento_id": evento_id}
    else:
        con.execute(
            "DELETE FROM eventos_etapa WHERE evento_id = ?",
            (evento_id,),
        )
        con.commit()
        return {"acao": "rejeitado", "evento_id": evento_id}
