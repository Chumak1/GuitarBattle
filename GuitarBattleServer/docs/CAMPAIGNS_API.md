# Campaigns API ("Tower riffs")

A campaign is an administrator-authored run: a name, a **default** bot
difficulty, and an ordered list of songs. Every stage may override the default
with its own bot difficulty. The number of stages equals the number of songs in
the list, and there is no limit on the number of campaigns.

Migrations: **`0026_campaigns`**, **`0028_campaign_song_bot_level`**,
**`0029_character_unlocks`** (reward character, per-user progress and character
collection), **`0034_campaign_cover`** (cover image URL and description),
**`0038_campaign_access`** (publication flag and the tester access list) and
**`0039_campaign_elite`** (elite catalogue flag).

## Data model

| Table | Columns |
|---|---|
| `campaigns` | `id UUID PK`, `name varchar(120) NOT NULL UNIQUE`, `bot_level smallint NOT NULL CHECK 0..2`, `reward_character_id UUID NULL FK ui_characters(id) ON DELETE SET NULL`, `reward_condition varchar(200) NULL`, `cover_image_url varchar(500) NULL`, `description varchar(400) NULL`, `is_published boolean NOT NULL DEFAULT false`, `is_elite boolean NOT NULL DEFAULT false`, `created_at`, `updated_at` |
| `campaign_songs` | `id UUID PK`, `campaign_id UUID FK campaigns(id) ON DELETE CASCADE`, `song_id UUID FK songs(id) ON DELETE CASCADE`, `position int NOT NULL CHECK >= 0`, `bot_level smallint NULL CHECK 0..2`, `UNIQUE(campaign_id, song_id)`, `UNIQUE(campaign_id, position)`, indexes on `campaign_id` and `song_id` |
| `campaign_access` | `id UUID PK`, `campaign_id UUID FK campaigns(id) ON DELETE CASCADE`, `user_id UUID FK users(id) ON DELETE CASCADE`, `created_at timestamptz NOT NULL`, `UNIQUE(campaign_id, user_id)`, indexes on `campaign_id` and `user_id` |
| `user_characters` | `user_id UUID FK users(id) ON DELETE CASCADE`, `character_id UUID FK ui_characters(id) ON DELETE CASCADE`, `unlocked_at timestamptz NOT NULL`, `source_campaign_id UUID NULL FK campaigns(id) ON DELETE SET NULL`, PK `(user_id, character_id)` |
| `user_campaign_progress` | `user_id UUID FK users(id) ON DELETE CASCADE`, `campaign_id UUID FK campaigns(id) ON DELETE CASCADE`, `best_stage int NOT NULL DEFAULT 0 CHECK >= 0`, `completed_at timestamptz NULL`, `updated_at timestamptz NOT NULL`, PK `(user_id, campaign_id)` |

`bot_level`: `0` = EASY, `1` = NORMAL, `2` = HARD. The admin UI shows those
labels; the desktop client receives the number.

`campaigns.bot_level` is the **default** used for newly added stages and the
fallback when `campaign_songs.bot_level` is `NULL`. Migration `0028` backfilled
every existing stage with its campaign's level, so towers created before the
migration kept exactly the behaviour they had.

`position` is 0-based. The order of the request list becomes `position` 0, 1, 2…

## Campaign JSON

Both the public and the admin endpoints return the same object:

```json
{
  "id": "3f0c2b42-6a1e-4d3e-9b9c-0f1a2b3c4d5e",
  "name": "Tower riffs",
  "bot_level": 1,
  "song_count": 2,
  "songs": [
    {
      "song_id": "8e7d6c5b-4a39-4827-9615-0413f2e1d0c9",
      "slug": "first-song",
      "title": "First Song",
      "difficulty": 3,
      "is_published": true,
      "position": 0,
      "bot_level": 0
    },
    {
      "song_id": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
      "slug": "second-song",
      "title": "Second Song",
      "difficulty": 4,
      "is_published": true,
      "position": 1,
      "bot_level": 2
    }
  ],
  "reward_character_id": 12,
  "reward_character_name": "Jackson",
  "reward_condition": "Complete Jackson Tower",
  "cover_image_url": "/media/campaigns/cover-4a1b2c3d-....png",
  "description": "Three stages of riffs, from warm-up to the Jackson solo.",
  "is_elite": false,
  "created_at": "2026-11-09T10:00:00Z",
  "updated_at": "2026-11-09T10:05:00Z"
}
```

