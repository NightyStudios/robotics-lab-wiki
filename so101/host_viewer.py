"""Open the native Rerun viewer for a local SO-101 container."""

import re
import shutil
import subprocess


def open_viewer(docker, container, state):
    if rerun := shutil.which('rerun'):
        command = [rerun]
    elif uvx := shutil.which('uvx'):
        command = [uvx, '--from', 'rerun-sdk==0.33.1', 'rerun']
    else:
        raise RuntimeError('Rerun Viewer не установлен. Не найдены rerun и uvx.')
    port = docker('port', container, '9876/tcp', check=False)
    match = re.fullmatch(r'127\.0\.0\.1:(\d+)', port.stdout.strip())
    if port.returncode or not match:
        raise RuntimeError('Локальный порт Rerun в контейнере не найден.')
    docker('exec', container, 'so101', 'rerun-server')
    with (state / 'rerun-viewer.log').open('ab') as log:
        subprocess.Popen([*command, '--connect', f'rerun+http://127.0.0.1:{match[1]}/proxy'],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
