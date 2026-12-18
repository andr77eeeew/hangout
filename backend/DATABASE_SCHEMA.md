# Hangout — Схема баз данных (для ER-диаграммы)

Сводный документ по всем хранилищам, моделям и коллекциям проекта Hangout.
Цель — собрать в одном месте всё необходимое, чтобы построить корректную ER-диаграмму, отражающую как явные FK (PostgreSQL), так и **неявные** ссылки между PostgreSQL и MongoDB (а также внутри Mongo).

---

## 1. Карта хранилищ

| Хранилище | Назначение | Что хранит |
|---|---|---|
| **PostgreSQL 16** (SQLAlchemy 2.0 async + Alembic) | OLTP, строго-типизированные сущности с FK | `users`, `tags`, `user_tags`, `notification_preferences` |
| **MongoDB 7** (Motor/pymongo async) | Документы переменной структуры, гибкие схемы | `activities`, `membership`, `chat_messages`, `notifications`, `reports`, `game_covers` |
| **Redis 7** | Эфемерное состояние (НЕ часть ER-диаграммы) | refresh-сессии (`refresh:jti:*`, `user_sessions:{user_id}`), rate-limit счётчики, дедуп-ключи уведомлений (`web_reminded:*`, `tag_match:*`, `membership_notification:*`, `notification:activity_canceled:*`), кэш RAWG. **Без сущностей данных — только TTL-ключи.** |
| **MinIO/S3** | Бинарные файлы (НЕ часть ER) | аватары, баннеры, обложки игр (ключи хранятся как строки в PG/Mongo: `users.avatar`, `users.banner`, `activities.extra_data.cover_key`, `game_covers.cover_key`) |

> ❗ Redis в ER-диаграмме обычно **не отображают**: там нет сущностей с атрибутами и связями — только key-value с TTL. Если хочется упомянуть — добавить отдельным блоком-комментарием рядом с диаграммой.

---

## 2. PostgreSQL: модели (`app/models/`)

Все таблицы наследуют `app.core.database.Base` (DeclarativeBase).

### 2.1 `users` (`app/models/user.py`)

| Поле | Тип | Ограничения | Примечание |
|---|---|---|---|
| `id` | `int` | PK | autoincrement |
| `username` | `varchar(50)` | UNIQUE, NOT NULL | |
| `email` | `varchar(255)` | UNIQUE, NOT NULL | |
| `password` | `varchar(255)` | NOT NULL | bcrypt-хэш |
| `is_active` | `bool` | NOT NULL, default `true` | |
| `created_at` | `timestamptz` | NOT NULL, server_default `now()` | |
| `avatar` | `varchar(255)` | NULL | S3-ключ |
| `banner` | `varchar(255)` | NULL | S3-ключ |
| `bio` | `varchar(255)` | NULL | |
| `user_role` | `enum(UserRole)` | NOT NULL, default `client` | `client` \| `moderator` |
| `created_activities_count` | `int` | NOT NULL, default `0` | счётчик созданных активностей |
| `visited_activities_count` | `int` | NOT NULL, default `0` | счётчик посещённых активностей |
| `is_banned` | `bool` | NOT NULL, default `false` | |
| `ban_reason` | `varchar(500)` | NULL | |
| `banned_at` | `timestamptz` | NULL | |
| `banned_until` | `timestamptz` | NULL | NULL = бессрочно |
| `banned_by_id` | `int` | NULL | **soft-ссылка на `users.id`** (без FK!) |
| `unban_reason` | `varchar(500)` | NULL | |
| `unbanned_at` | `timestamptz` | NULL | |
| `unbanned_by_id` | `int` | NULL | **soft-ссылка на `users.id`** (без FK!) |
| `session_version` | `int` | NOT NULL, default `0` | инкремент при бане/смене пароля → инвалидирует JWT |

Отношения SQLAlchemy:
- `favorite_tags: list[Tag]` через `secondary="user_tags"` (lazy=selectin) → many-to-many с `tags`.

### 2.2 `tags` (`app/models/tags.py`)

| Поле | Тип | Ограничения |
|---|---|---|
| `id` | `bigint` Identity | PK, indexed |
| `name` | `varchar(50)` | NOT NULL |
| `slug` | `varchar(50)` | UNIQUE, indexed, NOT NULL |
| `usage_count` | `bigint` | NOT NULL, default `0` |

### 2.3 `user_tags` (`app/models/tags.py`) — many-to-many

| Поле | Тип | FK | PK |
|---|---|---|---|
| `user_id` | `int` | → `users.id` ON DELETE CASCADE | составной PK |
| `tag_id` | `int` | → `tags.id` ON DELETE CASCADE | составной PK |

### 2.4 `notification_preferences` (`app/models/notification_preferences.py`)

