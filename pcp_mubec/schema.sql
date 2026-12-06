-- ============================================================
--  PCP MUBEC - esquema do banco (SQLite)
--  Substitui as abas de DB do PCP_2_0.xlsx por tabelas.
-- ============================================================

PRAGMA foreign_keys = ON;

-- ---------- DADOS-MESTRE (suas abas de DB internalizadas) ----------

-- Cadastro de itens (vem de "Cadastro itens")
CREATE TABLE IF NOT EXISTS itens (
    codigo        INTEGER PRIMARY KEY,
    descricao     TEXT,
    tipo          TEXT,            -- Produção / Revenda / Kit / Matéria Prima / Embalagem
    politica      TEXT,            -- 'estoque' | 'sob_demanda'
    acabamento    TEXT,            -- Zincagem / Bicro / Galvanização Fogo / Revenda / ...
    unidade       TEXT,
    estoque_min   REAL DEFAULT 0,
    estoque_alvo  REAL DEFAULT 0,
    peso_m        REAL,
    tem_dobra     INTEGER DEFAULT 0,  -- 1 se o item passa pela etapa de dobra
    curva         TEXT,               -- 'Curva A' | 'Curva B/C'
    producao_continua INTEGER DEFAULT 0  -- 1 = produzido continuamente, não entra na Lista de Falta/OPs
);

-- Estrutura de kits / BOM (vem de "Kits - Transforma")
CREATE TABLE IF NOT EXISTS bom (
    kit_codigo         INTEGER,
    componente_codigo  INTEGER,
    quantidade         REAL,
    PRIMARY KEY (kit_codigo, componente_codigo),
    FOREIGN KEY (kit_codigo)        REFERENCES itens(codigo),
    FOREIGN KEY (componente_codigo) REFERENCES itens(codigo)
);

-- Histórico de vendas (vem de "Vendas Últ 12 meses") - semente da previsão
CREATE TABLE IF NOT EXISTS historico_vendas (
    item_codigo  INTEGER,
    ano_mes      TEXT,             -- 'YYYY-MM'
    quantidade   REAL,
    PRIMARY KEY (item_codigo, ano_mes)
);

-- Roteiros: sequência de etapas por acabamento.
-- externo = 1 -> etapa em terceiro (gera evento de envio E de retorno).
CREATE TABLE IF NOT EXISTS roteiros (
    acabamento  TEXT,
    ordem       INTEGER,
    etapa       TEXT,
    externo     INTEGER DEFAULT 0,
    PRIMARY KEY (acabamento, ordem)
);

-- ---------- ENTRADAS (importadas das planilhas de alimentação) ----------
-- Estas são snapshots: cada importação substitui o conteúdo.

-- Carteira (demanda firme)
CREATE TABLE IF NOT EXISTS carteira (
    pedido          INTEGER,
    item_codigo     INTEGER,
    cliente_codigo  INTEGER,
    cliente_nome    TEXT,
    quantidade      REAL,
    unidade         TEXT,
    data_entrega    DATE,
    situacao        TEXT
);

-- Estoque (saldo de armazém - fonte da verdade: ERP)
CREATE TABLE IF NOT EXISTS estoque (
    item_codigo   INTEGER,
    quantidade    REAL,
    grupo         TEXT,
    definicao     TEXT,
    unidade       TEXT,
    valor_unit    REAL,
    valor_total   REAL,
    data_snapshot DATE
);

-- Compras (reposição em andamento)
CREATE TABLE IF NOT EXISTS compras (
    pedido         INTEGER,
    item_codigo    INTEGER,
    fornecedor     TEXT,
    qtd_programada REAL,
    qtd_recebida   REAL,
    qtd_receber    REAL,
    data_emissao   DATE,
    data_entrega   DATE,
    status         TEXT,
    situacao_item  TEXT
);

-- ---------- OPERACIONAL ----------

-- Ordens de produção (o que hoje vive na aba OPs)
CREATE TABLE IF NOT EXISTS ordens_producao (
    op_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    item_codigo  INTEGER,
    quantidade   REAL,
    acabamento   TEXT,
    data_criacao DATE,
    origem       TEXT,             -- 'demanda' | 'manual'
    pedido       INTEGER,          -- pedido da carteira atendido (sob_demanda: 1 OP por pedido)
    FOREIGN KEY (item_codigo) REFERENCES itens(codigo)
);

