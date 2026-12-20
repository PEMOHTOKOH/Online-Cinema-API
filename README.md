# Online Cinema API

An educational FastAPI backend for an online cinema. Users can search the movie catalog, save favorites, rate movies, and leave comments. Purchases go through Stripe Checkout. Once a signed Stripe webhook confirms payment, users can find the movie in their purchases and stream it if a moderator has uploaded an MP4.

## Getting started

From the project root, run the following in PowerShell.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.sample .env }
```

In `.env`, set your own `JWT_SECRET` (at least 32 characters) and `MINIO_ROOT_PASSWORD` (at least 8 characters). Keep `COMPOSE_PROFILES=development` to run Mailpit as a local inbox.

```powershell
docker compose up --build -d
docker compose exec api python -m src.database.populate admin@example.com
```

The administrator setup command prompts for a password between 12 and 128 characters. Include an uppercase letter, a lowercase letter, a number, and a special character.

- [Home](http://localhost:8000/)
- [Swagger sign-in](http://localhost:8000/docs/login)
- [Mailpit inbox](http://localhost:8025/)
- [API health check](http://localhost:8000/health)

If the default ports are in use, set `API_PORT` and `MAILPIT_PORT` in `.env`. If you change the API port, update `BASE_URL` and the Stripe CLI forwarding URL. Open Swagger and Mailpit on their configured ports.

Swagger and the OpenAPI JSON schema require an active account. Signing in to Swagger creates a short-lived session stored in an HttpOnly cookie. API clients can call `POST /account/login` and send the access token as `Authorization: Bearer <access_token>`.

## Demo walkthrough

1. Sign in to Swagger as the administrator. Create a certification with `POST /admin/references/certifications` and the request body `{"name":"PG"}`. Create a genre with `POST /admin/references/genres`.
2. Create a movie with `POST /admin/movies`, using the IDs returned in the previous step.

   ```json
   {
     "name": "Night Train",
     "year": 2024,
     "time": 93,
     "imdb": 8.0,
     "votes": 1200,
     "description": "A mystery aboard a train",
     "price": "5.25",
     "certification_id": 1,
     "genre_ids": [1]
   }
   ```
3. Register a viewer with `POST /account/register`. Open the activation email in Mailpit, confirm the account, and sign in to Swagger as the viewer.
4. Find the movie with `GET /movies?q=train&sort=price`. Add it to the cart with `PUT /cart/{movie_id}` and place an order with `POST /orders`.
5. Configure [Stripe test mode](#stripe-test-mode), then call `POST /orders/{order_id}/checkout` with `{"total_amount":"5.25"}`. Open the returned `checkout_url`. If the price has changed, the API returns `409` with the current total.
6. After payment, check `GET /orders/{order_id}`, `GET /payments`, and `GET /purchased`. A moderator can upload an MP4 with `PUT /admin/movies/{movie_id}/video`. The buyer can stream it from `GET /movies/{movie_id}/video` or open the video URL in a browser with an active Swagger session.

## Project layout

```text
src/
  main.py          # FastAPI app, router registration, and error handlers
  config/          # Settings and shared HTTP helpers
  database/        # SQLAlchemy models, engine and sessions, administrator setup
  notifications/   # Email outbox and Celery tasks
  routes/          # HTTP layer: request parsing, dependencies, and responses only
  services/        # Business logic: accounts, profiles, catalog, commerce, and video
  schemas/         # Request models
  security/        # Passwords, JWTs, and roles
  storages/        # MinIO wrapper that turns storage failures into StorageError
  tests/
    conftest.py    # Test client, accounts, and an in-memory MinIO fake
    test_integration/
