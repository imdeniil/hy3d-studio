# HY3D Studio

Локальный пайплайн `текст/изображение → 3D` с PBR-текстурированием, оформленный
как единое FastAPI-приложение с минимальным веб-интерфейсом и HTTP API для
внешних агентов.

Пайплайн:

```text
текстовый промпт ──► изображение SDXL ──┐
                                        ├─► MV-Adapter (6 видов → 4 для 2mv) ─► форма Hunyuan3D-2mv ─► Hunyuan3D 2.1 Paint ─► текстурированный GLB
изображение ────────────────────────────┘
ZIP с 4 видами ─────────────────────────────────────────────► форма Hunyuan3D-2mv ─► shape.glb
```

## Пример

Промпт: `a small blue ceramic teapot`

![Пример результата](examples/preview.png)

[**examples/example.glb**](examples/example.glb) — итоговая PBR-модель
(текстуры встроены). Также см. [examples/](examples/).

## Возможности

- **Текстовый вход**: SDXL генерирует изображение, затем запускается обычный
  полный пайплайн.
- **Вход-изображение**: одна картинка PNG/JPG/WebP проходит полный пайплайн.
- **ZIP с 4 видами**: генерация только формы (`shape.glb`, без текстур).
- **Веб-UI** и **API v1** в одном процессе.
- **API v1**: API-ключ, callback webhook, опциональная загрузка ZIP, скачивание,
  ACK, автоудаление по TTL, long-poll прогресса.
- **Параметры генерации через API**: опциональный объект `generation` для
  text/image-джобов; значения по умолчанию и официальные источники —
  [PARAMETERS.md](PARAMETERS.md).
- **Прогресс / обнаружение зависаний**: стадия, прогресс стадии, heartbeat,
  `stalled`.
- **Сохранение метаданных джобов** между перезапусками приложения (queued-джобы
  заново ставятся в очередь; interrupted помечаются failed, их callback
  отправляются).

## Требования

- NVIDIA CUDA GPU. Пайплайн собран и измерен на 32-ГБ картах класса V100 в
  FP16; на картах меньшего объёма могут потребоваться меньшее разрешение или
  другие настройки.
- Python 3.10+ и три Python-окружения:
  - **studio** — это приложение (FastAPI/uvicorn/httpx/Pillow);
  - **hunyuan** — Hunyuan3D-2 и Hunyuan3D-2.1 (PyTorch, `rembg`, дополнительные
    зависимости upstream);
  - **mvadapter** — MV-Adapter и SDXL (PyTorch/diffusers).
- Upstream-репозитории содержат собственные шаги установки. В частности,
  Hunyuan3D-2.1 Paint компилирует кастомные CUDA-расширения; следуйте его
  README.
- Приблизительные требования к RAM хоста (замеры на тестовом хосте с V100):
  - MV-Adapter: ~20 GB;
  - Hunyuan3D-2mv: ~7,5–9,7 GB на процесс;
  - Hunyuan3D 2.1 Paint: ~6 GB.
  Поэтому полный пайплайн обрабатывает один объект за раз; shape-only может
  параллельно запускать до `HY3D_SHAPE_WORKERS` форм (по умолчанию 2, максимум
  4). Один объект не может использовать больше одной GPU (у моделей нет
  tensor/pipeline parallel).

## Структура репозитория

```text
app.py                    FastAPI-приложение, очереди, планировщик, API v1, UI
scripts/                  скрипты стадий
agent_scenario.py         референсный клиент для сценария внешнего агента
consumer_test.py          тестовый клиент callback/upload/download/ACK
API.md                    справочник API v1
PARAMETERS.md             параметры генерации API и источники
AGENT_EXTERNAL.example.md инструкция для внешнего агента (плейсхолдеры)
requirements.txt          зависимости окружения studio
.env.example              все переменные конфигурации
start-studio.sh           лаунчер одного процесса
hy3d-studio.service       пример systemd-юнита
Caddyfile.example         пример reverse proxy (только API)
patches/                  патч официального MV-Adapter inference-скрипта
examples/                 один пример результата (превью + GLB)
```

## Конфигурация

Все пути к файлам, расположение моделей и параметры запуска задаются переменными
окружения. Начните с [`.env.example`](.env.example) и создайте `.env`
(`chmod 600`; он игнорируется git). Лаунчер загружает `.env`, если он есть
(пример systemd подключает его через `EnvironmentFile`); если запускаете
`uvicorn app:app` напрямую, экспортируйте переменные вручную.

