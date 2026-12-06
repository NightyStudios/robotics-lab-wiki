# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["pyserial==3.5", "pyzmq==27.1.0"]
# ///

"""macOS entry point for the SO-101 Docker workspace."""
import argparse
import csv
import io
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from uuid import uuid4

from bridge import ARMS, CAMERAS, CAMERA_ATTEMPTS, CAMERA_WARMUP, atomic_json
from mac_cameras import camera_inventory, camera_key, resolve_camera

SUPPORT_DIR = Path(__file__).resolve().parent
PROJECT = SUPPORT_DIR.parents[1]
sys.path.insert(0, str(SUPPORT_DIR.parent))
from host_viewer import open_viewer
STATE = PROJECT / '.launcher'
CONFIG = STATE / 'usb.json'
WORKSPACE = PROJECT / 'workspace'
ROLES = ARMS + CAMERAS
LABELS = dict(zip(ROLES, ('ведущую руку', 'ведомую руку', 'верхнюю камеру', 'фронтальную камеру')))
DOCKER = ['docker', '--context', 'desktop-linux']
CONTAINER = 'so101-workspace'
IMAGE = 'so101:cpu-v1'
PLATFORM = 'linux/amd64'


def status(message, color=37, *, stream=sys.stdout):
    if stream.isatty() and os.environ.get('TERM') != 'dumb' and not os.environ.get('NO_COLOR'):
        message = f'\033[{color}m{message}\033[0m'
    print(message, file=stream, flush=True)


def docker(*arguments, check=True, capture=True, timeout=25):
    result = subprocess.run([*DOCKER, *map(str, arguments)], capture_output=capture, text=True, timeout=timeout)
    if check and result.returncode:
        detail = (result.stderr or result.stdout or '').strip()
        raise RuntimeError(f'Docker завершился с кодом {result.returncode}. {detail}'.rstrip())
    return result


def docker_running():
    try:
        return docker('info', '--format', '{{.ServerVersion}}', check=False, timeout=8).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def docker_ready():
    if docker_running():
        return
    status('Запуск Docker Desktop...', 36)
    subprocess.run(['open', '-ga', 'Docker'], check=True)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            if docker('info', '--format', '{{.ServerVersion}}', check=False, timeout=5).returncode == 0:
                return
        except subprocess.TimeoutExpired:
            pass
        time.sleep(2)
    raise RuntimeError('Docker Desktop не запустился.')


@contextmanager
def session_lock():
    STATE.mkdir(exist_ok=True)
    with (STATE / 'lock').open('a') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('В другом терминале выполняется операция so101.') from error
        yield


def ensure_image():
    result = docker('image', 'inspect', '--format',
                    '{{.Architecture}} {{index .Config.Labels "io.so101.interface"}}', IMAGE, check=False)
    if not result.returncode and result.stdout.strip() == 'amd64 21':
        return
    status('Сборка образа SO-101...', 36)
    docker('build', '--platform', PLATFORM, '--build-arg', f'USER_UID={os.getuid()}',
           '--tag', IMAGE, SUPPORT_DIR.parent, capture=False, timeout=None)


