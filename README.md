# lorequest

Движок текстовых квестов для Telegram с локальной LLM · Telegram text-quest engine with a local LLM

[English](#english) | [Русский](#русский)

<p align="center"><img src="docs/demo.svg" alt="Sample session / Пример сессии" width="640"></p>
<p align="center"><sub>Illustrative session / Иллюстрация: authored text comes from <code>packs/lighthouse</code>; lines marked ✦ are model output and vary. Rebuild: <code>python tools/make_demo_svg.py</code></sub></p>

## English

### What it is

`lorequest` is a Telegram text-quest engine built on `aiogram`. The plot is written in advance and lives in YAML packs (`packs/`); the game logic is Python (`src/`). An OpenAI-compatible model (or a local OpenAI-compatible client) only writes the narrator's commentary, short "bridges" after free-text moves, a final verdict and the free chat after the ending. Every model reply is cleaned and validated, so a small model cannot drag the story off course.

**Key decisions**

| Decision | Implementation |
|---|---|
| The author owns the plot, the model only provides the voice | Locations and options live in `pack.yaml`; the model never changes them |
| Hallucination guards | Replies are cleaned and validated (required word, forbidden patterns, length), regenerated up to 3 times, then replaced by an authored fallback |
| Verified facts | A trigger word in the player's choice makes the code attach a fact from the pack's list; the model never recalls facts |
| Free-text moves do not break the story | A "bridge" explains the way to the next authored scene |
| Quest generator `/create` | A Telegram dialog → the local model returns schema-constrained JSON → code assembles and validates `pack.yaml` |
| Safe defaults | `access=owner` and `create=owner`; `/play` is also owner-only |

Also: isolated runtime state and model preferences with restart recovery, a start button and a "continue" button with shuffled labels, easter eggs, `/hint`s, a secret ending, a verdict that quotes the player's real choices, progress stored as JSON (survives restarts).

### Project structure

```
lorequest/
├── bot.py                    launcher: python bot.py (adds src/ to the import path)
├── src/lorequest/
│   ├── __main__.py           python -m lorequest (after pip install -e .)
│   ├── config.py             .env + config.json + CLI flags -> Settings
│   ├── core/                 the engine, no Telegram code
│   │   ├── pack.py           loads and VALIDATES pack.yaml
│   │   ├── llm.py            LLM API client (OpenAI-compatible), retries and reply checks
│   │   ├── generator.py      generation orchestration, validation and pack assembly
│   │   ├── generator_prompts.py  language assets, JSON schemas and prompt builders
│   │   ├── redaction.py      secret and personal-data masking for logs
│   │   ├── registry.py       safe pack discovery and loading
│   │   └── store.py          saved progress (JSON)
│   └── bot/                  the Telegram layer
│       ├── access.py         private-chat access control and per-user update locks
│       ├── create.py         /play and /create handlers
│       ├── session.py        per-user runtime lifecycle and mutable state
│       ├── states.py         aiogram FSM state definitions
│       ├── app.py            player handlers, generation coordination, polling and keyboards
│       └── messages.py       operator and /create dialog messages (en/ru)
├── packs/
│   ├── lighthouse/           demo pack «Последний свет» (The Last Light)
│   ├── template/             commented template
│   └── generated/            output of /create (git-ignored)
├── docs/pack-format.md       reference for the pack.yaml format
├── tests/                    pack, generator, prompt, validation, middleware and end-to-end tests
├── tools/                    eval_models.py (compare models), make_demo_svg.py
└── .env.example, config.example.json, requirements*.txt, pyproject.toml
```

Rule of thumb: **content goes in `packs/`, behaviour goes in `src/lorequest/`**. A new quest never needs engine changes.

### Run locally

You need Python 3.10+, an OpenAI-compatible API with a model, and a bot token from [@BotFather](https://t.me/BotFather).

```powershell
# Windows (PowerShell); on Linux/macOS: python3 -m venv .venv && source .venv/bin/activate, cp instead of copy
git clone <repository-url>
cd lorequest
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

copy .env.example .env
copy config.example.json config.json
```

`.env` (the token lives only here; the file is git-ignored):

```
TELEGRAM_TOKEN=token_from_BotFather
OPENAI_MODEL=gpt-4o-mini
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_API_KEY=sk-...      # exact key, or leave empty if your local backend doesn't require one
OPENAI_REVIEW_MODEL=        # optional reviewer client model; the pack generator does not use it yet
```

`config.json`: `owner_id` is your Telegram ID ([@userinfobot](https://t.me/userinfobot) shows it). The other keys are optional:

| Key | Meaning |
|---|---|
| `access` | Who may talk to the bot: `owner` (default), `list` (+ `allowed_ids`), `anyone` |
| `create` | Who may use `/create`: `owner` (default), `allowed`, `off` |
| `review_model` / `OPENAI_REVIEW_MODEL` | Optional reviewer model; not used by the `/create` generator yet |
| `operator_language` | Language of operator messages: `en` or `ru` |

With `access=anyone`, anyone can send requests to the bot. If `OPENAI_BASE_URL` is not a local endpoint (`localhost`, `127.0.0.1`, `::1`, or a `.local` host), startup logs a warning because requests may incur API costs. The defaults for `access` and `create` are `owner`; `/play` is always restricted to the owner.

Start it from the repository root:

```powershell
python bot.py                          # demo pack packs/lighthouse
python bot.py --pack packs/my_world    # your own pack
python bot.py --reset                  # wipe saved progress
```

Open the bot in Telegram and press `/start`. The hero name is taken from the Telegram profile and can be confirmed or replaced during the first run. During a quest, use the "✏️ Сменить имя / Change name" menu button to rename the hero without restarting the current scene. Settings precedence: environment variables > `.env` > `config.json` > defaults. Logs: `data/bot.log`.

**On a weak model.** The model writes only the narrator's comments, but on a small local model those texts can come out incoherent, repetitive or off-tone. Test the model before playing: `python tools/eval_models.py --pack packs/lighthouse <modelA> <modelB>`, and for your own quests use a stronger model or stricter prompts (see `docs/pack-format.md`). If the model does not answer, the bot substitutes authored fallbacks, and the story continues without breaking.

Also: the demo pack is short and authored; the narrator's replies vary (they are model output) but the scenes themselves are fixed by the pack.

### Create your own quest

**By hand.** Copy the template and edit `pack.yaml`:

```powershell
copy packs\template packs\my_world -Recurse
python bot.py --pack packs/my_world
```

A minimal fragment (one location):

```yaml
locations:
  - id: landing
    title: "🌊 <b>CHAPTER 1: The Landing.</b>"
    body: "The storm has thrown your boat onto the rocks."
    question: "What do you do, traveler?"
    options: ["Knock on the door.", "Climb the cliff path.", "Light a signal fire."]
    custom_label: "Describe your own plan."
    custom_prompt: "The Keeper listens. Describe your plan, traveler."
    context: "A storm-battered landing below a dark lighthouse."   # facts for the model
    instruction: "Comment gravely and a little wryly."             # how to react
    fallback: "The Keeper nods, traveler."                         # used if the model fails validation
    bridge_premise: "the player finds themselves in the lamp room" # how the next scene begins
```

The loader validates the pack on start and names the broken key. Main sections:

| Section | Purpose |
|---|---|
| `persona` | System prompt, the narrator's label, few-shot voice examples |
| `prompts` | Request templates: comment, bridge, verdict |
| `ui` | Every interface string (so the bot stays in the persona's voice) |
| `locations` | Ordered scenes (2-5 ready-made options + free text; `image` is a file name, `image_prompt` a prompt for an image generator) |
| `facts`, `easter_eggs`, `hints`, `secret_ending` | Verified facts, easter eggs, hints, a secret ending |
| `final`, `free_chat`, `validation` | The ending and verdict, free chat, reply validation rules |

Full reference: [docs/pack-format.md](docs/pack-format.md).

**With `/create`.** Send `/create` and complete the dialog: choose the story language, describe the topic, select a genre (or any genre), choose the scene count (2-6), enter the hero's name, and confirm generation. The model creates a story frame and scenes as schema-constrained JSON objects; each response is validated and rejected output is sent back with the validation error (up to 3 attempts). The code assembles and validates the pack with `Pack`, then saves it to `packs/generated/<name>/pack.yaml`. Use `/play` to select a pack; this command is restricted to the owner.

### Tests

```powershell
python tests\test_pack.py        # pack validation
python tests\test_generator.py           # generator orchestration and HTTP layer
python tests\test_generator_prompts.py   # prompt and JSON schema contracts
python tests\test_generator_validation.py # malformed model output boundaries
python -m unittest discover -s tests -p "test_security.py" -v
python -m unittest discover -s tests -p "test_bot_*.py" -v
python tests\flow_test.py                # the whole quest and /create dialog; external services are mocked

# Static analysis and dependency audit
pip install -r requirements-dev.txt
ruff check src tools tests
pip-audit -r requirements.txt
python tools\eval_models.py --pack packs/lighthouse modelA modelB   # Ollama default: localhost:11434; LM Studio: --url http://localhost:1234/v1
```

### Roadmap

- Image generation from `image_prompt` with automatic `image` wiring.
- A dedicated policy for per-user pack selection; current `/play` access remains owner-only.
- An optional fully generative mode: the model drives scenes within a schema, guided by an act skeleton.
- A rolling summary for long chats, more validators, a pack linter.
- Other LLM backends, a webhook mode, a database instead of JSON.

### License

MIT. Check the license of the model you run. Keep the bot token only in `.env`; if it ever reaches a public place, revoke it in @BotFather immediately.

## Русский

### Что это

`lorequest` — движок текстовых квестов для Telegram на `aiogram`. Сюжет написан заранее и хранится в YAML-паках (`packs/`), логика игры — в Python (`src/`). Модель (OpenAI-совместимый API или локальный OpenAI-совместимый клиент) пишет только комментарии рассказчика, «мостики» после свободных ходов, финальный вердикт и свободный чат после концовки. Каждый ответ модели чистится и проверяется, поэтому небольшая локальная модель не уводит историю в сторону.

**Ключевые решения**

| Решение | Как реализовано |
|---|---|
| Сюжет задан автором, модель — только голос | Локации и варианты лежат в `pack.yaml`; модель их не меняет |
| Защита от галлюцинаций | Очистка и валидация ответа (обязательное слово, запрещённые шаблоны, длина), до 3 перегенераций, затем авторская заготовка |
| Проверенные факты | Триггер-слово в выборе игрока → код подставляет факт из списка пака; модель факты не вспоминает |
| Свободный ход не ломает историю | «Мостик» объясняет переход к следующей авторской сцене |
| Генератор квестов `/create` | Диалог в Telegram → локальная модель отдаёт JSON по схеме → код собирает и проверяет `pack.yaml` |
| Безопасные значения по умолчанию | `access=owner` и `create=owner`; `/play` также доступна только владельцу |

Дополнительно: изолированное состояние runtime и предпочтения модели с восстановлением после перезапуска, кнопка-старт и кнопка «дальше» с меняющимися подписями, пасхалки, подсказки `/hint`, секретная концовка, вердикт со ссылками на реальные поступки игрока, прогресс в JSON.

### Структура проекта

```
lorequest/
├── bot.py                    лаунчер: python bot.py (добавляет src/ в путь импорта)
├── src/lorequest/
│   ├── __main__.py           python -m lorequest (после pip install -e .)
│   ├── config.py             .env + config.json + флаги CLI -> Settings
│   ├── core/                 ядро без Telegram
│   │   ├── pack.py           загрузка и ПРОВЕРКА pack.yaml
│   │   ├── llm.py            клиент LLM API (OpenAI-совместимый), ретраи и проверка ответов
│   │   ├── generator.py      /create: генерация и валидация новых паков
│   │   ├── generator_prompts.py схемы, языковые ресурсы и сборка промптов
│   │   ├── redaction.py      маскирование секретов и персональных данных в логах
│   │   ├── registry.py       безопасное обнаружение и загрузка паков
│   │   └── store.py          сохранённый прогресс (JSON)
│   └── bot/                  слой Telegram
│       ├── access.py         контроль доступа и блокировки обновлений пользователя
│       ├── create.py         обработчики /play и /create
│       ├── session.py        изолированные пользовательские runtime-сессии
│       ├── states.py         состояния FSM aiogram
│       ├── app.py            игровые обработчики, координация генерации, polling и клавиатуры
│       └── messages.py       сообщения оператору и диалога /create (en/ru)
├── packs/
│   ├── lighthouse/           демо-пак «Последний свет»
│   ├── template/             шаблон с комментариями
│   └── generated/            результат /create (в .gitignore)
├── docs/pack-format.md       справочник по формату pack.yaml
├── tests/                    проверка паков, генератора и сквозной тест (Telegram и модель подменены)
├── tools/                    eval_models.py (сравнение моделей), make_demo_svg.py
└── .env.example, config.example.json, requirements*.txt, pyproject.toml
```

Правило: **контент в `packs/`, поведение в `src/lorequest/`**. Для нового квеста код править не нужно.

### Запуск локально

Нужны: Python 3.10+, OpenAI-совместимый API с доступной моделью, токен бота от [@BotFather](https://t.me/BotFather).

```powershell
# Windows (PowerShell); в Linux/macOS: python3 -m venv .venv && source .venv/bin/activate, cp вместо copy
git clone <URL-репозитория>
cd lorequest
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

copy .env.example .env
copy config.example.json config.json
```

`.env` (токен только здесь, файл в `.gitignore`):

```
TELEGRAM_TOKEN=токен_от_BotFather
OPENAI_MODEL=gpt-4o-mini
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_API_KEY=sk-...          # пусто, если локальный бэкенд не требует ключа
OPENAI_REVIEW_MODEL=            # необязательно; отдельная модель для reviewer-клиента
```

`config.json`: `owner_id` — ваш Telegram ID (узнать: [@userinfobot](https://t.me/userinfobot)). Остальные ключи опциональны:

| Ключ | Значение |
|---|---|
| `access` | Кто может писать боту: `owner` (по умолчанию), `list` (+ `allowed_ids`), `anyone` |
| `create` | Кто может вызывать `/create`: `owner` (по умолчанию), `allowed`, `off` |
| `review_model` / `OPENAI_REVIEW_MODEL` | Необязательная модель-рецензент; генератор `/create` её пока не использует |
| `operator_language` | Язык сообщений оператору: `en` или `ru` |

При `access=anyone` бот принимает сообщения от всех пользователей. Если `OPENAI_BASE_URL` указывает не на `localhost`, `127.0.0.1`, `::1` или домен `.local`, при старте появится предупреждение о возможных расходах на API. Дефолты `access` и `create` — `owner`; `/play` всегда доступна только владельцу.

Запуск из корня репозитория:

```powershell
python bot.py                          # демо-пак packs/lighthouse
python bot.py --pack packs/my_world    # свой пак
python bot.py --reset                  # стереть сохранённый прогресс
```

Откройте бота в Telegram и нажмите `/start`. Имя героя берётся из имени Telegram; его можно подтвердить или заменить при первом запуске. Во время игры имя меняется кнопкой «✏️ Сменить имя / Change name» без перезапуска текущей сцены. Приоритет настроек: переменные окружения > `.env` > `config.json` > значения по умолчанию. Логи: `data/bot.log`.

**О слабой модели.** Модель пишет только комментарии рассказчика, но на небольшой локальной модели эти тексты могут получаться несвязными, повторяющимися или не по тону. Перед игрой проверьте модель: `python tools/eval_models.py --pack packs/lighthouse <modelA> <modelB>`, а для своих квестов — более сильную модель или более строгие промпты (см. `docs/pack-format.md`). Если модель не отвечает, бот подставляет авторские заготовки, и игра продолжается без разрушений сюжета.

### Как создать свой квест

**Вручную.** Скопируйте шаблон и отредактируйте `pack.yaml`:

```powershell
copy packs\template packs\my_world -Recurse
python bot.py --pack packs/my_world
```

Минимальный фрагмент (локация):

```yaml
locations:
  - id: landing
    title: "🌊 <b>CHAPTER 1: The Landing.</b>"
    body: "The storm has thrown your boat onto the rocks."
    question: "What do you do, traveler?"
    options: ["Knock on the door.", "Climb the cliff path.", "Light a signal fire."]
    custom_label: "Describe your own plan."
    custom_prompt: "The Keeper listens. Describe your plan, traveler."
    context: "A storm-battered landing below a dark lighthouse."   # факты для модели
    instruction: "Comment gravely and a little wryly."             # как реагировать
    fallback: "The Keeper nods, traveler."                         # если модель не справилась
    bridge_premise: "the player finds themselves in the lamp room" # как начинается следующая сцена
```

Загрузчик проверяет пак при старте и называет неверный ключ. Основные разделы:

| Раздел | Назначение |
|---|---|
| `persona` | Системный промпт, подпись рассказчика, few-shot примеры голоса |
| `prompts` | Шаблоны запросов: комментарий, мостик, вердикт |
| `ui` | Все строки интерфейса (бот остаётся «в голосе» персонажа) |
| `locations` | Упорядоченные сцены (2-5 готовых вариантов + свой ввод; `image` — имя файла, `image_prompt` — промпт для генератора картинок) |
| `facts`, `easter_eggs`, `hints`, `secret_ending` | Проверенные факты, пасхалки, подсказки, секретная концовка |
| `final`, `free_chat`, `validation` | Финал и вердикт, свободный чат, правила проверки ответов |

Полный справочник: [docs/pack-format.md](docs/pack-format.md).

**Через `/create`.** Отправьте боту `/create` и пройдите диалог: выберите язык истории, опишите тему, выберите жанр (или любой), укажите число сцен (2-6), введите имя героя и подтвердите генерацию. Модель создаёт каркас и сцены в виде JSON-объектов по схеме; каждый ответ проверяется, а отклонённый возвращается модели с ошибкой (до 3 попыток). Код собирает пак, проверяет его классом `Pack` и сохраняет в `packs/generated/<имя>/pack.yaml`. Для выбора пака используйте `/play`; команда доступна только владельцу.

### Тесты

```powershell
python tests\test_pack.py        # валидация паков
python tests\test_generator.py   # генератор: валидаторы, цикл исправлений, сохранение, HTTP-слой
python tests\flow_test.py        # весь квест и диалог /create; Telegram и модель подменены
python tools\eval_models.py --pack packs/lighthouse модель1 модель2   # Ollama default: localhost:11434; LM Studio: --url http://localhost:1234/v1
```

### Планы

- Генерация картинок по `image_prompt` и автоподстановка в `image`.
- Необязательный полностью генеративный режим: модель ведёт сцены по скелету актов в рамках схемы.
- Краткое резюме для длинных чатов, больше валидаторов, линтер паков.
- Другие LLM-бэкенды, webhook-режим, БД вместо JSON.

### Лицензия

MIT. Лицензию используемой модели проверяйте отдельно. Токен бота хранить только в `.env`; если он попал в публичное место — сразу перевыпустить в @BotFather.

---