-- Eventos de etapa: O CORAÇÃO. Append-only. O status da OP é DERIVADO daqui.
-- destino_item_codigo: NULL = evento da OP inteira (Laminação/Dobra, etapas
-- compartilhadas). Preenchido = evento de UM destino específico de uma OP
-- combinada (ver op_destinos) — banho/finalização rastreados por destino.
CREATE TABLE IF NOT EXISTS eventos_etapa (
    evento_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    op_id                INTEGER,
    etapa                 TEXT,
    sentido               TEXT,               -- 'envio' | 'retorno' | 'concluido'
    data                  DATE,
    origem                TEXT,               -- 'foto' | 'foto_incerto' | 'manual'
    foto_ref              TEXT,
    destino_item_codigo   INTEGER,
    FOREIGN KEY (op_id) REFERENCES ordens_producao(op_id)
);

-- Destinos de uma OP combinada: quando itens "iguais" (mesma peça, acabamento
-- diferente — ex: NAT 4642 e GE 4646) têm falta ao mesmo tempo, 1 OP é criada
-- sob o item primitivo (NAT) com a quantidade somada, e essa tabela registra
-- quanto dela é destinado a cada variante (cada destino vira sua própria
-- linha na Fila/Proc. Externos, com banho e finalização rastreados à parte).
-- quantidade_pedido/quantidade_estoque: a mesma quantidade total, quebrada
-- por origem da demanda — pra Proc. Externos mostrar quanto vai pra atender
-- pedido em carteira vs. quanto é só reposição de estoque (só faz sentido
-- pra itens política='estoque', que é a única política que entra aqui).
CREATE TABLE IF NOT EXISTS op_destinos (
    op_id               INTEGER,
    item_codigo         INTEGER,
    quantidade          REAL,
    quantidade_pedido    REAL DEFAULT 0,
    quantidade_estoque   REAL DEFAULT 0,
    PRIMARY KEY (op_id, item_codigo),
    FOREIGN KEY (op_id) REFERENCES ordens_producao(op_id),
    FOREIGN KEY (item_codigo) REFERENCES itens(codigo)
);

-- Vínculo de uma OP com múltiplos pedidos da carteira: usado quando o item
-- não é política='sob_demanda' (produção pra estoque) e vários pedidos são
-- atendidos por uma única OP — cada pedido vinculado aqui conta como
-- coberto (ver cobertura_por_par em pcp/calc.py), diferente do caso
-- sob_demanda onde cada pedido tem sua própria OP (coluna ordens_producao.pedido).
CREATE TABLE IF NOT EXISTS op_pedidos (
    op_id   INTEGER,
    pedido  INTEGER,
    PRIMARY KEY (op_id, pedido),
    FOREIGN KEY (op_id) REFERENCES ordens_producao(op_id)
);

-- Envio para Galvanização Fogo marcado por (pedido, item) — vale também para
-- itens sem OP/OC (kits, revenda, etc.). Quando há OP, o envio também vai pro
-- eventos_etapa; esta tabela é o vínculo direto pelo número do pedido.
CREATE TABLE IF NOT EXISTS gf_envios (
    pedido      INTEGER,
    item_codigo INTEGER,
    data_envio  TEXT,
    PRIMARY KEY (pedido, item_codigo)
);

-- Cópia guardada do relatório de Vendas Semanais (ver pcp/vendas_snapshot.py):
-- última consulta bem-sucedida ao MegaERP, servida pela página sem chamar a API.
CREATE TABLE IF NOT EXISTS vendas_snapshot (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    dados         TEXT,
    atualizado_em TEXT,
    slot_coberto  TEXT,
    ultimo_erro   TEXT,
    erro_em       TEXT
);

