# HY3D Studio — инструкция для внешнего агента

API v1. Базовый URL: **https://api.example.com**

Наружу открыт только `/api/v1/*`. UI и остальные пути закрыты (`404`).
Работать только по HTTPS.

## 1. Доступ

- **API key** (заголовок `X-API-Key` или `Authorization: Bearer`):
  `<HY3D_API_KEY>`
- **Webhook secret** (только для проверки HMAC входящих callback/upload):
  `<HY3D_WEBHOOK_SECRET>`

API key даёт полный доступ: создание генераций, чтение статусов, скачивание,
ACK/удаление. Не публиковать в открытых каналах.

Для bash-примеров ниже:

```bash
export HY3D_API_KEY='<HY3D_API_KEY>'
export HY3D_WEBHOOK_SECRET='<HY3D_WEBHOOK_SECRET>'
export HY3D_API_BASE='https://api.example.com'
```

Все запросы к `/api/v1/*` требуют:

```http
X-API-Key: <HY3D_API_KEY>
```

## 2. Что умеет сервис

1. Принимает **текстовый промпт** (SDXL генерирует картинку и запускает полный
   пайплайн: 6 видов → выбор 4 → 3D-форма → PBR-текстуры).
2. Принимает **ZIP с 4 видами** (`front`/`left`/`back`/`right`) — shape-only,
   без текстур; быстрее. Также принимает **одну картинку** — полный пайплайн.
3. Отдаёт **прогресс** по генерации (опционально).
4. Отправляет **webhook** о завершении и/или сам загружает ZIP-результат на
   указанный `result_upload_url`.
5. Отдаёт готовый **ZIP** по `/download` и принимает **ACK** (после него
   результат удаляется).

## 3. Сценарий работы

Шаги 1 и 2 — альтернативные способы запуска (текст ИЛИ картинка/ZIP). Далее
идёт опциональный контроль прогресса, получение результата и ACK.

### Шаг 1. Запуск по тексту

```bash
curl -sS -X POST "$HY3D_API_BASE/api/v1/jobs/text" \
  -H "X-API-Key: $HY3D_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "prompt": "a small blue ceramic teapot",
    "callback_url": "https://agent.example.com/hy3d/callback",
    "result_upload_url": "https://agent.example.com/hy3d/upload"
  }'
```

Ответ:

```json
{"job_id": "abc123def456", "status": "queued"}
```

`prompt` — пустой/длиннее 2000 символов отклоняется (400). Промпт лучше
писать по-английски (SDXL англоязычная).

### Шаг 2. Запуск по ZIP (shape-only)

ZIP должен содержать изображения с именами `front.*`, `left.*`, `back.*`,
`right.*` (`.png`/`.jpg`/`.jpeg`/`.webp`; можно в подпапках).

```bash
curl -sS -X POST "$HY3D_API_BASE/api/v1/jobs/shape" \
  -H "X-API-Key: $HY3D_API_KEY" \
  -F "file=@views.zip" \
  -F "callback_url=https://agent.example.com/hy3d/callback" \
  -F "result_upload_url=https://agent.example.com/hy3d/upload"
```

Этот эндпоинт делает **только 3D-форму** (`shape.glb`), без Paint и текстур.
Нужна текстурированная модель из одной картинки — используй
`POST /api/v1/jobs/image` (multipart, поле `file`):

```bash
curl -sS -X POST "$HY3D_API_BASE/api/v1/jobs/image" \
  -H "X-API-Key: $HY3D_API_KEY" \
  -F "file=@object.png" \
  -F "callback_url=https://agent.example.com/hy3d/callback" \
  -F "result_upload_url=https://agent.example.com/hy3d/upload"
```

Альтернатива уведомлениям — опрос (`callback_url` не задан): тогда иди в шаг 3.

### Параметры генерации (опционально)

Полный справочник параметров, допустимых значений и официальных источников:
[PARAMETERS.md](./PARAMETERS.md). По умолчанию используются:

```text
num_views=6, azimuth_deg=[0,45,90,180,270,315], view_indices=[0,2,3,4],
shift_mode="interpolated", shift_scale=8.0, guidance_scale=7.0,
num_inference_steps=40, background_color="#FFFFFF", object_scale=0.65,
front_view=true
```

Переопределить можно только нужные поля. Для текста `generation` — это
JSON-объект в теле запроса:

```bash
curl -sS -X POST "$HY3D_API_BASE/api/v1/jobs/text" \
  -H "X-API-Key: $HY3D_API_KEY" -H "Content-Type: application/json" \
  -d '{"prompt":"a wooden barrel","generation":{"guidance_scale":5.0,"num_inference_steps":30}}'
```

Для картинки `generation` — multipart-поле со строкой JSON:

