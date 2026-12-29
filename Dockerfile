# syntax=docker/dockerfile:1.7

# Imagem base fixada por digest. Com só a tag (`3.12-slim`), toda vez que o
# Docker Hub publica uma nova versão o BuildKit baixa a base de novo e
# descarta o cache de todas as camadas, inclusive a de dependências
# (~650 MB), e o build volta a levar minutos.
# Para atualizar (correções de segurança do Debian/Python), de tempos em
# tempos:
#   docker buildx imagetools inspect python:3.12-slim   # copie o "Digest"
# e troque o valor abaixo. Multi-arch: o mesmo digest serve amd64 e arm64.
ARG PYTHON_IMAGE=python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

# uv instala as dependências bem mais rápido que o pip. Versão fixada para
# o build não mudar sozinho.
FROM ghcr.io/astral-sh/uv:0.9.18 AS uv

FROM ${PYTHON_IMAGE} AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_LINK_MODE=copy \
    UV_SYSTEM_PYTHON=1

# Pacotes nativos: curl pro healthcheck; tini pra encerrar processos
# zumbis (Streamlit spawn-a alguns). O cache do apt fica num cache mount
# do BuildKit: fora da imagem e reaproveitado entre builds.
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && apt-get update \
    && apt-get install -y --no-install-recommends curl tini

# Usuário não-root com UID/GID 1000 (default em Linux). Casa com o dono
# dos bind mounts, evitando `chown` manual. `--non-unique` aceita IDs que já
# existem na imagem: no Mac, `id -g` é 20, que no Debian já é um grupo.
ARG APP_UID=1000
ARG APP_GID=1000
RUN groupadd --non-unique --gid "${APP_GID}" app \
    && useradd --non-unique --uid "${APP_UID}" --gid app --shell /bin/bash --create-home app

WORKDIR /app

# Dependências antes do código: mudar só o código não reinstala libs.
# O cache do uv (wheels baixadas) fica num cache mount, então mesmo quando
# esta camada precisa ser refeita (requirements mudou ou a base foi
# atualizada) não baixa tudo de novo. `tests/` das bibliotecas (~85 MB)
# não são usados em runtime e saem da imagem.
COPY requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    uv pip install -r requirements.txt \
    && find /usr/local/lib/python3.12/site-packages \
        -depth -type d \( -name tests -o -name test \) \
        -path "*/site-packages/*/*" -exec rm -rf {} +

# Pastas montadas via bind mount; precisam existir caso nada seja montado.
RUN mkdir -p /data /app/entrada /app/saida \
    && chown app:app /app /data /app/entrada /app/saida

# Código. `--chown` evita um `chown -R` depois, que duplicaria a camada.
COPY --chown=app:app . .

USER app

# PYTHONPATH=/app garante que `from db.seed import ...` funcione quando
# o Streamlit carrega `app/streamlit_app.py` — Streamlit só adiciona o
# diretório do arquivo (`/app/app/`) ao sys.path, não o cwd. Sem isso,
# qualquer import de pacote-irmão (db, parsers, imports, export) quebra.
ENV PYTHONPATH=/app \
    GASTOMETRO_DADOS_DIR=/data \
    GASTOMETRO_BACKUPS_KEEP=30 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false

EXPOSE 8501

# /_stcore/health é a rota oficial do Streamlit pra liveness.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://localhost:8501/_stcore/health || exit 1

# Tini PID 1 → encerra subprocessos do Streamlit limpo no `docker stop`.
# `python -m db.seed` antes do `streamlit` aplica as migrations e garante o
# banco pronto quando a UI subir. Idempotente: no-op em subidas seguintes.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["sh", "-c", \
     "python -m db.seed && exec streamlit run app/streamlit_app.py \
        --server.address=0.0.0.0 \
        --server.port=8501 \
        --server.headless=true"]
