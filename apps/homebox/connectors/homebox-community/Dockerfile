# syntax=docker/dockerfile:1.7
# homebox-mcp 1.5.1 at a pinned commit, built with its own lock file.
FROM python:3.13-slim@sha256:70729b46c69b4f1e97c4822c1af3df53a1476cf5ddc6c087c0c10bc3a5678c2f
WORKDIR /app
ADD --keep-git-dir=false https://github.com/dgahagan/homebox-mcp.git#b2c3c341b5ffcaef81bd3c6384fc8fc46615dac9 /app
RUN pip install --no-cache-dir uv==0.8.22 \
    && uv sync --frozen --no-dev --no-install-project \
    && pip uninstall -y uv
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
EXPOSE 8080
# It speaks to a program's own input and output by default; ContextForge needs it over HTTP.
CMD ["python", "-c", "from homebox_mcp import mcp; mcp.run(transport='streamable-http', host='0.0.0.0', port=8080)"]