```bash
curl -sS -X POST "$HY3D_API_BASE/api/v1/jobs/image" \
  -H "X-API-Key: $HY3D_API_KEY" \
  -F "file=@object.png" \
  -F 'generation={"guidance_scale":5.0}'
```

Неизвестные поля и несовместимые комбинации возвращают `422`. `shape-only`
параметр `generation` не поддерживает (тоже `422`).

### Шаг 3. Проверка прогресса (опционально)

```bash
curl -sS -H "X-API-Key: $HY3D_API_KEY" \
  "$HY3D_API_BASE/api/v1/jobs/$JOB/progress?wait=20"
```

`?wait=N` (0–30 с) — long-poll: ответ возвращается сразу при изменении
статуса/стадии/прогресса, иначе через N секунд. Это дешевле, чем частый опрос.

Что смотреть:

| Поле | Смысл |
|---|---|
| `status` | `queued` → `running` → `done` / `failed` (после ACK — `delivered`) |
| `stage` | `queued`, `text`, `prep`, `views`, `views_split`, `shape`, `paint`, `done` |
| `stage_progress` | прогресс текущей стадии: `{current, total, percent}` или `null` |
| `stalled` | `true` — стадия превысила таймаут или процесс стадии умер; признак зависания |
| `waiting_reason` | почему ещё нет прогресса: `queued: ...` / `starting: ...` / `null` |
| `log_available` | есть ли вывод в логе текущей стадии |
| `stage_elapsed_seconds` | сколько идёт текущая стадия (после завершения заморожено) |
| `job_elapsed_seconds` | общее время джоба |
| `log_tail` | последние строки лога (может быть пустым у queued — это нормально) |

**Не считай пустой `log_tail` зависанием.** Пока джоб в очереди/стартует, лога
нет. Признак проблемы — `stalled: true`. Завершение — `status` в
`done`/`failed`. Не опрашивай чаще раза в 10–20 секунд (или используй
`?wait=20`).

Полный статус (включая `progress` и `download_url` при завершении):

```bash
curl -sS -H "X-API-Key: $HY3D_API_KEY" "$HY3D_API_BASE/api/v1/jobs/$JOB"
```

Очередь:

```bash
curl -sS -H "X-API-Key: $HY3D_API_KEY" "$HY3D_API_BASE/api/v1/queue"
# {"full_queue":0,"shape_queue":0,"active_jobs":0,"shape_workers":2,"batch_size":1}
```

### Шаг 4. Уведомление о завершении

Если при создании передан `callback_url`, сервер после завершения
(`done` или `failed`) делает POST JSON на этот URL (до 3 попыток). Заголовки:

```http
Content-Type: application/json
X-HY3D-Event: job.completed | job.failed
X-HY3D-Job-Id: <job_id>
X-HY3D-Signature: sha256=<HMAC-SHA256 по сырому телу запроса, ключ = HY3D_WEBHOOK_SECRET>
```

Пример тела:

```json
{
  "event": "job.completed",
  "job_id": "abc123def456",
  "status": "done",
  "kind": "full",
  "stage": "done",
  "error": null,
  "download_url": "https://api.example.com/api/v1/jobs/abc123def456/download",
  "files": {
    "shape": "/jobs/abc123def456/shape.glb",
    "textured": "/jobs/abc123def456/textured_mesh.glb",
    "views": ["/jobs/abc123def456/views/front.png", "..."],
    "generated": "/jobs/abc123def456/t2i.png"
  },
  "upload": {"status": "ok", "http_status": 200, "attempts": 1},
  "created": 123,
  "completed_at": 124,
  "duration_seconds": 313.4
}
```

Проверка подписи (важно проверять именно **сырое тело** запроса, не
распарсенный JSON):

```python
import hashlib, hmac

def verify(raw_body: bytes, signature_header: str, secret: str) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header or "")
```

Ответь `2xx` на callback. Если ответ не `2xx`, сервер повторит попытку.

**`result_upload_url`** (опционально): если задан, сервер **до** webhook
загружает ZIP multipart-запросом (поле `file`). Заголовок
`X-HY3D-Signature` там — HMAC по **сырым байтам ZIP** (не по multipart-телу).
Проверяй так:

```python
def verify_upload(zip_bytes: bytes, signature_header: str, secret: str) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), zip_bytes, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header or "")
```

Если `callback_url` и `result_upload_url` не заданы — уведомления не будет,
используй опрос (шаг 3) и `/download` (шаг 5).

`callback_url` должен быть доступен **с HY3D-сервера** (публичный HTTPS или
LAN-адрес). Только `http(s)`.

### Шаг 5. Скачать результат и подтвердить (ACK)

