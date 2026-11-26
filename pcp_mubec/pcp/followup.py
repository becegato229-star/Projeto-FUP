"""
Follow up dos pedidos (/followup).

Tabela própria (`followup`), independente da `carteira` — ela é apagada e
recriada a cada importação, e aqui ficam as anotações do usuário (datas
previstas e motivo). A cada abertura da tela:
  • pedido novo na carteira  → ganha uma linha;
  • pedido que saiu da carteira → `concluido_em` é carimbado: a linha fica
    verde ("Concluído") e some da tela 1 dia depois (fica guardada, escondida);
  • pedido que volta à carteira → deixa de estar concluído.

O vendedor: a carteira não tem esse dado e a API do MegaERP só devolve o
CÓDIGO do representante. O código é buscado em segundo plano e o nome é dado
uma vez por representante (tabela `followup_vendedores`).
"""
import asyncio
from datetime import datetime, timedelta

from pcp.db import connect

SITU_ATIVAS = ("APROVADO", "ABERTO", "EM ABERTO", "EM PROCESSO", "LIBERADO", "BLOQUEADO")
CAMPOS_EDITAVEIS = {"data_prevista", "data_prevista_2", "motivo"}
MAX_TENTATIVAS_VENDEDOR = 3
INTERVALO_VENDEDOR_SEG = 600  # tenta preencher códigos de vendedor a cada 10 min


