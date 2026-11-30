# SO-101 в Docker

## Установка Docker

- **Windows x64.** Если WSL ещё нет, выполните `wsl --install -d Ubuntu` в PowerShell от администратора. После перезагрузки откройте Ubuntu один раз и закончите настройку. Скачайте и запустите установщик Docker Desktop для Windows x86_64. Используйте движок WSL 2. [Установка WSL](https://learn.microsoft.com/en-us/windows/wsl/install) · [Docker Desktop для Windows](https://docs.docker.com/desktop/setup/install/windows-install/)
- **Linux x64.** Установите Docker Engine по инструкции для своего дистрибутива. На Ubuntu добавьте официальный репозиторий Docker и установите пакеты из него. Проверьте, что служба запущена и `docker info` работает от вашего пользователя. [Установка Docker Engine](https://docs.docker.com/engine/install/) · [Инструкция для Ubuntu](https://docs.docker.com/engine/install/ubuntu/) · [Настройка доступа без sudo](https://docs.docker.com/engine/install/linux-postinstall/)
- **macOS.** Скачайте Docker Desktop для Apple Silicon или Intel. Откройте `.dmg`, перетащите Docker в «Программы» и запустите его. [Docker Desktop для Mac](https://docs.docker.com/desktop/setup/install/mac-install/)

## Запуск SO-101

Скачайте репозиторий целиком. Откройте терминал в папке `so101` и выполните команду для своей ОС.

| Система | Что установить заранее | Команда установки |
| --- | --- | --- |
| Windows x64 | Docker Desktop с WSL 2 и дистрибутив WSL | `.\windows\install-path.cmd` в PowerShell |
| Linux x64 | Python 3 и локальный Docker Engine с доступом к его сокету | `bash linux/install.sh` |
| macOS | Docker Desktop. Установщик использует Homebrew для `uv` и `ffmpeg` | `bash macos/install.sh` в Terminal.app |

Откройте новый терминал после установки. `so101 start` при первом запуске скачает зависимости и соберёт образ из общего Dockerfile. На Mac с Apple Silicon эта версия использует эмуляцию `linux/amd64`.

```text
so101 start --no-usb
so101 stop
so101 setup-usb
so101 start
```

Первый запуск без USB позволяет проверить Docker. Для работы с оборудованием выполните настройку USB и запустите контейнер с подключёнными руками и камерами. На macOS разрешение на камеры выдаётся терминалу, из которого запускается лаунчер.

На Windows при первом `so101 setup-usb` лаунчер проверит наличие `usbipd-win` и при необходимости скачает и запустит официальный установщик. Подтвердите запрос Windows на права администратора. При обычном `so101 start` эта проверка выполняется, если уже сохранена конфигурация USB. [Официальный установщик usbipd-win](https://github.com/dorssel/usbipd-win/releases/tag/v5.3.0)

Внутри контейнера `so101 --help` показывает команды калибровки, телеоперации, работы с датасетами и запуска модели. Для просмотра камер во время записи вызовите `so101 viewer` во втором терминале на компьютере. На Linux для просмотра нужен `rerun` или `uvx` в PATH.

Данные хранятся в `so101/workspace` на компьютере. В контейнере это `/workspace`. На Windows, Linux и macOS настройки устройств сохраняются локально в `so101/.launcher`.
