FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 POETRY_VIRTUALENVS_CREATE=false POETRY_NO_INTERACTION=1
WORKDIR /app
RUN pip install --no-cache-dir poetry==2.5.2
COPY pyproject.toml poetry.lock ./
RUN poetry install --only main --no-root
COPY alembic.ini ./
COPY src ./src
COPY commands ./commands
RUN mkdir /data && chown 10001:10001 /data
USER 10001:10001
CMD ["sh", "/app/commands/run_web_server_dev.sh"]
