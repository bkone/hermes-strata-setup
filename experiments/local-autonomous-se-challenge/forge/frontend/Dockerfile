# Forge web frontend: build the SPA, serve it with nginx (which also
# reverse-proxies /api and /ws to the backend — no CORS needed in prod).

FROM node:22-alpine AS build
WORKDIR /app

COPY package.json package-lock.json* ./
RUN npm ci --no-audit --no-fund 2>/dev/null || npm install --no-audit --no-fund

COPY . .
RUN npm run build

FROM nginx:alpine
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
HEALTHCHECK --interval=15s --timeout=3s --retries=4 \
    CMD wget -q -O /dev/null http://127.0.0.1:80/ || exit 1