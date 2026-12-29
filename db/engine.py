"""Engine + sessões SQLModel/SQLAlchemy do gastometro.

Configuração via variáveis de ambiente (todas opcionais):

- `GASTOMETRO_DB_URL`: URL completa do SQLAlchemy. Quando definida,
  vence tudo. Exemplos:
    `sqlite:///dados/gastometro.db` (padrão local)
    `postgresql+psycopg://user:senha@host:5432/gastometro` (Fase 5)
- `GASTOMETRO_DADOS_DIR`: pasta onde o `.db` mora quando `_DB_URL` não
  estiver definida. Útil pra apontar pra uma pasta sincronizada com
  iCloud / Drive / Dropbox sem mover código.
- `GASTOMETRO_ECHO_SQL`: se `1`/`true`, imprime SQL no stdout
  (útil em debugging local; ruidoso em produção).

Carrega `.env` da raiz do projeto se python-dotenv estiver disponível
e o arquivo existir.

Com separação por espaço (`db/contexto.py`), a URL vem do espaço ativo e
cada espaço tem a própria engine (cache por URL).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, create_engine

from db.contexto import RAIZ, dir_dados_base, espaco_atual, pasta_dados

load_dotenv(RAIZ / ".env", override=False)


def _dir_dados() -> Path:
    """Pasta de dados do espaço ativo (a raiz dos dados no principal)."""
    return pasta_dados()


def url_padrao() -> str:
    """URL do banco do espaço ativo; no principal, a configuração de sempre."""
    espaco = espaco_atual()
    if espaco is not None:
        return espaco.url
    explicita = os.getenv("GASTOMETRO_DB_URL")
    if explicita:
        return explicita
    db_path = dir_dados_base() / "gastometro.db"
    return f"sqlite:///{db_path}"


def _echo() -> bool:
    return os.getenv("GASTOMETRO_ECHO_SQL", "").strip().lower() in {"1", "true", "yes"}


def get_engine() -> Engine:
    """Engine do espaço ativo (uma por banco, reaproveitada)."""
    return _engine_para(url_padrao())


@cache
def _engine_para(url: str) -> Engine:
    """Cria a engine de `url`.

    Habilita PRAGMA foreign_keys em SQLite (não é o default).
    Pra Postgres/outros, é no-op.
    """
    if url.startswith("sqlite:///"):
        Path(url.removeprefix("sqlite:///")).expanduser().parent.mkdir(
            parents=True, exist_ok=True
        )
    connect_args: dict = {}
    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    eng = create_engine(url, echo=_echo(), connect_args=connect_args)

    if url.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _pragma_foreign_keys(dbapi_conn, _):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    _ENGINES.append(eng)
    return eng


@contextmanager
def get_session() -> Iterator[Session]:
    """Context manager idiomático: commit no sucesso, rollback no erro."""
    with Session(get_engine()) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


def resetar_engine_cache() -> None:
    """Fecha e descarta as engines; a próxima chamada recria. Útil em testes."""
    for eng in _ENGINES:
        eng.dispose()
    _ENGINES.clear()
    _engine_para.cache_clear()


# Engines já criadas (para `resetar_engine_cache` fechar as conexões).
_ENGINES: list[Engine] = []


def garantir_schema() -> None:
    """Aplica `alembic upgrade head` programaticamente (idempotente).

    Útil pro usuário final que não conhece Alembic: rodar `gastometro`
    pela primeira vez cria o banco e aplica todas as migrations sem
    precisar lembrar de comandos extras. Em produção/CI, prefira o
    comando explícito (`alembic upgrade head`).
    """
    from alembic.config import Config

    from alembic import command

    url = url_padrao()
    if url.startswith("sqlite:///"):
        Path(url.removeprefix("sqlite:///")).expanduser().parent.mkdir(
            parents=True, exist_ok=True
        )
    cfg = Config(str(RAIZ / "alembic.ini"))
    cfg.set_main_option("script_location", str(RAIZ / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