| Поле | Тип | Ограничения |
|---|---|---|
| `user_id` | `int` | PK, FK → `users.id` ON DELETE CASCADE |
| `membership_updates` | `bool` | NOT NULL, default `true` |
| `activity_reminders` | `bool` | NOT NULL, default `true` |
| `tag_subscriptions` | `bool` | NOT NULL, default `true` |
| `report_updates` | `bool` | NOT NULL, default `true` |

Связь: 1-к-1 с `users` (PK == FK).

---

## 3. MongoDB: коллекции (`app/core/mongo.py` + сервисы)

> ⚠️ В Mongo **нет FK** на уровне БД. Все ссылки между документами и на PG-таблицу `users` — **прикладные (soft-references)**. Их валидирует слой `services/`. В ER-диаграмме их следует рисовать пунктирными линиями (или подписать как «logical FK / no constraint»).

### 3.1 `activities`

Источник полей: `app/schemas/activity.py` (`ActivityBase`, `ActivityResponse`) + `app/services/activity.py`, `app/tasks/activity_lifecycle.py`.

| Поле | Тип | Примечание |
|---|---|---|
| `_id` | `ObjectId` | PK |
| `title` | `string` | 3..100 |
| `type` | `enum` | `open` \| `closed` |
| `format` | `enum` | `online` \| `offline` |
| `category` | `enum` | `games` \| `sport` \| `board_games` \| `movies` \| `foods` \| `music` \| `anime` |
| `extra_data` | `object \| null` | discriminator по `category`; вложенные структуры см. ниже |
| `description` | `string` | 10..2000 |
| `date` | `datetime` (tz-aware) | начало |
| `end_date` | `datetime` | конец; default = `date + 2h` |
| `max_members` | `int` | 2..20 |
| `tags` | `string[]` | slug-и, дублируют `tags.slug` из PG |
| `location` | `string \| null` | обязательно при `format=offline` |
| `creator_id` | `int` | **soft-FK → PostgreSQL `users.id`** |
| `current_members` | `int` | атомарно инкрементируется при join/approve |
| `status` | `enum` | `active` \| `started` \| `ended` \| `archived` \| `canceled` \| `completed` \| `expired` |
| `created_at` | `datetime` | |
| `updated_at` | `datetime` | |
| `started_at` | `datetime` | ставится celery beat |
| `ended_at` | `datetime` | ставится celery beat |
| `archived_at` | `datetime` | |
| `canceled_at` | `datetime` | |
| `attendance_counted_at` | `datetime` | флаг "attendance уже посчитан" |
| `attendance_counting_started_at` | `datetime` | lock на время обработки |

**Структуры `extra_data` (вложенные документы, по `category`):**

- `games` → `{category, game_name, platform(pc/playstation/xbox/nintendo/mobile/cross-platform), genre?, game_id?, cover_key?, cover_status(pending/ready/failed), cover_url?}`
- `board_games` → `{category, game_name, player_count?, complexity(easy/medium/hard)?}`
- `movies` → `{category, movie_name, genre?, cinema?}`
- `anime` → `{category, anime_name, episode_range?, genre?}`
- `sport` → `{category, sport_type, skill_level(beginner/intermediate/advanced)?, equipment_needed?}`
- `music` → `{category, genre?, role(listener/perfomer/jam)?}`
- `foods` → `null` (extra_data строго NULL)

**Индексы:** `(status, _id desc)`, `(status, category, _id desc)`, `(status, format, _id desc)`, `(tags, status, _id desc)`, `(date, status)`, `(status, date)`, `(status, end_date)`, `(status, ended_at)`, `(creator_id, _id desc)`, `(creator_id, status, _id desc)`, `(creator_id, status, date)`, `(status, date, end_date)`.

### 3.2 `membership`

Источник: `app/schemas/membership.py`, `app/services/membership.py`.

| Поле | Тип | Примечание |
|---|---|---|
| `_id` | `ObjectId` | PK |
| `activity_id` | `ObjectId` | **soft-FK → `activities._id`** |
| `user_id` | `int` | **soft-FK → PostgreSQL `users.id`** |
| `status` | `enum` | `pending` \| `approved` \| `rejected` \| `left` \| `kicked` |
| `joined_at` | `datetime` | момент подачи заявки/авто-join |
| `attended_at` | `datetime \| null` | ставится lifecycle-задачей, когда активность закончилась (использован для `visited_activities_count`) |

**Индексы:** уникальный `(activity_id, user_id)` partial `{status: {$in: [pending, approved]}}` (предотвращает дублирующиеся живые членства), `(activity_id, status)`, `(user_id, status)`, `(user_id, status, activity_id)`.

### 3.3 `chat_messages`

Источник: `app/schemas/chat.py`, `app/services/chat.py`.

