#!/opt/venv/bin/python
"""Profiles and small conveniences around unmodified LeRobot entry points."""
import argparse
import json
import math
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
from datetime import datetime

ROOT = Path('/workspace/config/lerobot')
MANIFEST = ROOT.parent / 'devices.json'
CAMERA_ROLES = ('top', 'front')
FILES = ('hardware.json', 'cameras.json', 'teleoperate.json', 'teleoperate-cameras.json', 'record.json',
         'replay.json', 'rollout.json', 'calibrate-leader.json',
         'calibrate-follower.json', 'setup-motors-leader.json', 'setup-motors-follower.json')


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def generate(manifest_path=MANIFEST, root=ROOT):
    manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig')) if manifest_path.exists() else {'Devices': []}
    devices = {device['Role']: device for device in manifest['Devices'] if device.get('Role')}
    roles = {role: device['Path'] for role, device in devices.items() if 'Path' in device}
    cameras = {}
    for role in CAMERA_ROLES:
        if role not in devices:
            continue
        if 'Camera' in devices[role]:
            cameras[role] = devices[role]['Camera']
            continue
        camera = dict(type='opencv', index_or_path=roles[role], width=640, height=480, fps=30, backend='V4L2')
        if fourcc := devices[role].get('Fourcc'):
            camera['fourcc'] = fourcc
        cameras[role] = camera
    profiles = {'cameras.json': cameras}
    hardware = {}
    if 'leader' in roles:
        hardware['teleop'] = dict(type='so101_leader', port=roles['leader'], id='so101_leader')
        for operation in ('calibrate', 'setup-motors'):
            profiles[f'{operation}-leader.json'] = {'teleop': hardware['teleop']}
    if 'follower' in roles:
        robot = dict(type='so101_follower', port=roles['follower'], id='so101_follower')
        hardware['robot'] = dict(robot, cameras=cameras)
        for operation in ('calibrate', 'setup-motors'):
            profiles[f'{operation}-follower.json'] = {'robot': robot}
        profiles['replay.json'] = {'robot': robot}
        profiles['rollout.json'] = {'robot': hardware['robot']}
    if 'robot' in hardware and 'teleop' in hardware:
        profiles['teleoperate.json'] = {'robot': robot, 'teleop': hardware['teleop']}
        if cameras:
            profiles['teleoperate-cameras.json'] = hardware
        profiles['record.json'] = hardware
    profiles['hardware.json'] = hardware
    root.mkdir(parents=True, exist_ok=True)
    for filename in FILES:
        if filename in profiles:
            atomic_json(root / filename, profiles[filename])
        else:
            # Only known generated files; never remove user-written configs.
            (root / filename).unlink(missing_ok=True)
    return profiles


def usb_manifest():
    if MANIFEST.is_file():
        return json.loads(MANIFEST.read_text(encoding='utf-8-sig'))
    return {}


def device_present(path):
    try:
        info = Path(path).stat()
        kernel_node = Path(f'/sys/dev/char/{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}')
        if not stat.S_ISCHR(info.st_mode):
            return False
        if not os.access(path, os.R_OK | os.W_OK):
            return False
        for device in usb_manifest().get('Devices', []):
            if device.get('Path') != str(path):
                continue
            if device.get('Transport') == 'pty':
                return Path(path).resolve().parent == Path('/dev/pts')
            if device.get('Key'):
                key = device['Key']
                if key not in kernel_node.resolve().parts:
                    return False
                number = (Path('/sys/bus/usb/devices') / key / 'devnum').read_text().strip()
                return number == device['DeviceNumber']
    except OSError:
        return False
    return kernel_node.exists()


def missing_ports(roles):
    return f'Не обнаружены порты: {", ".join(roles)}.'


def camera_present(settings):
    if settings.get('type') != 'zmq':
        return device_present(settings['index_or_path'])
    try:
        with socket.create_connection((settings['server_address'], settings['port']), timeout=0.5):
            return True
    except OSError:
        return False


def available_cameras(cameras):
    return {role: settings for role, settings in cameras.items() if camera_present(settings)}


def print_status(message, color, *, file=sys.stdout):
    if file.isatty() and os.environ.get('TERM') != 'dumb' and not os.environ.get('NO_COLOR'):
        message = f'\033[{color}m{message}\033[0m'
    print(message, file=file)


