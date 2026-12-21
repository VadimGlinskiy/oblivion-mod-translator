# Oblivion Mod Translator (`eet_tool.py`)

Токено-экономичный CLI-инструмент и скилл для качественного литературного перевода модов TES IV: Oblivion (XML из ESP-ESM Translator) в каноне официальной локализации 1С.

## Зачем это нужно
- **Быстрый 1С-поиск (`data/bdd.sqlite`):** 35-мегабайтная база `BDD_Oblivion_Eng-Rus.xml` индексируется один раз в SQLite; автоподбор ванильных локаций, NPC, книг и терминов работает за миллисекунды.
- **Сверхкомпактные чанки:** убирает шумные пути `Audio:` / `Meshes:` и повторяющиеся JSON-ключи, дедуплицирует одинаковые книги (`open`/`closed`) и повторяющиеся реплики одного NPC.
- **Микро-глоссарий под каждый чанк (`slice-glossary`):** вместо передачи всего глоссария на 1 000+ терминов в каждый чанк выдает только те термины, которые реально встречаются в данном чанке (экономия 80–90% токенов глоссария).
- **Жесткий автоаудит (`audit`):** 0 пропусков, 0 запрещенных для шрифтов 1С символов (`ёЁ«»—–…`), 100% `cp1251`, проверка HTML-тегов книг 1-в-1, проверка обращений на «вы» и гендерно-нейтрального пола ГГ.
- **Безопасная запись (`apply`):** сохраняет UTF-8 BOM, CRLF и все нетронутые поля XML байт-в-байт, проставляя `<STATUS>99</STATUS>` для чистого импорта в ESP-ESM Translator.

## Быстрый старт
```powershell
# 1. Один раз проиндексировать эталонную базу 1С:
python eet_tool.py index-bdd

# 2. Подготовить мод (валидация, авто-1С, дедупликация, чанки):
python eet_tool.py prepare "D:\Projects\ESP\MyMod.xml" --work "work\MyMod"

# 3. После перевода ent_*.json собрать общий глоссарий:
python eet_tool.py build-glossary --work "work\MyMod"

# 4. Нарезать микро-глоссарий под конкретный чанк:
python eet_tool.py slice-glossary --work "work\MyMod" --chunk dial_01

# 5. Проверить перевод и записать обратно в XML:
python eet_tool.py audit "D:\Projects\ESP\MyMod.xml" --work "work\MyMod"
python eet_tool.py apply "D:\Projects\ESP\MyMod.xml" --work "work\MyMod"
```

## Глобальный скилл
Скилл `oblivion-mod-translate` установлен в `C:\Users\vadim-devops\.agents\skills\oblivion-mod-translate\SKILL.md` (копия также хранится в корне этого репозитория), поэтому все ИИ-агенты автоматически знают пайплайн, правила 1С и команды `eet_tool.py`.
