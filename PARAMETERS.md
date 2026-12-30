# Параметры генерации HY3D Studio

## Как передать параметры

Параметры передаются необязательным объектом `generation` при создании
полного джоба (text или image). Если объект не указан или указан частично,
незаданные поля берутся из значений по умолчанию.

Для `POST /api/v1/jobs/text` это обычное JSON-поле:

```json
{
  "prompt": "a small blue ceramic teapot",
  "generation": {
    "num_views": 6,
    "azimuth_deg": [0, 45, 90, 180, 270, 315],
    "view_indices": [0, 2, 3, 4],
    "shift_mode": "interpolated",
    "shift_scale": 8.0,
    "guidance_scale": 7.0,
    "num_inference_steps": 40,
    "background_color": "#FFFFFF",
    "object_scale": 0.65,
    "front_view": true
  }
}
```

Для `POST /api/v1/jobs/image` это multipart-поле `generation` со строкой JSON:

```bash
curl -H "X-API-Key: KEY" \
  -F file=@object.png \
  -F 'generation={"guidance_scale":5.0}' \
  https://api.example.com/api/v1/jobs/image
```

Можно передать только нужные поля; остальные останутся по умолчанию.
Неизвестные поля и некорректные комбинации отклоняются с `422`.
Для `POST /api/v1/jobs/shape` (shape-only) объект `generation` не
поддерживается: эндпоинт вернёт `422`.

## Значения по умолчанию

| Поле | Тип | Наш default | Официальный default / источник | Уровень | Описание |
|---|---|---|---|---|---|
| `num_views` | int | `6` | `6` в официальном `--num_views`; фактически скрипт берёт `len(azimuth_deg)` | MV-Adapter | Число генерируемых видов. API допускает `4` или `6` (для 2mv нужно 4 выбранных вида). |
| `azimuth_deg` | list[int] | `[0, 45, 90, 180, 270, 315]` | Точно такой же default в официальном скрипте | MV-Adapter | Азимуты видов. Длина должна совпадать с `num_views`; значения уникальны. |
| `view_indices` | list[int] | `[0, 2, 3, 4]` | — (настройка нашего пайплайна) | Пайплайн | Какие 4 вида (в каком порядке) отдать в Hunyuan3D-2mv: 0→front, 2→left, 3→back, 4→right. Индексы уникальны и меньше `num_views`. |
| `shift_mode` | str | `"interpolated"` | `ShiftSNRScheduler` поддерживает `"default"` и `"interpolated"`; официальный inference использует `"interpolated"` | MV-Adapter | Режим сдвига SNR-расписания. |
| `shift_scale` | float | `8.0` | `8.0` в официальном inference | MV-Adapter | Масштаб сдвига; должен быть больше 0. |
| `guidance_scale` | float | `7.0` | `3.0` в официальном CLI/demo | MV-Adapter | CFG scale; должен быть больше 0. `7.0` — дефолт нашего пайплайна. |
| `num_inference_steps` | int | `40` | `50` в официальном CLI/demo | MV-Adapter | Число шагов; должно быть больше 0. `40` — дефолт нашего пайплайна. |
| `background_color` | str | `"#FFFFFF"` | Официальный `preprocess_image` использует серый `0.5` | Пайплайн | Цвет фона при подготовке reference-изображения для MV-Adapter. |
| `object_scale` | float | `0.65` | Официальный `preprocess_image` масштабирует на `0.9` | Пайплайн | Доля кадра, которую занимает объект (в пределах `(0, 1]`). |
| `front_view` | bool | `true` | — (настройка нашего пайплайна) | Пайплайн | Для текстовых джобов добавляет в промпт SDXL `strict front view` и исключает 3/4, side, back, top, angled и серый фон. На image-вход не влияет. |

Ограничения `num_views`: официальный README упоминает генерацию на
2/3/4/6 видов, но Hunyuan3D-2mv требует 4 вида для формы, поэтому API
принимает только `4` и `6`. Для `num_views=4` нужно явно задать, например,
`azimuth_deg=[0, 90, 180, 270]` и `view_indices=[0, 1, 2, 3]`.

При `num_views=6` по умолчанию в 2mv уходят виды `0°, 90°, 180°, 270°`
(индексы `[0, 2, 3, 4]`). Виды 45° и 315° остаются в общем `views_grid.png`,
но в форму не идут.

## Промпты и прочие дефолты, связанные с параметрами

Это не поля объекта `generation`; они задаются в коде/окружении:

- SDXL positive suffix (для `front_view=true`, `object_scale=0.65`,
  `background_color=#FFFFFF`):
  `single object only, centered, full object visible with margins, object occupies about 65% of the frame, plain pure white background, studio lighting, high detail, strict front view`
- SDXL negative:
  `multiple objects, two objects, text, letters, watermark, logo, collage, cropped, part of object, blurry, low quality, deformed, three-quarter view, side view, back view, top view, angled view, gray background`
- MV-Adapter text: `high quality`; negative prompt:
  `watermark, ugly, deformed, noisy, blurry, low contrast` (официальный default).
- Hunyuan3D 2.1 Paint: фиксированный `high quality` и официальный negative prompt
  `watermark, ugly, deformed, noisy, blurry, low contrast`.
- SDXL seed/steps остаются `HY3D_T2I_SEED=42` / `HY3D_T2I_STEPS=20` в окружении
  и не входят в `generation`.

## Официальные источники

- MV-Adapter, README (Image-to-Multiview, 6-view схема, официальные примеры):
  https://github.com/huanngzh/MV-Adapter/blob/main/README.md
- MV-Adapter, официальный `inference_i2mv_sdxl.py` (CLI defaults,
  `preprocess_image`, `azimuth_deg`):  
  https://github.com/huanngzh/MV-Adapter/blob/main/scripts/inference_i2mv_sdxl.py
- MV-Adapter, `ShiftSNRScheduler` (режимы `default`/`interpolated`,
  `shift_scale`):  
  https://github.com/huanngzh/MV-Adapter/blob/main/mvadapter/schedulers/scheduling_shift_snr.py
- MV-Adapter, официальный Gradio demo (prompt `high quality`, defaults):
  https://github.com/huanngzh/MV-Adapter/blob/main/scripts/gradio_demo_i2mv.py
- MV-Adapter model card:
  https://huggingface.co/huanngzh/mv-adapter
- Hunyuan3D-2, пример multi-view shape (`front`/`left`/`back`/`right`):
  https://github.com/Tencent-Hunyuan/Hunyuan3D-2/blob/main/examples/shape_gen_multiview.py
- Hunyuan3D-2mv:
  https://huggingface.co/tencent/Hunyuan3D-2mv