def cameras_test(config, output):
    import cv2
    import draccus
    from lerobot.cameras.opencv import OpenCVCamera, OpenCVCameraConfig
    cameras = json.loads(config.read_text(encoding='utf-8')) if config.is_file() else {}
    if not cameras:
        raise ValueError(missing_ports(CAMERA_ROLES))
    print_status('Проверка камер...', 36)
    output.mkdir(parents=True, exist_ok=True)
    opened = []
    failed = False
    saved = 0
    if config == ROOT / 'cameras.json':
        available = available_cameras(cameras)
        if not available:
            raise ValueError(missing_ports(tuple(cameras)))
        if available != cameras:
            print_status(missing_ports(tuple(role for role in cameras if role not in available)), 33, file=sys.stderr)
            failed = True
        cameras = available
    try:
        for role, parameters in cameras.items():
            try:
                options = {key: value for key, value in parameters.items() if key != 'type'}
                if parameters.get('type') == 'zmq':
                    from lerobot.cameras.zmq import ZMQCamera, ZMQCameraConfig

                    camera = ZMQCamera(draccus.decode(ZMQCameraConfig, options))
                else:
                    camera = OpenCVCamera(draccus.decode(OpenCVCameraConfig, options))
                camera.connect()
                opened.append((role, camera))
            except Exception as error:
                failed = True
                print_status(f'Камера {role} не открылась: {error}', 33, file=sys.stderr)
        # All configured cameras remain open while capturing.
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        for role, camera in opened:
            try:
                frame = camera.read()
                path = output / f'{role}-{stamp}.jpg'
                if camera.color_mode.value == 'rgb':
                    frame = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
                if not cv2.imwrite(str(path), frame):
                    raise RuntimeError(f'Не удалось сохранить изображение: {path}')
                saved += 1
                print_status(f'Камера {role}: кадр {frame.shape[1]}×{frame.shape[0]} сохранён в {path}', 32)
            except Exception as error:
                failed = True
                print_status(f'Камера {role}: {error}', 33, file=sys.stderr)
    finally:
        for role, camera in reversed(opened):
            try:
                camera.disconnect()
            except Exception as error:
                failed = True
                print_status(f'Не удалось закрыть камеру {role}: {error}', 33, file=sys.stderr)
    if failed:
        print_status(f'Проверка камер прошла не полностью. Сохранено кадров: {saved}.', 33, file=sys.stderr)
    return int(saved == 0)


def check_arm_calibration(profile, arguments):
    from lerobot.configs.parser import parse_arg
    from lerobot.utils.constants import HF_LEROBOT_CALIBRATION

    missing = []
    for role, section, folder in (('leader', 'teleop', 'teleoperators/so_leader'),
                                  ('follower', 'robot', 'robots/so_follower')):
        if section not in profile:
            continue
        config = profile[section]
        device_id = parse_arg(f'{section}.id', arguments) or config['id']
        override = parse_arg(f'{section}.calibration_dir', arguments)
        directory = Path(override) if override else HF_LEROBOT_CALIBRATION / folder
        path = directory / f'{device_id}.json'
        try:
            calibration = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            calibration = None
        if not isinstance(calibration, dict) or not calibration:
            missing.append(f'Рука {role} не откалибрована.')
    if missing:
        raise ValueError('\n'.join(missing))


class CameraParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('Неверные параметры теста камер.')


class RolloutParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('Неверные параметры запуска модели.')