| Переменная | Назначение / значение по умолчанию |
|---|---|
| `HY3D_HOME` | Домашний каталог проекта; по умолчанию — каталог с `app.py` |
| `HY3D_JOBS_DIR` | Каталоги джобов; по умолчанию `$HY3D_HOME/jobs` |
| `HY3D_STATE_DIR` | Постоянные метаданные джобов; по умолчанию `$HY3D_HOME/state` |
| `HY3D_SCRIPTS_DIR` | Скрипты стадий; по умолчанию `$HY3D_HOME/scripts` |
| `HY3D_HOST`, `HY3D_PORT` | Адрес и порт для `start-studio.sh` |
| `HY3D_STUDIO_PYTHON` | Python окружения studio (лаунчер) |
| `HY3D_HUNYUAN_PYTHON` | Python окружения Hunyuan |
| `HY3D_MVADAPTER_PYTHON` | Python окружения MV-Adapter/SDXL |
| `HY3D_MVADAPTER_DIR` | Путь к клону исходников MV-Adapter |
| `HY3D_HUNYUAN3D2_DIR` | Путь к клону исходников Hunyuan3D-2 |
| `HY3D_HUNYUAN3D21_DIR` | Путь к клону исходников Hunyuan3D-2.1 |
| `HY3D_HF_HOME` | Кэш Hugging Face, используемый пайплайном |
| `HY3D_U2NET_HOME` | Каталог моделей `rembg` (по умолчанию `~/.u2net`) |
| `HY3D_SDXL_MODEL` | Локальный каталог SDXL в формате diffusers (загружается с `local_files_only=True`) |
| `HY3D_SDXL_VAE_MODEL` | Локальный каталог SDXL VAE (загружается с `local_files_only=True`) |
| `HY3D_MVADAPTER_MODEL` | Локальный каталог весов MV-Adapter или repo id |
| `HY3D_SHAPE_MODEL` | Модель формы; по умолчанию `tencent/Hunyuan3D-2mv` |
| `HY3D_PAINT_MODEL` | Модель Paint; по умолчанию `tencent/Hunyuan3D-2.1` |
| `HY3D_DINO_MODEL` | Модель DINOv2; по умолчанию `facebook/dinov2-giant` |
| `HY3D_REALESRGAN_CKPT` | Путь к `RealESRGAN_x4plus.pth` |
| `HY3D_T2I_SEED`, `HY3D_T2I_STEPS` | seed / число шагов SDXL (по умолчанию 42 / 20) |
| `HY3D_SHAPE_WORKERS` | Число shape-воркеров/GPU (1–4, по умолчанию 2) |
| `HY3D_BATCH_SIZE` | Размер батча полного пайплайна (по умолчанию 1; ограничение по RAM) |
| `HY3D_BATCH_WINDOW` | Окно объединения очереди в секундах (по умолчанию 3.0) |
| `HY3D_API_KEY` | Ключ API v1 (обязателен для `/api/v1/*`) |
| `HY3D_WEBHOOK_SECRET` | HMAC-секрет для подписи callback/upload (обязателен, если задан хотя бы один URL) |
| `HY3D_PUBLIC_BASE_URL` | Базовый URL для `download_url` / callback |
| `HY3D_RESULT_TTL_HOURS` | Автоудаление неподтверждённых API-результатов (по умолчанию 24 ч) |

Если путь относительный, он разрешается относительно текущего рабочего каталога
процессом, который его получает; собственные значения по умолчанию в приложении
заданы относительно каталога проекта.

## Установка

### 1. Окружение приложения и исходники

