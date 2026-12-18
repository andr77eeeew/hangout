# API Contract — Hangout Backend

Документ для клиентской стороны. Версия: 0.1.0. Базовый URL по умолчанию: `http://localhost:8000`.

> Источник истины — Swagger/OpenAPI на `/docs` и `/redoc`. Этот документ — высокоуровневая выжимка для разработки клиента.

---

## Содержание

1. [Общие правила](#общие-правила)
2. [Аутентификация и сессии](#аутентификация-и-сессии)
3. [Авторизация](#авторизация)
4. [Ошибки и коды статусов](#ошибки-и-коды-статусов)
5. [Пагинация](#пагинация)
6. [Загрузка файлов](#загрузка-файлов)
7. [Endpoints](#endpoints)
   1. [Health](#health)
   2. [Auth — `/user`](#auth--user)
   3. [Profile — `/user`](#profile--user)
   4. [Users & Moderation — `/users`](#users--moderation--users)
   5. [Moderation helper — `/moderation`](#moderation-helper--moderation)
   6. [Activities — `/activities`](#activities--activities)
   7. [Membership — `/activities/:id/...`](#membership--activitiesid)
   8. [Chat — `/activities/:id/chat`](#chat--activitiesidchat)
   9. [Games — `/games`](#games--games)
   10. [Web Notifications — `/user/notifications`](#web-notifications--usernotifications)
   11. [Reports — `/reports`](#reports--reports)
8. [Schemas](#schemas)
9. [WebSocket-протокол чата](#websocket-протокол-чата)
10. [Rate limits](#rate-limits)
11. [Веб-уведомления — типы и preferences](#веб-уведомления--типы-и-preferences)

---

## Общие правила

- Сервер общается **только JSON**'ом, кроме `multipart/form-data` для загрузки файлов.
- Все даты — **ISO 8601 с таймзоной** (`...Z` или `+00:00`). Серверный пояс — UTC. Pydantic нормализует входящие naive-даты как «недопустимые» — клиент **обязан** слать tz-aware.
- ID активностей, membership, отчётов, нотификаций, сообщений чата — Mongo **ObjectId** в виде строки из 24 hex-символов.
- ID пользователей и тегов — `int`.
- Все `PATCH`-эндпоинты — частичное обновление (`exclude_unset=True`). Шли только изменённые поля.

## Аутентификация и сессии

- **Access token** — JWT (HS256), TTL `ACCESS_TTL_MINUTES` (по умолчанию 30 мин). Шли его в HTTP-заголовке `Authorization: Bearer <token>`.
- **Refresh token** — JWT, выдаётся как `httpOnly` cookie `refresh_token` с `secure`/`samesite=lax`. TTL `REFRESH_TTL_DAYS` (по умолчанию 30 дней).
- **Rotation**: каждый успешный `/user/refresh` инвалидирует старый refresh и выдаёт новый. Старый jti помечается потраченным в Redis.
- Все запросы, кроме `register`/`login`/`refresh`/`/health`/`/docs`/`/games/search` (последний может быть и анонимным), требуют `Authorization` заголовок. WebSocket-чат тоже требует Bearer-токен (см. ниже).

Frontend (web):
- При CORS-запросах **обязательно** ставь `credentials: 'include'`. Если запрашиваешь с другого origin, добавь его в `CORS_ORIGINS`.
- На `401` из-за просроченного access — повтори запрос через `/user/refresh` и retry.

## Авторизация

Роли (`UserRole`):
- `client` — обычный пользователь.
- `moderator` — модератор. Имеет доступ к `/reports/*`, `/users/:id/ban`, `/users/:id/unban`, `/moderation/users/:id`.

В ряде эндпоинтов доступ ограничен ещё и автором ресурса (creator активности, владелец чата). Если запрещено — приходит `403`.

Забаненные пользователи (`is_banned=true`) не могут логиниться (`401`).

## Ошибки и коды статусов

Стандартная форма ошибки:

```json
{ "detail": "Human-readable message" }
```

| Код | Когда | Примеры |
|---|---|---|
| 400 | Бизнес-валидация / некорректные параметры | `Cannot join own activity`, `Invalid activity id`, `Activity is not active` |
| 401 | Нет/истёк/невалидный токен | `Invalid refresh token`, `Incorrect email or password` |
| 403 | Доступ запрещён | `Only the activity creator can manage members`, `Permission denied` |
| 404 | Ресурс не найден | `User not found`, `Activity not found`, `Notification not found` |
| 409 | Конфликт | `Already applied to this activity`, `Email already registered` |
| 422 | Pydantic-валидация payload или политика (пример — `Activity must be scheduled at least 2 hours in advance`, `end_date must be after date`) | |
| 429 | Rate-limit (см. ниже) | заголовок `Retry-After` |
| 503 | Внешний сервис недоступен | `Auth service temporarily unavailable`, `File upload service unavailable`, `Database unavailable` |

422 у FastAPI возвращается с массивом `detail` (по `(loc, msg, type)`), а кастомные 422 в сервисах — со строковым `detail`. Клиент должен поддерживать оба формата.

WebSocket-коды закрытия:
- `4000` — общая ошибка handshake/валидации.
- `4003` — отказ в доступе (нет membership; кик во время сессии).
- `4004` — активность не найдена / не существует.
- `4008` — превышение rate-limit с уровнем больше `MAX_VIOLATIONS_BEFORE_DISCONNECT`.

## Пагинация

Cursor-based по убыванию `_id` MongoDB.

Запрос:
```
GET /activities/feed?limit=10&cursor=652bf6e2c0...
```

Ответ:
```json
{
  "items": [...],
  "next_cursor": "652bf6e2c0...",
  "has_more": true
}
```

Если `next_cursor` пустой — больше страниц нет. Лимиты:
- `/activities/feed`: 1..50, default 10.
- `/activities/{id}/chat/history`: default 50.
- `/user/notifications`: 1..100, default 20.
- `/reports`: 1..100, default 50.
- `/user/activities/:section`, `/user/chats/:section`: 1..100, default 20.
- `/user/activities`, `/user/chats`: `limit_per_section` 1..50, default 10.

## Загрузка файлов

- `PATCH /user/avatar`, `PATCH /user/banner` — `multipart/form-data`, поле `file`.
- Жёстко валидируется содержимое (через PIL декодер). Имя файла/Content-Type клиента **игнорируются** — расширение и MIME-тип объекта в S3 определяются по реальному формату.
- Allowed: JPEG/PNG/GIF/WEBP. Размер ≤ 5 МБ (avatar) / 10 МБ (banner). Defence-in-depth против decompression-bomb (`MAX_IMAGE_PIXELS=25M`).
- Старая S3-объект удаляется после успешной перепривязки. При сбое cleanup задача-компенсация ставится в Celery (`delete_orphan_s3_object`).

---

## Endpoints

### Health

| Метод | Путь | Auth | Описание |
|---|---|---|---|
| GET | `/health` | — | Liveness `{"status":"ok"}` |
| GET | `/health/db` | — | Readiness Postgres |
| GET | `/` | — | `{"project":"Hangout","version":"0.1.0"}` |

### Auth — `/user`

#### `POST /user/register`

Регистрирует нового пользователя.

Request:
```json
{
  "username": "alex_22",
  "email": "alex@example.com",
  "password": "Strong1Password"
}
```

Правила:
- `username`: ≥3 символа, `[a-zA-Z0-9_]+`.
- `password`: ≥8 символов, ≤72 байт UTF-8, минимум 1 заглавная и 1 цифра.

Response 200: `UserResponse` (см. [Schemas](#schemas)).

Возможные ошибки: 400 (email/username занят), 422 (валидация), 429.

#### `POST /user/login`

Request:
```json
{ "email": "alex@example.com", "password": "Strong1Password" }
```

Response 200:
```json
{ "access_token": "<jwt>", "token_type": "bearer" }
```
+ httpOnly cookie `refresh_token`.

Ошибки: 401 (неверные креды), 503 (Redis недоступен).

#### `POST /user/refresh`

Без тела, шлёт refresh через cookie.

Response 200: `{ "access_token": "...", "token_type": "bearer" }` + новая cookie. Старый jti после этого недействителен.

Ошибки: 401, 503.

#### `POST /user/logout`

Отзывает refresh-сессию по jti из cookie. Cookie удаляется.

Response 200: `{ "message": "Successfully logged out" }`.

### Profile — `/user`

| Метод | Путь | Описание |
|---|---|---|
| GET | `/user/me` | Текущий пользователь (UserResponse с presigned avatar/banner). |
| PATCH | `/user/me` | Обновить `username`, `email`, `bio`. |
| PATCH | `/user/password` | Обновить пароль (`old_password`, `new_password`). Инвалидирует все refresh-сессии (bump `session_version`). |
| PATCH | `/user/avatar` | Загрузить аватар (multipart). |
| PATCH | `/user/banner` | Загрузить баннер (multipart). |
| GET | `/user/activities` | Все мои активности по 5 секциям (created/participating/started/ended/archived) — `MyActivitiesResponse`. |
| GET | `/user/activities/{section}` | Курсорный список одной секции (`created`/`participating`/`started`/`ended`/`archived`). |
| GET | `/user/chats` | Сводка по чатам — те же 4 секции, но без `started`. |
| GET | `/user/chats/{section}` | Курсорный список чатов секции. |
| POST | `/user/tags/{tag_name}/favorite` | Toggle тега в избранном. |
| GET | `/user/notification-preferences` | Получить preferences (4 булевых флага). |
| PATCH | `/user/notification-preferences` | Обновить любой набор из 4 флагов. |

### Users & Moderation — `/users`

| Метод | Путь | Auth | Описание |
|---|---|---|---|
| GET | `/users/{user_id}/profile` | client | Публичный профиль — `PublicUserProfileResponse`. |
| POST | `/users/{user_id}/ban` | moderator | Бан с обязательным `reason`, опциональной `duration_days` (если нет — permanent). |
| POST | `/users/{user_id}/unban` | moderator | Снять бан с опциональным `reason`. |

### Moderation helper — `/moderation`

| Метод | Путь | Auth | Описание |
|---|---|---|---|
| GET | `/moderation/users/{user_id}` | moderator | Полный пользовательский профиль модерации — `ModerationUserResponse`. |

### Activities — `/activities`

#### `POST /activities/`

Создать активность.

Request — `ActivityCreate`:
```json
{
  "title": "We urgently need a healer for the raid!",
  "type": "open",
  "format": "online",
  "category": "games",
  "extra_data": {
    "category": "games",
    "game_name": "World of Warcraft",
    "platform": "pc",
    "genre": "MMORPG"
  },
  "description": "Let's go take down the boss. We'll coordinate on Discord.",
  "date": "2026-08-10T18:00:00Z",
  "end_date": null,
  "max_members": 5,
  "tags": ["wow", "mmo", "raid"],
  "location": null
}
```

Правила:
- `date` ≥ now + 2h (валидируется на сервере), tz-aware.
- `end_date` опционально. Если не указано, ставится `date + 2h`.
- `max_members` ∈ [2, 20].
- `tags`: 1..5 уникальных тегов (нормализуются `lowercase`, `#`-префикс срезается).
- `location` обязателен при `format=offline`.
- `extra_data` обязателен **кроме** `category=foods` (там должен быть `null`).
- `extra_data.category` должен совпадать с `category` верхнего уровня.

Response 201: `ActivityResponse`.

#### `GET /activities/feed`

Фид публичных активностей. Параметры:

| Параметр | Тип | Описание |
|---|---|---|
| `limit` | int (1..50) | default 10 |
| `cursor` | str? | курсор |
| `category` | enum? | фильтр по категории |
| `format` | enum? | `online` \| `offline` |
| `tags` | str? | csv тегов, требуется все (`$all`) |
| `date_from` | datetime? | tz-aware |
| `date_to` | datetime? | tz-aware |

Response 200: `ActivityResponseFeed`.

#### `GET /activities/{activity_id}`

Деталь активности.

Response 200: `ActivityResponse`.

#### `PATCH /activities/{activity_id}`

Обновить активность. Доступ — только creator или moderator. Шли только изменённые поля.

Запрещено:
- любые правки в статусах `ended`, `archived`, `canceled` → 400.
- в `started` можно править только `title` и `description` → 400 на остальное.
- `max_members` < `current_members` → 422.
- При смене `date`/`end_date`/`format` сервер дополнительно проверяет 2-часовой буфер от now до start и доступность участников по календарю (conflict service).

Response 200: `ActivityResponse`.

#### `DELETE /activities/{activity_id}`

Отмена активности (soft delete: статус → `canceled`). Уведомления участникам ставятся в Celery с redis-дедупом. Доступ — creator/moderator.

Response 204.

### Membership — `/activities/:id/...`

| Метод | Путь | Описание |
|---|---|---|
| POST | `/activities/{activity_id}/join` | Заявка на участие. Для `open` — сразу `approved`, для `closed` — `pending`. Атомарная резервация места. |
| POST | `/activities/{activity_id}/leave` | Покинуть активность (для approved-участника, не для creator). |
| GET | `/activities/{activity_id}/members` | Список членов. Creator/moderator видят `approved` + `pending`; остальные — только `approved`. |
| GET | `/activities/{activity_id}/members/me` | Моё текущее membership или `null`. По умолчанию возвращает только «живые» memberships (`approved`, `pending`). Чтобы получить любую запись (`left`, `kicked`, `rejected`), передай `?include_inactive=true`. |
| POST | `/activities/{activity_id}/members/{membership_id}/approve` | Одобрить pending. Сначала проверка конфликта календаря, затем atomic `$inc current_members`. |
| POST | `/activities/{activity_id}/members/{membership_id}/reject` | Отклонить pending. |
| POST | `/activities/{activity_id}/members/{membership_id}/kick` | Кикнуть approved. Закрывает WS чата (`code=4003`), декрементит `visited_activities_count`, если уже был учтён. |

Все нотификации этих действий — асинхронно через Celery (`notify_membership_change_task`).

### Chat — `/activities/:id/chat`

#### `GET /activities/{activity_id}/chat/history`

Курсорная история сообщений.

Параметры: `limit` (default 50), `cursor` (`_id` сообщения).

Response 200: `ChatHistoryResponse`.

#### `WS /activities/{activity_id}/chat`

WebSocket-эндпоинт чата. Подробнее — раздел [WebSocket-протокол чата](#websocket-протокол-чата).

### Games — `/games`

#### `GET /games/search?q=...`

Прокси-поиск к RAWG c кэшем в Redis (TTL 2 часа).

Параметры: `q` (≥1 символ; **клиенту рекомендуется ≥2** + debounce 300–500 мс).

Response 200:
```json
{
  "results": [
    {"rawg_id": 4200, "name": "Portal", "slug": "portal", "cover_url": "https://..."}
  ],
  "cached": true
}
```

### Web Notifications — `/user/notifications`

| Метод | Путь | Описание |
|---|---|---|
| GET | `/user/notifications?limit=&cursor=&unread_only=` | Курсорный список web-нотификаций. |
| GET | `/user/notifications/unread-count` | `{ "count": N }`. |
| POST | `/user/notifications/{notification_id}/read` | Пометить прочитанным. |
| POST | `/user/notifications/read-all` | Пометить все прочитанными. Возвращает `{ updated_count }`. |
| DELETE | `/user/notifications/{notification_id}` | Soft-delete (`deleted_at`). |

### Reports — `/reports`

Все эндпоинты, кроме `POST /reports`, требуют роль `moderator`.

| Метод | Путь | Описание |
|---|---|---|
| POST | `/reports` | Создать репорт. Минимум reason 10..1000 симв. + `reported_user_id`. Опционально `activity_id` или `chat_message_id`. |
| GET | `/reports?status=&cursor=&limit=` | Список репортов. Фильтр по `ReportStatus`. |
| POST | `/reports/{report_id}/take` | Модератор «берёт в работу» (`open` → `in_review`). |
| POST | `/reports/{report_id}/resolve` | Резолв с обязательным `resolution`. Может вызвать бан по `ban_user=true` + `ban_reason` (+ optional `ban_duration_days`). |
| POST | `/reports/{report_id}/dismiss` | Отклонить репорт. |
| GET | `/reports/user/{user_id}?cursor=&limit=` | История репортов на/от пользователя. |

---

## Schemas

### `UserResponse`
```ts
{
  id: number,
  username: string,
  avatar: string | null,         // presigned URL
  banner: string | null,         // presigned URL
  email: string,
  bio: string | null,
  created_at: string,            // ISO datetime
  is_banned: boolean,
  user_role: "client" | "moderator",
  created_activities_count: number,
  visited_activities_count: number,
  favorite_tags: { id: number, name: string }[]
}
```

### `PublicUserProfileResponse`
То же, без `email`, `is_banned`, `user_role`.

### `ActivityResponse`
```ts
{
  _id: string,                   // ObjectId
  creator: {
    id: number,
    username: string,
    avatar_key: string | null,
    avatar_url: string | null
  } | null,
  title: string,
  type: "open" | "closed",
  format: "online" | "offline",
  category: "games" | "sport" | "board_games" | "movies" | "foods" | "music" | "anime",
  extra_data: GameDetails | BoardGameDetails | MovieDetails | AnimeDetails | SportDetails | MusicDetails | null,
  description: string,
  date: string,                  // ISO datetime
  end_date: string,
  max_members: number,
  current_members: number,
  status: "active" | "started" | "ended" | "archived" | "canceled" | "completed" | "expired",
  tags: string[],
  location: string | null,
  created_at: string,
  updated_at: string
}
```

### `GameDetails` (один из вариантов `extra_data`)
```ts
{
  category: "games",
  game_name: string,
  platform: "pc" | "playstation" | "xbox" | "nintendo" | "mobile" | "cross-platform",
  genre: string | null,
  game_id: number | null,
  cover_key: string | null,
  cover_status: "pending" | "ready" | "failed",
  cover_url: string | null       // presigned URL когда cover_status="ready"
}
```

Остальные details:
- `BoardGameDetails`: `category="board_games"`, `game_name`, `player_count`, `complexity ∈ {easy,medium,hard}`.
- `MovieDetails`: `category="movies"`, `movie_name`, `genre`, `cinema` (имеет смысл при `format="offline"`).
- `AnimeDetails`: `category="anime"`, `anime_name`, `episode_range`, `genre`.
- `SportDetails`: `category="sport"`, `sport_type`, `skill_level ∈ {beginner,intermediate,advanced}`, `equipment_needed`.
- `MusicDetails`: `category="music"`, `genre`, `role ∈ {listener,perfomer,jam}`.
- `category="foods"`: `extra_data=null`.

### `MembershipResponse`
```ts
{
  _id: string,
  activity_id: string,
  user_id: number,
  status: "pending" | "approved" | "rejected" | "left" | "kicked",
  joined_at: string,
  user_preview: { id: number, username: string, avatar_url: string | null } | null
}
```

### `WebNotificationResponse`
```ts
{
  _id: string,
  type: WebNotificationType,
  title: string,
  body: string,
  data: Record<string, any>,
  priority: "low" | "normal" | "high",
  read_at: string | null,
  created_at: string,
  expires_at: string
}
```

### `ChatMessageResponse`
```ts
{
  _id: string,
  activity_id: string,
  user_id: number,
  username: string,
  avatar_url: string | null,
  content: string,
  message_type: "text" | "system",
  created_at: string
}
```

### `ReportResponse`
```ts
{
  _id: string,
  reporter_id: number,
  reported_user_id: number,
  activity_id: string | null,
  chat_message_id: string | null,
  reason: string,
  status: "open" | "in_review" | "resolved" | "dismissed",
  moderator_id: number | null,
  moderator_notes: string | null,
  resolution: string | null,
  created_at: string,
  updated_at: string,
  taken_at: string | null,
  resolved_at: string | null
}
```

### `NotificationPreferencesResponse`
```ts
{
  user_id: number,
  membership_updates: boolean,
  activity_reminders: boolean,
  tag_subscriptions: boolean,
  report_updates: boolean
}
```

### `GameSearchResponse`
```ts
{
  results: { rawg_id: number, name: string, slug: string, cover_url: string | null }[],
  cached: boolean
}
```

### `ModerationUserResponse`
Полный профиль для модератора: `id`, `username`, `email`, `avatar`, `banner`, `bio`, `user_role`, `is_active`, `is_banned`, `ban_reason`, `banned_at`, `banned_until`, `banned_by_id`, `unban_reason`, `unbanned_at`, `unbanned_by_id`, `created_at`.

---

## WebSocket-протокол чата

### Установка соединения

```
ws(s)://<host>/activities/{activity_id}/chat
Authorization: Bearer <access_token>      // часть handshake-заголовков
```

Сервер до `accept()` проверяет:
- валидность токена,
- что активность существует,
- что пользователь — creator/approved-member и не забанен.

Закрытие до accept:
- `4004` — активность не найдена/нет доступа по бизнес-правилам (404/400 в сервисе).
- `4003` — нет прав (403).
- `4000` — прочие.

### Сообщения сервера

Все исходящие — `WebSocketEnvelope`:
```json
{ "event": "message" | "system" | "member_count" | "error", "data": {...} }
```

- `event="message"`, `data=ChatMessageResponse` — новое сообщение.
- `event="system"`, `data={"content":"...","type":"join"|"leave"|"kicked"}`.
- `event="member_count"`, `data={"online_count": N}`.
- `event="error"`, `data={"detail":"..."}`.

### Сообщения клиента

```json
{ "event": "message", "data": { "content": "Hello!" } }
```

`data.content` валидируется как `ClientChatMessage`: `min_length=1, max_length=2000`. Перед проверкой длины сервер делает Unicode NFC-нормализацию, удаляет невидимые символы (`U+200B`, `U+200C`, `U+200D`, `U+FEFF`, `U+2060`, `U+180E`) и `.strip()`. Любой другой `event` → `error`. То есть клиенту не нужно нормализовывать самому, но и нет смысла слать «пустые» сообщения из ZWJ.

### Rate-limit чата

См. `ws_rate_limit.py`. После N нарушений (`MAX_VIOLATIONS_BEFORE_DISCONNECT`) — сервер закрывает сокет с `4008`. До этого — каждый отдельный лишний пакет отдаёт `error`.

### Кик во время сессии

Когда другой клиент кикает пользователя, сервер дополнительно закроет его WS с `code=4003`, `reason="Kicked from activity"`. Клиент должен корректно отрабатывать эту причину (показать сообщение и не пытаться немедленно переподключиться).

---

## Rate limits

Все лимиты — Redis-based, sliding window. Возврат `429` с `Retry-After`.

| Эндпоинт | Окно | Лимит (по умолчанию) | Конфиг |
|---|---|---|---|
| `POST /user/register` | 60s по IP | 3 | `RATE_LIMIT_REGISTER_*` |
| `POST /user/login` | 60s по IP + email | 5 | `RATE_LIMIT_LOGIN_*` |
| `POST /user/refresh` | 60s по IP + user | 10 | `RATE_LIMIT_REFRESH_*` |
| `PATCH /user/password` | 60s по IP + user | 5 | `RATE_LIMIT_PASSWORD_UPDATE_*` |
| `PATCH /user/avatar` / `banner` | 300s по IP + user | 10 | `RATE_LIMIT_UPLOAD_IMAGE_*` |
| `POST /users/:id/ban` / `unban` | 60s по IP + moderator | 20 | `RATE_LIMIT_MODERATION_*` |

WebSocket-чат имеет собственный rate-limiter по сообщениям (отдельный от HTTP-лимитов).

---

## Веб-уведомления — типы и preferences

`WebNotificationType` (значение → когда):


| type | Когда | Управляется preferences |
|---|---|---|
| `membership_request` | Кто-то подал заявку на закрытую активность | `membership_updates` |
| `membership_approved` | Заявка пользователя одобрена | `membership_updates` |
| `membership_rejected` | Заявка отклонена | `membership_updates` |
| `member_kicked` | Участника кикнули | **mandatory** (нельзя отключить) |
| `activity_reminder` | Активность скоро начнётся (~2 ч) | `activity_reminders` |
| `activity_canceled` | Создатель отменил активность | **mandatory** |
| `tag_match` | Новая активность подходит подписанным тегам | `tag_subscriptions` |
| `report_resolved` | Репорт разрешён модератором | **mandatory** |
| `report_dismissed` | Репорт отклонён модератором | **mandatory** |
| `system` | Системное сообщение | **mandatory** |

Mandatory-типы игнорируют `NotificationPreferences` (это карательные/безопасные оповещения, которые пользователь не должен пропустить).

Preferences хранятся в Postgres (`notification_preferences` table). Клиент тянет/обновляет через `/user/notification-preferences`.

---

## Чек-лист для интеграции клиента

1. Привязать CORS-origin в `.env`. Использовать `credentials: 'include'`.
2. Реализовать access-token interceptor + retry через `/user/refresh` на 401.
3. Для запросов с tz-aware датами форматировать через `Date.toISOString()`.
4. Для всех списков — поддержать infinite scroll по `next_cursor`.
5. На загрузке аватара/баннера не доверять собственному content-type, сервер всё равно проверяет содержимое.
6. WS-чат: handle `code=4003` (кик) явно — не reconnect.
7. Для модератора — отдельные ветки UI на `/reports`, `/users/:id/ban|unban`, `/moderation/users/:id`.
8. Web-уведомления — поллинг `/user/notifications/unread-count` каждые 30–60 c (или WebSocket-расширение в будущем).