def rollout(arguments):
    parser = RolloutParser(prog='so101 rollout', description='Запуск обученной модели ACT или SmolVLA.')
    parser.add_argument('model', metavar='МОДЕЛЬ', help='Папка с чекпоинтом или репозиторий Hugging Face.')
    parser.add_argument('--task', metavar='ЗАДАЧА', help='Текст инструкции для SmolVLA.')
    parser.add_argument('--duration', type=float, default=10, metavar='СЕКУНДЫ')
    parser.add_argument('--device', choices=('cpu', 'cuda'), default='cpu',
                        help='Устройство для модели. По умолчанию cpu.')
    parser.add_argument('--camera-map', action='append', metavar='РОЛЬ=ИМЯ',
                        help='Передать камеру SO-101 под именем из чекпоинта. Флаг можно повторить.')
    args = parser.parse_args(arguments or ['--help'])
    if not math.isfinite(args.duration) or args.duration <= 0:
        raise ValueError('Длительность должна быть положительным числом.')
    if args.device == 'cuda':
        import torch

        if not torch.cuda.is_available():
            raise ValueError('CUDA недоступна внутри контейнера.')

    profile_path = ROOT / 'rollout.json'
    if not profile_path.is_file():
        raise ValueError(missing_ports(('follower',)))
    profile = json.loads(profile_path.read_text(encoding='utf-8'))
    robot = profile['robot']
    if not device_present(robot['port']):
        raise ValueError(missing_ports(('follower',)))
    check_arm_calibration(profile, [])

    from huggingface_hub import hf_hub_download

    path = Path(args.model).expanduser()
    if path.exists() or path.is_absolute() or args.model.startswith(('.', '~')):
        model = str(path.resolve())
        config_path = path / 'config.json'
        if not config_path.is_file():
            raise ValueError('В папке модели отсутствует config.json.')
    else:
        model = args.model
        config_path = Path(hf_hub_download(model, filename='config.json'))
    config = json.loads(config_path.read_text(encoding='utf-8'))
    policy_type = config.get('type')
    if policy_type not in ('act', 'smolvla'):
        raise ValueError(f'Тип модели не поддерживается: {policy_type}.')
    task = (args.task or '').strip()
    if policy_type == 'smolvla' and not task:
        raise ValueError('Для SmolVLA не указана задача.')
    image_prefix = 'observation.images.'
    roles = [key.removeprefix(image_prefix) for key in (config.get('input_features') or {})
             if key.startswith(image_prefix) and not key.startswith(image_prefix + 'empty_camera_')]
    if args.camera_map:
        camera_map = {}
        for assignment in args.camera_map:
            role, _, model_name = assignment.partition('=')
            if role not in CAMERA_ROLES or not model_name:
                raise ValueError(f'Неверное сопоставление камеры: {assignment}.')
            if model_name not in roles:
                raise ValueError(f'Камера {model_name} отсутствует в конфигурации модели.')
            if role in camera_map or model_name in camera_map.values():
                raise ValueError(f'Повторяющееся сопоставление камеры: {assignment}.')
            camera_map[role] = model_name
        if policy_type == 'act' and set(camera_map.values()) != set(roles):
            raise ValueError('Модель ACT требует сопоставить все камеры чекпоинта.')
    else:
        if unknown := [role for role in roles if role not in CAMERA_ROLES]:
            raise ValueError(f'Модель ожидает неподдерживаемые камеры: {", ".join(unknown)}.')
        camera_map = {role: role for role in roles}

    cameras = robot.get('cameras', {})
    available = available_cameras({role: cameras[role] for role in camera_map if role in cameras})
    if missing := [role for role in camera_map if role not in available]:
        raise ValueError(missing_ports(missing))
    robot['cameras'] = {model_name: available[role] for role, model_name in camera_map.items()}

    print_status('Загрузка модели. После подключения /start запускает движение, /stop его останавливает.', 36)
    with tempfile.TemporaryDirectory(prefix='so101-rollout-') as directory:
        profile_path = Path(directory) / 'rollout.json'
        atomic_json(profile_path, profile)
        return subprocess.call([
            'lerobot-rollout', f'--config_path={profile_path}', f'--policy.path={model}',
            '--strategy.type=base', '--interactive=true', f'--device={args.device}',
            f'--task={task}', f'--duration={args.duration}',
        ])


