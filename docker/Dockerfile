# Node.js build stage
FROM node:alpine AS node-builder

WORKDIR /lexiflux

COPY webapp /lexiflux/webapp
RUN npm --prefix webapp ci && npm --prefix webapp run build

# ====================
FROM python:3.12

ENV LEXIFLUX_UI_SETTINGS_ONLY=true
ENV LEXIFLUX_SKIP_AUTH=true
ENV LEXIFLUX_ENV=docker

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV DJANGO_DEBUG=False
ENV DJANGO_ALLOWED_HOSTS=*

RUN apt-get update && apt-get install -y git

WORKDIR /lexiflux

COPY lexiflux ./lexiflux
COPY requirements.txt .
COPY manage .

COPY --from=node-builder /lexiflux/lexiflux/static/lexiflux/app /lexiflux/lexiflux/static/lexiflux/app

RUN pip install --no-cache-dir -r requirements.txt gunicorn

# The image has no Git data to take the version from.
ARG VERSION
RUN test -z "$VERSION" || echo "$VERSION" > lexiflux/static/lexiflux/app/release.txt

RUN ./manage migrate
RUN ./manage default-user

COPY docker/start.sh /start.sh

CMD ["/start.sh"]
