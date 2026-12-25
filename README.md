# Oblivion Mod Translator

Скрипт (`eet_tool.py`) и скилл для нейросетей (`SKILL.md`), чтобы переводить моды на TES IV: Oblivion на русский (под 1С). Работает с XML из ESP-ESM Translator (EET4). Нужен только Python 3.10+, ничего доустанавливать не надо.

## Зачем это вообще

Если просто кинуть нейросети XML мода и сказать «переведи», она кучу токенов и времени сжигает зря:
- каждый раз перечитывает базу 1С на 35 МБ;
- тащит весь глоссарий в каждом запросе;
- переводит одинаковые книги и реплики по два раза;
- ставит `ё`, `«»`, `—`, `…`, которых нет в шрифтах 1С Oblivion (в игре вместо них квадраты).

`eet_tool.py` берет эту рутину на себя. Нейросеть занимается только самим переводом.

## Как работает

1. **Выгрузка из игры.** Ты открываешь мод (`.esp`/`.esm`) в программе ESP-ESM Translator и сохраняешь его в `.xml`.
2. **Подготовка (делает скрипт за пару секунд).** Скрипт делает резервную копию оригинала, выкидывает служебный код и мусор, сам подставляет готовые переводы ванильных имён/предметов/книг из официальной базы (и из прошлых твоих модов через `tm.sqlite`), убирает дубли и делит оставшийся текст на аккуратные пронумерованные пачки.
3. **Словарь мода.** Сначала нейросеть переводит только короткую пачку с именами персонажей, названиями мест и предметов. Из этого скрипт собирает единый словарь мода, чтобы один и тот же персонаж или предмет везде назывался одинаково.
4. **Короткие шпаргалки на каждую пачку.** Для каждого куска текста скрипт вырезает только те термины из словаря и официальной базы, которые реально встречаются в этом куске — нейросеть не перечитывает всю базу заново.
5. **Перевод по кускам (можно прерываться).** Python выдаёт модели только одну короткую пачку за раз (с защитой HTML-тегов, `%%` и `%s`/`%d` маркерами `[[T0]]`/`[[P1]]`), сохраняет каждую принятую строку в `state/project.sqlite`, после журнала сам собирает `PLOT_SUMMARY.md` без вызовов модели и повторяет только битые ключи. Если сессия оборвётся, следующий запуск продолжит ровно с непринятых строк.
6. **Проверка на ошибки.** В движке и файловой очереди маркеры тегов и спецификаторов (`%s`, `%d`, `%%`, HTML) проверяются автоматически по составу и порядку до восстановления. `eet_tool audit` дополнительно проверяет пропуски, HTML-теги книг, символы шрифта 1С, `cp1251`, пробелы перед `!`/`?`, статус 80 и эвристики обращений/рода.
7. **Безопасная сборка обратно.** Если ошибок нет, скрипт автоматически меняет английские картинки-буквицы в книгах (`Book/fancy_font/...`) на русские буквицы 1С (`Book_rus/fancy_font/r_01..28.dds`, а для редких букв без текстуры убирает чужую латинскую картинку), подставляет все переводы во временный файл, перепроверяет целостность XML и публикует результат (не трогая служебные поля, BOM и CRLF). С `--output` собирается новая копия XML, а исходник остаётся нетронутым. Всем новым строчкам ставится статус `50` («На проверке», не зелёный `99`).

`manifest.json` версии 1 хранит SHA-256 исходного `orig_backup.xml` и отдельно хеш итоговой копии (`output_xml_sha256` при `--output` или `applied_xml_sha256` при старом `apply`). Свежесть аудита проверяется по исходнику, картам `out/*.json` и `dups.json`. Старые manifest без версии и хешей остаются читаемыми.

## Как пользоваться

### 1. Скачать

```powershell
git clone https://github.com/VadimGlinskiy/oblivion-mod-translator.git D:\Projects\oblivion-mod-translator
```

Если нужно пересобрать индекс из другого файла базы Oblivion (1C), укажи путь к нему:

```powershell
python D:\Projects\oblivion-mod-translator\eet_tool.py index-bdd --bdd "ПУТЬ_К_BDD.xml"
```

### 2. Подключить скилл