def main():
    arguments = sys.argv[1:]
    command = arguments.pop(0) if arguments else 'help'
    if command in ('help', '--help', '-h'):
        print('SO-101: команды внутри контейнера')
        print('  so101 cameras-test [--output /workspace/data/camera-tests]')
        print('  so101 setup-motors leader|follower')
        print('  so101 calibrate leader|follower')
        print('  so101 teleoperate [--cameras] [дополнительные параметры LeRobot]')
        print('    --cameras передаёт кадры в Rerun. Откройте его командой so101 viewer на компьютере.')
        print('    --display_data=false отключает передачу кадров.')
        print('  so101 dataset — запись и управление датасетами')
        print('  so101 rollout МОДЕЛЬ [--task ЗАДАЧА] [--duration СЕКУНДЫ] [--device cpu|cuda]')
        print('  so101 configs — показать каталог готовых конфигураций')
        print('Остановка и настройка USB выполняются снаружи контейнера.')
        return 0
    if command == 'dataset':
        from so101_dataset import main as dataset_main

        return dataset_main(arguments, print_status)
    if command == 'rollout':
        return rollout(arguments)
    if command == 'rerun-server':
        from so101_dataset import ensure_viewer_server

        ensure_viewer_server()
        return 0
    if command == 'generate-configs':
        generate()
        return 0
    if command == 'configs':
        print_status(f'Конфигурации LeRobot: {ROOT}', 33)
        for path in sorted(ROOT.glob('*.json')):
            print(f'  {path.name}')
        return 0
    if command == 'cameras-test':
        if '--help' in arguments or '-h' in arguments:
            print('Тест настроенных камер top и front с сохранением кадров.')
            print('so101 cameras-test [--config /workspace/config/lerobot/cameras.json] [--output /workspace/data/camera-tests]')
            return 0
        parser = CameraParser(add_help=False)
        parser.add_argument('--config', type=Path, default=ROOT / 'cameras.json')
        parser.add_argument('--output', type=Path, default=Path('/workspace/data/camera-tests'))
        args = parser.parse_args(arguments)
        return cameras_test(args.config, args.output)
    with_cameras = False
    motor_command = command in ('calibrate', 'setup-motors')
    if motor_command:
        if '--help' in arguments or '-h' in arguments:
            from so101_motors import print_help

            print_help(command)
            return 0
        role = arguments.pop(0) if arguments else ''
        if not role:
            raise ValueError('Не указана роль руки.')
        if role not in ('leader', 'follower'):
            raise ValueError(f'Неизвестная роль руки: {role}.')
        profile = ROOT / f'{command}-{role}.json'
        arms = (role,)
    elif command == 'teleoperate':
        with_cameras = '--cameras' in arguments
        arguments = [argument for argument in arguments if argument != '--cameras']
        profile = ROOT / ('teleoperate-cameras.json' if with_cameras else 'teleoperate.json')
        arms = ('leader', 'follower')
    else:
        raise ValueError(f'Неизвестная команда: {command}.')
    if '--help' in arguments or '-h' in arguments:
        return subprocess.call([f'lerobot-{command}', '--help'])
    from lerobot.configs.parser import parse_arg

    explicit_config = parse_arg('config_path', arguments)
    if explicit_config and with_cameras:
        raise ValueError('Параметры --config_path и --cameras несовместимы.')
    if not explicit_config:
        stored_profile = json.loads(profile.read_text(encoding='utf-8')) if profile.is_file() else None
        missing = []
        for required_role in arms:
            section = 'teleop' if required_role == 'leader' else 'robot'
            settings = stored_profile.get(section, {}) if stored_profile else {}
            port = parse_arg(f'{section}.port', arguments) or settings.get('port', f'/dev/so101-{required_role}')
            if not device_present(port):
                missing.append(required_role)
        if missing:
            raise ValueError(missing_ports(missing))
        if stored_profile is None:
            if with_cameras:
                raise ValueError(missing_ports(CAMERA_ROLES))
            raise ValueError('Не обнаружены порты в конфигурации.')
        if command == 'teleoperate':
            teleop_profile = stored_profile
            check_arm_calibration(teleop_profile, arguments)
        arguments = [f'--config_path={profile}', *arguments]
    if motor_command:
        from so101_motors import run

        return run(command, role, arguments, print_status)
    from so101_teleop import run

    preview_roles = ()
    if with_cameras:
        cameras = teleop_profile['robot']['cameras']
        available = available_cameras(cameras)
        if not available:
            raise ValueError(missing_ports(tuple(cameras) or CAMERA_ROLES))
        print_status(f'Камеры: {", ".join(available)}.', 37)
        if not any(parse_arg(option, arguments) is not None
                   for option in ('display_data', 'display_mode', 'display_ip', 'display_port')):
            preview_roles = tuple(available)
            arguments.append('--display_data=true')
            print_status('Для просмотра кадров откройте so101 viewer в терминале компьютера.', 37)
        if available != cameras:
            missing = [role for role in cameras if role not in available]
            print_status(f'Недоступны камеры: {", ".join(missing)}.', 33, file=sys.stderr)
            teleop_profile['robot']['cameras'] = available
            with tempfile.TemporaryDirectory(prefix='so101-teleoperate-') as directory:
                active_profile = Path(directory) / profile.name
                atomic_json(active_profile, teleop_profile)
                return run([f'--config_path={active_profile}', *arguments[1:]], print_status,
                           preview_roles=preview_roles)
    return run(arguments, print_status, preview_roles=preview_roles)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print_status(f'Ошибка: {error}', 33, file=sys.stderr)
        sys.exit(1)
