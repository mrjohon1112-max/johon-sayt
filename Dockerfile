FROM oven/bun:1 AS build
WORKDIR /app
COPY package.json bun.lock bunfig.toml ./
RUN bun install --frozen-lockfile
COPY . .
# Only public browser settings may be passed at build time.
ARG VITE_SUPABASE_URL
ARG VITE_SUPABASE_PUBLISHABLE_KEY
ENV VITE_SUPABASE_URL=$VITE_SUPABASE_URL VITE_SUPABASE_PUBLISHABLE_KEY=$VITE_SUPABASE_PUBLISHABLE_KEY
ENV NITRO_PRESET=node-server
RUN bun run build
RUN test -f .output/server/index.mjs

FROM node:24-bookworm-slim
WORKDIR /app
RUN apt-get update \
  && apt-get install -y --no-install-recommends python3 ca-certificates \
  && rm -rf /var/lib/apt/lists/*
# bir martalik guruh tozalash (userbot) uchun
RUN apt-get update \
  && apt-get install -y --no-install-recommends python3-pip \
  && pip install --no-cache-dir --break-system-packages telethon==1.46.0 \
  && rm -rf /var/lib/apt/lists/*
ENV NODE_ENV=production HOST=0.0.0.0 PORT=8080
COPY --from=build --chown=node:node /app/.output ./.output
COPY --from=build --chown=node:node /app/autopilot ./autopilot
COPY --from=build --chown=node:node /app/start.sh ./start.sh
RUN mkdir -p /app/data && chown -R node:node /app/data && chmod +x /app/start.sh
USER node
EXPOSE 8080
CMD ["/app/start.sh"]
