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


def create_schema(con):
    con.executescript(SCHEMA.read_text(encoding="utf-8"))
    con.commit()