| Поле | Тип | Примечание |
|---|---|---|
| `_id` | `ObjectId` | PK |
| `activity_id` | `ObjectId` | **soft-FK → `activities._id`** |
| `user_id` | `int` | **soft-FK → PostgreSQL `users.id`** (отправитель) |
| `username` | `string` | денормализация (snapshot на момент отправки) |
| `avatar_url` | `string \| null` | денормализация (presigned URL — может протухнуть) |
| `content` | `string` | 1..2000, NFC + strip zero-width |
| `message_type` | `enum` | `text` \| `system` |
| `created_at` | `datetime` | |

**Индексы:** `(activity_id, _id desc)`, `(activity_id)`.

### 3.4 `notifications` (web-уведомления)

Источник: `app/schemas/web_notification.py`, `app/services/web_notification.py`.

| Поле | Тип | Примечание |
|---|---|---|
| `_id` | `ObjectId` | PK |
| `user_id` | `int` | **soft-FK → PostgreSQL `users.id`** (получатель) |
| `type` | `enum` | `membership_request` / `membership_approved` / `membership_rejected` / `member_kicked` / `activity_reminder` / `activity_canceled` / `tag_match` / `report_resolved` / `report_dismissed` / `system` |
| `title` | `string` | |
| `body` | `string` | |
| `data` | `object` | свободная форма; типично содержит `activity_id`, `membership_id`, `report_id`, `matched_tags`, `actor_user_id` — все это **soft-ссылки** |
| `priority` | `enum` | `low` \| `normal` \| `high` |
| `channel` | `string` | всегда `"web"` |
| `read_at` | `datetime \| null` | |
| `deleted_at` | `datetime \| null` | soft-delete |
| `created_at` | `datetime` | |
| `expires_at` | `datetime` | TTL по умолчанию из `NOTIFICATION_DEFAULT_TTL_DAYS` |

**Индексы:** `(user_id, deleted_at, _id desc)`, `(user_id, read_at, deleted_at)`, `(expires_at)` с `expireAfterSeconds=0` (TTL-удаление).

### 3.5 `reports`

Источник: `app/schemas/report.py`, `app/services/report.py`.

| Поле | Тип | Примечание |
|---|---|---|
| `_id` | `ObjectId` | PK |
| `reporter_id` | `int` | **soft-FK → PostgreSQL `users.id`** |
| `reported_user_id` | `int` | **soft-FK → PostgreSQL `users.id`** |
| `activity_id` | `ObjectId \| null` | **soft-FK → `activities._id`** (опц., контекст) |
| `chat_message_id` | `ObjectId \| null` | **soft-FK → `chat_messages._id`** (опц., конкретное сообщение) |
| `reason` | `string` | 10..1000 |
| `status` | `enum` | `open` \| `in_review` \| `resolved` \| `dismissed` |
| `moderator_id` | `int \| null` | **soft-FK → PostgreSQL `users.id`** (тот, кто взял) |
| `moderator_notes` | `string \| null` | до 1000 |
| `resolution` | `string \| null` | 5..1000 |
| `created_at` | `datetime` | |
| `updated_at` | `datetime` | |
| `taken_at` | `datetime \| null` | момент перехода `open → in_review` |
| `resolved_at` | `datetime \| null` | момент `resolved`/`dismissed` |

**Индексы:** `(status, _id desc)`, `(reported_user_id, _id desc)`, `(reporter_id, reported_user_id, status)`, `(moderator_id, status)`.

### 3.6 `game_covers`

Источник: `app/schemas/activity.py` (`GameCovers`), `app/tasks/rawg.py`.

| Поле | Тип | Примечание |
|---|---|---|
| `_id` | `ObjectId` | PK |
| `game_name` | `string` | как пришло |
| `game_name_normalized` | `string` | UNIQUE; lower + trim — ключ кэша |
| `game_id` | `int` | RAWG id (не уникален!) |
| `game_slug` | `string` | |
| `cover_key` | `string \| null` | ключ в S3 |
| `rawg_url` | `string \| null` | исходник RAWG |
| `cover_status` | `enum` | `pending` \| `ready` \| `failed` |
| `fetched_at` | `datetime` | |

**Индексы:** уникальный `(game_name_normalized)`, неуникальный `(game_id)`. **Не имеет логических FK** к остальным сущностям — это **независимый кэш-словарь**. С `activities` связь только косвенная: `activities.extra_data.game_id` / `activities.extra_data.game_name` совпадают по значению.

---

## 4. Сводная таблица связей (для ER-диаграммы)

### 4.1 Жёсткие FK (PostgreSQL)
| От | К | Тип | Каскад |
|---|---|---|---|
| `user_tags.user_id` | `users.id` | N:M | CASCADE |
| `user_tags.tag_id` | `tags.id` | N:M | CASCADE |
| `notification_preferences.user_id` | `users.id` | 1:1 | CASCADE |

