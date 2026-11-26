"""Remove itens de cadastro_pendente que não vieram da carteira."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from pcp.db import connect

con = connect()
deleted = con.execute(
    "DELETE FROM cadastro_pendente WHERE origem != 'carteira'"
).rowcount
con.commit()

remaining = con.execute(
    "SELECT codigo, descricao FROM cadastro_pendente"
).fetchall()

print(f"Removidos {deleted} registros (estoque/bom)")
print(f"Restantes (apenas carteira): {len(remaining)}")
for r in remaining:
    print(" ", r)
con.close()
