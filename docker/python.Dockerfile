# One image for the Python services (MCP server, worker, policy loader, evals), installed from uv.lock.
# The compose file picks the command per service. Build context: repository root.
FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/venv PATH=/venv/bin:$PATH \
    PROMPTS_DIR=/app/agent/prompts PRICING_FILE=/app/config/pricing.yml POLICY_CONFIG=/app/config/policy.yml
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY agent/pyproject.toml agent/pyproject.toml
COPY mcp-server/pyproject.toml mcp-server/pyproject.toml
COPY worker/pyproject.toml worker/pyproject.toml
COPY evals/pyproject.toml evals/pyproject.toml
COPY agent agent
COPY mcp-server mcp-server
COPY worker worker
COPY evals evals
COPY config config
COPY policy policy
COPY scripts scripts
COPY payments-service/src/main/resources/seed payments-service/src/main/resources/seed
RUN uv sync --frozen --no-dev
RUN useradd --system --uid 10001 app
USER app
