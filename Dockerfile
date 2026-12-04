FROM node:22-alpine AS frontend
WORKDIR /src
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./frontend/
COPY frontend/patches frontend/patches/
RUN cd frontend && pnpm install --frozen-lockfile
COPY frontend ./frontend
# The SPA imports the palette shared with Django templates.
COPY config/static/shared ./config/static/shared
RUN cd frontend && pnpm build

FROM python:3.12-slim AS application
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy

COPY --from=ghcr.io/astral-sh/uv:0.7.10 /uv /usr/local/bin/uv

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

ENV PATH="/app/.venv/bin:$PATH"

COPY LICENSE.md manage.py ./
COPY apps/ apps/
COPY config/*.py config/
COPY config/root/ config/root/
COPY config/templates/ config/templates/
COPY config/static/shared/ config/static/shared/
COPY config/static/vendor/ config/static/vendor/
COPY --from=frontend /src/config/static/spa /app/config/static/spa

RUN test ! -e tests && uv sync --locked --no-dev

EXPOSE 8000
COPY docker/entrypoint.sh /entrypoint.sh
RUN groupadd --gid 10001 pgeye && useradd --uid 10001 --gid pgeye --create-home pgeye \
    && chmod +x /entrypoint.sh && chmod -R a+rX apps config \
    && mkdir -p /app/staticfiles && chown pgeye:pgeye /app/staticfiles
USER pgeye
ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "config.asgi:application", "--host", "0.0.0.0", "--port", "8000", "--lifespan", "on"]

FROM application AS runtime
# CI or make agent-stage supplies both binaries before the image build.
COPY --chmod=0755 dist/agents/linux-x86_64/pgeye-agent  config/static/agents/linux-x86_64/pgeye-agent
COPY --chmod=0755 dist/agents/linux-aarch64/pgeye-agent config/static/agents/linux-aarch64/pgeye-agent

RUN python manage.py collectstatic --noinput
