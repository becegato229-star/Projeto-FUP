# PCP MUBEC — Web App

Substituição do `PCP_2_0.xlsx` por um web app com FastAPI + React + SQLite.
Esqueleto validado contra o `PCP_2_0.xlsx` real, pronto pra ser desenvolvido.

## Arquitetura

```
Backend (FastAPI + SQLite)    Frontend (React)
├─ Banco persistente          ├─ Dashboard
├─ APIs REST                  ├─ Abas: Carteira, Estoque, Cadastro, Import
├─ Lógica de cálculo          └─ Formulários de cadastro de item
└─ Upload de planilhas
```

Deploy: Dockerfile → Railway (ou seu hosting).

## O que já está pronto

- **Backend (FastAPI)**: `main.py` com 8 rotas de API.
- **Frontend (React)**: Dashboard com abas, tabelas, upload.
- **Banco**: Esquema validado (8 tabelas).
- **Docker**: Pronto pra Railway.

## Como rodar localmente

### Backend

```bash
pip install -r requirements.txt
python scripts/build_db.py /caminho/para/PCP_2_0.xlsx
python -m uvicorn main:app --reload
```

Abre em http://localhost:8000 e http://localhost:8000/docs (Swagger).

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Roda em http://localhost:5173, proxy automático pro backend.

### Build

```bash
cd frontend
npm run build
```

Gera `frontend/dist/` (servido pelo FastAPI).

## Deploy no Railway

Vide `DEPLOY.md`.

## Dados (validado contra seu Excel)

| Tabela | Linhas | Nota |
|--------|-------:|------|
| itens | 2.841 | ✓ cadastro-mestre |
| bom | 1.015 | ✓ estrutura kits |
| historico_vendas | 5.063 | ✓ item × mês |
| carteira | 324 | ✓ Aprov. 292, Bloq. 16, Aberto 15, Fat. parcial 1 |
| estoque | 417 | ✓ 254 de política "estoque" |
| compras | 19 | 3 atrasadas |

### Furos de dados expostos

- **121** itens em kits sem cadastro → `cadastro_pendente`
- **55** itens em estoque sem cadastro → `cadastro_pendente`
- **372** itens sem política → precisam decisão

Total na fila: **176 códigos** (deduplicados).

## Estrutura

```
pcp_mubec/
  main.py
  schema.sql
  requirements.txt
  Dockerfile
  DEPLOY.md
  README.md
  pcp/
    db.py / seed_master.py / import_feeds.py
  scripts/
    build_db.py
  frontend/
    src/ (App.jsx, App.css, main.jsx)
    vite.config.js
    package.json
    index.html
  pcp.db
```

## Próximos passos (no Claude Code)

1. **Motor de necessidade líquida** → validar contra Follow Up do Excel
2. **Reposição de estoque** → demanda automática
3. **OPs e rastreio** → eventos_etapa (ida/volta por etapa)
4. **Leitura de foto** → upload + IA → eventos
5. **IA de exceção** → avisos sobre atraso/travamento
6. **Interface de cadastro** → forma pra registrar itens da fila
7. **Painel de OP** → detalhe + histórico

## Decisões fixadas

- **Previsão**: forma atual (blend + offsets Excel)
- **Fronteira ERP**: estoque = ERP, em-processo = app
- **Roteiros**: padrão Laminação → Dobra → {banho} → Finalização (ajustar ao real)
- **Política**: estoque vs sob_demanda governa reposição
