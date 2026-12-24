# Node.js build stage
FROM node:alpine AS node-builder

WORKDIR /lexiflux

COPY *.js* /lexiflux/
COPY lexiflux/viewport /lexiflux/lexiflux/viewport
RUN npm install && npm run build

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

COPY --from=node-builder /lexiflux/lexiflux/static/lexiflux/bundle.js /lexiflux/lexiflux/static/lexiflux/bundle.js
COPY --from=node-builder /lexiflux/lexiflux/static/lexiflux/app /lexiflux/lexiflux/static/lexiflux/app

RUN pip install --no-cache-dir -r requirements.txt gunicorn
RUN ./manage migrate
RUN ./manage default-user

COPY docker/start.sh /start.sh

CMD ["/start.sh"]