Скопируй [SKILL.md](SKILL.md) в папку скиллов твоего агента (OpenCode, Claude Code, Antigravity и т. п.):

```text
C:\Users\ТВОЕ_ИМЯ\.agents\skills\oblivion-mod-translate\SKILL.md
```

Если репа лежит не в `D:\Projects\oblivion-mod-translator`, поменяй путь внутри `SKILL.md`.

### 3. Перевести мод

Есть два основных способа — **через агента** (по умолчанию) или **автономно через локальную модель** (LM Studio / `llama-server`):

- **Через агента (`agent`, по умолчанию):** выгрузи `.esp` из ESP-ESM Translator в `.xml` и напиши агенту:

```text
Переведи мод для Oblivion по скиллу oblivion-mod-translate:
Файл: D:\Projects\ESP\MyMod.xml
Описание мода: [описание с Nexus или путь к README]
```

Агент работает через файловую очередь `prepare` → `next-task` → `submit-task` → `progress --json` → `apply --output` и читает только по одной маленькой пачке за раз.

- **Автономно через локальный сервер (`local`, без интернета и от окна 4096 токенов):** запусти модель в LM Studio (`http://127.0.0.1:1234/v1`) и выполни:

```powershell
python eet_tool.py translate "D:\Projects\ESP\MyMod.xml" --work "work\MyMod" --mode local --config "config.example.json" --output "D:\Projects\ESP\MyMod.ru.xml"
```

Переменная `$env:EET_TRANSLATOR_MODE = "local"` (или `"agent"`) задаёт режим по умолчанию, а явный `--mode` всегда главнее. При `--resume` сохраняется режим, в котором проект был начат.

Потом залей готовый `.xml` обратно в ESP-ESM Translator. Переведенные строки будут висеть со статусом `50` («На проверке») — можно спокойно пробежаться глазами и собрать `.esp`.

## Команды вручную

```powershell
# Найти термин в базе 1С
python eet_tool.py lookup "Champion of Cyrodiil" "Mundane Ring" "Blackwood Company"

# Проверить XML, подставить ваниль 1С, убрать дубли и порезать на куски
python eet_tool.py prepare "D:\Projects\ESP\MyMod.xml" --work "work\MyMod"

# Оценить план без обращения к модели; JSON-файл создаётся только с --report
python eet_tool.py estimate "D:\Projects\ESP\MyMod.xml" --config config.json --report "estimate.json"

# Создать проект и перевести через локальный сервер (или продолжить после прерывания)
python eet_tool.py translate "D:\Projects\ESP\MyMod.xml" --work "work\MyMod" --mode local --config config.example.json --output "D:\Projects\ESP\MyMod.ru.xml"
python eet_tool.py translate "D:\Projects\ESP\MyMod.xml" --work "work\MyMod" --mode local --config config.example.json --resume --output "D:\Projects\ESP\MyMod.ru.xml"

# Файловая очередь для агента (выдача одной короткой пачки и приём ответа вне out/)
python eet_tool.py next-task --work "work\MyMod"
python eet_tool.py submit-task --work "work\MyMod" --task-id "<ID>" --response "work\MyMod\state\answer.json"

# Посмотреть этап, готовые ключи, остаток, предупреждения и журнал расходов (текстом или компактным JSON)
python eet_tool.py progress --work "work\MyMod"
python eet_tool.py progress --work "work\MyMod" --json
python eet_tool.py progress --work "work\MyMod" --chunk dial_01

# Экспорт и импорт спорных строк для ручной вычитки
python eet_tool.py export-review --work "work\MyMod" --output "work\MyMod\reports\review_edit.jsonl"
python eet_tool.py import-review --work "work\MyMod" --input "work\MyMod\reports\review_edit.jsonl" --author "editor"

# Собрать общий глоссарий мода (после перевода out/ent_*.json)
python eet_tool.py build-glossary --work "work\MyMod"

# Сделать короткие глоссарии сразу для всех кусков (кроме ent_*)
python eet_tool.py slice-all --work "work\MyMod"

# Или под один кусок
python eet_tool.py slice-glossary --work "work\MyMod" --chunk dial_01

# Пополнить общую память переводов из готового мода (prepare подхватит ее сам)
python eet_tool.py tm-import "D:\Projects\ESP\FinishedMod.xml"

# Выгрузить из старого перевода только диалоги с "вы" (или "ты") в chunks\pronouns.txt для точечной правки
python eet_tool.py extract-pronouns --work "work\MyMod" --mode vy

# Проверить перевод и сохранить полный машиночитаемый аудит
python eet_tool.py audit "D:\Projects\ESP\MyMod.xml" --work "work\MyMod" --report "work\MyMod\audit_report.json"

# Собрать проверенный перевод в новый XML, не перезаписывая исходник
python eet_tool.py apply "D:\Projects\ESP\MyMod.xml" --work "work\MyMod" --output "D:\Projects\ESP\MyMod.ru.xml"

# Старый вариант apply без --output сохраняет поведение записи в исходный путь
python eet_tool.py apply "D:\Projects\ESP\MyMod.xml" --work "work\MyMod"
```