commands/          # API container startup script
docker/            # MinIO and test Dockerfiles
```

To run the API from PyCharm, configure the `uvicorn` module with the arguments `src.main:app --host 127.0.0.1 --port 18081`. Set the working directory to the project root and configure the application environment variables in the run configuration.

## Stripe test mode

Set `STRIPE_SECRET_KEY` to your Stripe test key, then start the Stripe CLI.

```powershell
stripe listen --events checkout.session.completed,checkout.session.expired,charge.refunded --forward-to localhost:8000/payments/stripe/webhook
```

Copy the signing secret displayed by the CLI into `STRIPE_WEBHOOK_SECRET`, then run `docker compose up -d` to apply the environment changes. Use a card from the [Stripe testing documentation](https://docs.stripe.com/testing).

The API records the payment and grants access after verifying the signed webhook. A full refund revokes streaming access.

## Data and services

- The data layer uses the SQLAlchemy 2.0 ORM (`src/database/models.py`). SQLite is the supported and tested database: it runs in WAL mode, and write sessions start with `BEGIN IMMEDIATE`. `DATABASE_PATH` sets the SQLite file. The API and Celery share the database directory. Monetary values are stored as integer USD cents and returned as decimal strings.
- Queries use portable SQL (search uses `ILIKE`, sorting uses `lower()`), so `DATABASE_URL` can point to another database supported by SQLAlchemy, for example PostgreSQL. That setup is not tested in CI, and you need to add its driver (for example `psycopg`) to the dependencies. On SQLite, the app replaces the built-in `lower()`, which only handles ASCII, so search ignores case in any language.
- Alembic manages the schema (`alembic.ini`, migrations in `src/database/migrations/versions`). The API container runs `alembic upgrade head` before it starts, and the app also applies pending migrations on startup. A database created by the previous version (before migrations existed) is adopted as the initial revision, and its data is kept. Celery workers never migrate the schema.
- Stripe requests never run inside a database transaction. Each flow reads the order, calls Stripe, then re-checks the order in a short write transaction. If the order changed in the meantime, the API expires the new Checkout session and returns `409`.
- Movie lists load genres, stars, and directors in one batch query per relation, so the number of queries does not grow with the page size.
- Redis acts as the Celery broker. Celery Beat clears expired tokens hourly. A worker sends emails over SMTP from a transactional outbox. Each email has a status (`pending`, `sending`, `sent`, or `failed`). A worker claims a batch in one transaction, so two workers never send the same email. A failed email is retried with exponential backoff and marked `failed` after five attempts. A claim from a crashed worker is released after five minutes. Sent emails are kept for 30 days, and each one carries a stable `Message-ID` so mail servers can drop duplicates.
- MinIO stores avatars and videos in private buckets. `GET /account/avatar` returns your avatar, and `GET /users/{user_id}/avatar` returns another user's avatar to signed-in users. When an avatar or video is replaced, the previous object is deleted after the database is updated. If MinIO is unreachable, the API returns `503` instead of an unhandled error. Docker builds MinIO from a [pinned source release](https://github.com/minio/minio/releases/tag/RELEASE.2025-10-15T17-29-55Z) on the first build.
- A movie's `available` field controls whether it can be purchased. The order API reports any movies it excluded.
- Registration does not reveal whether an email is already registered, consistent with resending activation and password reset. A repeated registration returns the same response: an inactive account gets a new activation link, and an active one gets an email suggesting a sign-in or a password reset.
- Swagger covers the API workflows. The app also provides pages for sign-in, email confirmation, password reset, and the return from Checkout.

## Database migrations

After changing a model in `src/database/models.py`, generate a migration, review it, and commit it with the change:

```powershell
poetry run alembic revision --autogenerate -m "describe the change"
poetry run alembic upgrade head
```

`poetry run alembic check` reports models that have no migration yet, and `poetry run alembic downgrade -1` rolls back the latest migration.

## Checks and tests

```powershell
poetry install --no-root
poetry run ruff check .
poetry run mypy src --exclude src/tests
poetry run python -m pytest --cov=src --cov-report=term-missing
```

To run the tests in Docker, use `docker compose -f docker-compose-tests.yml run --build --rm tests`.

The tests use a temporary SQLite database and an in-memory MinIO fake. They stub outgoing Stripe Checkout and refund calls, verify webhook signatures with the Stripe SDK, and check that no transaction is open during Stripe calls, that the movie list runs a fixed number of queries, how the email outbox retries, and that the migrations match the models.

## GitHub Actions and EC2

GitHub Actions runs Ruff, mypy, pytest with coverage, and a Docker build. After the checks pass on a push to `main`, the workflow deploys to EC2 if the repository variable `CINEMA_DEPLOY` is set to `true`.

Configure the repository secrets `EC2_HOST`, `EC2_USER`, `EC2_SSH_KEY`, and `EC2_KNOWN_HOSTS` with a verified SSH host key. The EC2 instance needs Docker Compose, a deployment user with Docker access, and a `~/cinema/.env` file containing the application settings.

When using an HTTPS reverse proxy, set the public `BASE_URL`, enable `COOKIE_SECURE=true`, and configure your SMTP server and Stripe webhook secret. Register the public HTTPS webhook URL in Stripe. Set the proxy's request body limit to accommodate video uploads. SQLite and MinIO persist their data in Docker volumes.
