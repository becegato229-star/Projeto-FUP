"""Sincroniza as solicitações do Google Forms (planilha de respostas) com a
tabela `solicitacoes`. A planilha é lida pelo link de exportação CSV — precisa
estar compartilhada como "qualquer pessoa com o link"."""
import csv
import hashlib
import io
from datetime import datetime

import requests

PLANILHA_ID = "1uK3ufwiHu08Ismxh6WL1jogKfwS8-z6HgIwR0I-MImI"
_URL = f"https://docs.google.com/spreadsheets/d/{PLANILHA_ID}/export?format=csv"


def _iso(carimbo: str) -> str:
    try:
        return datetime.strptime(carimbo.strip(), "%d/%m/%Y %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return carimbo.strip()


def sincronizar(con) -> int:
    """Importa linhas novas da planilha. Retorna quantas foram adicionadas."""
    r = requests.get(_URL, timeout=20)
    r.raise_for_status()
    linhas = list(csv.reader(io.StringIO(r.content.decode("utf-8"))))[1:]

    novas = 0
    for l in linhas:
        l = (l + [""] * 5)[:5]
        carimbo, nome, pedido, cliente, descricao = (c.strip() for c in l)
        if not carimbo:
            continue
        chave = hashlib.sha1("|".join([carimbo, nome, pedido, descricao]).encode()).hexdigest()
        cur = con.execute(
            "INSERT OR IGNORE INTO solicitacoes "
            "(chave, nome, pedido, cliente, descricao, data_solicitacao) VALUES (?,?,?,?,?,?)",
            (chave, nome, pedido, cliente, descricao, _iso(carimbo)),
        )
        novas += cur.rowcount
    con.commit()
    return novas
