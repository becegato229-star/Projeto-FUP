"""Monta o banco do zero: cria esquema, semeia dados-mestre, importa os 3 feeds.

Uso:
    python scripts/build_db.py /caminho/para/PCP_2_0.xlsx

Por padrão usa as ABAS do próprio PCP_2_0.xlsx como feeds (Carteira/Estoque/
Compras). Em produção, troque os caminhos por arquivos separados do ERP.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pcp.db import connect, create_schema, DB_PATH  # noqa: E402
from pcp.seed_master import seed_all                # noqa: E402
from pcp.import_feeds import import_all             # noqa: E402


def main(workbook):
    import openpyxl
    if DB_PATH.exists():
        DB_PATH.unlink()
    con = connect()
    create_schema(con)

    wb = openpyxl.load_workbook(workbook, data_only=True)

    print("Dados-mestre (semente única):")
    for tabela, n in seed_all(con, workbook, wb=wb).items():
        print(f"  {tabela:18s} {n:>7d} linhas")

    print("\nFeeds importados:")
    for feed, info in import_all(con, workbook, wb=wb).items():
        print(f"  {feed:10s} {info['linhas']:>5d} linhas | "
              f"{info['novos_itens']:>4d} itens novos -> cadastro_pendente")

    wb.close()

    pend = con.execute("SELECT COUNT(*) FROM cadastro_pendente").fetchone()[0]
    print(f"\nFila de cadastro pendente: {pend} código(s) a registrar.")
    print(f"Banco gerado em: {DB_PATH}")
    con.close()


if __name__ == "__main__":
    wb = sys.argv[1] if len(sys.argv) > 1 else "PCP 20.xlsx"
    main(wb)
