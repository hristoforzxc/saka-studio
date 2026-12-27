# Компоненты saka studio для Windows x64

В таблице приведены версии из окружения сборки. Копии лицензий лежат в каталоге `licenses`. В архиве исходников saka studio находятся файлы приложения, тесты и скрипты сборки. Сторонние проекты распространяются отдельно их авторами.

| Компонент | Назначение | Лицензия и файл в комплекте |
|---|---|---|
| [CPython 3.12.7](https://github.com/python/cpython/tree/v3.12.7) | Среда выполнения графического приложения | PSF и сопутствующие уведомления в `Python.txt` |
| [Qt 6.12.0](https://code.qt.io/cgit/qt/qt5.git/), [PySide6 Essentials и Shiboken6 6.12.0](https://code.qt.io/cgit/pyside/pyside-setup.git/) | Окна, графика и связь Qt с Python | Для модулей с LGPLv3 см. `LGPL-3.0.txt` и `GPL-3.0.txt`. У дополнительных модулей Qt и их зависимостей могут быть собственные условия. |
| [Capstone 5.0.9](https://www.capstone-engine.org) | Чтение машинных инструкций | BSD, `capstone-5.0.9.txt` |
| [LIEF 1.0.0](https://github.com/lief-project/LIEF) | Структуры PE, ELF и Mach-O | Apache 2.0, `Apache-2.0.txt` |
| [dnfile 0.18.0](https://github.com/malwarefrank/dnfile) | Метаданные .NET | MIT, `dnfile-0.18.0.txt` |
| [dncil 1.0.2](https://github.com/mandiant/dncil) | Чтение CIL | Apache 2.0, `dncil-1.0.2.txt` |
| [pefile 2024.8.26](https://github.com/erocarrera/pefile) | Чтение PE для dnfile | MIT, `pefile-2024.8.26.txt` |
| [PyInstaller 6.22.3](https://github.com/pyinstaller/pyinstaller) | Упаковка приложения и загрузчик | GPLv2 или более поздняя версия со специальным исключением. См. `pyinstaller-6.22.3.txt`. |

## Сборка и замена библиотек

Ядро, консольный клиент и учебный пример собраны с помощью [Sakust](https://github.com/hristoforzxc/Sakust) версии 0.3.0 из ветки main. Компилятор и средства сборки Microsoft в комплект не входят. В каталоге `sakust-src` находятся модули saka studio и адаптер Windows на C. Нативная библиотека использует Windows CNG для вычисления SHA-256.

Библиотеки Qt загружаются динамически. Для работы с другой совместимой сборкой Qt создайте виртуальное окружение по инструкции в README, установите в него соответствующие версии PySide6 Essentials и Shiboken6 и запустите `python -X utf8 main.py --self-test`. Затем запустите `python -X utf8 main.py` или пересоберите EXE командой `python -X utf8 build.py`. Используйте Python из созданного окружения.

## Внешние программы

Справочник содержит названия и адреса проектов. Адаптеры используют отдельно установленные программы. Сами программы, их дистрибутивы и среды Java и .NET в комплект не включены. Для основного просмотра файлов в saka studio их установка не требуется.
