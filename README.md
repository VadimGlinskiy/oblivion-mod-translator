# Oblivion Mod Translator

![Format](https://img.shields.io/badge/format-EET4%20XML-2f81f7?style=flat)
![Python](https://img.shields.io/badge/python-3.10%2B-3776ab?style=flat&logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-none-2ea043?style=flat)
![Canon](https://img.shields.io/badge/canon-1C%20(cp1251)-d29922?style=flat)
![License](https://img.shields.io/badge/license-Apache%202.0-lightgrey?style=flat)

Скрипт (`eet_tool.py`) и скилл для нейросетей (`SKILL.md`) для перевода модов **TES IV: Oblivion** на русский по канону 1С. Работает с XML из ESP-ESM Translator (EET4), требует только Python 3.10+ без сторонних библиотек.

> [!TIP]
> **Выборочный перевод (`--only`).** Мод можно переводить не целиком, а по отдельным категориям (указываются в `prepare` через запятую, например `--only entity,quest`):
> - `entity` — названия предметов, оружия, брони, заклинаний, локаций, фракций и имена NPC;
> - `script` — скриптовые сообщения и всплывающие окна;
> - `quest` — записи журнала и стадии квестов;
> - `book` — тексты книг и записок;
> - `dialogue` — темы и реплики диалогов.

## Зачем это нужно

Если просто отдать нейросети XML мода, она тратит лишние токены и ломает файл:
- заново перечитывает базу 1С на 35 МБ и тащит весь глоссарий в каждом запросе;
- переводит одинаковые книги и реплики по нескольку раз;
- ставит `ё`, `«»`, `—`, `…`, которых нет в шрифтах 1С Oblivion (в игре вместо них квадраты);
- теряет скриптовые сообщения `SCPT.SCDA` или затирает старые статусы мода.

`eet_tool.py` берёт всю механику на себя — нейросеть занимается только переводом.

## Как это работает

1. **Выгрузка.** Открываешь `.esp`/`.esm` в ESP-ESM Translator и экспортируешь в `.xml`.
2. **Подготовка (`prepare`).** Скрипт сохраняет бэкап, отсекает код и мусор, сам подставляет ванильные строки из базы 1С (и прошлых переводов из `tm.sqlite`), убирает дубли и режет остаток на пачки.
3. **Словарь мода.** Сначала переводятся имена, места и предметы — из них собирается единый глоссарий, чтобы названия не прыгали по всему моду.
4. **Перевод с полным контекстом.** Скрипт выдаёт компактные пачки с короткими вырезками словаря, упаковывает мелкие диалоги целыми сценами (`--pack-scenes`), передаёт агенту **кто говорит (имя, пол, раса), тему, квест, прошлые реплики сцены и подсказку из `SCTX`-скрипта**, после журнала квестов собирает **пересказ сюжета (`PLOT_SUMMARY.md`)**, а для похожих ванильных книг находит **эталон из базы 1С (`1c_refs`)**. HTML-теги и `%s`/`%d` прячутся за маркеры, следующая задача выдаётся сразу при сдаче текущей (`submit-task --next --inline auto`), а мелкие опечатки (`ё`, `«»`, `—`, `…`, пробелы перед `!`/`?`) вне тегов чинятся автоматически. Если сессия оборвётся — работа продолжится с того же места.
5. **Проверка (`audit`).** Проверяет маркеры, теги, `cp1251`, битую кодировку (`??????`), запрещённые символы шрифта, статус `80`, лишнее «вы» и пол игрока.
6. **Безопасная сборка (`apply`).** Меняет английские буквицы книг (`Book/fancy_font/...`) на русские 1С (`Book_rus/fancy_font/r_01..28.dds`), перепроверяет XML, BOM и CRLF и пишет результат со статусом `50` («На проверке», никогда не `99`). С `--output` исходник вообще не трогается.

**Что создаётся на диске:** под каждый мод заводится своя рабочая папка `work\<ИмяМода>\` — внутри лежат `orig_backup.xml` (резервная копия), `state\` (очередь SQLite и файлы ответов), `out\` (готовые пачки), `GLOSSARY.md` и `PLOT_SUMMARY.md`. Итоговый переведённый файл сохраняется туда, куда укажешь в `--output` (например, `MyMod_ru.xml` рядом с исходником).

## Быстрый старт

### 1. Скачать

```powershell
git clone https://github.com/VadimGlinskiy/oblivion-mod-translator.git D:\Projects\oblivion-mod-translator
```

Если нужно пересобрать индекс из другого файла базы Oblivion (1C):

```powershell
python D:\Projects\oblivion-mod-translator\eet_tool.py index-bdd --bdd "ПУТЬ_К_BDD.xml"
```

### 2. Подключить скилл

Скопируй [SKILL.md](SKILL.md) в папку скиллов твоего агента (OpenCode, Claude Code, Antigravity и т. п.):

```text
C:\Users\ТВОЕ_ИМЯ\.agents\skills\oblivion-mod-translate\SKILL.md
```

Если репозиторий лежит в другой папке, поправь путь внутри `SKILL.md`.

### 3. Перевести мод

**Вариант А — через агента (по умолчанию).** Напиши агенту:

```text
Переведи мод для Oblivion по скиллу oblivion-mod-translate:
Файл: D:\Projects\ESP\MyMod.xml
Описание мода: [описание с Nexus или путь к README]
```

**Вариант Б — через локальную модель (LM Studio / `llama-server`).** Запусти сервер на `http://127.0.0.1:1234/v1` и выполни:

```powershell
python eet_tool.py translate "D:\Projects\ESP\MyMod.xml" --work "work\MyMod" --mode local --config "config.example.json" --output "D:\Projects\ESP\MyMod_ru.xml"
```

Скрипт подстраивает размер пачек под контекст модели (работает от **4096 токенов**), сам дробит длинные книги и умеет продолжать после обрыва (`--resume`).

Готовый `.xml` импортируй обратно в ESP-ESM Translator — все переведённые строки будут со статусом `50` («На проверке»).

## Основные команды

```powershell
# Подготовить мод целиком (бэкап, автоподстановка 1С, дедупликация, нарезка)
python eet_tool.py prepare "D:\Projects\ESP\MyMod.xml" --work "work\MyMod"

# Подготовить только выбранные категории (entity, script, quest, book, dialogue)
python eet_tool.py prepare "D:\Projects\ESP\MyMod.xml" --work "work\MyMod" --only entity
python eet_tool.py prepare "D:\Projects\ESP\MyMod.xml" --work "work\MyMod" --only entity,quest

# Найти термин в базе 1С
python eet_tool.py lookup "Champion of Cyrodiil" "Mundane Ring" "Blackwood Company"

# Проверить перевод и сохранить отчёт аудита
python eet_tool.py audit "D:\Projects\ESP\MyMod.xml" --work "work\MyMod" --report "work\MyMod\audit_report.json"

# Собрать перевод в новый XML (исходник не меняется)
python eet_tool.py apply "D:\Projects\ESP\MyMod.xml" --work "work\MyMod" --output "D:\Projects\ESP\MyMod_ru.xml"
```

<details>
<summary>Дополнительные команды, режимы, переменные среды и коды выхода</summary>

```powershell
# Оценить объём и прогноз токенов до запуска (без сети и создания work)
python eet_tool.py estimate "D:\Projects\ESP\MyMod.xml" --config config.example.json --report "estimate.json"

# Продолжить локальный перевод после обрыва
python eet_tool.py translate "D:\Projects\ESP\MyMod.xml" --work "work\MyMod" --mode local --config config.example.json --resume --output "D:\Projects\ESP\MyMod_ru.xml"

# Очередь задач для агента (упаковка целых сцен + выдача следующей пачки при сдаче)
python eet_tool.py next-task --work "work\MyMod" --pack-scenes --inline auto
python eet_tool.py submit-task --work "work\MyMod" --task-id "<ID>" --response "work\MyMod\state\answers\<ID>.json" --next --inline auto

# Прогресс, остаток и расходы
python eet_tool.py progress --work "work\MyMod"
python eet_tool.py progress --work "work\MyMod" --json
python eet_tool.py progress --work "work\MyMod" --chunk dial_01

# Ручная вычитка спорных строк
python eet_tool.py export-review --work "work\MyMod" --output "work\MyMod\reports\review_edit.jsonl"
python eet_tool.py import-review --work "work\MyMod" --input "work\MyMod\reports\review_edit.jsonl" --author "editor"

# Глоссарий, память переводов и точечная правка "вы/ты"
python eet_tool.py build-glossary --work "work\MyMod"
python eet_tool.py slice-all --work "work\MyMod"
python eet_tool.py slice-glossary --work "work\MyMod" --chunk dial_01
python eet_tool.py tm-import "D:\Projects\ESP\FinishedMod.xml"
python eet_tool.py extract-pronouns --work "work\MyMod" --mode vy

# Записать перевод прямо поверх исходного XML (старый вариант)
python eet_tool.py apply "D:\Projects\ESP\MyMod.xml" --work "work\MyMod"
```

- **Облако и лимит бюджета:** `translate` поддерживает `--mode cloud` и `--mode hybrid` (книги в облако, остальное локально), если в [config.example.json](config.example.json) включён `allow_cloud: true`, ключ задан в переменной окружения, указаны тарифы и передан `--max-cost-usd`. Перед каждым запросом резервируется его верхняя цена.
- **Режим через переменную среды:**
  ```powershell
  $env:EET_TRANSLATOR_MODE = "local"     # переводить через LM Studio
  Remove-Item Env:EET_TRANSLATOR_MODE    # вернуть режим агента (по умолчанию)
  ```
  Явный `--mode` всегда главнее переменной.
- **Коды выхода:** `0` — готово; `2` — ошибка аргументов/конфига; `3` — перевод не завершён или есть строки на вычитку; `4` — сервер недоступен; `5` — упёрлись в бюджет; `6` — папка `work` от другого файла или занята.
- **Откат и автотесты:** с `--output` исходник и `orig_backup.xml` не меняются (достаточно удалить новый файл). Тесты без GPU и сети: `python -m unittest discover -s tests -v`.

</details>

## Замеры на реальном моде

Чистый A/B-тест в двух пустых сессиях на **`thievery_DEE1AC14.xml`** (833 записи, 503 переведённые строки, без субагентов, данные из `opencode.db`):

| Показатель | Без скилла (A) | Со скиллом (B) | B, только перевод* |
|---|---:|---:|---:|
| Всего токенов | 12 165 419 | **10 181 571** (-16,3%) | **4 052 681** |
| Cache read | 11 774 208 | **9 757 440** (-17,1%) | **3 693 184** |
| Input (uncached) | 273 066 | 301 499 (+10,4%) | **260 561** |
| Output | 44 683 | 44 646 (-0,1%) | **33 965** |
| Reasoning | 73 462 | 77 986 (+6,2%) | **64 971** |
| Время | 20 мин 22 с | **17 мин 59 с** (-11,7%) | **14 мин 03 с** |
| Пропущено `SCPT.SCDA` | 119 | **0** | **0** |
| Затёрто старых `STATUS=98/52` | 136 | **0** | **0** |

*\*В «Со скиллом (B)» включён сбор подробного отчёта из `opencode.db` (как в A — для честного сравнения). В «B, только перевод» отчёт вычтен (`6,06M` cache read и `4 мин 17 с`).*

- **Без скилла (A):** пропущено 119 `SCPT.SCDA`, затёрто 136 старых статусов (`98`/`52`), канон 1С нарушен («Черный конь», «Тибер Септим I», «имп»), книга *The Real Barenziah* переведена с нуля, 3 ошибки пола ГГ.
- **Со скиллом (B):** все 503 строки переведены в `STATUS=50`, старые статусы целы, *The Real Barenziah* подхвачена по 1С (`1c_refs`, сходство `0,799`), `Auto-1C` сэкономил 21 строку и дедупликация — 12. Аудит чистый (`0` ошибок).

### Живой прогон обновлённой очереди

На живом прогоне мода `The Last Thundercat_EFC39925.xml` (119 записей, 84 переводимые строки: сущности, скрипты, журнал квеста, книга и 6 тем диалогов) весь перевод от `prepare` до готового XML уложился в **5 задач** и **11 вызовов инструментов** — 6 запусков скрипта и 5 записей файла ответа. Отдельно читать файлы задач агенту вообще не пришлось: все 5 пачек (от 717 Б до 7,2 КБ в компактном JSON) поместились в `--inline auto`, а все 6 диалоговых сцен ушли одной пачкой без разрывов. Для сравнения, по старой схеме (без упаковки целых сцен и без `--next --inline`) этот же мод требовал 11 задач и примерно 36–38 вызовов — больше чем в три раза чаще. Все 84 строки приняты с первой попытки, аудит прошёл с нулём ошибок и предупреждений.

## Правила перевода

- Ваниль строго по канону 1С из `bdd.sqlite` («Защитник Сиродила», «Университет волшебства», «Земное кольцо», «компания "Черный лес"», «дэйдра/дэйдрический»).
- Вместо `ё`, `Ё`, `«`, `»`, `—`, `–`, `…` и кривых кавычек используются `е`, `Е`, `"`, `-`, `...` (ограничение шрифтов 1С, проверка `cp1251`).
- В диалогах к игроку на «ты» («вы» — только ко множеству людей).
- Про игрока — без мужского и женского рода, нейтрально.

## Другие игры и проверка перевода

| Серия | Репозитории |
|---|---|
| **The Elder Scrolls** | [TES III: Morrowind](https://github.com/VadimGlinskiy/morrowind-mod-translator) · **TES IV: Oblivion** · [TES V: Skyrim](https://github.com/VadimGlinskiy/skyrim-mod-translator) |
| **Fallout** | [Fallout 3](https://github.com/VadimGlinskiy/fallout3-mod-translator) · [Fallout: New Vegas](https://github.com/VadimGlinskiy/vegas-mod-translator) · [Fallout 4](https://github.com/VadimGlinskiy/fallout4-mod-translator) |
| **Проверка (QA)** | [Universal Mod Translation QA](https://github.com/VadimGlinskiy/mod-translation-qa) — независимая офлайн-проверка готовых XML (орфография, грамматика, смысл, теги, автопатчи) |

## Лицензия

[Apache 2.0](LICENSE)
