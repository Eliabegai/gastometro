"""Testes do pacote de backup (exportar/importar banco + PDFs)."""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

import db.pacote as pc


@pytest.fixture
def pastas(tmp_path, monkeypatch, banco_temporario):
    """PDFs e extras em pastas temporárias, nunca nas do projeto."""
    entrada = tmp_path / "entrada"
    entrada.mkdir()
    extras = {
        "planilha_url.txt": tmp_path / "dados_extra" / "planilha_url.txt",
        "categorias_usuario.json": tmp_path / "categorias_usuario.json",
    }
    monkeypatch.setattr(pc, "pasta_entrada", lambda: entrada)
    monkeypatch.setattr(pc, "_extras", lambda: extras)
    return entrada, extras


def _divida(nome: str) -> None:
    from db.repository import salvar_divida

    salvar_divida(nome=nome, saldo=1000, parcela_mensal=100)


def _nomes_dividas() -> list[str]:
    from db.repository import listar_dividas_df

    return sorted(listar_dividas_df(incluir_quitadas=True)["nome"])


def test_exportar_e_importar_restaura_banco_e_pdfs(pastas):
    entrada, extras = pastas
    _divida("Carro")
    (entrada / "Fatura_01.pdf").write_bytes(b"%PDF-1 a")
    (entrada / "sub").mkdir()
    (entrada / "sub" / "Fatura_02.pdf").write_bytes(b"%PDF-1 b")
    extras["categorias_usuario.json"].write_text('{"x": "y"}')

    buffer = io.BytesIO()
    info = pc.exportar_pacote(buffer)
    assert info.contagens["divida"] == 1
    assert sorted(info.pdfs) == ["Fatura_01.pdf", "sub/Fatura_02.pdf"]
    assert info.extras == ["categorias_usuario.json"]

    # "limpa" o app: outra dívida no banco, PDFs apagados
    _divida("Casa")
    for p in entrada.rglob("*.pdf"):
        p.unlink()
    extras["categorias_usuario.json"].write_text("{}")

    lido = pc.ler_pacote(io.BytesIO(buffer.getvalue()))
    assert lido.contagens["divida"] == 1
    r = pc.importar_pacote(io.BytesIO(buffer.getvalue()))

    assert _nomes_dividas() == ["Carro"]
    assert r.backup_anterior is not None and r.backup_anterior.exists()
    assert sorted(r.pdfs_copiados) == ["Fatura_01.pdf", "sub/Fatura_02.pdf"]
    assert (entrada / "sub" / "Fatura_02.pdf").read_bytes() == b"%PDF-1 b"
    assert extras["categorias_usuario.json"].read_text() == '{"x": "y"}'


def test_importar_pdfs_nao_duplica_e_renomeia_conflito(pastas):
    entrada, _ = pastas
    (entrada / "igual.pdf").write_bytes(b"mesmo")
    (entrada / "conflito.pdf").write_bytes(b"original")
    buffer = io.BytesIO()
    pc.exportar_pacote(buffer)
    (entrada / "conflito.pdf").write_bytes(b"editado depois")

    r = pc.importar_pacote(io.BytesIO(buffer.getvalue()), banco=False)
    assert r.pdfs_iguais == 1
    assert r.pdfs_renomeados == ["conflito__importado2.pdf"]
    assert (entrada / "conflito.pdf").read_bytes() == b"editado depois"
    assert (entrada / "conflito__importado2.pdf").read_bytes() == b"original"


def test_importar_so_pdfs_mantem_banco(pastas):
    _divida("Carro")
    buffer = io.BytesIO()
    pc.exportar_pacote(buffer)
    _divida("Casa")
    r = pc.importar_pacote(io.BytesIO(buffer.getvalue()), banco=False)
    assert not r.banco_restaurado and r.backup_anterior is None
    assert _nomes_dividas() == ["Carro", "Casa"]


def _zip_com(arquivos: dict[str, bytes]) -> io.BytesIO:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for nome, dados in arquivos.items():
            zf.writestr(nome, dados)
    buffer.seek(0)
    return buffer


def _pacote_valido() -> dict[str, bytes]:
    buffer = io.BytesIO()
    pc.exportar_pacote(buffer)
    with zipfile.ZipFile(io.BytesIO(buffer.getvalue())) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def test_rejeita_zip_que_nao_e_pacote(pastas):
    with pytest.raises(pc.PacoteInvalido, match="não é um pacote"):
        pc.ler_pacote(_zip_com({"foto.jpg": b"x"}))
    with pytest.raises(pc.PacoteInvalido, match=r"\.zip válido"):
        pc.ler_pacote(io.BytesIO(b"nao e zip"))


@pytest.mark.parametrize(
    "nome", ["entrada/../../fora.pdf", "/etc/passwd", "entrada/x.exe", "app/streamlit_app.py"]
)
def test_rejeita_caminhos_perigosos(pastas, nome):
    arquivos = _pacote_valido()
    arquivos[nome] = b"x"
    with pytest.raises(pc.PacoteInvalido):
        pc.importar_pacote(_zip_com(arquivos))


