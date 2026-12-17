FROM python:3.12-slim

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
CMD ["sh", "-ec", "python manage.py migrate --noinput && python manage.py collectstatic --noinput && exec waitress-serve --listen=0.0.0.0:8076 config.wsgi:application"]
