"""Camada web (FastAPI) sobre o backend de PCP.

Sobe um app com:
  GET  /                  -> painel (contagens, carteira, fila de cadastro)
  POST /importar          -> upload de planilha .xlsx e importa os 3 feeds
  POST /pendentes/{cod}   -> registra um item da fila de cadastro
  POST /rebuild           -> recria o banco do zero (semente + feeds) a partir de um upload

Rodar local:
    uvicorn webapp.main:app --reload
"""
import sys
import tempfile
from pathlib import Path

from fastapi import FastAPI, UploadFile, File, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pcp.db import connect, create_schema, DB_PATH       # noqa: E402
from pcp.seed_master import seed_all                      # noqa: E402
from pcp.import_feeds import import_all                   # noqa: E402

app = FastAPI(title="PCP MUBEC")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _ensure_db():
    con = connect()
    create_schema(con)
    return con


def _save_upload(upload: UploadFile) -> str:
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
    tmp.write(upload.file.read())
    tmp.close()
    return tmp.name


@app.get("/", response_class=HTMLResponse)
def painel(request: Request):
    con = _ensure_db()
    counts = {
        t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("itens", "bom", "carteira", "estoque", "compras",
                  "ordens_producao", "eventos_etapa", "cadastro_pendente")
    }
    carteira = con.execute(
        "SELECT situacao, COUNT(*) FROM carteira GROUP BY situacao ORDER BY 2 DESC"
    ).fetchall()
    pendentes = con.execute(
        "SELECT codigo, descricao, origem FROM cadastro_pendente "
        "ORDER BY origem, codigo LIMIT 50"
    ).fetchall()
    con.close()
    return templates.TemplateResponse(request, "index.html", {
        "counts": counts,
        "carteira": carteira, "pendentes": pendentes,
        "db_path": str(DB_PATH),
    })


@app.post("/importar")
def importar(arquivo: UploadFile = File(...)):
    path = _save_upload(arquivo)
    con = _ensure_db()
    import_all(con, path)
    con.close()
    return RedirectResponse("/", status_code=303)


@app.post("/rebuild")
def rebuild(arquivo: UploadFile = File(...)):
    path = _save_upload(arquivo)
    if DB_PATH.exists():
        DB_PATH.unlink()
    con = connect()
    create_schema(con)
    seed_all(con, path)
    import_all(con, path)
    con.close()
    return RedirectResponse("/", status_code=303)


@app.post("/pendentes/{codigo}")
def registrar(codigo: int, descricao: str = Form(""),
              tipo: str = Form(""), politica: str = Form("")):
    con = _ensure_db()
    con.execute(
        "INSERT OR REPLACE INTO itens (codigo, descricao, tipo, politica) "
        "VALUES (?,?,?,?)",
        (codigo, descricao or None, tipo or None, politica or None),
    )
    con.execute("DELETE FROM cadastro_pendente WHERE codigo = ?", (codigo,))
    con.commit()
    con.close()
    return RedirectResponse("/", status_code=303)