`translate` принимает `--mode agent|local|cloud|hybrid`, `--config` (пример: [config.example.json](config.example.json)), `--resume`, `--output` и `--max-cost-usd`:
- **Режим `agent` (по умолчанию):** файловая очередь `prepare` → `next-task` → `submit-task` → `progress --json` → `apply --output` (без сетевых вызовов, состояние в `work/<Mod>/state/project.sqlite`, релевантные 1С-термины подмешиваются из `glossary.json` и `bdd.sqlite`).
- **Режим `local`:** автономный перевод через локальный OpenAI-совместимый сервер на `127.0.0.1` (LM Studio / `llama-server`), работает от окна `4096` токенов, защищает теги маркерами, сам дробит длинные книги, уменьшает пачку при `finish_reason=length` и собирает `PLOT_SUMMARY.md` на Python.
- **Режимы `cloud` и `hybrid`:** включаются только явно при `budget.allow_cloud=true`, HTTPS-профиле `profiles.cloud`, ключе из переменной окружения, заданных `Decimal`-ставках и положительном лимите `max_cost_usd` (если заданы оба лимита — конфиг и `--max-cost-usd`, действует более строгий). Верхняя стоимость резервируется до каждого платного вызова; при тайм-ауте резерв удерживается до сверки.
- **Дополнительная экономия (модули `translator/reuse.py`, `translator/transport.py`):** таблица происхождения TM (`tm_provenance`: черновики `STATUS=50` не попадают в доверенную память), безопасные fuzzy-подсказки, декларативные утверждённые шаблоны для предметов с русской плюрализацией (`1/2/5/11/21`), проектный локальный кэш ответов с повторной валидацией и `compact`-транспорт (`1|текст`) для простых строк.
- **Выбор режима:** явный `--mode` имеет приоритет над переменной `EET_TRANSLATOR_MODE` (`agent` или `local`; при `--resume` сохраняется режим из `manifest.json`).
- **Ручная вычитка:** `export-review --work <dir> --output <file.jsonl>` и `import-review --work <dir> --input <file.jsonl> --author <name>`.

Для новых команд (`estimate`, `translate`, `progress`, `next-task`, `submit-task`, `export-review`, `import-review`, `apply --output`) коды завершения: `0` — успех (`WARN` не ломает код `0`); `2` — аргумент или конфигурация (включая `--force` с `--output`); `3` — данные, незавершённый перевод или обязательный `REVIEW`; `4` — сервер недоступен; `5` — остановка по бюджету; `6` — несовместимая рабочая папка или занятая блокировка. Старые команды сохраняют прежние коды.

**Схемы, откат и тесты:** форматы зафиксированы в [manifest.schema.json](manifest.schema.json), [output_registry.schema.json](output_registry.schema.json) и [audit_report.schema.json](audit_report.schema.json). При `apply --output` исходный XML и `orig_backup.xml` остаются нетронутыми — для отката достаточно удалить новую копию и открыть исходник в EET4. Быстрые синтетические тесты (без GPU и сети): `python -m unittest discover -s tests -v`; тяжёлые прогоны по P0-фикстурам: `python -m unittest tests/local_p0_baselines.py -v`.

## Тест на реальном моде

Чистый A/B-тест в **двух отдельных пустых сессиях** на **`thievery_DEE1AC14.xml`** (833 записи, 503 переведенные строки, без сабагентов). Одна и та же модель, цифры из `opencode.db` (`session_v2`):

