# Hangout

Backend for a platform where people organize online and offline activities: game sessions, meetups, small community
events. Users publish an activity, others join or apply, participants talk in a live chat, and moderators handle
reports and bans.

## Features

- **Accounts**: registration, JWT access tokens, refresh token rotation, rate-limited login
- **Profiles**: avatar, banner, bio, interest tags
- **Activities**: online and offline, per-category validation, feed with filters and cursor pagination
- **Membership**: open or approval-based joining, approve / reject / kick / leave, schedule conflict check
- **Chat**: WebSocket room per activity, history, online counter, per-user rate limit
- **Notifications**: in-app feed, reminders before start, tag matches, user preferences
- **Moderation**: reports, report history, temporary and permanent bans
- **Game covers**: search and cover download through the RAWG API

## Stack

Python 3.13, FastAPI, SQLAlchemy 2 (async), Alembic, Pydantic 2, Celery, pytest, uv, Docker Compose.

| Service | What it is used for |
|---|---|
| PostgreSQL | users, tags, bans, notification preferences |
| MongoDB | activities, memberships, chat messages, notifications, reports |
| Redis | refresh sessions, rate limits, deduplication of background jobs |
| RabbitMQ | Celery broker |
| MinIO (S3) | avatars, banners, game covers |

## Run

Docker with Compose is all you need.

```bash
git clone https://github.com/andr77eeeew/hangout.git
cd hangout
cp .env.example .env
docker compose up --build
```

The example values work locally as they are; replace the passwords and `SECRET_KEY` for anything else. Migrations are
applied on startup.

- Swagger UI: http://localhost:8000/docs
- MinIO console: http://localhost:9001
- RabbitMQ management: http://localhost:15672

`docker-compose.override.yaml` adds auto-reload and is picked up automatically. To run without it:
`docker compose -f docker-compose.yaml up`.

After changing dependencies, recreate the virtualenv volume. This also deletes local data:

```bash
docker compose down -v
docker compose up --build
```

## Tests

The tests use mocks and do not need running services.

```bash
cd backend
uv sync
uv run pytest
```

## Project layout

```text
backend/
  app/
    api/        routers
    services/   business logic
    models/     SQLAlchemy models
    schemas/    Pydantic schemas
    tasks/      Celery tasks
    core/       settings, database clients, security, WebSocket manager
  migrations/   Alembic
  tests/
```

## Background jobs

| Job | Schedule |
|---|---|
| Move activities through `active`, `started`, `ended`, `archived` | every 5 min |
| Lift expired bans | every 5 min |
| Send reminders about upcoming activities | every 15 min |

Membership notifications, tag matches, cancellations, cover downloads and orphaned file cleanup run on demand.

## Documentation

- [API contract](API_CONTRACT.md) (Russian)
- [Database schema](backend/DATABASE_SCHEMA.md) (Russian)

## License

[MIT](LICENSE)