```bash
curl -sS -H "X-API-Key: $HY3D_API_KEY" \
  -o result.zip \
  "$HY3D_API_BASE/api/v1/jobs/$JOB/download"

# ACK: тело необязательно
curl -sS -X POST -H "X-API-Key: $HY3D_API_KEY" \
  "$HY3D_API_BASE/api/v1/jobs/$JOB/ack"
```

Эквивалент с телом: `-H "Content-Type: application/json" -d '{"success": true}'`.

- ACK принимается только для завершённого джоба (`done`/`failed`); иначе
  **409** и ничего не удаляет.
- При `success: true` сервер удаляет весь каталог результата, джоб получает
  `status: "delivered"`, `download` после этого → **410**.
- `{"success": false}` результата не удаляет.
- Без ACK API-результаты автоматически удаляются через
  `HY3D_RESULT_TTL_HOURS` (по умолчанию 24 ч).
- Метаданные джоба сохраняются, поэтому `GET /api/v1/jobs/{id}` работает и
  после удаления файлов (статус `delivered`/`expired`).

## 4. Справочник эндпоинтов

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/api/v1/jobs/text` | JSON `{prompt, callback_url?, result_upload_url?, generation?}` |
| POST | `/api/v1/jobs/image` | multipart `file` (одна картинка) |
| POST | `/api/v1/jobs/shape` | multipart `file` (ZIP с 4 видами) |
| GET | `/api/v1/jobs/{id}` | статус + вложенный `progress` |
| GET | `/api/v1/jobs/{id}/progress` | прогресс; `?wait=0..30` long-poll |
| GET | `/api/v1/jobs/{id}/download` | ZIP результата (`200`/`409`/`410`) |
| POST | `/api/v1/jobs/{id}/ack` | подтверждение; тело `{success}` или пустое |
| GET | `/api/v1/queue` | состояние очередей |

`job_id` — 12 hex-символов.

## 5. Что в ZIP-результате

Полный пайплайн (текст или одна картинка) — 14 файлов:

| Файл | Что это |
|---|---|
| `textured_mesh.glb` | **готовый результат**: модель с встроенными PBR-текстурами |
| `shape.glb` | неокрашенная геометрия (основа Paint) |
| `textured_mesh.jpg` | карта baseColor |
| `textured_mesh_metallic.jpg` | карта metallic |
| `textured_mesh_roughness.jpg` | карта roughness |
| `views/front.png`, `left.png`, `back.png`, `right.png` | 4 вида |
| `views_grid.png` | 6 видов (по умолчанию) одной картинкой |
| `t2i.png` | сгенерированное по тексту изображение (только для текстового входа) |
| `prompt.txt` | промпт (только для текстового входа) |
| `log.txt` | лог генерации |
| `job.json` | метаданные (`job_id`, `kind`, `status`, `stage`, ...) |

Shape-only (`/api/v1/jobs/shape`): `shape.glb` + 4 `views/*.png` + `log.txt` +
`job.json` — **без текстур и карт**.

Исходная входная картинка в ZIP не включается. ZIP, загруженный на
`result_upload_url`, и ZIP из `/download` могут отличаться метаданными
архива; сравнивай содержимое файлов/хэши, а не сырые байты.

## 6. Ошибки и что делать

| Код | Причина | Действие |
|---|---|---|
| 401 | нет/неверный API key | исправить ключ, не повторять |
| 404 | джоб не найден | фатально (не существует/удалён) |
| 409 | ACK до завершения или download до `done` | дождаться завершения |
| 410 | download после ACK/TTL | результат уже удалён |
| 400/422 | некорректный запрос | исправить тело/файл, не повторять как есть |
| 5xx | временная ошибка сервера | повторить с backoff |

## 7. Время и очередь

- **Shape-only**: ~1.5–2 минуты (замер: 96 с). До 2 джобов параллельно (2 GPU).
- **Полный пайплайн по тексту**: ~5–6 минут (замер: 313 с). Выполняется по
  одному объекту за раз; один джоб занимает одну GPU целиком.
- Если очередь занята, джоб может долго висеть в `status: "queued"` — это не
  зависание. Смотри `stalled` и `stage_elapsed_seconds`.
- Таймауты стадий: text 300 с, prep 180, views 900, views_split 240, shape 600,
  paint 600. При превышении `stalled` становится `true`.

## 8. Безопасность

- API key = полный доступ к генерациям и удалению результатов. Не пересылать
  третьим лицам; при утечке — ротировать на сервере.
- Webhook secret нужен только для проверки подписи; тоже не публиковать.
- Все запросы — по HTTPS.
- Сервер принимает `callback_url`/`result_upload_url` от владельца ключа и
  делает исходящие запросы на эти адреса — указывай только свои/доверенные URL.
- UI снаружи закрыт; наружу доступен только `/api/v1/*`.
