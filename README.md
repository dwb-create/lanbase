# LanBase

[![GitHub release](https://img.shields.io/github/v/release/dwb-create/lanbase?color=blue)](https://github.com/dwb-create/lanbase/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Platform: Windows](https://img.shields.io/badge/platform-Windows-informational)](#требования)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-yellow)](https://python.org)

> Localhost LAN companion for two PCs: folder sync, AirDrop-style file transfer, chat,
> shared notepad, device presence — no internet, no cloud, no server.

**LanBase** — домашняя утилита «два компа как один»: файлы, чат и внимание к сети
без интернета, без облаков и без установки серверов. Только Python и локальная сеть.

## Возможности

- **Устройства** — компы видят друг друга автоматически (presence каждые 5 сек), статус «в сети / оффлайн» обновляется сам
- **Синхронизация папки** — incremental push: передаются только изменённые файлы (по размеру и mtime)
- **Быстрая передача файла** — выбрал файл → он улетает на второй комп в папку приёмника
- **Входящие** — все принятые файлы в одном списке, двойной клик открывает
- **Чат** — сообщения выбранному устройству или всем сразу
- **Общий блокнот** — один текст на два компа, синхронизируется при печати
- **Уведомления** — всплывашки о файлах и сообщениях, с режимом «Не беспокоить»
- **Игровые серверы** — кнопка «Игры» находит запущенные серверы Minecraft, Source, Terraria, Valheim, Rust
- **Имя** — свой ник вместо имени компьютера
- **Трей и автозапуск** — сворачивается в трей, может стартовать с Windows

## Требования

- Windows 10+
- Python 3.8+ (tkinter идёт в комплекте)
- Для трея: `pip install pystray pillow` (start.bat ставит сам; без него программа работает как раньше)

## Запуск

```bat
start.bat
```

или

```bat
python lanbase.py
```

Программу нужно запустить **на обоих компах**. При первом запуске
Windows Firewall спросит про доступ — разрешите обе сети, иначе компы
не увидят друг друга.

## Как это работает

| Порт | Протокол | Зачем |
|------|----------|-------|
| 51820 | UDP | discovery + presence |
| 51821 | TCP | синхронизация и передача файлов |
| 51822 | TCP | чат |
| 51823 | TCP | общий блокнот |

Всё остаётся внутри локальной сети: никаких внешних серверов.

## Разработка

```bat
python test_lan.py
```

Тесты поднимают реальные сокеты на localhost и проверяют discovery,
присутствие, синхронизацию (полную, no-op и diff), входящие, чат и блокнот.

Сборка однофайлового exe (папку сборки держу вне репозитория, сам exe в git не попадает):

```bat
python -m PyInstaller --onefile --noconsole --name LanBase lanbase.py
```

## Файлы

- `lanbase.py` — всё приложение (сеть + GUI)
- `test_lan.py` — сетевые тесты
- `start.bat` — запуск с автоустановкой зависимостей трея
- `settings.json`, `notes.txt` — создаются программой, в git не попадают