```bash
git clone https://github.com/imdeniil/hy3d-studio.git
cd hy3d-studio
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

### 2. Upstream-пайплайны

Клонируйте upstream-репозитории вне отслеживания git (каталог `vendor/`
игнорируется):

```bash
mkdir -p vendor
git clone https://github.com/huanngzh/MV-Adapter.git vendor/MV-Adapter
git clone https://github.com/Tencent-Hunyuan/Hunyuan3D-2.git vendor/Hunyuan3D-2
git clone https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1.git vendor/Hunyuan3D-2.1
(cd vendor/MV-Adapter && git apply ../../patches/mvadapter_inference_i2mv_sdxl.patch)
```

Патч добавляет в официальный `scripts/inference_i2mv_sdxl.py` параметры
`--shift_mode`, `--shift_scale`, `--object_scale`, `--background_color` и
валидацию `--num_views`. Без него приложение не сможет передать новые
параметры генерации.

Создайте окружения **mvadapter** и **hunyuan**, следуя инструкциям
upstream-репозиториев. Замечания:

- `MV-Adapter` требует SDXL/diffusers и собственные зависимости; используйте это
  окружение как `HY3D_MVADAPTER_PYTHON`.
- `Hunyuan3D-2` и `Hunyuan3D-2.1` в этом проекте используют одно окружение
  (`HY3D_HUNYUAN_PYTHON`). Следуйте требованиям upstream и соберите кастомные
  CUDA-расширения, необходимые для Hunyuan3D-2.1 Paint.
- Установите `rembg` в окружение **hunyuan** (используется для удаления фона в
  `prep_input.py` и `split_views.py`).

### 3. Модели

Веса моделей в репозиторий не входят. Источники:

| Компонент | Исходный код | Веса |
|---|---|---|
| SDXL base | — | [stabilityai/stable-diffusion-xl-base-1.0](https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0) |
| SDXL VAE | — | [madebyollin/sdxl-vae-fp16-fix](https://huggingface.co/madebyollin/sdxl-vae-fp16-fix) |
| MV-Adapter | [huanngzh/MV-Adapter](https://github.com/huanngzh/MV-Adapter) | [huanngzh/mv-adapter](https://huggingface.co/huanngzh/mv-adapter) (`mvadapter_i2mv_sdxl.safetensors`) |
| Hunyuan3D-2 (форма) | [Tencent-Hunyuan/Hunyuan3D-2](https://github.com/Tencent-Hunyuan/Hunyuan3D-2) | [tencent/Hunyuan3D-2mv](https://huggingface.co/tencent/Hunyuan3D-2mv) (`hunyuan3d-dit-v2-mv`) + VAE из [tencent/Hunyuan3D-2](https://huggingface.co/tencent/Hunyuan3D-2) (`hunyuan3d-vae-v2-0`) |
| Hunyuan3D-2.1 (Paint) | [Tencent-Hunyuan/Hunyuan3D-2.1](https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1) | [tencent/Hunyuan3D-2.1](https://huggingface.co/tencent/Hunyuan3D-2.1) (`hunyuan3d-paintpbr-v2-1`) |
| DINOv2 | — | [facebook/dinov2-giant](https://huggingface.co/facebook/dinov2-giant) |
| Real-ESRGAN | [xinntao/Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN) | [RealESRGAN_x4plus.pth](https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth) |
| Удаление фона | [danielgatis/rembg](https://github.com/danielgatis/rembg) | `u2net` (скачивается rembg при первом использовании) |

Пример скачивания (пути соответствуют `.env.example`; при необходимости
измените под свою установку):

```bash
pip install -U huggingface_hub
export HF_HOME=/opt/models/hf

hf download stabilityai/stable-diffusion-xl-base-1.0 --local-dir /opt/models/sdxl-fp16
hf download madebyollin/sdxl-vae-fp16-fix --local-dir /opt/models/sdxl-vae-fp16-fix
hf download huanngzh/mv-adapter --local-dir /opt/models/mv-adapter

hf download tencent/Hunyuan3D-2mv
hf download tencent/Hunyuan3D-2
hf download tencent/Hunyuan3D-2.1
hf download facebook/dinov2-giant

mkdir -p vendor/Hunyuan3D-2.1/hy3dpaint/ckpt
curl -L -o vendor/Hunyuan3D-2.1/hy3dpaint/ckpt/RealESRGAN_x4plus.pth \
  https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth
```

`HY3D_SHAPE_MODEL`, `HY3D_PAINT_MODEL` и `HY3D_DINO_MODEL` принимают как repo id
Hugging Face, так и локальный путь. Пайплайн формы автоматически обращается за
VAE к `tencent/Hunyuan3D-2`. `HY3D_SDXL_MODEL` и `HY3D_SDXL_VAE_MODEL` — это
локальные каталоги diffusers (скрипты загружают их с `local_files_only=True`).
Модель `u2net` хранится в `HY3D_U2NET_HOME`; один раз дайте `rembg` скачать её
или положите `u2net.onnx` туда вручную.

### 4. Настройка и запуск

```bash
cp .env.example .env
chmod 600 .env
# укажите пути, API-ключ, webhook-секрет, публичный URL
./start-studio.sh
```

Пример `.env` предполагает, что репозиторий находится в `/opt/hy3d-studio`, а
модели — в `/opt/models`; измените значения под своё расположение.

Запускайте ровно **один** процесс приложения. Очереди джобов и индекс в памяти
относятся к процессу; несколько uvicorn-воркеров не поддерживаются. Каталоги
`jobs/` и `state/` создаются приложением автоматически.

Сервис будет доступен по настроенному адресу прослушивания. Тот же процесс
обслуживает локальный UI и `/api/v1/*`; UI не защищён API-ключом (см.
[API.md](API.md)). Пример systemd-юнита: [`hy3d-studio.service`](hy3d-studio.service).

## API v1

Полный справочник: [API.md](API.md).

- `POST /api/v1/jobs/text`, `/image`, `/shape` — создать джоб.
- `GET /api/v1/jobs/{id}` — статус и прогресс.
- `GET /api/v1/jobs/{id}/progress[?wait=0..30]` — long-poll прогресса.
- `GET /api/v1/jobs/{id}/download` — ZIP с результатом.
- `POST /api/v1/jobs/{id}/ack` — подтвердить и удалить результат.
- `GET /api/v1/queue` — состояние очередей.

Обязательный заголовок: `X-API-Key: <HY3D_API_KEY>` (или
`Authorization: Bearer ...`). Используйте опциональные `callback_url` для
уведомлений о завершении и `result_upload_url` для получения ZIP. Для
text/image-джобов можно передать опциональный объект `generation` с параметрами
MV-Adapter и подготовки кадра; полный справочник — [PARAMETERS.md](PARAMETERS.md).
Shape-only `generation` не принимает. Оба поля описаны в `API.md`.

Референсные клиенты:

- [agent_scenario.py](agent_scenario.py) — джоб text/image/shape, long-poll
  прогресса, проверка callback/upload, скачивание, ACK.
- [consumer_test.py](consumer_test.py) — тест HMAC и upload/download/ACK.

Для внешнего агента см. [AGENT_EXTERNAL.example.md](AGENT_EXTERNAL.example.md)
(замените плейсхолдеры и укажите `HY3D_API_BASE` на ваше развёртывание).

Оба референсных клиента читают `HY3D_API_BASE` (по умолчанию
`http://127.0.0.1:7860`), `HY3D_API_KEY`, `HY3D_WEBHOOK_SECRET`,
`HY3D_CALLBACK_HOST` (по умолчанию `127.0.0.1`) и `HY3D_CALLBACK_PORT` (по
умолчанию `9999`); `consumer_test.py` дополнительно читает `HY3D_PROMPT` (по
умолчанию `a small blue ceramic teapot`).

## Эксплуатационные заметки

- **Только один процесс.** Не запускайте несколько воркеров/реплик: очереди,
  состояние джобов и блокировка GPU-планировщика находятся внутри процесса.
- **Поведение при рестарте:** метаданные хранятся в JSON в `HY3D_STATE_DIR`. При
  старте queued-джобы заново ставятся в очередь; джобы, которые были `running`,
  помечаются `failed` (`stage: "interrupted"`), и их callback отправляются.
  Доставленные джобы сохраняют финальный статус; артефакты удаляются по ACK/TTL.
- **Память:** полный пайплайн обрабатывает один объект за раз; shape-only
  использует до `HY3D_SHAPE_WORKERS` воркеров/GPU (по умолчанию 2, максимум 4).
  Увеличивайте это значение только если RAM хоста позволяет один 2mv-процесс на
  воркер.
- **Доступ к UI:** UI и эндпоинты `/api/generate*` не защищены аутентификацией;
  если сервис доступен из недоверенных сетей, открывайте только `/api/v1/*`.
- **Текстовые промпты:** SDXL ориентирован в первую очередь на английский;
  промпты дополняются инструкциями про один объект и однотонный фон.
- **Превью в UI:** встроенный веб-интерфейс загружает `model-viewer` с публичного
  CDN, поэтому для 3D-превью нужен доступ в интернет.

## Лицензия

Файл лицензии для кода этого репозитория не включён. Сторонние исходники, модели
и веса, указанные выше, распространяются под своими лицензиями; изучите их перед
использованием или распространением.
