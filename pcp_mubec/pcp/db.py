"""Conexão com o banco e criação do esquema."""
import os
import sqlite3
from pathlib import Path

# Em produção (Railway), aponte PCP_DB_PATH para um volume persistente,
# ex.: PCP_DB_PATH=/data/pcp.db — senão o banco some a cada redeploy.
DB_PATH = Path(os.environ.get(
    "PCP_DB_PATH",
    Path(__file__).resolve().parent.parent / "pcp.db",
))
SCHEMA = Path(__file__).resolve().parent.parent / "schema.sql"


def connect(db_path=DB_PATH):
    con = sqlite3.connect(db_path)
    con.execute("PRAGMA foreign_keys = ON")
    return con


# Colunas que entraram depois da tabela existir: CREATE TABLE IF NOT EXISTS não
# mexe em tabela já criada, então elas são acrescentadas aqui quando faltarem.
_COLUNAS_ACRESCENTADAS = {
    "itens": {"curva": "TEXT"},
    "ordens_producao": {"pedido": "INTEGER"},
}


def create_schema(con):
    con.executescript(SCHEMA.read_text(encoding="utf-8"))
    for tabela, colunas in _COLUNAS_ACRESCENTADAS.items():
        existentes = {r[1] for r in con.execute(f"PRAGMA table_info({tabela})")}
        for coluna, tipo in colunas.items():
            if coluna not in existentes:
                con.execute(f"ALTER TABLE {tabela} ADD COLUMN {coluna} {tipo}")
    from pcp.maquinas import garantir_maquinas
    garantir_maquinas(con)
    con.commit()
