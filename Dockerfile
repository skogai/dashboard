FROM node:24-bookworm-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY index.html tsconfig.json vite.config.ts schema.json ./
COPY src ./src
COPY public ./public
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && \
    groupadd --system --gid 10001 dashboard && \
    useradd --system --uid 10001 --gid dashboard --no-create-home dashboard && \
    mkdir /data && chown dashboard:dashboard /data
COPY dashboard.py schema.json ./
COPY --from=build /app/dist ./dist
ENV SKOGAI_DB=/data/dashboard.sqlite3 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
EXPOSE 8080
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "4", "--access-logfile", "-", "dashboard:create_app()"]