def read_config():
    if not CONFIG.exists():
        return {}
    data = json.loads(CONFIG.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('Неверный формат USB-конфигурации.')
    return data


def arm_inventory():
    from serial.tools import list_ports

    return {port.device: {'path': port.device} for port in list_ports.comports()
            if port.device.startswith(('/dev/cu.usbmodem', '/dev/cu.usbserial', '/dev/cu.wchusbserial'))}


def describe(device):
    return device.get('path') or f'{device["name"]} [{device["index"]}]'


def choose_role(role, inventory, assigned):
    status(f'Ожидаем {LABELS[role]} {role}. Отключите USB-кабель и подключите обратно после сообщения.')
    status('Если устройство пока не подключено, подключите его перед отключением.')
    previous = inventory()
    reserved = {}
    for other, device in assigned.items():
        if role in ARMS:
            reserved[device['path']] = other
        else:
            camera = resolve_camera(device, previous)
            reserved[camera_key(camera or device)] = other
    removed = None
    while True:
        time.sleep(0.65 if role in CAMERAS else 0.3)
        current = inventory()
        disappeared = previous.keys() - current.keys()
        added = current.keys() - previous.keys()
        if removed is not None:
            if added == {removed} and not disappeared:
                device = current[removed]
                status(f'Подключено обратно: {describe(device)}', 33)
                return device
            if added or disappeared:
                status('Обнаружено изменение других USB-устройств. Ожидание нового отключения.', 33)
                removed = None
        elif len(disappeared) == 1 and not added:
            key = next(iter(disappeared))
            device = previous[key]
            if role in CAMERAS and not device.get('uid') and device['count'] > 1:
                status(f'Отключено устройство с именем {device["name"]}. Ожидание подключения.', 33)
                return confirm_same_name(device, inventory, reserved)
            if key in reserved:
                status(f'Устройство уже назначено: {reserved[key]}.', 33)
            else:
                removed = key
                status(f'Отключено: {describe(device)}. Ожидание подключения в тот же разъём.', 33)
        elif added:
            for key in added:
                status(f'Обнаружено USB: {describe(current[key])}', 33)
        previous = current


def confirm_same_name(device, inventory, reserved):
    name, count = device['name'], device['count']
    while True:
        group = {key: item for key, item in inventory().items() if item['name'] == name}
        if len(group) != count:
            time.sleep(0.65)
            continue
        if group.keys() <= reserved.keys():
            raise ValueError(f'Все камеры с именем {name} уже назначены.')
        status('Обнаружены камеры с одинаковым именем. Выбор по индексу AVFoundation.', 33)
        for key, item in group.items():
            assigned = f' — {reserved[key]}' if key in reserved else ''
            status(f'  {describe(item)}{assigned}')
        answer = input('Индекс камеры: ').strip()
        for key, item in group.items():
            if str(item['index']) == answer and key not in reserved:
                status(f'Подключено обратно: {describe(item)}', 33)
                return item
        status('Неверный индекс или камера уже назначена.', 33)


def setup(args):
    roles = ARMS + CAMERAS
    if args.arms:
        roles = ARMS
    elif args.cameras:
        roles = CAMERAS
    elif args.arm_role or args.camera_role:
        roles = tuple(role for role in (args.arm_role, args.camera_role) if role)
    if args.arm_role and args.arms:
        roles = (args.arm_role,)
    if args.camera_role and args.cameras:
        roles = (args.camera_role,)
    if (args.arms and args.camera_role) or (args.cameras and args.arm_role):
        raise ValueError('Роль устройства не соответствует выбранной группе.')

    config = read_config()
    status('Определение USB-устройств. Ctrl+C отменяет настройку без замены конфигурации.', 36)
    for role in roles:
        print()
        inventory = arm_inventory if role in ARMS else camera_inventory
        same_kind = ARMS if role in ARMS else CAMERAS
        assigned = {other: device for other, device in config.items()
                    if other in same_kind and other != role
                    and (other not in roles or other in roles[:roles.index(role)])}
        device = choose_role(role, inventory, assigned)
        config[role] = {key: value for key, value in device.items() if key not in ('index', 'ffmpeg_uid')}
        status(f'Назначено: {role} — {describe(device)}', 32)

    print()
    atomic_json(CONFIG, config)
    status('USB-настройки сохранены.', 32)


def configured_devices(config):
    devices, errors = {}, {}
    if any(role in config for role in ARMS):
        arms = arm_inventory()
        for role in ARMS:
            if role in config:
                path = config[role]['path']
                if path in arms:
                    devices[role] = path
    if any(role in config for role in CAMERAS):
        try:
            cameras = camera_inventory()
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            errors['cameras'] = str(error)
        else:
            used = set()
            for role in CAMERAS:
                if role not in config:
                    continue
                camera = resolve_camera(config[role], cameras)
                if camera is None:
                    continue
                key = camera_key(camera)
                if key in used:
                    errors[role] = 'На эту камеру уже назначена другая роль.'
                    continue
                used.add(key)
                devices[role] = config[role]
    return devices, errors


def current_container():
    result = docker('container', 'inspect', CONTAINER, check=False)
    if result.returncode:
        if 'No such' in result.stderr:
            return None
        raise RuntimeError(result.stderr.strip())
    data = json.loads(result.stdout)[0]
    labels = data['Config']['Labels'] or {}
    if labels.get('io.so101.launcher') != 'mac-desktop' or labels.get('io.so101.root') != str(PROJECT):
        raise RuntimeError(f'Имя {CONTAINER} занято другим контейнером.')
    return data['State']['Running'], labels['io.so101.session']


def signal_bridge(session):
    runtime = STATE / session
    if not re.fullmatch('[0-9a-f]{32}', session) or not runtime.is_dir():
        return
    if (runtime / 'request.json').exists():
        (runtime / 'stop').touch()
        deadline = time.monotonic() + 5
        while not (runtime / 'closed').exists():
            if time.monotonic() > deadline:
                return
            time.sleep(0.1)
    for name in ('request.json', 'bridge.json', 'stop', 'active', 'closed'):
        (runtime / name).unlink(missing_ok=True)
    runtime.rmdir()


def stop_container(container):
    if container and container[0]:
        status('Остановка контейнера...', 36)
        docker('stop', CONTAINER)
    if container:
        signal_bridge(container[1])
    status('Контейнер остановлен.', 31)


def bridge_ports(devices, runtime):
    if not devices:
        return {}, {}
    atomic_json(runtime / 'request.json', {'devices': devices, 'docker': DOCKER})
    with (STATE / 'usb-bridge.log').open('ab') as stream:
        stream.write(f'\nСессия {runtime.name}\n'.encode())
        process = subprocess.Popen(
            [sys.executable, str(SUPPORT_DIR / 'bridge.py'), 'host', str(runtime)],
            cwd=PROJECT, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream, start_new_session=True,
        )
    cameras_count = sum(role in CAMERAS for role in devices)
    deadline = time.monotonic() + 8 + cameras_count * CAMERA_ATTEMPTS * (CAMERA_WARMUP + 2)
    ports, failed = {}, {}
    while process.poll() is None and time.monotonic() < deadline:
        try:
            state = json.loads((runtime / 'bridge.json').read_text(encoding='utf-8'))
        except FileNotFoundError:
            time.sleep(0.15)
            continue
        ports = state['ports']
        failed = state['failed']
        if set(ports) | set(failed) == devices.keys():
            break
        time.sleep(0.15)
    if process.poll() is not None:
        ports = {}
    for role in devices.keys() - ports.keys() - failed.keys():
        failed[role] = 'истекло время ожидания подключения'
    return ports, failed


def start_new(args):
    config = {} if args.no_usb else read_config()
    WORKSPACE.mkdir(exist_ok=True)
    if not args.no_usb:
        status('Подключение устройств к контейнеру...', 36)
    devices, errors = configured_devices(config)
    if devices or errors:
        (STATE / 'usb-bridge.log').write_text('', encoding='utf-8')
    if errors:
        with (STATE / 'usb-bridge.log').open('a', encoding='utf-8') as stream:
            stream.write(f'{errors}\n')
    mount = io.StringIO()
    csv.writer(mount).writerow(('type=bind', f'source={WORKSPACE}', 'target=/workspace'))
    session = uuid4().hex
    runtime = STATE / session
    runtime.mkdir(mode=0o700)
    started = False
    container_created = False
    attached = None
    try:
        ports, failures = bridge_ports(devices, runtime)
        docker('run', '-d', '--platform', PLATFORM, '--name', CONTAINER,
               '--label', 'io.so101.launcher=mac-desktop', '--label', f'io.so101.session={session}',
               '--label', f'io.so101.root={PROJECT}', '--publish', '127.0.0.1::9876',
               '--hostname', 'so101', '--mount', mount.getvalue().rstrip('\r\n'),
               IMAGE, 'python', '/opt/so101/bridge.py', 'client', json.dumps(ports), timeout=40)
        container_created = True
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            result = docker('exec', CONTAINER, 'cat', '/tmp/so101-mac-ready.json', check=False)
            if not result.returncode:
                attached = json.loads(result.stdout)
                break
            container = current_container()
            if not container or not container[0]:
                break
            time.sleep(0.25)
        if attached is None:
            output = docker('logs', '--tail', '16', CONTAINER, check=False)
            detail = (output.stdout + output.stderr).strip()
            raise RuntimeError(f'Контейнер не подготовил рабочую среду. {detail}'.rstrip())

        if not args.no_usb:
            for role in ROLES:
                if role in attached:
                    status(f'  {role}: подключено', 32)
                elif role in failures:
                    status(f'  {role}: {failures[role]}', 33, stream=sys.stderr)
                elif role in config:
                    status(f'  {role}: не удалось подключить', 33)
                else:
                    status(f'  {role}: конфигурация не найдена', 33)
        (runtime / 'active').touch()
        started = True
        status(f'Контейнер запущен: {CONTAINER}.', 32)
        status(f'Рабочая папка на Mac: {WORKSPACE}')
    finally:
        if not started:
            signal_bridge(session)
            if container_created:
                docker('rm', '-f', CONTAINER, check=False)


def start(args):
    with session_lock():
        docker_ready()
        ensure_image()
        container = current_container()
        if container and container[0]:
            status('Контейнер уже работает:', 33)
            status('1 — Остановить, удалить и создать новый')
            status('2 — Открыть ещё одну консоль в текущем контейнере')
            choice = input('Введите 1 или 2: ').strip()
            if choice == '2':
                args.no_shell = False
            elif choice == '1':
                confirm = input('Текущие процессы и консоли будут завершены. Файлы /workspace сохранятся. Продолжить? [y/N]: ')
                if confirm.strip().lower() not in ('y', 'yes', 'да', 'д'):
                    return 0
                stop_container(container)
                docker('rm', CONTAINER)
                start_new(args)
            else:
                raise ValueError('Неверный вариант.')
        else:
            if container:
                signal_bridge(container[1])
                docker('rm', CONTAINER)
            start_new(args)
    if args.no_shell:
        return 0
    return docker('exec', '-it', CONTAINER, 'bash', '-i', capture=False, check=False, timeout=None).returncode


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('Неверная команда или параметры.')


HELP = '''SO-101 · команды вне контейнера
  so101 start [--no-usb] [--no-shell]
  so101 setup-usb [--arms [leader|follower] | --cameras]
  so101 setup-usb --arm-role leader|follower
  so101 setup-usb --camera-role top|front
  so101 status
  so101 viewer
  so101 stop
Без флагов setup-usb настраивает руки, затем камеры top и front.'''


def main():
    arguments = sys.argv[1:]
    if not arguments or arguments[0] in ('help', '-h', '--help'):
        print(HELP)
        return 0
    parser = Parser(add_help=False, allow_abbrev=False)
    routes = parser.add_subparsers(dest='command', parser_class=Parser)
    start_parser = routes.add_parser('start', add_help=False, allow_abbrev=False)
    start_parser.add_argument('--no-usb', action='store_true')
    start_parser.add_argument('--no-shell', action='store_true')
    setup_parser = routes.add_parser('setup-usb', add_help=False, allow_abbrev=False)
    groups = setup_parser.add_mutually_exclusive_group()
    groups.add_argument('--arms', nargs='?', const=True, choices=ARMS)
    groups.add_argument('--cameras', action='store_true')
    setup_parser.add_argument('--arm-role', choices=ARMS)
    setup_parser.add_argument('--camera-role', choices=CAMERAS)
    for command in ('status', 'stop', 'viewer'):
        routes.add_parser(command, add_help=False)
    if '-h' in arguments or '--help' in arguments:
        print(HELP)
        return 0
    args = parser.parse_args(arguments)
    if args.command == 'setup-usb' and args.arms in ARMS:
        if args.arm_role and args.arm_role != args.arms:
            raise ValueError('Указаны разные роли руки.')
        args.arm_role = args.arms
    if args.command == 'start':
        return start(args)
    if args.command == 'viewer':
        container = current_container() if docker_running() else None
        if not container or not container[0]:
            raise RuntimeError('Контейнер не запущен.')
        open_viewer(docker, CONTAINER, STATE)
        return 0
    if args.command == 'status':
        if docker_running():
            container = current_container()
        else:
            container = None
        running = bool(container and container[0])
        status('Контейнер запущен.' if running else 'Контейнер остановлен.', 32 if running else 31)
    else:
        with session_lock():
            if args.command == 'stop':
                if docker_running():
                    stop_container(current_container())
                else:
                    stop_container(None)
            elif args.command == 'setup-usb':
                container = current_container() if docker_running() else None
                if container and container[0]:
                    confirm = input('Настройка USB остановит текущие процессы. Продолжить? [y/N]: ')
                    if confirm.strip().lower() not in ('y', 'yes', 'да', 'д'):
                        return 0
                    stop_container(container)
                setup(args)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (KeyboardInterrupt, EOFError):
        status('\nОперация отменена.', 33, stream=sys.stderr)
        raise SystemExit(130)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        status(f'Ошибка: {error}', 33, stream=sys.stderr)
        raise SystemExit(1)
