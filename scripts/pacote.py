"""Exporta ou importa o pacote de backup do gastometro (banco + PDFs).

Uso:
    python -m scripts.pacote exportar                      # pede senha; .gmbackup
    python -m scripts.pacote exportar ~/backup.gmbackup
    python -m scripts.pacote exportar ~/backup.zip --sem-senha
    python -m scripts.pacote ver backup.gmbackup           # só mostra o conteúdo
    python -m scripts.pacote importar backup.gmbackup      # pede confirmação
    python -m scripts.pacote importar backup.zip --sim     # sem perguntar
    python -m scripts.pacote importar backup.zip --so-pdfs # mantém o banco atual
    python -m scripts.pacote decifrar backup.gmbackup      # gera o .zip comum

Senha: perguntada no terminal ou lida de `GASTOMETRO_PACOTE_SENHA`.
Espaço: `--espaco <slug>` (padrão: principal). Ver `python -m scripts.pacote espacos`.

Importar substitui o banco do espaço pelo do pacote (com backup automático
em `backups/`) e copia os PDFs que faltam. Detalhes em `db/pacote.py`.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from contextlib import nullcontext
from pathlib import Path

from db.contexto import usar_espaco
from db.pacote import (
    EXTENSAO_CIFRADO,
    TABELAS_CONTADAS,
    InfoPacote,
    PacoteInvalido,
    contagens_atuais,
    decifrar,
    eh_cifrado,
    exportar_pacote_bytes,
    importar_pacote,
    ler_pacote,
    nome_sugerido,
)

ENV_SENHA = "GASTOMETRO_PACOTE_SENHA"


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


def _senha(confirmar: bool) -> str:
    if os.getenv(ENV_SENHA):
        return os.environ[ENV_SENHA]
    senha = getpass.getpass("Senha do pacote: ")
    if confirmar and getpass.getpass("Repita a senha: ") != senha:
        raise PacoteInvalido("As senhas não conferem.")
    return senha


def _senha_se_cifrado(arquivo: Path) -> str | None:
    with arquivo.open("rb") as fh:
        return _senha(confirmar=False) if eh_cifrado(fh.read(16)) else None


def _espaco(slug: str | None):
    if not slug:
        return nullcontext()
    from db.espacos import listar_espacos

    for e in listar_espacos():
        if e.slug == slug:
            return usar_espaco(e)
    raise PacoteInvalido(f"Espaço '{slug}' não existe. Veja: python -m scripts.pacote espacos")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--espaco", default=None, help="Slug do espaço (padrão: principal).")
    sub = parser.add_subparsers(dest="comando", required=True)
    exp = sub.add_parser("exportar", help="Gera o pacote com banco, PDFs e extras.")
    exp.add_argument("destino", nargs="?", type=Path, default=None)
    exp.add_argument("--sem-senha", action="store_true", help="Gera .zip sem cifrar.")
    ver = sub.add_parser("ver", help="Valida e mostra o conteúdo de um pacote.")
    ver.add_argument("arquivo", type=Path)
    imp = sub.add_parser("importar", help="Restaura um pacote.")
    imp.add_argument("arquivo", type=Path)
    imp.add_argument("--so-pdfs", action="store_true", help="Não mexe no banco atual.")
    imp.add_argument("--sim", action="store_true", help="Não pede confirmação.")
    dec = sub.add_parser("decifrar", help="Converte um .gmbackup em .zip comum.")
    dec.add_argument("arquivo", type=Path)
    dec.add_argument("destino", nargs="?", type=Path, default=None)
    sub.add_parser("espacos", help="Lista os espaços (slug e nome).")
    args = parser.parse_args(argv)

    try:
        if args.comando == "espacos":
            from db.espacos import listar_espacos

            for e in listar_espacos():
                print(f"{e.slug:24s} {e.nome}{'  (principal)' if e.legado else ''}")
            return 0

        if args.comando == "decifrar":
            dados = args.arquivo.read_bytes()
            destino = args.destino or args.arquivo.with_suffix(".zip")
            destino.write_bytes(decifrar(dados, _senha(confirmar=False)))
            print(f"Zip gravado em: {destino.resolve()}  (sem senha: guarde com cuidado)")
            return 0

        with _espaco(args.espaco):
            if args.comando == "exportar":
                senha = None if args.sem_senha else _senha(confirmar=True)
                destino = args.destino or Path(nome_sugerido(cifrado=bool(senha)))
                if destino.is_dir():
                    destino = destino / nome_sugerido(cifrado=bool(senha))
                if senha and destino.suffix != EXTENSAO_CIFRADO:
                    destino = destino.with_suffix(EXTENSAO_CIFRADO)
                dados, info = exportar_pacote_bytes(senha)
                destino.write_bytes(dados)
                print(f"Pacote gravado em: {destino.resolve()}")
                _imprimir(info)
                return 0

            senha = _senha_se_cifrado(args.arquivo)
            info = ler_pacote(args.arquivo, senha)
            _imprimir(info, contagens_atuais())
            if args.comando == "ver":
                return 0

            if not args.so_pdfs and not args.sim:
                resposta = input(
                    "\nO banco atual será SUBSTITUÍDO pelo do pacote (um backup é feito "
                    "antes). Continuar? [s/N] "
                )
                if resposta.strip().lower() not in {"s", "sim"}:
                    print("Cancelado.")
                    return 1
            r = importar_pacote(args.arquivo, banco=not args.so_pdfs, senha=senha)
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