def test_rejeita_schema_desconhecido(pastas, tmp_path):
    arquivos = _pacote_valido()
    db = tmp_path / "x.db"
    db.write_bytes(arquivos["gastometro.db"])
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE alembic_version SET version_num = 'ffffffffffff'")
    arquivos["gastometro.db"] = db.read_bytes()
    with pytest.raises(pc.PacoteInvalido, match="versão de schema"):
        pc.importar_pacote(_zip_com(arquivos))


def test_rejeita_formato_mais_novo(pastas):
    arquivos = _pacote_valido()
    manifesto = json.loads(arquivos["manifest.json"])
    manifesto["versao_formato"] = 99
    arquivos["manifest.json"] = json.dumps(manifesto).encode()
    with pytest.raises(pc.PacoteInvalido, match="versão mais nova"):
        pc.ler_pacote(_zip_com(arquivos))


def test_cli_exportar_ver_importar(pastas, tmp_path, capsys):
    from scripts.pacote import main

    _divida("Carro")
    destino = tmp_path / "bk.zip"
    assert main(["exportar", str(destino), "--sem-senha"]) == 0
    assert destino.exists()
    assert main(["ver", str(destino)]) == 0
    assert "dívidas" in capsys.readouterr().out
    _divida("Casa")
    assert main(["importar", str(destino), "--sim"]) == 0
    assert _nomes_dividas() == ["Carro"]


def test_pagina_backup_gera_pacote(banco_temporario, pastas):
    from streamlit.testing.v1 import AppTest

    raiz = Path(__file__).resolve().parents[1]
    at = AppTest.from_file(str(raiz / "app/paginas/backup.py"), default_timeout=30)
    at.run()
    assert not at.exception
    at.text_input(key="backup_senha").set_value("senha-forte-1")
    at.text_input(key="backup_senha2").set_value("senha-forte-1")
    at.button(key="backup_gerar").click().run()
    assert not at.exception
    assert any("Pacote pronto" in s.value for s in at.success)
    _dados, _info, nome = at.session_state["backup_pacote_gerado"]
    assert nome.endswith(".gmbackup")
    assert _dados[:8] == pc.MAGIC_CIFRADO


def test_pagina_backup_senhas_diferentes(banco_temporario, pastas):
    from streamlit.testing.v1 import AppTest

    raiz = Path(__file__).resolve().parents[1]
    at = AppTest.from_file(str(raiz / "app/paginas/backup.py"), default_timeout=30)
    at.run()
    at.text_input(key="backup_senha").set_value("senha-forte-1")
    at.text_input(key="backup_senha2").set_value("outra-senha-2")
    at.button(key="backup_gerar").click().run()
    assert any("não conferem" in e.value for e in at.error)
    assert "backup_pacote_gerado" not in at.session_state


def test_pacote_cifrado_ida_e_volta(pastas):
    entrada, _ = pastas
    _divida("Carro")
    (entrada / "f.pdf").write_bytes(b"%PDF")
    dados, info = pc.exportar_pacote_bytes("senha-forte-1")
    assert dados[:8] == pc.MAGIC_CIFRADO
    assert b"gastometro.db" not in dados  # nada legível sem a senha
    with pytest.raises(pc.SenhaNecessaria):
        pc.ler_pacote(io.BytesIO(dados))
    with pytest.raises(pc.SenhaIncorreta):
        pc.ler_pacote(io.BytesIO(dados), "senha-errada")
    adulterado = dados[:-1] + bytes([dados[-1] ^ 1])
    with pytest.raises(pc.SenhaIncorreta):
        pc.ler_pacote(io.BytesIO(adulterado), "senha-forte-1")
    _divida("Casa")
    pc.importar_pacote(io.BytesIO(dados), senha="senha-forte-1")
    assert _nomes_dividas() == ["Carro"]


def test_senha_curta_recusada(pastas):
    with pytest.raises(pc.PacoteInvalido, match="8 caracteres"):
        pc.exportar_pacote_bytes("curta")


def test_cli_cifrado_e_decifrar(pastas, tmp_path, monkeypatch):
    from scripts.pacote import main

    monkeypatch.setenv("GASTOMETRO_PACOTE_SENHA", "senha-forte-1")
    _divida("Carro")
    assert main(["exportar", str(tmp_path / "bk.zip")]) == 0
    cifrado = tmp_path / "bk.gmbackup"
    assert cifrado.exists() and cifrado.read_bytes()[:8] == pc.MAGIC_CIFRADO
    assert main(["ver", str(cifrado)]) == 0
    assert main(["decifrar", str(cifrado), str(tmp_path / "aberto.zip")]) == 0
    assert zipfile.is_zipfile(tmp_path / "aberto.zip")