def garantir_tabelas(con):
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS followup (
            pedido            INTEGER PRIMARY KEY,
            cliente           TEXT,
            data_entrega      TEXT,
            vendedor_codigo   INTEGER,
            vendedor          TEXT,
            data_prevista     TEXT,
            data_prevista_2   TEXT,
            motivo            TEXT,
            criado_em         TEXT,
            concluido_em      TEXT,
            tentativas_vendedor INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS followup_vendedores (
            codigo INTEGER PRIMARY KEY,
            nome   TEXT
        );
        """
    )


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def sincronizar(con) -> None:
    """Alinha `followup` com a carteira atual (barato — só lê o banco local)."""
    garantir_tabelas(con)
    ph = ",".join("?" * len(SITU_ATIVAS))
    atuais = {
        p: (cli, (dt or "")[:10] or None)
        for p, cli, dt in con.execute(
            f"""SELECT pedido, MAX(cliente_nome), MIN(data_entrega) FROM carteira
                WHERE UPPER(TRIM(situacao)) IN ({ph}) AND pedido IS NOT NULL GROUP BY pedido""",
            SITU_ATIVAS,
        )
    }
    # Carteira vazia = importação ruim/em andamento: não conclui nada à toa
    if not atuais:
        return

    agora = _agora()
    for pedido, (cliente, entrega) in atuais.items():
        con.execute(
            """INSERT INTO followup (pedido, cliente, data_entrega, criado_em) VALUES (?,?,?,?)
               ON CONFLICT(pedido) DO UPDATE SET cliente=excluded.cliente,
                   data_entrega=excluded.data_entrega, concluido_em=NULL""",
            (pedido, cliente, entrega, agora),
        )
    # Sumiu da carteira → carimba (uma vez só) o momento em que foi notado
    fora = [r[0] for r in con.execute("SELECT pedido FROM followup WHERE concluido_em IS NULL")
            if r[0] not in atuais]
    con.executemany("UPDATE followup SET concluido_em=? WHERE pedido=?", [(agora, p) for p in fora])
    con.commit()


def listar(con) -> list[dict]:
    """Linhas visíveis: ativas + concluídas há menos de 1 dia."""
    sincronizar(con)
    limite = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    nomes = dict(con.execute("SELECT codigo, nome FROM followup_vendedores"))
    rows = con.execute(
        """SELECT pedido, cliente, data_entrega, vendedor_codigo, vendedor,
                  data_prevista, data_prevista_2, motivo, concluido_em
           FROM followup
           WHERE concluido_em IS NULL OR concluido_em > ?
           ORDER BY (concluido_em IS NOT NULL), data_entrega, pedido""",
        (limite,),
    ).fetchall()
    out = []
    for pedido, cliente, entrega, vcod, vend, prev1, prev2, motivo, concl in rows:
        out.append({
            "pedido": pedido, "cliente": cliente, "data_entrega": entrega,
            "vendedor_codigo": vcod, "vendedor": vend or nomes.get(vcod) or "",
            "data_prevista": prev1, "data_prevista_2": prev2, "motivo": motivo or "",
            "concluido": concl is not None,
        })
    return out


def atualizar(con, pedido: int, campos: dict) -> bool:
    """Grava campos editáveis. `vendedor` com código conhecido nomeia o
    representante inteiro (vale pra todos os pedidos dele)."""
    garantir_tabelas(con)
    row = con.execute("SELECT vendedor_codigo FROM followup WHERE pedido=?", (pedido,)).fetchone()
    if not row:
        return False
    for k, v in campos.items():
        if k in CAMPOS_EDITAVEIS:
            v = (v or "").strip() or None
            con.execute(f"UPDATE followup SET {k}=? WHERE pedido=?", (v, pedido))
        elif k == "vendedor":
            nome = (v or "").strip()
            codigo = row[0]
            if codigo is not None:
                if nome:
                    con.execute("INSERT INTO followup_vendedores (codigo, nome) VALUES (?,?) "
                                "ON CONFLICT(codigo) DO UPDATE SET nome=excluded.nome", (codigo, nome))
                else:
                    con.execute("DELETE FROM followup_vendedores WHERE codigo=?", (codigo,))
                con.execute("UPDATE followup SET vendedor=NULL WHERE pedido=?", (pedido,))
            else:
                con.execute("UPDATE followup SET vendedor=? WHERE pedido=?", (nome or None, pedido))
    con.commit()
    return True


def preencher_vendedores() -> int:
    """Busca na API do MegaERP o código do representante dos pedidos que ainda
    não têm (bloqueante). Retorna quantos foram preenchidos."""
    import time
    import requests
    from pcp import megaerp

    con = connect()
    try:
        garantir_tabelas(con)
        pend = [r[0] for r in con.execute(
            "SELECT pedido FROM followup WHERE vendedor_codigo IS NULL AND concluido_em IS NULL "
            "AND tentativas_vendedor < ?", (MAX_TENTATIVAS_VENDEDOR,))]
        if not pend:
            return 0
        token = megaerp._autenticar()
        fin = int(time.time())
        ini = fin - 180 * 86400
        achados: dict[int, int] = {}
        houve_falha = False  # erro da API não pode gastar tentativa do pedido
        # "cancelado" é grande: só entra se ainda sobrou pedido sem código (um
        # pedido cancelado no ERP pode seguir na carteira importada). "faturado"
        # fica de fora de propósito — estoura o tempo limite da API.
        for grupo in (("aberto", "aprovado", "faturadoParcial", "bloqueado"), ("cancelado",)):
            if all(p in achados for p in pend):
                break
            for status in grupo:
                try:
                    pedidos = megaerp._buscar_pedidos(token, status, ini, fin)
                except Exception as e:  # um status que falha não derruba os outros
                    print(f"[followup] consulta '{status}' falhou: {e}")
                    houve_falha = True
                    continue
                for p in pedidos:
                    cod = (p.get("representante") or {}).get("codigo")
                    if p.get("codigo") in pend and cod is not None:
                        achados[p["codigo"]] = cod
        for pedido in pend:
            if pedido in achados:
                con.execute("UPDATE followup SET vendedor_codigo=? WHERE pedido=?", (achados[pedido], pedido))
            elif not houve_falha:
                # todas as consultas funcionaram e o pedido não está em nenhuma
                con.execute("UPDATE followup SET tentativas_vendedor=tentativas_vendedor+1 WHERE pedido=?", (pedido,))
        con.commit()
        return len(achados)
    finally:
        con.close()


async def agendador_vendedores():
    """Loop em segundo plano: preenche o código do vendedor dos pedidos novos.
    Falhas da API (timeout etc.) são ignoradas — tenta de novo no próximo ciclo."""
    while True:
        try:
            con = connect()
            try:
                sincronizar(con)
            finally:
                con.close()
            await asyncio.to_thread(preencher_vendedores)
        except Exception as e:
            print(f"[followup] preenchimento de vendedores falhou: {e}")
        await asyncio.sleep(INTERVALO_VENDEDOR_SEG)
