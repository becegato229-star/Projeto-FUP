import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from pcp.db import connect
from pcp.calc import calcular_necessidade_liquida

con = connect()
result = calcular_necessidade_liquida(con)

cart = [r for r in result if r['tipo'] == 'carteira']
est  = [r for r in result if r['tipo'] == 'estoque']

print(f'Total linhas: {len(result)}  (carteira={len(cart)}, estoque={len(est)})')

print('\nAmostra carteira:')
for r in cart[:3]:
    n_ped = len(r.get('pedidos') or [])
    print(f'  [{r["item_codigo"]}] {(r["descricao"] or "")[:40]}')
    print(f'    demanda={r["demanda"]} estoq={r["estoque"]} falta={r["falta"]} pedidos={n_ped}')
    for p in (r.get('pedidos') or [])[:2]:
        print(f'      pedido {p["pedido"]} cli={p["cliente"][:20]} qtd={p["quantidade"]} dt={p["data_entrega"]}')

print('\nAmostra estoque:')
for r in est[:3]:
    print(f'  [{r["item_codigo"]}] {(r["descricao"] or "")[:40]}')
    print(f'    media={r["demanda"]} estoq={r["estoque"]} falta={r["falta"]}')

con.close()