-- Follow up dos pedidos (ver pcp/followup.py): anotações do usuário por pedido,
-- independentes da carteira (que é recriada a cada importação).
CREATE TABLE IF NOT EXISTS followup (
    pedido              INTEGER PRIMARY KEY,
    cliente             TEXT,
    data_entrega        TEXT,
    vendedor_codigo     INTEGER,
    vendedor            TEXT,
    data_prevista       TEXT,
    data_prevista_2     TEXT,
    motivo              TEXT,
    criado_em           TEXT,
    concluido_em        TEXT,
    tentativas_vendedor INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS followup_vendedores (
    codigo INTEGER PRIMARY KEY,
    nome   TEXT
);

-- Solicitações recebidas pelo Google Forms (planilha de respostas). nome/pedido/
-- cliente/descricao/data_solicitacao vêm da planilha; resposta/data_resposta
-- são preenchidas no PCP. `chave` evita importar a mesma linha duas vezes.
CREATE TABLE IF NOT EXISTS solicitacoes (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    chave             TEXT UNIQUE,
    nome              TEXT,
    pedido            TEXT,
    cliente           TEXT,
    descricao         TEXT,
    data_solicitacao  TEXT,
    resposta          TEXT,
    data_resposta     TEXT
);

-- Fila de cadastro: códigos vistos nas planilhas que ainda não existem em itens.
CREATE TABLE IF NOT EXISTS cadastro_pendente (
    codigo       INTEGER PRIMARY KEY,
    descricao    TEXT,
    origem       TEXT,             -- qual planilha trouxe
    detectado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Prazos por etapa por item (dias úteis).
-- Se o item não tiver prazo cadastrado, usa o padrão do roteiro (tabela roteiros_prazos_padrao).
CREATE TABLE IF NOT EXISTS prazos_etapa (
    item_codigo  INTEGER,
    etapa        TEXT,
    dias         REAL,             -- dias úteis estimados para concluir a etapa
    PRIMARY KEY (item_codigo, etapa),
    FOREIGN KEY (item_codigo) REFERENCES itens(codigo)
);

-- Prazos padrão por acabamento+etapa (fallback quando item não tem prazo específico).
CREATE TABLE IF NOT EXISTS prazos_padrao (
    acabamento  TEXT,
    etapa       TEXT,
    dias        REAL,
    PRIMARY KEY (acabamento, etapa)
);

-- Ordens de compra (revenda): geradas a partir da Lista de Falta,
-- vinculadas a pedidos específicos para rastreabilidade.
-- status: 'pendente' | 'exportado' | 'cancelado'
CREATE TABLE IF NOT EXISTS ordens_compra (
    oc_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    pedido       INTEGER,
    item_codigo  INTEGER,
    descricao    TEXT,
    cliente_nome TEXT,
    quantidade   REAL,
    data_entrega DATE,
    data_criacao DATE,
    status       TEXT DEFAULT 'pendente',
    FOREIGN KEY (item_codigo) REFERENCES itens(codigo)
);

-- Datas sugeridas por etapa de cada OP (calculadas na criação).
CREATE TABLE IF NOT EXISTS op_datas_etapa (
    op_id         INTEGER,
    etapa         TEXT,
    data_inicio   DATE,
    data_fim      DATE,
    PRIMARY KEY (op_id, etapa),
    FOREIGN KEY (op_id) REFERENCES ordens_producao(op_id)
);

-- Máquinas da produção: trefila (1) → cortadoras (4) → laminadoras (12).
-- Toda matéria-prima passa pela trefila; a OP é vinculada às máquinas na hora de
-- imprimir a folha do dia (não ao gerar a OP).
CREATE TABLE IF NOT EXISTS maquinas (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo   TEXT NOT NULL,          -- 'trefila' | 'cortadora' | 'laminadora'
    nome   TEXT NOT NULL,
    ativa  INTEGER NOT NULL DEFAULT 1,
    ordem  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS op_maquinas (
    op_id        INTEGER NOT NULL,
    tipo         TEXT NOT NULL,
    maquina_id   INTEGER NOT NULL,
    atribuida_em TEXT,
    PRIMARY KEY (op_id, tipo),
    FOREIGN KEY (op_id) REFERENCES ordens_producao(op_id),
    FOREIGN KEY (maquina_id) REFERENCES maquinas(id)
);
