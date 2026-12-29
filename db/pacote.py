"""Pacote de backup: exporta e importa tudo do gastometro num único `.zip`.

Conteúdo do pacote:

- `manifest.json` — formato, data, versão do schema (Alembic), contagens das
  tabelas e lista dos PDFs. Lido antes de importar para mostrar o que vem.
- `gastometro.db` — cópia consistente do banco SQLite (API de backup do
  SQLite, segura com o app rodando).
- `entrada/…` — os PDFs de fatura arquivados ao importar.
- `extras/planilha_url.txt`, `extras/categorias_usuario.json` — configurações
  soltas, quando existem.

Importar:

1. valida o zip (só caminhos conhecidos, sem `..`, tamanho limitado) e o
   banco (cabeçalho SQLite e versão do schema que este app conhece);
2. faz backup do banco atual em `dados/backups/` (`pre_importacao_pacote`);
3. grava o banco do pacote **por cima** do atual com a API de backup do
   SQLite — o arquivo não é trocado, então conexões abertas continuam
   válidas (funciona também no Windows);
4. aplica as migrations pendentes (pacote de versão anterior do app);
5. copia os PDFs: o mesmo arquivo não é duplicado; nome igual com conteúdo
   diferente ganha sufixo. Nenhum PDF existente é apagado.

Com senha, o `.zip` inteiro é cifrado (AES-256-GCM, chave derivada da
senha por scrypt) e salvo como `.gmbackup`. Só o próprio app abre: pela
página Backup ou `python -m scripts.pacote decifrar`. Sem a senha, os dados
não podem ser recuperados.

Só SQLite. Para Postgres, use `pg_dump`/`pg_restore`.

CLI: `python -m scripts.pacote --help`.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import IO, Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from db.backup import _caminho_sqlite, fazer_backup
from db.contexto import pasta_dados, principal_ou_atual
from db.contexto import pasta_entrada as _pasta_entrada_espaco
from db.engine import RAIZ, garantir_schema, get_engine, resetar_engine_cache

FORMATO = "gastometro-backup"
VERSAO_FORMATO = 1
NOME_MANIFESTO = "manifest.json"
NOME_BANCO = "gastometro.db"
PREFIXO_PDFS = "entrada/"
PREFIXO_EXTRAS = "extras/"
EXTENSOES_ENTRADA = {".pdf"}
# Um pacote real tem poucos MB; o limite só barra zip malicioso/corrompido.
LIMITE_DESCOMPACTADO = 2 * 1024**3

TABELAS_CONTADAS = {
    "lancamento": "lançamentos",
    "fatura": "faturas",
    "divida": "dívidas",
    "categoria": "categorias",
    "override_categoria": "regras de categoria",
    "orcamento_meta": "metas de orçamento",
    "pessoa": "pessoas",
    "conta": "contas",
}

_SQLITE_MAGIC = b"SQLite format 3\x00"

# Pacote cifrado: MAGIC + sal (16) + nonce (12) + AES-GCM(zip).
MAGIC_CIFRADO = b"GMBKENC1"
EXTENSAO_CIFRADO = ".gmbackup"
_TAM_SAL = 16
_TAM_NONCE = 12
_SCRYPT_N = 2**15
_SENHA_MINIMA = 8


def pasta_entrada() -> Path:
    """PDFs arquivados do espaço ativo (mesma pasta de `_importar_pdfs`)."""
    return _pasta_entrada_espaco()


def _extras() -> dict[str, Path]:
    """Arquivos soltos que entram no pacote: nome no zip → caminho local."""
    if principal_ou_atual() is not None:
        return {"planilha_url.txt": pasta_dados() / "planilha_url.txt"}
    return {
        "planilha_url.txt": RAIZ / "dados" / "planilha_url.txt",
        "categorias_usuario.json": RAIZ / "categorias_usuario.json",
    }


class PacoteInvalido(ValueError):
    """O arquivo não é um pacote do gastometro ou não pode ser importado."""


class SenhaNecessaria(PacoteInvalido):
    """O pacote é protegido por senha e nenhuma foi informada."""


class SenhaIncorreta(PacoteInvalido):
    """A senha não abre o pacote (ou o arquivo foi alterado)."""


# --------------------------------------------------------------------------
# Senha
# --------------------------------------------------------------------------


def _chave(senha: str, sal: bytes) -> bytes:
    return Scrypt(salt=sal, length=32, n=_SCRYPT_N, r=8, p=1).derive(senha.encode("utf-8"))


def validar_senha(senha: str) -> None:
    if len(senha) < _SENHA_MINIMA:
        raise PacoteInvalido(f"A senha precisa ter pelo menos {_SENHA_MINIMA} caracteres.")


def cifrar(dados: bytes, senha: str) -> bytes:
    validar_senha(senha)
    sal, nonce = os.urandom(_TAM_SAL), os.urandom(_TAM_NONCE)
    cabecalho = MAGIC_CIFRADO + sal + nonce
    return cabecalho + AESGCM(_chave(senha, sal)).encrypt(nonce, dados, cabecalho)


def eh_cifrado(dados: bytes) -> bool:
    return dados[: len(MAGIC_CIFRADO)] == MAGIC_CIFRADO


def decifrar(dados: bytes, senha: str | None) -> bytes:
    if not eh_cifrado(dados):
        return dados
    if not senha:
        raise SenhaNecessaria("Este pacote é protegido por senha. Informe a senha.")
    ini = len(MAGIC_CIFRADO)
    sal = dados[ini : ini + _TAM_SAL]
    nonce = dados[ini + _TAM_SAL : ini + _TAM_SAL + _TAM_NONCE]
    cabecalho = dados[: ini + _TAM_SAL + _TAM_NONCE]
    try:
        return AESGCM(_chave(senha, sal)).decrypt(nonce, dados[len(cabecalho) :], cabecalho)
    except InvalidTag as exc:
        raise SenhaIncorreta("Senha incorreta (ou arquivo corrompido).") from exc


def _ler_bytes(arquivo: Path | IO[bytes]) -> bytes:
    if isinstance(arquivo, (str, Path)):
        return Path(arquivo).read_bytes()
    return arquivo.read()


@dataclass
class InfoPacote:
    criado_em: str
    versao_schema: str | None
    contagens: dict[str, int]
    pdfs: list[str]
    extras: list[str]
    tamanho_pdfs: int = 0
    avisos: list[str] = field(default_factory=list)


@dataclass
class ResultadoImportacao:
    banco_restaurado: bool
    backup_anterior: Path | None
    pdfs_copiados: list[str]
    pdfs_iguais: int
    pdfs_renomeados: list[str]
    extras_restaurados: list[str]


# --------------------------------------------------------------------------
# Banco
# --------------------------------------------------------------------------


def _banco_atual() -> Path:
    caminho = _caminho_sqlite()
    if caminho is None:
        raise PacoteInvalido(
            "O banco configurado não é SQLite. Exportar/importar pacote só funciona "
            "com SQLite; para Postgres use pg_dump/pg_restore."
        )
    return caminho


def _conectar_leitura(caminho: Path) -> sqlite3.Connection:
    # `as_uri()` dá `file:///C:/...` no Windows e escapa espaços.
    return sqlite3.connect(Path(caminho).resolve().as_uri() + "?mode=ro", uri=True)


def _versao_schema(caminho: Path) -> str | None:
    try:
        conn = _conectar_leitura(caminho)
    except sqlite3.Error:
        return None
    try:
        linha = conn.execute("SELECT version_num FROM alembic_version LIMIT 1").fetchone()
        return str(linha[0]) if linha else None
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _contagens(caminho: Path) -> dict[str, int]:
    conn = _conectar_leitura(caminho)
    try:
        existentes = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        return {
            tabela: int(conn.execute(f'SELECT COUNT(*) FROM "{tabela}"').fetchone()[0])
            for tabela in TABELAS_CONTADAS
            if tabela in existentes
        }
    finally:
        conn.close()


def _revisoes_conhecidas() -> set[str]:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(RAIZ / "alembic.ini"))
    cfg.set_main_option("script_location", str(RAIZ / "alembic"))
    return {rev.revision for rev in ScriptDirectory.from_config(cfg).walk_revisions()}


def _copiar_sqlite(origem: Path, destino: Path) -> None:
    """Cópia página a página pela API de backup do SQLite (consistente)."""
    src = _conectar_leitura(origem)
    try:
        dst = sqlite3.connect(destino)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def contagens_atuais() -> dict[str, int]:
    """Contagens do banco em uso (para comparar com um pacote)."""
    caminho = _banco_atual()
    return _contagens(caminho) if caminho.exists() else {}


# --------------------------------------------------------------------------
# Exportar
# --------------------------------------------------------------------------


def _pdfs_locais() -> list[Path]:
    base = pasta_entrada()
    if not base.is_dir():
        return []
    return sorted(
        p for p in base.rglob("*") if p.is_file() and p.suffix.lower() in EXTENSOES_ENTRADA
    )


def nome_sugerido(agora: datetime | None = None, *, cifrado: bool = False) -> str:
    extensao = EXTENSAO_CIFRADO if cifrado else ".zip"
    return f"gastometro_backup_{(agora or datetime.now()):%Y-%m-%d_%H%M}{extensao}"


def exportar_pacote(destino: Path | IO[bytes]) -> InfoPacote:
    """Grava o pacote em `destino` (arquivo ou buffer) e devolve o resumo."""
    banco = _banco_atual()
    if not banco.exists():
        raise PacoteInvalido(f"Banco não encontrado em {banco}.")
    pdfs = _pdfs_locais()
    extras = {nome: p for nome, p in _extras().items() if p.is_file()}

    with tempfile.TemporaryDirectory() as tmp:
        copia = Path(tmp) / NOME_BANCO
        _copiar_sqlite(banco, copia)
        info = InfoPacote(
            criado_em=datetime.now().isoformat(timespec="seconds"),
            versao_schema=_versao_schema(copia),
            contagens=_contagens(copia),
            pdfs=[p.relative_to(pasta_entrada()).as_posix() for p in pdfs],
            extras=sorted(extras),
            tamanho_pdfs=sum(p.stat().st_size for p in pdfs),
        )
        manifesto = {
            "formato": FORMATO,
            "versao_formato": VERSAO_FORMATO,
            "criado_em": info.criado_em,
            "versao_schema": info.versao_schema,
            "contagens": info.contagens,
            "pdfs": info.pdfs,
            "extras": info.extras,
        }
        with zipfile.ZipFile(destino, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(NOME_MANIFESTO, json.dumps(manifesto, ensure_ascii=False, indent=2))
            zf.write(copia, NOME_BANCO)
            for p, rel in zip(pdfs, info.pdfs, strict=True):
                # PDF já é comprimido: guardar sem recomprimir é mais rápido.
                zf.write(p, PREFIXO_PDFS + rel, compress_type=zipfile.ZIP_STORED)
            for nome, p in extras.items():
                zf.write(p, PREFIXO_EXTRAS + nome)
    return info


def exportar_pacote_bytes(senha: str | None = None) -> tuple[bytes, InfoPacote]:
    """Pacote em memória; com `senha`, cifrado (formato `.gmbackup`)."""
    if senha:
        validar_senha(senha)
    buffer = io.BytesIO()
    info = exportar_pacote(buffer)
    dados = buffer.getvalue()
    return (cifrar(dados, senha) if senha else dados), info


# --------------------------------------------------------------------------
# Ler / validar
# --------------------------------------------------------------------------


def _nome_seguro(nome: str) -> PurePosixPath:
    caminho = PurePosixPath(nome)
    if caminho.is_absolute() or ".." in caminho.parts or "\\" in nome or ":" in nome:
        raise PacoteInvalido(f"Caminho não permitido no pacote: {nome}")
    return caminho


@contextmanager
def _abrir(arquivo: Path | IO[bytes], senha: str | None = None) -> Iterator[zipfile.ZipFile]:
    dados = decifrar(_ler_bytes(arquivo), senha)
    try:
        zf = zipfile.ZipFile(io.BytesIO(dados))
    except (zipfile.BadZipFile, OSError) as exc:
        raise PacoteInvalido("O arquivo não é um .zip válido.") from exc
    with zf:
        yield zf


def _validar_estrutura(zf: zipfile.ZipFile) -> dict[str, Any]:
    nomes = zf.namelist()
    if NOME_MANIFESTO not in nomes or NOME_BANCO not in nomes:
        raise PacoteInvalido(
            "Este .zip não é um pacote do gastometro (faltam manifest.json e gastometro.db)."
        )
    total = 0
    for item in zf.infolist():
        if item.is_dir():
            continue
        nome = _nome_seguro(item.filename).as_posix()
        permitido = (
            nome in {NOME_MANIFESTO, NOME_BANCO}
            or (
                nome.startswith(PREFIXO_PDFS)
                and PurePosixPath(nome).suffix.lower() in EXTENSOES_ENTRADA
            )
            or (nome.startswith(PREFIXO_EXTRAS) and nome[len(PREFIXO_EXTRAS) :] in _extras())
        )
        if not permitido:
            raise PacoteInvalido(f"Arquivo inesperado no pacote: {nome}")
        total += item.file_size
    if total > LIMITE_DESCOMPACTADO:
        raise PacoteInvalido("Pacote grande demais depois de descompactado.")
    try:
        manifesto = json.loads(zf.read(NOME_MANIFESTO))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise PacoteInvalido("manifest.json ilegível.") from exc
    if manifesto.get("formato") != FORMATO:
        raise PacoteInvalido("manifest.json não é de um pacote do gastometro.")
    if int(manifesto.get("versao_formato", 0)) > VERSAO_FORMATO:
        raise PacoteInvalido(
            "Pacote criado por uma versão mais nova do app. Atualize o app antes de importar."
        )
    return manifesto


def _extrair_banco(zf: zipfile.ZipFile, pasta: Path) -> Path:
    destino = pasta / NOME_BANCO
    with zf.open(NOME_BANCO) as src, destino.open("wb") as dst:
        shutil.copyfileobj(src, dst)
    with destino.open("rb") as fh:
        if fh.read(16) != _SQLITE_MAGIC:
            raise PacoteInvalido("gastometro.db do pacote não é um banco SQLite.")
    return destino


def _info(zf: zipfile.ZipFile, manifesto: dict[str, Any], banco: Path) -> InfoPacote:
    versao = _versao_schema(banco)
    pdfs = [
        i.filename[len(PREFIXO_PDFS) :]
        for i in zf.infolist()
        if i.filename.startswith(PREFIXO_PDFS) and not i.is_dir()
    ]
    info = InfoPacote(
        criado_em=str(manifesto.get("criado_em") or ""),
        versao_schema=versao,
        contagens=_contagens(banco),
        pdfs=pdfs,
        extras=[
            i.filename[len(PREFIXO_EXTRAS) :]
            for i in zf.infolist()
            if i.filename.startswith(PREFIXO_EXTRAS) and not i.is_dir()
        ],
        tamanho_pdfs=sum(
            i.file_size for i in zf.infolist() if i.filename.startswith(PREFIXO_PDFS)
        ),
    )
    if versao is None:
        raise PacoteInvalido("O banco do pacote não tem versão de schema (alembic_version).")
    if versao not in _revisoes_conhecidas():
        raise PacoteInvalido(
            f"O banco do pacote está numa versão de schema que este app não conhece "
            f"({versao}). Atualize o app antes de importar."
        )
    return info


def ler_pacote(arquivo: Path | IO[bytes], senha: str | None = None) -> InfoPacote:
    """Valida o pacote e devolve o resumo, sem alterar nada."""
    with _abrir(arquivo, senha) as zf, tempfile.TemporaryDirectory() as tmp:
        manifesto = _validar_estrutura(zf)
        banco = _extrair_banco(zf, Path(tmp))
        return _info(zf, manifesto, banco)


# --------------------------------------------------------------------------
# Importar
# --------------------------------------------------------------------------


def _hash_arquivo(caminho: Path) -> str:
    h = hashlib.sha256()
    with caminho.open("rb") as fh:
        for bloco in iter(lambda: fh.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def _hash_membro(zf: zipfile.ZipFile, nome: str) -> str:
    h = hashlib.sha256()
    with zf.open(nome) as fh:
        for bloco in iter(lambda: fh.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def _destino_livre(destino: Path) -> Path:
    n = 2
    candidato = destino
    while candidato.exists():
        candidato = destino.with_name(f"{destino.stem}__importado{n}{destino.suffix}")
        n += 1
    return candidato


def _restaurar_banco(zf: zipfile.ZipFile, tmp: Path) -> Path | None:
    origem = _extrair_banco(zf, tmp)
    atual = _banco_atual()
    backup = fazer_backup(motivo="pre_importacao_pacote") if atual.exists() else None
    atual.parent.mkdir(parents=True, exist_ok=True)
    # Solta as conexões do pool antes de reescrever o arquivo.
    get_engine().dispose()
    _copiar_sqlite(origem, atual)
    resetar_engine_cache()
    garantir_schema()
    return backup


def _restaurar_pdfs(zf: zipfile.ZipFile) -> tuple[list[str], int, list[str]]:
    base = pasta_entrada()
    copiados: list[str] = []
    renomeados: list[str] = []
    iguais = 0
    for item in zf.infolist():
        if item.is_dir() or not item.filename.startswith(PREFIXO_PDFS):
            continue
        rel = _nome_seguro(item.filename[len(PREFIXO_PDFS) :])
        destino = base.joinpath(*rel.parts)
        if not destino.resolve().is_relative_to(base.resolve()):
            raise PacoteInvalido(f"Caminho não permitido no pacote: {item.filename}")
        if destino.exists():
            if _hash_arquivo(destino) == _hash_membro(zf, item.filename):
                iguais += 1
                continue
            destino = _destino_livre(destino)
            renomeados.append(destino.relative_to(base).as_posix())
        destino.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(item) as src, destino.open("wb") as dst:
            shutil.copyfileobj(src, dst)
        copiados.append(destino.relative_to(base).as_posix())
    return copiados, iguais, renomeados


def _restaurar_extras(zf: zipfile.ZipFile) -> list[str]:
    restaurados = []
    for nome, local in _extras().items():
        membro = PREFIXO_EXTRAS + nome
        if membro not in zf.namelist():
            continue
        if local.exists():
            shutil.copy2(local, local.with_name(local.name + ".antes_da_importacao"))
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(zf.read(membro))
        restaurados.append(nome)
    return restaurados


def importar_pacote(
    arquivo: Path | IO[bytes],
    *,
    banco: bool = True,
    pdfs: bool = True,
    extras: bool = True,
    senha: str | None = None,
) -> ResultadoImportacao:
    """Restaura o pacote. `banco=True` **substitui** o banco atual (com backup)."""
    with _abrir(arquivo, senha) as zf, tempfile.TemporaryDirectory() as tmp:
        manifesto = _validar_estrutura(zf)
        _info(zf, manifesto, _extrair_banco(zf, Path(tmp)))  # valida antes de mexer
        backup = _restaurar_banco(zf, Path(tmp)) if banco else None
        copiados, iguais, renomeados = _restaurar_pdfs(zf) if pdfs else ([], 0, [])
        restaurados = _restaurar_extras(zf) if extras else []
    return ResultadoImportacao(
        banco_restaurado=banco,
        backup_anterior=backup,
        pdfs_copiados=copiados,
        pdfs_iguais=iguais,
        pdfs_renomeados=renomeados,
        extras_restaurados=restaurados,
    )
