"""
Pré-cadastro automático de itens pendentes.

Para cada item em cadastro_pendente:
  1. Busca o item mais similar em `itens` por similaridade de descrição
  2. Copia tipo, politica, acabamento, tem_dobra, unidade do similar
  3. Retorna a sugestão junto com o score de confiança

O usuário só revisa e confirma.
"""
from __future__ import annotations
from difflib import SequenceMatcher
from typing import List, Optional
import re


# ─── Similaridade de texto ────────────────────────────────────────────────────

def _tokens(s: str) -> set:
    """Quebra descrição em tokens normalizados."""
    if not s:
        return set()
    return set(re.findall(r'[\w/]+', s.upper()))


def _score(a: str, b: str) -> float:
    """
    Score combinado: Jaccard de tokens + SequenceMatcher.
    Retorna 0..1.
    """
    if not a or not b:
        return 0.0
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    jaccard = len(ta & tb) / len(ta | tb)
    seq = SequenceMatcher(None, a.upper(), b.upper()).ratio()
    return 0.6 * jaccard + 0.4 * seq


def _confianca(score: float) -> str:
    if score >= 0.75:
        return "alta"
    if score >= 0.45:
        return "media"
    return "baixa"


# ─── Carregamento dos itens conhecidos ────────────────────────────────────────

def _carregar_itens(con) -> List[dict]:
    rows = con.execute(
        "SELECT codigo, descricao, tipo, politica, acabamento, tem_dobra, unidade, peso_m "
        "FROM itens WHERE descricao IS NOT NULL"
    ).fetchall()
    return [
        {"codigo": r[0], "descricao": r[1], "tipo": r[2],
         "politica": r[3], "acabamento": r[4], "tem_dobra": bool(r[5]),
         "unidade": r[6] or "PC", "peso_m": r[7]}
        for r in rows
    ]


def _melhor_match(descricao: str, itens: List[dict]) -> tuple[Optional[dict], float]:
    """Retorna (item_mais_similar, score)."""
    if not descricao or not itens:
        return None, 0.0
    melhor, melhor_score = None, 0.0
    for item in itens:
        s = _score(descricao, item["descricao"])
        if s > melhor_score:
            melhor_score = s
            melhor = item
    return melhor, melhor_score


# ─── Função principal ─────────────────────────────────────────────────────────

def gerar_pre_cadastro(con) -> List[dict]:
    """
    Para cada item em cadastro_pendente, gera uma sugestão de cadastro.
    Retorna lista ordenada: maior confiança primeiro, sem descrição por último.
    """
    pendentes = con.execute(
        "SELECT codigo, descricao, origem FROM cadastro_pendente ORDER BY codigo"
    ).fetchall()

    itens_conhecidos = _carregar_itens(con)

    resultado = []
    for codigo, descricao, origem in pendentes:
        match, score = _melhor_match(descricao, itens_conhecidos)

        sugestao = {
            "codigo":     codigo,
            "descricao":  descricao,
            "origem":     origem,
            "confianca":  _confianca(score) if descricao else "sem_desc",
            "score":      round(score, 3),
            "similar_codigo":    match["codigo"]    if match else None,
            "similar_descricao": match["descricao"] if match else None,
            # Campos pré-preenchidos
            "tipo":       match["tipo"]       if match and score >= 0.35 else None,
            "politica":   match["politica"]   if match and score >= 0.35 else None,
            "acabamento": match["acabamento"] if match and score >= 0.35 else None,
            "tem_dobra":  match["tem_dobra"]  if match and score >= 0.35 else False,
            "unidade":    match["unidade"]    if match and score >= 0.35 else "PC",
            "peso_m":     match["peso_m"]     if match and score >= 0.55 else None,
        }
        resultado.append(sugestao)

    # Ordena: alta confiança → média → baixa → sem desc
    ORDEM = {"alta": 0, "media": 1, "baixa": 2, "sem_desc": 3}
    resultado.sort(key=lambda x: (ORDEM.get(x["confianca"], 9), -x["score"]))
    return resultado


def confirmar_cadastros(con, itens: List[dict]) -> dict:
    """
    Salva os itens confirmados em `itens` e remove de `cadastro_pendente`.
    Também salva prazos_etapa se informados (prazo_laminacao, prazo_dobra, prazo_banho, prazo_finalizacao).
    """
    salvos, erros = 0, []
    for item in itens:
        try:
            cod = item["codigo"]
            acab = item.get("acabamento")
            tem_dobra = 1 if item.get("tem_dobra") else 0

            con.execute(
                "INSERT OR REPLACE INTO itens "
                "(codigo, descricao, tipo, politica, acabamento, unidade, peso_m, tem_dobra) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    cod,
                    item.get("descricao") or f"[{cod}]",
                    item.get("tipo"),
                    item.get("politica"),
                    acab,
                    item.get("unidade") or "PC",
                    item.get("peso_m"),
                    tem_dobra,
                ),
            )

            # Salva prazos de etapa se informados
            prazos = [
                ("Laminação",   item.get("prazo_laminacao")),
                ("Dobra",       item.get("prazo_dobra")),
                ("Finalização", item.get("prazo_finalizacao")),
            ]
            # Banho usa o nome do acabamento se for tipo banho, senão "Banho"
            prazo_banho = item.get("prazo_banho")
            etapa_banho = acab if acab else "Banho"
            if prazo_banho:
                prazos.append((etapa_banho, prazo_banho))

            for etapa, dias in prazos:
                if dias is not None and float(dias) > 0:
                    con.execute(
                        "INSERT OR REPLACE INTO prazos_etapa (item_codigo, etapa, dias) VALUES (?,?,?)",
                        (cod, etapa, float(dias)),
                    )
                else:
                    # Remove prazo zerado para não poluir
                    con.execute(
                        "DELETE FROM prazos_etapa WHERE item_codigo=? AND etapa=?",
                        (cod, etapa),
                    )

            con.execute("DELETE FROM cadastro_pendente WHERE codigo=?", (cod,))
            salvos += 1
        except Exception as e:
            erros.append({"codigo": item.get("codigo"), "erro": str(e)})
    con.commit()
    return {"salvos": salvos, "erros": erros}
