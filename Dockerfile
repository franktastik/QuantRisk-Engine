FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m pip install --no-cache-dir '.[service]' \
    && groupadd --system quantrisk \
    && useradd --system --gid quantrisk quantrisk \
    && install -d -o quantrisk -g quantrisk /data
USER quantrisk
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "quantrisk.service:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
