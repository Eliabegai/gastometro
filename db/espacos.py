"""Espaços, membros e convites — quem pode entrar e em qual banco.

Fica num SQLite próprio (`<dados>/controle.db`), separado dos bancos de
dados financeiros. Regras:

- cada e-mail pertence a **um** espaço (`membro`), com papel `dono` ou
  `membro`; quem é do mesmo espaço vê os mesmos dados (ex.: um casal);
- só entra quem é membro ou tem **convite** pendente; o convite aponta para
  um espaço existente ou cria um novo ao ser aceito;
- administradores (convidam e criam espaços): `GASTOMETRO_ADMIN_EMAILS`;
  sem essa variável, os donos do espaço principal;
- compatibilidade: os e-mails de `GASTOMETRO_ALLOWED_EMAILS` viram donos do
  espaço principal (onde estão os dados de antes da separação).
"""

from __future__ import annotations

import os
import re
import sqlite3
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from db.contexto import Espaco, dir_dados_base, usar_espaco

PAPEL_DONO = "dono"
PAPEL_MEMBRO = "membro"
PAPEIS = (PAPEL_DONO, PAPEL_MEMBRO)
SLUG_PRINCIPAL = "principal"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS espaco (
    id INTEGER PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    nome TEXT NOT NULL,
    legado INTEGER NOT NULL DEFAULT 0,
    criado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS membro (
    email TEXT PRIMARY KEY,
    espaco_id INTEGER NOT NULL REFERENCES espaco(id),
    papel TEXT NOT NULL,
    criado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS convite (
    email TEXT PRIMARY KEY,
    espaco_id INTEGER REFERENCES espaco(id),
    nome_espaco TEXT,
    papel TEXT NOT NULL,
    convidado_por TEXT NOT NULL,
    criado_em TEXT NOT NULL
);
"""


class EspacoError(ValueError):
    """Operação de espaço/convite inválida (mensagem para o usuário)."""


@dataclass(frozen=True)
class Membro:
    email: str
    espaco: Espaco
    papel: str


@dataclass(frozen=True)
class Convite:
    email: str
    espaco: Espaco | None
    nome_espaco: str | None
    papel: str
    convidado_por: str
    criado_em: str

    @property
    def destino(self) -> str:
        return self.espaco.nome if self.espaco else f"{self.nome_espaco} (novo)"


def caminho_controle() -> Path:
    return dir_dados_base() / "controle.db"


def _agora() -> str:
    return datetime.now().isoformat(timespec="seconds")


def normalizar_email(email: str | None) -> str:
    return (email or "").strip().lower()


def _emails_env(nome: str) -> list[str]:
    return [normalizar_email(e) for e in os.getenv(nome, "").split(",") if e.strip()]


@contextmanager
def _conectar() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(caminho_controle())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        conn.executescript(_SCHEMA)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _espaco_da_linha(row: sqlite3.Row) -> Espaco:
    return Espaco(id=row["id"], slug=row["slug"], nome=row["nome"], legado=bool(row["legado"]))


def _garantir_principal(conn: sqlite3.Connection) -> Espaco:
    row = conn.execute("SELECT * FROM espaco WHERE legado = 1").fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO espaco (slug, nome, legado, criado_em) VALUES (?, ?, 1, ?)",
            (SLUG_PRINCIPAL, "Principal", _agora()),
        )
        row = conn.execute("SELECT * FROM espaco WHERE legado = 1").fetchone()
    principal = _espaco_da_linha(row)
    for email in _emails_env("GASTOMETRO_ALLOWED_EMAILS"):
        conn.execute(
            "INSERT OR IGNORE INTO membro (email, espaco_id, papel, criado_em) "
            "VALUES (?, ?, ?, ?)",
            (email, principal.id, PAPEL_DONO, _agora()),
        )
    return principal


def espaco_principal() -> Espaco:
    with _conectar() as conn:
        return _garantir_principal(conn)


def listar_espacos() -> list[Espaco]:
    with _conectar() as conn:
        _garantir_principal(conn)
        rows = conn.execute("SELECT * FROM espaco ORDER BY legado DESC, nome").fetchall()
    return [_espaco_da_linha(r) for r in rows]


def membro_do_email(email: str | None) -> Membro | None:
    email = normalizar_email(email)
    if not email:
        return None
    with _conectar() as conn:
        _garantir_principal(conn)
        row = conn.execute(
            "SELECT m.email, m.papel, e.* FROM membro m JOIN espaco e ON e.id = m.espaco_id "
            "WHERE m.email = ?",
            (email,),
        ).fetchone()
    if row is None:
        return None
    return Membro(email=row["email"], espaco=_espaco_da_linha(row), papel=row["papel"])


def listar_membros() -> list[Membro]:
    with _conectar() as conn:
        _garantir_principal(conn)
        rows = conn.execute(
            "SELECT m.email, m.papel, e.* FROM membro m JOIN espaco e ON e.id = m.espaco_id "
            "ORDER BY e.legado DESC, e.nome, m.email"
        ).fetchall()
    return [Membro(r["email"], _espaco_da_linha(r), r["papel"]) for r in rows]


def eh_admin(email: str | None) -> bool:
    email = normalizar_email(email)
    if not email:
        return False
    admins = _emails_env("GASTOMETRO_ADMIN_EMAILS")
    if admins:
        return email in admins
    m = membro_do_email(email)
    return m is not None and m.espaco.legado and m.papel == PAPEL_DONO


def _convite_da_linha(conn: sqlite3.Connection, row: sqlite3.Row) -> Convite:
    espaco = None
    if row["espaco_id"] is not None:
        e = conn.execute("SELECT * FROM espaco WHERE id = ?", (row["espaco_id"],)).fetchone()
        espaco = _espaco_da_linha(e) if e else None
    return Convite(
        email=row["email"],
        espaco=espaco,
        nome_espaco=row["nome_espaco"],
        papel=row["papel"],
        convidado_por=row["convidado_por"],
        criado_em=row["criado_em"],
    )


def convite_do_email(email: str | None) -> Convite | None:
    email = normalizar_email(email)
    if not email:
        return None
    with _conectar() as conn:
        row = conn.execute("SELECT * FROM convite WHERE email = ?", (email,)).fetchone()
        return _convite_da_linha(conn, row) if row else None


def listar_convites() -> list[Convite]:
    with _conectar() as conn:
        rows = conn.execute("SELECT * FROM convite ORDER BY criado_em").fetchall()
        return [_convite_da_linha(conn, r) for r in rows]


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def convidar(
    email: str,
    *,
    convidado_por: str,
    espaco_id: int | None = None,
    nome_novo_espaco: str | None = None,
    papel: str = PAPEL_MEMBRO,
) -> Convite:
    """Convida `email` para um espaço existente ou para um espaço novo."""
    email = normalizar_email(email)
    if not _EMAIL_RE.match(email):
        raise EspacoError("E-mail inválido.")
    if papel not in PAPEIS:
        raise EspacoError("Papel inválido.")
    nome_novo = (nome_novo_espaco or "").strip() or None
    if (espaco_id is None) == (nome_novo is None):
        raise EspacoError("Escolha um espaço existente ou informe o nome do espaço novo.")
    if membro_do_email(email) is not None:
        raise EspacoError(f"{email} já tem acesso a um espaço.")
    with _conectar() as conn:
        if espaco_id is not None and not conn.execute(
            "SELECT 1 FROM espaco WHERE id = ?", (espaco_id,)
        ).fetchone():
            raise EspacoError("Espaço não encontrado.")
        conn.execute(
            "INSERT OR REPLACE INTO convite "
            "(email, espaco_id, nome_espaco, papel, convidado_por, criado_em) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                email,
                espaco_id,
                nome_novo,
                PAPEL_DONO if nome_novo else papel,
                normalizar_email(convidado_por),
                _agora(),
            ),
        )
        row = conn.execute("SELECT * FROM convite WHERE email = ?", (email,)).fetchone()
        return _convite_da_linha(conn, row)


def cancelar_convite(email: str) -> None:
    with _conectar() as conn:
        conn.execute("DELETE FROM convite WHERE email = ?", (normalizar_email(email),))


def _slug(nome: str, existentes: set[str]) -> str:
    base = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:40] or "espaco"
    slug, n = base, 2
    while slug in existentes or slug == SLUG_PRINCIPAL:
        slug, n = f"{base}-{n}", n + 1
    return slug


def preparar_banco(espaco: Espaco) -> None:
    """Cria/migra o banco do espaço e semeia o básico (categorias)."""
    from db.seed import seed_inicial

    with usar_espaco(espaco):
        seed_inicial()


def aceitar_convite(email: str) -> Membro:
    """Transforma o convite em acesso; cria o espaço se for um novo."""
    email = normalizar_email(email)
    with _conectar() as conn:
        _garantir_principal(conn)
        row = conn.execute("SELECT * FROM convite WHERE email = ?", (email,)).fetchone()
        if row is None:
            raise EspacoError("Convite não encontrado.")
        if row["espaco_id"] is not None:
            e = conn.execute("SELECT * FROM espaco WHERE id = ?", (row["espaco_id"],)).fetchone()
            if e is None:
                raise EspacoError("O espaço deste convite não existe mais.")
            espaco = _espaco_da_linha(e)
        else:
            existentes = {r[0] for r in conn.execute("SELECT slug FROM espaco")}
            slug = _slug(row["nome_espaco"] or email.split("@")[0], existentes)
            cur = conn.execute(
                "INSERT INTO espaco (slug, nome, legado, criado_em) VALUES (?, ?, 0, ?)",
                (slug, row["nome_espaco"], _agora()),
            )
            espaco = Espaco(id=int(cur.lastrowid or 0), slug=slug, nome=row["nome_espaco"])
        conn.execute(
            "INSERT INTO membro (email, espaco_id, papel, criado_em) VALUES (?, ?, ?, ?)",
            (email, espaco.id, row["papel"], _agora()),
        )
        conn.execute("DELETE FROM convite WHERE email = ?", (email,))
    preparar_banco(espaco)
    return Membro(email=email, espaco=espaco, papel=row["papel"])


def remover_membro(email: str) -> None:
    """Tira o acesso de `email`. Os dados do espaço continuam intactos."""
    email = normalizar_email(email)
    m = membro_do_email(email)
    if m is None:
        return
    if m.espaco.legado and m.papel == PAPEL_DONO:
        donos = [
            x for x in listar_membros() if x.espaco.legado and x.papel == PAPEL_DONO
        ]
        if len(donos) <= 1:
            raise EspacoError("O espaço principal precisa de pelo menos um dono.")
    if email in _emails_env("GASTOMETRO_ALLOWED_EMAILS"):
        raise EspacoError(
            f"{email} está em GASTOMETRO_ALLOWED_EMAILS e voltaria no próximo acesso. "
            "Tire o e-mail do .env primeiro."
        )
    with _conectar() as conn:
        conn.execute("DELETE FROM membro WHERE email = ?", (email,))


def migrar_todos() -> list[Espaco]:
    """Aplica migrations e seed em todos os espaços (subida do container)."""
    espacos = listar_espacos()
    for e in espacos:
        preparar_banco(e)
    return espacos
