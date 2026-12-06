# Docker для LeRobot

Руки собраны, полигон готов. Теперь нужно подключить оборудование к компьютеру. Допустим, у меня робот подключён к Linux, а у вас к Windows. Запустить LeRobot нам обоим нужно одинаково, но компьютеры по-разному видят платы и камеры, да и версии Python у нас могут отличаться. Как тогда написать одну инструкцию, по которой у обоих всё заработает?

В статье про Docker вы уже собирали образ вручную. Для SO-101 мы собрали в одном образе Python 3.12, LeRobot 0.7.0 и всё необходимое для работы с моторами и камерами.

В архиве лежат скрипты для трёх ОС и общий `support/Dockerfile`. Скачайте и распакуйте архив, затем откройте папку `so101`.

[Скачать so101.zip](./downloads/so101.zip)

## Добавление so101 в PATH

Откройте терминал в распакованной папке `so101` и следуйте инструкции для своей ОС. Установщик добавит команду `so101` в `PATH`, чтобы вы могли вызывать её из любой папки.

### Windows

На Windows x64 скачайте Docker Desktop и выберите режим **WSL 2**. Если WSL ещё не установлен, выполните `wsl --install -d Ubuntu` в PowerShell от имени администратора. После установки перезагрузите компьютер и откройте Ubuntu один раз, чтобы завершить настройку. [Docker Desktop для Windows](https://docs.docker.com/desktop/setup/install/windows-install/) · [Установка WSL](https://learn.microsoft.com/ru-ru/windows/wsl/install)

Запустите Docker Desktop и проверьте в PowerShell, что `docker info` выводит сведения о сервере. Затем выполните из папки `so101`.

```powershell
.\windows\install.cmd
```

### Linux

На Linux x64 понадобятся Python 3 и Docker Engine. Установите Docker по инструкции для своего дистрибутива. Затем выполните `docker info` от своего пользователя и убедитесь, что команда выводит сведения о сервере. [Установка Docker Engine](https://docs.docker.com/engine/install/) · [Доступ к Docker без sudo](https://docs.docker.com/engine/install/linux-postinstall/)

Запустите установщик из папки `so101`.

```bash
bash linux/install.sh
```

### macOS

Скачайте Docker Desktop для Apple Silicon или Intel. Откройте `.dmg`, перенесите Docker в «Программы» и запустите его. Проверьте в **Terminal.app**, что `docker info` выводит сведения о сервере. На Apple Silicon образ запускается через эмуляцию `linux/amd64`. [Docker Desktop для macOS](https://docs.docker.com/desktop/setup/install/mac-install/)

Запустите установщик в **Terminal.app** из папки `so101`.

```bash
bash macos/install.sh
```

При необходимости установщик поставит через Homebrew `uv` и `ffmpeg`.

## Запуск контейнера без USB

После установки откройте новый терминал **на компьютере**. Руки и камеры для этой проверки можно оставить отключёнными.

```text
so101 start --no-usb
```

При первом запуске лаунчер скачает зависимости и соберёт образ. Когда появится Bash, проверьте текущую папку **внутри контейнера**.

```bash
pwd
```

Если команда вывела `/workspace`, контейнер запустился. Увидеть те же файлы на компьютере можно в папке `so101/workspace`. В ней будут храниться пробные снимки, датасеты и калибровки.

> [!NOTE] Первый запуск Rerun
> Rerun — программа для просмотра данных робота. В нашем комплекте через неё можно смотреть трансляцию с камер во время телеоперации или записи датасета.
>
> Если хотите смотреть трансляцию, запустите Rerun один раз заранее, пока тестовый контейнер ещё работает. Откройте **второй терминал на компьютере** и выполните `so101 viewer`. На Windows программа скачается при первом запуске. На macOS и Linux, если Rerun ещё не установлен, его загрузит `uvx`. На Linux для этого сначала установите `uv`. Подождите, пока откроется окно. Без подключённых камер оно будет пустым.

Введите `exit` в терминале с Bash, чтобы вернуться **в терминал компьютера**, затем остановите контейнер командой `so101 stop`.

## Подготовьте USB перед подключением робота

В следующей статье вы подключите руки и камеры и назначите им роли `leader`, `follower`, `top` и `front`. Назначения сохраняются в `so101/.launcher`.

### Windows

Проверьте в PowerShell, установлен ли `usbipd-win`, командой `usbipd --version`. Если PowerShell не находит команду, установите пакет через `winget`.

```powershell
winget install --interactive --exact --id dorssel.usbipd-win
```

Если `winget` недоступен, скачайте файл `*_x64.msi` со страницы релизов и запустите его. После установки откройте новый PowerShell и снова выполните `usbipd --version`. [Релизы usbipd-win](https://github.com/dorssel/usbipd-win/releases)

### macOS

Если система запросит доступ к камерам, разрешите его для **Terminal.app**, из которого запускаете `so101`.

## Без Docker

Вы также можете установить LeRobot напрямую на свой компьютер и работать без Docker. [Документация LeRobot](https://huggingface.co/docs/lerobot/installation)

## Дополнительные материалы

- [Docker Desktop для Windows](https://docs.docker.com/desktop/setup/install/windows-install/) и [подключение USB к WSL 2](https://learn.microsoft.com/ru-ru/windows/wsl/connect-usb)
- [Docker Engine для Ubuntu](https://docs.docker.com/engine/install/ubuntu/) и [Docker Desktop для macOS](https://docs.docker.com/desktop/setup/install/mac-install/)
- [Установка uv](https://docs.astral.sh/uv/getting-started/installation/) и [установка LeRobot](https://huggingface.co/docs/lerobot/installation)
- [Репозиторий команды sirius-lerobot со скриптами запуска](https://github.com/NightyStudios/sirius-lerobot)
