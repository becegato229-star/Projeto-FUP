"""
Camada de acesso do FlowLog (dez/2026).

Antes disso, QUALQUER pessoa com o endereço lia e escrevia em todas as
rotas /api. Esta camada fecha isso: fora das rotas públicas, todo pedido
precisa de UMA destas duas provas de identidade:

  - Pessoa  -> login com Google, só e-mails @mubec.com.br, guardado num
              cookie de sessão assinado.
  - Máquina -> cabeçalho  Authorization: Bearer <chave>  , conferido
              contra a variável FLOWLOG_API_KEY (n8n, Duet, MCP).

Tudo por variáveis de ambiente (Railway > Variables), nunca no código:
  SESSION_SECRET       segredo que assina o cookie            (obrigatório)
  FLOWLOG_API_KEY      chave das integrações                   (obrigatório p/ máquina)
  GOOGLE_CLIENT_ID     id do cliente OAuth (botão do Google)   (obrigatório p/ pessoa)
  ALLOWED_EMAIL_DOMAIN domínio liberado  (padrão: mubec.com.br)
  LOCK_IMPORTS         "1" fecha também as rotas de importação;
                       enquanto não for "1", elas ficam abertas para
                       não quebrar o n8n/Silvia antes de terem a chave.

O PCP (/pcp) tem login próprio e fica de fora desta porteira.
"""
import hmac
import os

from fastapi import APIRouter, Form, HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

DOMINIO = os.environ.get("ALLOWED_EMAIL_DOMAIN", "mubec.com.br").lower()

# Abrem sem login nenhum: a tela de login, o retorno do Google, os arquivos
# do site, o favicon e um check de saúde. Também o PCP, que tem login próprio.
PUBLICAS = ("/login", "/auth/", "/static/", "/favicon", "/healthz",
            "/pcp", "/pcp-entrar", "/api/pcp/", "/restaurar-pcp")

# Importações: continuam abertas até LOCK_IMPORTS=1 (transição do n8n).
IMPORTS = ("/api/importar", "/api/importar-fup-lote", "/api/v2/importar",
           "/api/cobranca/importar")


def _prefixo(path: str, prefixos) -> bool:
    return any(path == p or path.startswith(p) for p in prefixos)


def _chave_ok(request: Request) -> bool:
    esperada = os.environ.get("FLOWLOG_API_KEY") or ""
    if not esperada:
        return False
    auth = request.headers.get("authorization", "")
    if not auth[:7].lower() == "bearer ":
        return False
    return hmac.compare_digest(auth[7:].strip(), esperada)


def _logado(request: Request) -> bool:
    try:
        return bool(request.session.get("email"))
    except AssertionError:
        # SessionMiddleware não instalado — trata como não logado.
        return False


def _import_aberto(path: str) -> bool:
    if os.environ.get("LOCK_IMPORTS") == "1":
        return False
    return _prefixo(path, IMPORTS)


class Porteira(BaseHTTPMiddleware):
    """Deixa passar público, quem está logado ou quem traz a chave certa.
    O resto: 401 nas rotas de API, redireciona para /login nas páginas."""

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if (_prefixo(path, PUBLICAS) or _logado(request)
                or _chave_ok(request) or _import_aberto(path)):
            return await call_next(request)
        if path.startswith("/api"):
            return JSONResponse({"detail": "Não autorizado. Faça login ou envie a chave de API."}, status_code=401)
        destino = "/login?volta=" + path
        return RedirectResponse(destino, status_code=302)


router = APIRouter()


@router.get("/login")
def tela_login():
    client_id = os.environ.get("GOOGLE_CLIENT_ID", "")
    volta_js = "new URLSearchParams(location.search).get('volta') || '/novo'"
    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="pt-BR"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Entrar — FlowLog</title>
<script src="https://accounts.google.com/gsi/client" async defer></script>
<style>
  body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#0f172a;
       color:#e2e8f0;display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}}
  .card{{background:#1e293b;padding:40px 36px;border-radius:16px;text-align:center;
        box-shadow:0 10px 40px rgba(0,0,0,.4);max-width:360px;width:90%}}
  h1{{font-size:20px;margin:0 0 6px}} p{{color:#94a3b8;font-size:14px;margin:0 0 24px}}
  #erro{{color:#f87171;font-size:13px;margin-top:16px;min-height:18px}}
  .g{{display:flex;justify-content:center}}
</style></head><body>
<div class="card">
  <h1>FlowLog</h1>
  <p>Entre com sua conta <b>@{DOMINIO}</b></p>
  <div class="g"><div id="g_id_onload"
      data-client_id="{client_id}"
      data-callback="aoEntrar"></div>
    <div class="g_id_signin" data-type="standard" data-size="large"
         data-text="signin_with" data-locale="pt-BR"></div></div>
  <div id="erro"></div>
</div>
<script>
async function aoEntrar(resp) {{
  const erro = document.getElementById('erro'); erro.textContent = '';
  try {{
    const r = await fetch('/auth/google', {{
      method: 'POST', headers: {{'Content-Type':'application/x-www-form-urlencoded'}},
      body: 'credential=' + encodeURIComponent(resp.credential)
    }});
    const d = await r.json().catch(() => ({{}}));
    if (!r.ok) throw new Error(d.detail || ('Erro ' + r.status));
    location.href = {volta_js};
  }} catch (e) {{ erro.textContent = e.message; }}
}}
</script></body></html>""")


@router.post("/auth/google")
def entrar_google(request: Request, credential: str = Form(...)):
    client_id = os.environ.get("GOOGLE_CLIENT_ID")
    if not client_id:
        raise HTTPException(503, "Login não configurado (falta GOOGLE_CLIENT_ID).")
    try:
        from google.oauth2 import id_token
        from google.auth.transport import requests as g_requests
        info = id_token.verify_oauth2_token(credential, g_requests.Request(), client_id)
    except Exception:
        raise HTTPException(401, "Não foi possível validar o login do Google.")

    email = (info.get("email") or "").lower()
    dominio = email.split("@")[-1] if "@" in email else ""
    if not info.get("email_verified") or dominio != DOMINIO:
        raise HTTPException(403, f"Só contas @{DOMINIO} podem entrar.")

    request.session["email"] = email
    request.session["nome"] = info.get("name") or email
    return JSONResponse({"ok": True, "email": email})


@router.get("/auth/eu")
def quem_sou(request: Request):
    return {"email": request.session.get("email"), "nome": request.session.get("nome")}


@router.post("/auth/sair")
def sair(request: Request):
    request.session.clear()
    return JSONResponse({"ok": True})


@router.get("/healthz")
def saude():
    return {"ok": True}
