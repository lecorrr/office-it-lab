ARG PYTHON_IMAGE=python:3.13-slim-trixie

FROM ghcr.io/astral-sh/uv:0.11.32 AS uv

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEFAULT_GROUPS=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# Dependencies first, so a source change does not reinstall them.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-editable

FROM ${PYTHON_IMAGE}
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /var/lib/officeit /etc/asterisk/office /var/spool/officeit/calls /var/spool/officeit/recordings \
    && chown -R 10001:10001 /var/lib/officeit /etc/asterisk/office /var/spool/officeit
COPY --from=build /app/.venv /app/.venv
COPY company /app/company
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    USER=officeit \
    OFFICEIT_COMPANY_DIR=/app/company \
    OFFICEIT_DATA_DIR=/var/lib/officeit \
    OFFICEIT_PBX_OFFICE_DIR=/etc/asterisk/office \
    OFFICEIT_PBX_SPOOL_DIR=/var/spool/officeit/calls \
    OFFICEIT_PBX_RECORDINGS_DIR=/var/spool/officeit/recordings
WORKDIR /app
USER 10001:10001
ENTRYPOINT ["officeit"]
CMD ["serve"]