List responses wrap the items: `{ "items": [ ... ] }`. The **public** object has
exactly the fields above; the admin object adds `is_published`, `status`,
`access_count` and `access_users` (see
[Publication and test access](#publication-and-test-access)).

Notes:

- `song_count` is `len(songs)`. For the **public** endpoint that counts only
  published stages; for the admin endpoint it counts every configured stage.
- `songs` is always sorted by `position` (ascending, 0-based).
- `songs[].bot_level` is the **effective** level: the stored per-stage value,
  or `campaigns.bot_level` when the stage has none. Always `0..2`.
- An explicit `position` is not sent by the client; it is assigned by the
  server from the request order.
- `reward_character_id` is the **public integer** character id on the public
  endpoint and the internal UUID on the admin endpoint
  (`AdminCampaignItem`). `reward_character_name` is the display name;
  `reward_condition` is the administrator text or the derived
  `Complete <campaign name>`. All three are `null` when the tower rewards
  nothing. They are additive: an older client ignores them.
- `is_elite` (migration `0039`) is an additive **presentation** flag. The public
  catalogue lists elite towers first, and the admin list shows an `ELITE`
  badge. It never changes who may see the tower: the publication/access rules
  below still apply.

## Elite towers

Added by migration **`0039_campaign_elite`**. `campaigns.is_elite` defaults to
`false`; the migration leaves every existing tower regular.

- `GET /campaigns` sorts **elite first**; inside the elite and the regular group
  the previous order is kept (`name`, then `id`), so the listing is stable.
- Visibility is independent: an elite **draft** stays hidden, an elite **test**
  tower stays restricted to its access list, and an elite **published** tower
  with an empty list is public like any other.
- Administrators set it on create (`is_elite`) and switch it with
  `PATCH /admin/campaigns/{id}` (`{"is_elite": true|false}`). An explicit `null`
  is **422**, exactly like `is_published`.
- The admin SPA saves the switch immediately and rolls it back when the request
  fails.

## Publication and test access

Added by migration **`0038_campaign_access`**. Every campaign carries
`is_published`; new towers are created **unpublished** and the migration marked
all existing towers published, so nothing disappeared from production.

The administrator-facing status is derived from two facts (nothing is stored
twice):

| `is_published` | `campaign_access` rows | `status` | Who can see/play it |
|---|---|---|---|
| `false` | any | `draft` | only administrators |
| `true` | 0 | `published` | everyone, anonymous included |
| `true` | ≥ 1 | `test` | only the listed accounts (and administrators) |

Rules:

- **No caching.** A flag or access change applies to the very next request.
- `GET /campaigns` accepts an **optional** Bearer token. With a valid token the
  response also contains the *test* towers the account is listed for; without a
  token (or with an expired/broken one — treated as anonymous, never 401) only
  published towers with an empty access list are returned.
- Every other game endpoint (`GET /campaigns/progress`,
  `POST /campaigns/{id}/progress`, `POST /campaigns/{id}/reset`,
  `POST /campaigns/{id}/stages/{position}/result`) applies the same rule and
  answers **404** for an inaccessible tower — the same answer as for an unknown
  id — so a closed tower cannot be probed. `GET /campaigns/progress` simply
  omits it.
- An **administrator** bypasses the filter on both the admin and the game
  endpoints: a draft can be previewed and played before it is handed to testers.
- The public payload never reveals `is_published`, the tester list or the
  derived `status`; it only carries the additive `is_elite` flag (migration
  `0039`), which an older client ignores.

Admin representation:

```json
{
  "id": "...",
  "name": "Tower riff",
  "is_published": true,
  "status": "test",
  "access_count": 2,
  "access_users": [
    {"id": "...", "username": "tester", "display_name": "Tester", "avatar": null}
  ],
  "song_count": 3,
  "published_song_count": 1
}
```

`access_users` is filled by the single-tower admin responses
(`GET /admin/campaigns/{id}`, `PATCH`, `PUT .../songs`, cover and access
changes) and is `null` in `GET /admin/campaigns`, where only `access_count` is
loaded (one grouped query, no N+1).

`published_song_count` (additive) is the number of **stages a player would get**:
configured stages whose song is published, not archived and not a tester-only
test song — the same rule the public list uses. `song_count` counts every
configured stage, so `published_song_count == 0` while `song_count > 0` means the
tower is configured but invisible: `GET /campaigns` drops a tower without a
single published stage, for its testers included. The admin editor uses it to
warn ("башня скрыта") and the list row shows it as `опубликовано: N`. It is
computed for the whole collection in one pass over the eagerly loaded rows plus
one `test_song_ids()` query, so the list stays free of N+1 queries.

## Character unlocks

A character is owned when it is a *starter* (`ui_characters.is_starter`, set for
`Ray` and `Luna`) or when a `user_characters` row exists. Registration inserts
the starter rows explicitly; migration `0029` backfills every existing account
with the starters and with the character it already had selected, so no profile
loses its choice when ownership starts being enforced.

`GET /api/v1/characters` accepts an **optional** Bearer token and additionally
returns, per character:

| Field | Meaning |
|---|---|
| `unlocked` | the requesting player may select it; anonymous requests see only starters as unlocked |
| `unlock_campaign_id` | public UUID of the tower that rewards it, if any |
| `unlock_campaign_name` | the tower name |
| `unlock_condition` | custom administrator text or `Complete <campaign name>` |

`PATCH /api/v1/auth/me` rejects a character the player does not own with
**422 `{"detail":"Character is locked"}`**. An unknown id keeps
`Unknown character_id`; `character_id: null` still clears the selection.

## Progress and rewards

### `GET /api/v1/campaigns/progress`

Bearer. Server-side progress of the signed-in player:

```json
{"items": [{"campaign_id": "...", "best_stage": 1, "stage_count": 3, "completed": false}]}
```

`stage_count` counts **published** stages only (the same list the client plays).
`best_stage` is the stage of the **current run** (`0..stage_count`), i.e.
`user_campaign_progress.best_stage % stage_count`; the value `stage_count`
means the run is finished. `completed` is history and stays `true` after a
tower has been cleared once, even when a new run is on stage 0.

### `POST /api/v1/campaigns/{campaign_id}/progress`

Bearer, body `{"best_stage": <int >= 0>}`. `extra="forbid"`: a `character_id`
or any other field is **422**. The server:

1. clamps the value to the published stage count;
2. stores `max(existing, incoming)` (progress never decreases);
3. sets `completed_at` when the final published stage is cleared;
4. grants `campaigns.reward_character_id` idempotently
   (`ON CONFLICT DO NOTHING`, `source_campaign_id` = this tower).

Response:

```json
{
  "campaign_id": "...",
  "best_stage": 3,
  "stage_count": 3,
  "completed": true,
  "unlocked_character": {"id": 12, "name": "Jackson", "sheet_url": "/media/characters/....png"},
  "already_owned": false
}
```

- `unlocked_character` is filled **only on the transition to completion** and
  only when the reward was newly granted;
- if the reward was already owned, it is `null` and `already_owned` is `true`;
- a tower without `reward_character_id` completes with a `null` unlock;
- replaying a completed tower grants nothing twice.

The client cannot request a specific unlock: it only reports how many stages it
cleared, and the server decides whether the tower is finished and which
character (if any) is granted. A client that sends a forged `best_stage` only
marks its own progress; the reward still comes from the tower configuration.
The stored counter is monotonic and clamped to the published stage count; the
answer shows the current run (`displayed_stage`), so a report of `3` on a
3-stage tower answers `best_stage: 3, completed: true`.

### `POST /api/v1/campaigns/{campaign_id}/reset`

Bearer, no body. The client's **RESET** button now starts a new run on the
server: the raw `user_campaign_progress.best_stage` counter is set back to `0`,
so the next reported stage is `0` again.

* `completed_at` and `completion_count` are **kept** (history and the repeat XP
  factor); the server never re-grants a reward.
* No XP or rating changes, and there is no body to send.
* Idempotent: a second call returns the same answer. A player who never played
  the tower gets no progress row.
* Unknown campaign → `404`; anonymous → `401`.

Response (`CampaignProgressResult`):

```json
{
  "campaign_id": "...",
  "best_stage": 0,
  "stage_count": 3,
  "completed": true,
  "unlocked_character": null,
  "already_owned": false
}
```

`completed` mirrors the kept `completed_at`; `stage_count` is the current
number of published stages.

## Public endpoint

### `GET /api/v1/campaigns`

Bearer **optional**. Returns `{ "items": [Campaign, ...] }`.

- Only **published** songs (`is_published = true`) are included.
- Only towers the caller may play: published, and either with an empty
  `campaign_access` list or with the caller on it. The token is optional; the
  client sends it when a player is signed in and then also receives its test
  towers.
- Campaigns are ordered by `is_elite` (elite first), then by `name`, then by
  `id` as a stable tie-breaker.
- **Decision:** a campaign whose published-song list is empty is **omitted**
  from the public response. It stays visible in the admin panel and reappears
  automatically when one of its songs is published again.

## Admin endpoints

All require `Authorization: Bearer <access_token>` of a user with
`is_admin = true` (the same `require_admin` dependency as `/admin/songs`).
Anonymous → 401, non-admin → 403.

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/v1/admin/campaigns` | — | `{items: [Campaign]}` (all stages, including drafts; `access_users: null`) |
| POST | `/api/v1/admin/campaigns` | `{name, bot_level, reward_character_id?, reward_condition?, description?, is_published?, is_elite?}` | 201 `Campaign` (empty song list, draft unless `is_published: true`); 422 unknown reward character |
| GET | `/api/v1/admin/campaigns/{id}` | — | `Campaign` with `access_users`; 404 unknown |
| PATCH | `/api/v1/admin/campaigns/{id}` | `{name?, bot_level?, reward_character_id?, reward_condition?, description?, is_published?, is_elite?}` | `Campaign`; 404 unknown; 409 duplicate name; 422 null/out-of-range/unknown reward |
| DELETE | `/api/v1/admin/campaigns/{id}` | — | 204; 404 unknown |
| POST | `/api/v1/admin/campaigns/{id}/cover` | multipart `file` (PNG/JPEG/WebP) | 201 `Campaign` with the new `cover_image_url`; 415 unsupported type; 413 over 2 MiB |
| DELETE | `/api/v1/admin/campaigns/{id}/cover` | — | `Campaign` with `cover_image_url: null` |
| PUT | `/api/v1/admin/campaigns/{id}/songs` | `{songs: [{song_id, bot_level?}]}` **или** legacy `{song_ids: [uuid, ...]}` | `Campaign` after the atomic replacement; 404 unknown campaign/song; 422 duplicate ids, out-of-range level, both/neither shape |
| PATCH | `/api/v1/admin/campaigns/{id}/songs/{song_id}` | `{bot_level: 0..2}` | `Campaign`; 404 unknown campaign or a song that is not a stage; 422 out-of-range level |
| POST | `/api/v1/admin/campaigns/{id}/access` | `{user_ids: [uuid, ...]}` (≤ 500) | `Campaign` with the updated `access_users`; 404 unknown campaign **or** unknown user id (nothing is written) |
| DELETE | `/api/v1/admin/campaigns/{id}/access/{user_id}` | — | `Campaign` with the updated list; 404 when the account is not listed |
| GET | `/api/v1/admin/users?search=&limit=` | — | `{items: [{id, username, display_name, avatar}]}` for the access picker |

### Tester access

`POST .../access` is **idempotent**: ids already in the list are skipped, an
empty `user_ids` is a no-op that answers the current payload, and a retried
request is safe. Validation happens before any write, so one unknown id rejects
the whole batch with `404 {"detail": "Unknown user ids: ..."}`. The unique
constraint `(campaign_id, user_id)` also makes two concurrent administrators
resolve to the stored list. `DELETE` removes one grant; a user who is not listed
is **404**. Removing the last tester turns a published tower back into a public
one.

`GET /admin/users?search=` is the player picker: case-insensitive substring
match over login, display name **and** email, ordered by login, at most
`limit` (default 10, max 50) rows. Only identifiers are returned — the email is
searchable but never echoed, so personal data stays in
`GET /admin/statistics/users`, which is the place that already exposes it.
Anonymous → 401, non-admin → 403.

### Cover image

Uploads are validated by the **file signature** (PNG, JPEG or WebP), never by
the client `content_type`; any other type is **415** and a file over
`MAX_CAMPAIGN_COVER_BYTES` (default 2 MiB) is **413** before anything is
written. The file is stored under `CAMPAIGN_MEDIA_DIR` (default
`/data/landing_media/campaigns`, inside the landing media volume) and published
as an origin-relative URL: `cover_image_url = "/media/campaigns/cover-<uuid>.<ext>"`.
The desktop client downloads `ApiClient::serverOrigin + cover_image_url`.

Every upload gets a new uuid name, so replacing a cover returns a **new URL**
(clients cache by URL) and the previous file is deleted after the new URL is
committed. `DELETE .../cover` removes the file and clears the column; both
routes are idempotent. Deleting a campaign also removes its cover file.
`description` is trimmed; an empty string (or `null`) clears it, more than 400
characters is **422**. The cover has no JSON request field: it is set only by
the upload route.

### Name uniqueness

`campaigns.name` is unique in the database. The API additionally compares names
case-insensitively, so `Tower riffs` and `tower RIFFS` are the same campaign and
the second attempt returns **409 `Campaign name already exists`**. Names are
trimmed; an all-space name is rejected with 422.

### Replacing the ordered list

`PUT /admin/campaigns/{id}/songs` replaces the whole list in one transaction.
Exactly one of two shapes must be sent; sending both or neither is **422**.

Per-stage form (current):

```json
{"songs": [{"song_id": "...", "bot_level": 0}, {"song_id": "...", "bot_level": 2}]}
```

- array order = stage order (`songs[0]` is position `0`);
- an omitted/`null` `bot_level` stores `NULL`, i.e. "use the campaign
  default";
- an explicit `bot_level` outside `0..2` → **422**;

Legacy form (older admin pages):

```json
{"song_ids": ["...", "..."]}
```

- the per-stage level of a song that is already in the campaign is preserved
  (matched by `song_id`);
- a newly added song is stored with `NULL`, i.e. the campaign default;

Common rules:

- duplicates (same UUID twice) → **422**, the previous list is unchanged;
- an unknown song UUID → **404**, the previous list is unchanged;
- `{"songs": []}` / `{"song_ids": []}` clears the campaign; it stays in the
  admin list and disappears from the public list;
- the campaign's `updated_at` is bumped.

The endpoint validates everything **before** deleting the old rows, so a
rejected request never loses the configured stages.

### Changing one stage's level

`PATCH /admin/campaigns/{id}/songs/{song_id}` with `{"bot_level": 0|1|2}`
changes a single stage in place: the order, positions and every other stage are
untouched, and `campaigns.updated_at` is bumped. A `song_id` that is not a stage
of that campaign returns **404**; an out-of-range level returns **422**. The
admin SPA uses the extended `PUT` for `SAVE`; this endpoint exists for small
targeted updates.

## Deletion rules

- Deleting a campaign cascades to `campaign_songs`.
- Permanently deleting a song (`DELETE /admin/songs/{id}?permanent=true`, only
  possible while no player result references it) cascades to its
  `campaign_songs` rows. Archiving a song keeps the stage; the public endpoint
  filters it out because archived songs are unpublished.

## Admin SPA

Tab «КАМПАНИИ / TOWER RIFFS» (`app/static/admin/admin-campaigns.js`, panel
`#sectionCampaigns`):

- create form: name + default bot difficulty (`EASY` / `NORMAL` / `HARD`,
  submitted as `0` / `1` / `2`); new towers are created as **drafts**;
- list table: name, status badge (`Черновик` / `Тестовая` / `Опубликована`),
  tester count, default bot difficulty, song count, edit/delete;
- editor: name, default bot difficulty (`Сложность по умолчанию` — applies to
  new stages), optional `Описание` (textarea, `PATCH` `description`, empty
  clears it), cover block (thumbnail preview or a placeholder, file input,
  `Загрузить обложку` → `POST .../cover`, `Удалить обложку` → `DELETE .../cover`;
  a client-side 2 MiB check rejects oversized files before upload and every
  upload returns a new URL, so the preview reloads), reward character
  (`Персонаж-награда`, options from
  `GET /admin/ui-levels`, internal UUID plus `— без награды —`), optional
  `Условие разблокировки` (empty = derived `Complete <name>`; the placeholder
  shows it), song picker from
  `GET /admin/songs?limit=200&offset=0&archived=false` (title — slug · Dn),
  `ADD`, ordered list with a per-stage `EASY`/`NORMAL`/`HARD` select and
  up/down/remove, `SAVE` (`PATCH` metadata + reward + description when changed
  + `PUT` songs with the per-stage levels in the current order) and `DELETE`
  campaign.
- **publication block** (`Публикация`): a `Опубликована` switch, the derived
  status badge and the tester counter. The switch is an **immediate** action —
  `PATCH {is_published}` on change, like the cover buttons, and never mixed with
  the unsaved `SAVE` fields. A rejected request restores the switch.
- **elite switch** (`Элитная башня`) in the same block: `PATCH {is_elite}` on
  change, also immediate and also restored when the request fails. The list row
  shows a bright `ELITE` badge next to the status badge; the switch does not
  alter the status or the tester list.
- **access block** (`Пользователи с доступом`): a debounced (300 ms, ≥ 2
  characters) search field calling `GET /admin/users?search=`, a result row per
  found account with `Добавить` (`POST .../access`), the current list with
  `Удалить` (`DELETE .../access/{user_id}`), a `Выбрано: N` counter and the hint
  that an empty list means "everyone after publication". Every change is
  immediate and the editor re-renders from the response, so the badge always
  matches the server.
- the list row shows the reward character name under the campaign name.

`GET /admin/songs` accepts `limit` up to **200** (raised from 100 for this
picker; this only widens the accepted range).

## Battle stage results (client 1.8.0+, migration 0030)

`POST /api/v1/campaigns/{campaign_id}/stages/{position}/result` (Bearer) is the
authoritative Battle reward path:

```json
{"run_id": "UUID", "won": true, "score_points": 400, "accuracy_percent": 100.0,
 "perfect_count": 200, "great_count": 0, "good_count": 0, "miss_count": 0,
 "completion_percent": 33.3333, "notes_total": 600, "notes_played": 200}
```

Response: `run_id`, `already_processed`, `won`, `stage_count`, `best_stage`,
`completed`, `score_points`, `normalized_score`, `completion_percent`,
`xp_earned`, `xp_breakdown`, `xp_total`, `level`, `level_up`, `pb_improved`,
`repeat_factor`, `unlocked_character`.

* `position == best_stage % stage_count` (a finished tower starts its next run
  at stage 0); otherwise `409 stage_not_current`. No published stages → `409
  no_stages`. Unknown campaign → 404. The response reports the same value
  (`displayed_stage`), so replayed stages never look like a finished tower.
* `(user_id, run_id)` is unique: retrying the same run returns the stored row
  with `already_processed=true`, without XP or progress changes.
* A loss stores the run (and `normalized_score`) but awards nothing and resets
  the run: `best_stage` becomes `0`, so the next attempt starts at the first
  stage. `completed_at` and `completion_count` are history/anti-farm data and
  are kept.
* XP uses the unchanged solo formula and the tower repeat factor of
  `user_campaign_progress.completion_count`; see `docs/REWARDS_API.md` and
  `GET /api/v1/gameplay/rules`.
* `completion_count` is the number of full completions (backfilled to 1 for
  towers completed before migration 0030), so a replayed tower already starts on
  the 50% slot.
* `POST /campaigns/{id}/progress` is unchanged and still used for local-progress
  sync; it never awards XP.
