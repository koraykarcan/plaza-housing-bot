FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml LICENSE README.md ./
COPY src ./src

RUN pip install --no-cache-dir . && \
    useradd --create-home --shell /usr/sbin/nologin plazabot && \
    mkdir -p /data && chown plazabot:plazabot /data

USER plazabot
VOLUME ["/data"]

ENTRYPOINT ["plazabot"]
CMD ["--config", "/data/config.json", "run"]
