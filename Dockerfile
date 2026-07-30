FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY nl2sql ./nl2sql
RUN pip install --no-cache-dir .

COPY scripts ./scripts

RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health').status==200 else 1)"

# NOTE: no authentication. This service executes model-generated SQL — put it
# behind a gateway that handles auth and rate limiting.
CMD ["uvicorn", "nl2sql.api:app", "--host", "0.0.0.0", "--port", "8000"]
