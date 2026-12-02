# LiveKit's agent-starter-react, the page people talk to the assistant on.
# Built from one reviewed commit; the base image is pinned by digest.
FROM node:24-alpine@sha256:44fce696f38ba8c987c4db89954051000bbd05ffd8d8659ba15ed4a8602e937f AS build

ARG REPOSITORY=https://github.com/livekit-examples/agent-starter-react.git
ARG COMMIT=9e1fc2f40fd7ceaccbe4a872b21765b49eefea80

RUN apk add --no-cache git
WORKDIR /app
RUN git init -q . \
 && git remote add origin "$REPOSITORY" \
 && git fetch -q --depth 1 origin "$COMMIT" \
 && git checkout -q FETCH_HEAD \
 && rm -rf .git

# Mu3Lab's token route: the room token names the signed-in person (see token-route.ts).
COPY token-route.ts app/api/token/route.ts

# The page reads LIVEKIT_URL to choose between this server and LiveKit's hosted demo agent.
# Read it on every request, never once at build time when it is not set yet.
RUN printf "\nexport const dynamic = 'force-dynamic';\n" >> app/page.tsx

# Build a standalone server: only the files the running page needs, not the build tools (about
# 0.2 GB instead of 2.6 GB). The build stops if the pinned commit's config no longer matches.
RUN sed -i "s|const nextConfig: NextConfig = {|const nextConfig: NextConfig = {\n  output: 'standalone',|" next.config.ts \
 && grep -q "output: 'standalone'" next.config.ts

RUN corepack enable && pnpm install --frozen-lockfile && pnpm build

FROM node:24-alpine@sha256:44fce696f38ba8c987c4db89954051000bbd05ffd8d8659ba15ed4a8602e937f AS runtime

ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1
# The standalone server listens on HOSTNAME:PORT; Docker would otherwise set HOSTNAME to the container's name.
ENV HOSTNAME=0.0.0.0
ENV PORT=3000
WORKDIR /app
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
COPY --from=build --chown=node:node /app/public ./public
USER node
EXPOSE 3000
CMD ["node", "server.js"]
