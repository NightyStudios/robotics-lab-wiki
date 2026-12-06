# SO-101 в Docker

[Скачайте архив so101.zip](https://nightystudios.github.io/robotics-lab-wiki/downloads/so101.zip), распакуйте его и откройте терминал в папке `so101`. Оттуда выполните команду установки для своей ОС.

| Система | Что установить заранее | Команда установки |
| --- | --- | --- |
| Windows x64 | Docker Desktop с WSL 2, дистрибутив WSL и `usbipd-win` для рук и камер | `.\windows\install.cmd` в PowerShell |
| Linux x64 | Python 3 и локальный Docker Engine с доступом к его сокету | `bash linux/install.sh` |
| macOS | Docker Desktop. Установщик использует Homebrew для `uv` и `ffmpeg` | `bash macos/install.sh` в Terminal.app |

Откройте новый терминал после установки. `so101 start` при первом запуске скачает зависимости и соберёт образ из общего Dockerfile. На Mac с Apple Silicon эта версия использует эмуляцию `linux/amd64`.

```text
so101 start --no-usb
exit
so101 stop
so101 setup-usb
so101 start
```

Первый запуск без USB позволяет проверить Docker. Дождитесь, пока откроется Bash, а затем выполните в нём `exit`. Остальные команды из блока выполняйте в терминале компьютера. `so101 setup-usb` по очереди настраивает руки и камеры. Для обеих рук используйте `so101 setup-usb --arms`, для одной добавьте её роль, например `so101 setup-usb --arms follower`. На macOS разрешение на камеры выдаётся терминалу, из которого запускается лаунчер.

Внутри контейнера `so101 --help` показывает команды калибровки, телеоперации, работы с датасетами и запуска модели. Чтобы посмотреть живые кадры, откройте Rerun командой `so101 viewer` во втором терминале на компьютере. Кадры будут поступать в Rerun во время записи датасета или при запуске `so101 teleoperate --cameras` внутри контейнера. На Linux для просмотра нужен `rerun` или `uvx` в `PATH`.

Данные хранятся в `so101/workspace` на компьютере. В контейнере это `/workspace`. На Windows, Linux и macOS настройки устройств сохраняются локально в `so101/.launcher`.
