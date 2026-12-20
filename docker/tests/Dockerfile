FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 POETRY_VIRTUALENVS_CREATE=false POETRY_NO_INTERACTION=1
WORKDIR /app
RUN pip install --no-cache-dir poetry==2.5.2
COPY pyproject.toml poetry.lock ./
RUN poetry install --no-root
COPY pytest.ini ./
COPY alembic.ini ./
COPY src ./src
CMD ["python", "-m", "pytest", "--cov=src", "--cov-report=term-missing"]
