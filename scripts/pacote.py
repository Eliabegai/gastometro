"""Exporta ou importa o pacote de backup do gastometro (banco + PDFs).

Uso:
    python -m scripts.pacote exportar                      # gastometro_backup_<data>.zip
    python -m scripts.pacote exportar ~/backup.zip
    python -m scripts.pacote ver backup.zip                # só mostra o conteúdo
    python -m scripts.pacote importar backup.zip           # pede confirmação
    python -m scripts.pacote importar backup.zip --sim     # sem perguntar
    python -m scripts.pacote importar backup.zip --so-pdfs # mantém o banco atual

Importar substitui o banco atual pelo do pacote (com backup automático em
`dados/backups/`) e copia os PDFs que faltam. Detalhes em `db/pacote.py`.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from db.pacote import (
    TABELAS_CONTADAS,
    InfoPacote,
    PacoteInvalido,
    contagens_atuais,
    exportar_pacote,
    importar_pacote,
    ler_pacote,
    nome_sugerido,
)


def _mb(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB"


def _imprimir(info: InfoPacote, atuais: dict[str, int] | None = None) -> None:
    print(f"Criado em: {info.criado_em}")
    print(f"Versão do schema: {info.versao_schema}")
    for tabela, rotulo in TABELAS_CONTADAS.items():
        if tabela not in info.contagens:
            continue
        linha = f"  {rotulo:22s} {info.contagens[tabela]:>7}"
        if atuais is not None:
            linha += f"   (hoje: {atuais.get(tabela, 0)})"
        print(linha)
    print(f"PDFs: {len(info.pdfs)} ({_mb(info.tamanho_pdfs)})")
    if info.extras:
        print(f"Extras: {', '.join(info.extras)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="comando", required=True)
    exp = sub.add_parser("exportar", help="Gera o .zip com banco, PDFs e extras.")
    exp.add_argument("destino", nargs="?", type=Path, default=None)
    ver = sub.add_parser("ver", help="Valida e mostra o conteúdo de um pacote.")
    ver.add_argument("arquivo", type=Path)
    imp = sub.add_parser("importar", help="Restaura um pacote.")
    imp.add_argument("arquivo", type=Path)
    imp.add_argument("--so-pdfs", action="store_true", help="Não mexe no banco atual.")
    imp.add_argument("--sim", action="store_true", help="Não pede confirmação.")
    args = parser.parse_args(argv)

    try:
        if args.comando == "exportar":
            destino = args.destino or Path(nome_sugerido())
            if destino.is_dir():
                destino = destino / nome_sugerido()
            info = exportar_pacote(destino)
            print(f"Pacote gravado em: {destino.resolve()}")
            _imprimir(info)
            return 0

        info = ler_pacote(args.arquivo)
        _imprimir(info, contagens_atuais())
        if args.comando == "ver":
            return 0

        if not args.so_pdfs and not args.sim:
            resposta = input(
                "\nO banco atual será SUBSTITUÍDO pelo do pacote (um backup é feito antes). "
                "Continuar? [s/N] "
            )
            if resposta.strip().lower() not in {"s", "sim"}:
                print("Cancelado.")
                return 1
        r = importar_pacote(args.arquivo, banco=not args.so_pdfs)
    except (PacoteInvalido, FileNotFoundError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1

    if r.banco_restaurado:
        print(f"\nBanco restaurado. Backup do anterior: {r.backup_anterior or '(não havia banco)'}")
    print(f"PDFs copiados: {len(r.pdfs_copiados)}; já existiam iguais: {r.pdfs_iguais}")
    for nome in r.pdfs_renomeados:
        print(f"  nome repetido com conteúdo diferente, salvo como: {nome}")
    if r.extras_restaurados:
        print(f"Extras restaurados: {', '.join(r.extras_restaurados)}")
    print("Pronto. Se o app estiver aberto, recarregue a página.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