### 4.2 Soft-references внутри PostgreSQL (БЕЗ FK, проверка на уровне приложения)
| От | К | Зачем |
|---|---|---|
| `users.banned_by_id` | `users.id` | модератор, забанивший |
| `users.unbanned_by_id` | `users.id` | модератор, разбанивший |

### 4.3 Soft-references PostgreSQL ↔ MongoDB
| Mongo поле | PG таблица.поле | Кардинальность |
|---|---|---|
| `activities.creator_id` | `users.id` | N:1 |
| `membership.user_id` | `users.id` | N:1 |
| `chat_messages.user_id` | `users.id` | N:1 |
| `notifications.user_id` | `users.id` | N:1 |
| `reports.reporter_id` | `users.id` | N:1 |
| `reports.reported_user_id` | `users.id` | N:1 |
| `reports.moderator_id` | `users.id` | N:1 |
| `activities.tags[]` (значение) | `tags.slug` | N:M (через значение, не id) |

### 4.4 Soft-references внутри MongoDB
| От | К | Кардинальность |
|---|---|---|
| `membership.activity_id` | `activities._id` | N:1 |
| `chat_messages.activity_id` | `activities._id` | N:1 |
| `reports.activity_id` | `activities._id` | N:1 (опц.) |
| `reports.chat_message_id` | `chat_messages._id` | N:1 (опц.) |
| `notifications.data.activity_id` | `activities._id` | logical, в JSON-payload |
| `notifications.data.membership_id` | `membership._id` | logical, в JSON-payload |
| `notifications.data.report_id` | `reports._id` | logical, в JSON-payload |
| `activities.extra_data.game_id` (для category=games) | `game_covers.game_id` | N:1 (опц., не уникальный) |

### 4.5 Изолированные сущности
- `game_covers` — словарь-кэш, прямых ссылок-полей нет (косвенно связан с `activities` по game_id/game_name).

---

## 5. Ответ на вопрос «будут ли коллекции Mongo без связей?»

**Нет, не будут.** Отсутствие FK в MongoDB ≠ отсутствие связей.

На ER-диаграмме отображаются **логические сущности и зависимости предметной области**, а не физические FK-constraints. В Hangout каждая Mongo-коллекция (кроме `game_covers`) ссылается:
- **на PostgreSQL `users`** через `creator_id` / `user_id` / `reporter_id` / `reported_user_id` / `moderator_id`,
- **друг на друга внутри Mongo** через `activity_id`, `chat_message_id` и т.д.

Эти связи **реальны** — их валидирует прикладной код (`services/`), они индексированы, используются в join-логике (например, `_fetch_users_map` в `ActivityService`, `_check_creator_or_moderator` в `MembershipService`, hybrid-проверки в `tasks/consistency.py`).

### Рекомендация по нотации ER

1. **Двухслойная диаграмма:**
   - Блок «PostgreSQL» (4 сущности, сплошные FK-линии).
   - Блок «MongoDB» (6 коллекций).
   - Между блоками — **пунктирные линии** для soft-FK с подписью кардинальности (1, N) и пометкой «application-level FK».
2. **Условные обозначения** (легенда):
   - сплошная линия + ромбик = настоящий FK с CASCADE;
   - пунктирная линия = soft-reference (нет constraint в БД);
   - двойная пунктирная = ссылка через значение в payload (`notifications.data.*`).
3. **Денормализованные поля** (`chat_messages.username`, `chat_messages.avatar_url`, `activities.tags[]`) можно подписать как «snapshot/denorm» — это не отдельные сущности, но важный контекст для диплома.
4. **Redis и S3** — отметить в углу диаграммы текстом, без сущностей.

---

## 6. Источники (где это всё лежит в коде)

- PG модели — `backend/app/models/{user.py, tags.py, notification_preferences.py}`
- PG Base / engine — `backend/app/core/database.py`
- Alembic — `backend/migrations/versions/*.py`
- Mongo init + collection getters + индексы — `backend/app/core/mongo.py`
- Mongo «схемы» (Pydantic-зеркало документов) — `backend/app/schemas/{activity.py, membership.py, chat.py, report.py, web_notification.py}`
- Запись/чтение Mongo (источник истины по фактическому набору полей) — `backend/app/services/{activity.py, membership.py, chat.py, report.py, web_notification.py}` и `backend/app/tasks/{activity_lifecycle.py, web_notifications.py, rawg.py, consistency.py}`
- Hybrid PG↔Mongo консистентность (явно показывает все soft-FK) — `backend/app/tasks/consistency.py`
- Redis-ключи (refresh, dedup, rate-limit) — `backend/app/services/auth.py`, `backend/app/core/rate_limit.py`, `backend/app/tasks/web_notifications.py`