| Что мерили | Без скилла (A) | Со скиллом (B) | B, только перевод* |
|---|---:|---:|---:|
| Всего токенов | 12 165 419 | **10 181 571** (-16,3%) | **4 052 681** |
| Cache read | 11 774 208 | **9 757 440** (-17,1%) | **3 693 184** |
| Input (uncached) | 273 066 | 301 499 (+10,4%) | **260 561** |
| Output | 44 683 | 44 646 (-0,1%) | **33 965** |
| Reasoning | 73 462 | 77 986 (+6,2%) | **64 971** |
| Время | 20 мин 22 с | **17 мин 59 с** (-11,7%) | **14 мин 03 с** |
| Пропущено `SCPT.SCDA` | 119 | **0** | **0** |
| Затерто старых `STATUS=98/52` | 136 | **0** | **0** |

*В последних двух колонках разные границы: в тесте мы просили обе сессии собрать подробный отчет из `opencode.db`. В колонке «Со скиллом (B)» отчет включен — это честное сравнение с A (`-16,3%` токенов, `-11,7%` времени). В колонке «B, только перевод» отчет вычтен (он съел `6,06M` `Cache read` и `4 мин 17 с`) — примерно столько уходит в обычной работе, когда отчет не нужен.

**Что сломалось без скилла (A):**
- Пропущено **119** скриптовых строк `SCPT.SCDA` (остались на английском в `STATUS=0`).
- Затерто **136** старых статусов мода (`STATUS=98`: было `149`, стало `41`; `STATUS=52`: было `28`, стало `0`).
- Мимо канона 1С: «Черный конь» вместо «Вороного курьера», «Тибер Септим I» вместо «Тайбера Септима», «имп» вместо «беса».
- *The Real Barenziah, Part 2 (Uncut Edition)* переведена целиком с нуля.
- В ходе ручной проверки приходилось править 3 ошибки пола ГГ (`ты слышал`, `Ты пришел`, `ты добыл`).

**Что уцелело со скиллом (B):**
- Все **503** нужные строки переведены и записаны со `STATUS=50` — ни одного пропуска (включая все `119` `SCPT.SCDA`).
- Все старые статусы мода нетронуты (`98`: `149`, `52`: `28`, `1`: `1`), `0` мутаций служебных полей.
- Канон 1С выдержан, а *The Real Barenziah, Part 2 (Uncut Edition)* подхвачена через `1c_refs` (`partial:Book2CommonRealBarenziahV2`, сходство с 1С `0,799` с учетом восстановленной вырезанной Храмом сцены).
- Итоговый XML полностью чист: валидный, BOM, CRLF (`0` одиночных LF), `0` запрещенных глифов, `0` ошибок `cp1251`, `0` расхождений HTML-тегов книг, `0` реальных ошибок пола ГГ.
- Экономия `prepare`: `Auto-1C` — 21 запись, дубли — 12 (включая копии Барензии), `Auto-TM` — 0 (`data/tm.sqlite` не был наполнен).

## Правила перевода в скилле

- Ваниль только по 1С из `bdd.sqlite` («Защитник Сиродила», «Университет волшебства», «Земное кольцо», «компания "Черный лес"», «дэйдра/дэйдрический»).
- Вместо `ё`, `Ё`, `«`, `»`, `—`, `–`, `…` и кривых кавычек пишем `е`, `Е`, `"`, `-`, `...`.
- В диалогах к игроку на «ты» («вы» только если людей несколько).
- Про игрока не пишем в мужском или женском роде — держим нейтрально.

## Другие игры

- [TES III: Morrowind](https://github.com/VadimGlinskiy/morrowind-mod-translator)
- **TES IV: Oblivion** (этот репозиторий)
- [TES V: Skyrim](https://github.com/VadimGlinskiy/skyrim-mod-translator)
- [Fallout 3](https://github.com/VadimGlinskiy/fallout3-mod-translator)
- [Fallout: New Vegas](https://github.com/VadimGlinskiy/vegas-mod-translator)
- [Fallout 4](https://github.com/VadimGlinskiy/fallout4-mod-translator)

## Лицензия

[Apache 2.0](LICENSE)
