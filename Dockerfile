FROM python:3.12-slim AS translation
WORKDIR /opt/translation
COPY requirements-translation.txt .
RUN pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --target lib -r requirements-translation.txt
COPY install_translation.py *.argosmodel ./
RUN python install_translation.py

FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DEMO_MODE=0 \
    DJANGO_DEBUG=0

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt \
    && useradd --uid 10001 --user-group --create-home app \
    && chown app:app /app

COPY manage.py .
COPY config/ ./config/
COPY directory/ ./directory/
COPY signups/ ./signups/

USER app
EXPOSE 8076
# Waitress strips untrusted forwarding headers. Only use HTTPS under a TLS-only gateway.
CMD ["sh", "-ec", "python manage.py migrate --noinput; python manage.py collectstatic --noinput; scheme=http; if [ \"${TRUST_HTTPS_PROXY:-0}\" = 1 ]; then scheme=https; fi; exec waitress-serve --url-scheme=$scheme --listen=0.0.0.0:8076 config.wsgi:application"]

FROM runtime AS web
ENV PYTHONPATH=/opt/translation/lib
COPY --from=translation /opt/translation/lib /opt/translation/lib
COPY --from=translation /opt/translation/.models /app/.models
RUN python -c "import ctranslate2, sentencepiece; assert all(ctranslate2.contains_model(f'.models/translate-{direction}-1_9/model') for direction in ('en_zh','zh_en'))"
