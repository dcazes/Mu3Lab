# overseerr-mcp 2.3.2 as its makers publish it, with looking kept apart from changing (read-only.js).
FROM ghcr.io/jhomen368/overseerr-mcp:2.3.2@sha256:fbb0f45210a6dbb5c70b6defe388d3e2fe65bb9ec353eac51d6ff2e9c67bacf4
USER root
COPY read-only.js /tmp/read-only.js
RUN node /tmp/read-only.js && node --check /app/build/index.js && rm /tmp/read-only.js
USER mcpuser
