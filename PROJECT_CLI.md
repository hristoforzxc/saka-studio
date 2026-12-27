# Проекты saka studio из командной строки

Команда `scan` создаёт локальный снимок файлов. Команда `search` ищет текст или байты в файлах из снимка. Команда `diff` сравнивает два снимка, даже если исходные файлы уже недоступны. Всем трём командам нужны параметр `-o` и **новое имя** результата. Папка для результата должна существовать. Сохраняйте снимки и отчёты за пределами исследуемой папки, чтобы они не попали в следующий снимок.

## Готовая сборка Windows x64

В PowerShell перейдите в папку распакованного комплекта. У `SakaStudio.exe` нет консоли. В режиме `--project-cli` программа работает без окна и записывает результат в указанный файл. Для ожидания и чтения кода завершения используйте `Start-Process` с параметрами `-Wait -PassThru`.

```powershell
$studio = (Resolve-Path -LiteralPath .\SakaStudio.exe).Path
$folder = (Get-Location).Path
$proc = Start-Process -FilePath $studio -WorkingDirectory $folder -WindowStyle Hidden -Wait -PassThru -ArgumentList '--project-cli scan ".\demo.sample" -o ".\before.saka"'
$proc.ExitCode

$proc = Start-Process -FilePath $studio -WorkingDirectory $folder -WindowStyle Hidden -Wait -PassThru -ArgumentList '--project-cli search ".\before.saka" "KERNEL32.dll" -o ".\hits.json"'
$proc.ExitCode
Get-Content -LiteralPath .\hits.json -Encoding utf8 -Raw

$proc = Start-Process -FilePath $studio -WorkingDirectory $folder -WindowStyle Hidden -Wait -PassThru -ArgumentList '--project-cli scan ".\demo.sample" ".\README.md" -o ".\after.saka"'
$proc.ExitCode

$proc = Start-Process -FilePath $studio -WorkingDirectory $folder -WindowStyle Hidden -Wait -PassThru -ArgumentList '--project-cli diff ".\before.saka" ".\after.saka" -o ".\changes.csv"'
$proc.ExitCode
Import-Csv -LiteralPath .\changes.csv -Delimiter ';' -Encoding utf8
```

В учебном файле строка `KERNEL32.dll` начинается со смещения 131046. При сравнении второй снимок содержит один дополнительный файл `README.md` со статусом `added`.

## Запуск из исходников

В папке с `project_cli.py` нужен только Python 3.12. Справка по параметрам доступна через `--help`. Снимки совместимы с вкладкой «Проект».

```powershell
python -X utf8 project_cli.py --help
python -X utf8 project_cli.py search --help
python -X utf8 project_cli.py scan .\demo.sample -o .\first.saka
python -X utf8 project_cli.py search .\first.saka "4D 5A" --mode HEX -o .\bytes.csv
python -X utf8 project_cli.py scan .\demo.sample .\sakust-src -o .\second.saka
python -X utf8 project_cli.py diff .\first.saka .\second.saka -o .\delta.json
$LASTEXITCODE
```

## Форматы и ограничения

- `scan PATH... -o NAME.saka` принимает несколько файлов и папок. Подпапки обходятся автоматически. Сетевые пути, ссылки и точки повторной обработки пропускаются либо отклоняются. Снимок содержит абсолютные пути, размеры, время изменения, типы и SHA-256. Содержимое файлов в него не входит.
- `search NAME.saka QUERY [--mode MODE] -o FILE` ищет точные совпадения с учётом регистра, включая перекрывающиеся. Режимы — `UTF-8` по умолчанию, `"UTF-16 LE"`, `"UTF-16 BE"` и `HEX`. Для HEX подходят `4D5A` и `"4D 5A"`. Если размер, время изменения или SHA-256 файла изменились, его результаты исключаются. Создайте новый снимок, чтобы искать в текущей версии. В JSON есть массив `hits`, число зарегистрированных предупреждений `error_count` и признак ограничения `truncated`. Поля `offset` и `length` измеряются в байтах, смещения начинаются с нуля. Поле `preview` содержит фрагмент файла.
- `diff OLD.saka NEW.saka -o FILE` возвращает только изменения. Возможные статусы — `added`, `removed`, `changed`, `renamed`. Совпадение размера и SHA-256 у одной исчезнувшей и одной появившейся записи считается вероятным перемещением. Изменение только времени записи пропускается. JSON содержит массив `changes`.
- Для `search` и `diff` укажите расширение `.json` или `.csv`. JSON записывается в UTF-8. CSV содержит заголовок и использует UTF-8 с BOM и разделитель «точка с запятой». Перед передачей результатов проверьте пути и фрагменты текста. Запрос может сохраниться в истории оболочки.
- Лимиты на одну операцию — 5 000 источников, 50 000 путей при обходе, 5 000 файлов, 16 ГиБ чтения, 5 000 совпадений, 100 сообщений об ошибках. Длина пути ограничена 2 048 символами, запрос — 64 КиБ после кодирования, снимок — 32 МиБ.

## Коды завершения

При неполном обходе команда `scan` записывает в снимок признак `"partial": true`. Поиск по такому снимку и сравнение с ним в любом порядке сохраняют отчёт и возвращают код 3, даже если новых ошибок чтения нет. В неполном отчёте JSON тоже есть признак `"partial": true`. Для CSV проверяйте код завершения. Пропуски в снимке могут выглядеть как добавление или удаление файлов.

| Код | Значение |
|---|---|
| 0 | Операция завершена или показана справка. Пустой список совпадений или изменений тоже считается успехом. |
| 1 | Ошибка чтения, проверки снимка или записи. Этот код возвращается и при попытке заменить существующий файл результата. |
| 2 | Неверные параметры, формат запроса или расширение результата. |
| 3 | Частичный результат сохранён. Один из снимков неполный, некоторые файлы недоступны, изменились или превышен лимит. |
| 130 | Процесс Python получил прерывание с клавиатуры. |
