FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN useradd --system --uid 10001 --user-group --create-home newpostdin

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=10001:10001 config/ ./config/
COPY --chown=10001:10001 src/ ./src/

RUN mkdir -p /app/data /app/output \
    && chown -R 10001:10001 /app/config /app/data /app/output

USER 10001:10001

EXPOSE 8000

CMD ["python", "-m", "src.web.app"]
