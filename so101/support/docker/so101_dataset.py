"""SO-101 dataset commands using the pinned LeRobot recording and dataset APIs."""
import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime
import fcntl
import json
import logging
import math
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import socket
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
import traceback
from unittest.mock import patch

DATA = Path(os.environ.get('HF_LEROBOT_HOME', '/workspace/data/datasets'))
RUNTIME = Path('/tmp/so101-dataset')
LOGS = Path('/workspace/data/logs')
ACTIVE = RUNTIME / 'active'
GRPC_PORT = 9876
GRPC = f'rerun+http://127.0.0.1:{GRPC_PORT}/proxy'
CAMERAS = ('top', 'front')
PREVIEW_INTERVAL = 0.125
PREVIEW_EDGE = 320


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(f'Неверные параметры команды dataset. {message}')


@contextmanager
def lock(name):
    RUNTIME.mkdir(exist_ok=True)
    with (RUNTIME / name).open('a') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('В контейнере уже выполняется операция с датасетом.') from error
        yield


def dataset_path(name, existing=True):
    parts = name.split('/')
    if not 1 <= len(parts) <= 2:
        raise ValueError('Неверное имя датасета.')
    for part in parts:
        if (not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}', part)
                or part.endswith('.')
                or re.fullmatch(r'CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]', part.split('.')[0], re.I)):
            raise ValueError('Неверное имя датасета.')
    path = DATA.joinpath(*parts)
    if not path.resolve().is_relative_to(DATA.resolve()) or path.is_symlink():
        raise ValueError('Путь находится вне каталога датасетов.')
    if existing and not (path / 'meta/info.json').is_file():
        raise ValueError(f'Датасет не найден: {name}.')
    return path


def dataset_id(name):
    return name if '/' in name else f'local/{name}'


def dataset_info(path):
    return json.loads((path / 'meta/info.json').read_text(encoding='utf-8'))


def list_datasets(out):
    paths = sorted({*DATA.glob('*/meta/info.json'), *DATA.glob('*/*/meta/info.json')})
    if not paths:
        out('Локальных датасетов нет.', 37)
    for info in paths:
        path = info.parent.parent
        out(f'{path.relative_to(DATA)} · эпизодов: {dataset_info(path)["total_episodes"]}', 37)


def describe(path, info, out):
    streams = ', '.join(name.removeprefix('observation.images.') for name in info['features']
                        if name.startswith('observation.images.'))
    out(f'Датасет: {path.relative_to(DATA)}', 37)
    out(f'Эпизодов: {info["total_episodes"]} · кадров: {info["total_frames"]} · {info["fps"]} Гц', 37)
    out(f'Камеры: {streams or "нет"}', 37)
    out(f'Папка: {path}', 37)


@contextmanager
def recording_session():
    with tempfile.TemporaryDirectory(prefix='record-', dir=RUNTIME) as directory:
        marker = Path(directory) / 'stop'
        temporary = marker.parent / 'active'
        temporary.write_text(marker.parent.name, encoding='ascii')
        temporary.replace(ACTIVE)
        try:
            yield marker
        finally:
            ACTIVE.unlink(missing_ok=True)


def stop_recording(out):
    try:
        name = ACTIVE.read_text(encoding='ascii')
        if not re.fullmatch(r'record-[a-z0-9_]+', name):
            raise FileNotFoundError
        (RUNTIME / name / 'stop').touch()
    except FileNotFoundError as error:
        raise ValueError('Активной записи нет.') from error
    out('Остановка записи запрошена. Дождитесь сохранения датасета.', 36)


def recording_profile(roles):
    from so101_tools import ROOT, available_cameras, check_arm_calibration, device_present, missing_ports

    config_path = ROOT / 'record.json'
    if not config_path.is_file():
        raise ValueError(missing_ports([role for role in ('leader', 'follower')
                                        if not device_present(f'/dev/so101-{role}')] or ('leader', 'follower')))
    profile = json.loads(config_path.read_text(encoding='utf-8'))
    missing = [role for role, section in (('leader', 'teleop'), ('follower', 'robot'))
               if not device_present(profile[section]['port'])]
    cameras = available_cameras(profile['robot']['cameras'])
    missing.extend(role for role in roles if role not in cameras)
    if missing:
        raise ValueError(missing_ports(missing))
    check_arm_calibration(profile, [])
    profile['robot']['cameras'] = {role: cameras[role] for role in roles}
    return profile


@contextmanager
def capture_native_errors(log):
    previous = os.dup(2)
    try:
        os.dup2(log.fileno(), 2)
        yield
    finally:
        os.dup2(previous, 2)
        os.close(previous)


def preview_image(frame):
    import cv2

    height, width = frame.shape[:2]
    edge = max(height, width)
    if edge <= PREVIEW_EDGE:
        return frame
    scale = PREVIEW_EDGE / edge
    return cv2.resize(frame, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)


def viewer_listening():
    try:
        with socket.create_connection(('127.0.0.1', GRPC_PORT), timeout=0.3):
            return True
    except OSError:
        return False


def ensure_viewer_server():
    RUNTIME.mkdir(exist_ok=True)
    with (RUNTIME / 'viewer.lock').open('a') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        if viewer_listening():
            return
        LOGS.mkdir(parents=True, exist_ok=True)
        with (LOGS / 'rerun-server.log').open('ab') as log:
            process = subprocess.Popen(
                ['rerun', '--serve-grpc', '--bind', '0.0.0.0', '--port', str(GRPC_PORT),
                 '--server-memory-limit', '128MB'],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
            )
        limit = time.monotonic() + 10
        while process.poll() is None and time.monotonic() < limit:
            if viewer_listening():
                return
            time.sleep(0.1)
        if process.poll() is None:
            process.terminate()
            process.wait()
        raise RuntimeError('Сервер Rerun не запустился.')


def open_preview(roles):
    import rerun as rr
    import rerun.blueprint as rrb

    ensure_viewer_server()
    stream = rr.RecordingStream('SO-101')
    layout = rrb.Blueprint(rrb.Horizontal(
        *(rrb.Spatial2DView(origin=f'/cameras/{role}', name=role) for role in roles),
    ))
    stream.connect_grpc(GRPC)
    stream.send_blueprint(layout)
    return stream


def publish_preview(stream, observation, roles):
    import cv2
    import rerun as rr

    for role in roles:
        frame = observation.get(role)
        if frame is None:
            frame = observation.get(f'observation.images.{role}')
        if frame is None:
            continue
        frame = cv2.cvtColor(preview_image(frame), cv2.COLOR_RGB2BGR)
        ok, jpeg = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if ok:
            stream.log(f'/cameras/{role}', rr.EncodedImage(contents=jpeg.tobytes(), media_type='image/jpeg'))


def live_preview(roles):
    pending = Queue(maxsize=1)
    finished = Event()
    next_frame = 0.0
    worker = None

    def send_frames():
        try:
            stream = open_preview(roles)
            while not finished.is_set() or not pending.empty():
                try:
                    observation = pending.get(timeout=PREVIEW_INTERVAL)
                except Empty:
                    continue
                publish_preview(stream, observation, roles)
            stream.flush(timeout_sec=1)
        except Exception:
            logging.exception('Сбой предпросмотра Rerun.')
        finally:
            finished.set()

    def start(*_args, **_kwargs):
        nonlocal worker
        worker = Thread(target=send_frames, daemon=True)
        worker.start()

    def display(_mode, observation=None, **_options):
        nonlocal next_frame
        if observation is None or worker is None or finished.is_set():
            return
        now = time.monotonic()
        if now < next_frame:
            return
        next_frame = now + PREVIEW_INTERVAL
        try:
            pending.put_nowait(observation)
        except Full:
            # A slow viewer must never delay recording or motor control.
            pass

    def finish(*_args, **_kwargs):
        if finished.is_set():
            return
        finished.set()
        if worker is not None:
            worker.join(timeout=0.25)

    return start, display, finish


def run_record(profile, marker, out):
    from lerobot.scripts import lerobot_record as upstream

    if marker.exists():
        return
    finished = Event()
    watcher = None
    original_listener = upstream.init_keyboard_listener

    def init_controls():
        nonlocal watcher
        listener, events = original_listener()

        def watch():
            while not finished.is_set():
                if marker.exists():
                    events['stop_recording'] = True
                    events['exit_early'] = True
                    return
                finished.wait(0.06)

        watcher = Thread(target=watch, daemon=True)
        watcher.start()
        return listener, events

    console = sys.stdout

    def report(message, *_args, **_kwargs):
        logging.info('%s', message)
        with redirect_stdout(console):
            report_status(message)

    def report_status(message):
        if message.startswith('Recording episode '):
            out(f'Запись эпизода {message.rsplit(" ", 1)[-1]}...', 36)
        elif message == 'Reset the environment':
            out('Пауза между эпизодами.', 33)
        elif message == 'Re-record episode':
            out('Дубль сброшен.', 33)
        elif message == 'Stop recording':
            out('Сохранение датасета...', 36)

    LOGS.mkdir(parents=True, exist_ok=True)
    log = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='record-', suffix='.log',
                                      dir=LOGS, delete=False)
    out(f'Журнал записи: {log.name}', 37)
    out('Управление записью: n или → — дальше, r или ← — дубль заново, q или Esc — завершить.', 37)
    root_logger = logging.getLogger()
    handlers, level = root_logger.handlers[:], root_logger.level
    root_logger.handlers.clear()
    init_preview, show_preview, finish_preview = live_preview(tuple(profile['robot']['cameras']))
    try:
        with log, tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', suffix='.json') as stream:
            json.dump(profile, stream, ensure_ascii=False)
            stream.flush()
            try:
                with capture_native_errors(log), redirect_stdout(log), redirect_stderr(log), patch.multiple(
                    upstream, init_keyboard_listener=init_controls, log_say=report,
                    init_visualization=init_preview, shutdown_visualization=finish_preview,
                    log_visualization_data=show_preview
                ), patch.object(sys, 'argv', ['lerobot-record', f'--config_path={stream.name}']):
                    upstream.main()
            except KeyboardInterrupt:
                out('Запись прервана. Сохранённые эпизоды доступны.', 33)
            except BaseException:
                traceback.print_exc(file=log)
                raise
    finally:
        finished.set()
        if watcher is not None:
            watcher.join()
        for handler in root_logger.handlers:
            handler.close()
        root_logger.handlers[:] = handlers
        root_logger.setLevel(level)


def record(args, out):
    resume = args.command == 'resume'
    path = dataset_path(args.name, existing=resume)
    roles = CAMERAS if args.cameras in (None, 'both') else (args.cameras,)
    fps = args.fps or 30
    task = args.task
    video = True
    encoder = {'vcodec': 'h264'}
    if resume:
        from lerobot.datasets.io_utils import load_tasks

        info = dataset_info(path)
        features = info['features']
        saved = tuple(role for role in CAMERAS if f'observation.images.{role}' in features)
        if not saved or any(key.removeprefix('observation.images.') not in saved for key in features
                            if key.startswith('observation.images.')):
            raise ValueError('В датасете сохранён другой набор камер.')
        if args.cameras and roles != saved:
            raise ValueError('Набор камер отличается от сохранённого датасета.')
        if args.fps and args.fps != info['fps']:
            raise ValueError('Частота кадров отличается от сохранённого датасета.')
        roles, fps = saved, info['fps']
        camera_features = [features[f'observation.images.{role}'] for role in roles]
        formats = {feature['dtype'] for feature in camera_features}
        if len(formats) != 1:
            raise ValueError('У камер сохранены разные типы кадров.')
        video = formats == {'video'}
        if video:
            codecs = {(feature.get('info', {}).get('video.codec'), feature.get('info', {}).get('video.pix_fmt'))
                      for feature in camera_features}
            if len(codecs) != 1:
                raise ValueError('У камер сохранены разные форматы видео.')
            codec, pixel_format = codecs.pop()
            if codec not in ('h264', 'hevc', 'av1') or not pixel_format:
                raise ValueError('Сохранённый формат видео не поддерживает дозапись.')
            encoder = {'vcodec': codec, 'pix_fmt': pixel_format}
        if task is None:
            tasks = load_tasks(path)
            if len(tasks.index) != 1:
                raise ValueError('Нужно указать задачу для новых эпизодов.')
            task = str(tasks.index[0])
    elif path.exists():
        raise ValueError(f'Папка датасета уже существует: {args.name}.')
    if not task or not task.strip():
        raise ValueError('Не указано описание задачи.')
    profile = recording_profile(roles)
    profile['display_data'] = not args.no_viewer
    profile.update(resume=resume, play_sounds=False, dataset={
        'repo_id': dataset_id(args.name), 'root': str(path), 'single_task': task.strip(),
        'no_stamp': True, 'push_to_hub': False, 'fps': fps, 'num_episodes': args.episodes,
        'episode_time_s': args.episode_time, 'reset_time_s': args.reset_time,
        'video': video, 'rgb_encoder': encoder,
    })
    with recording_session() as marker:
        run_record(profile, marker, out)
    if (path / 'meta/info.json').is_file():
        describe(path, dataset_info(path), out)


def validate_episode(index, count):
    if not 0 <= index < count:
        raise ValueError(f'Эпизод не найден: {index}.')


def view(args, path, count, out):
    validate_episode(args.episode, count)
    from lerobot.datasets import LeRobotDataset

    dataset = LeRobotDataset(dataset_id(args.name), root=path, episodes=[args.episode], video_backend='pyav')
    roles = [role for role in CAMERAS if f'observation.images.{role}' in dataset.meta.camera_keys]
    if not roles:
        raise ValueError('В эпизоде нет видео камер top или front.')
    stream = open_preview(roles)
    stride = max(1, math.ceil(dataset.fps * PREVIEW_INTERVAL))
    start = time.monotonic()
    out(f'Воспроизведение эпизода {args.episode} в Rerun...', 36)
    for index in range(0, len(dataset), stride):
        frame = dataset[index]
        images = {role: (frame[f'observation.images.{role}'].permute(1, 2, 0) * 255).round().byte().numpy()
                  for role in roles}
        time.sleep(max(0, start + index / dataset.fps - time.monotonic()))
        publish_preview(stream, images, roles)
    stream.flush(timeout_sec=3)


def remove_episodes(args, path, count, out):
    from lerobot.datasets import LeRobotDataset
    from lerobot.datasets.dataset_tools import delete_episodes

    indices = sorted(set(args.indices))
    for index in indices:
        validate_episode(index, count)
    if len(indices) == count:
        raise ValueError('Нельзя удалить все эпизоды датасета.')
    if input(f'Удалить эпизоды {indices} с сохранением резервной копии? [y/N]: ').strip().lower() not in (
        'y', 'yes', 'д', 'да'
    ):
        out('Удаление отменено.', 33)
        return
    suffix = f'-backup-{datetime.now():%Y%m%d-%H%M%S-%f}'
    backup = path.with_name(path.name[:63 - len(suffix)] + suffix)
    with tempfile.TemporaryDirectory(prefix='.so101-edit-', dir=path.parent) as directory:
        result = Path(directory) / 'dataset'
        dataset = LeRobotDataset(dataset_id(args.name), root=path, video_backend='pyav')
        delete_episodes(dataset, indices, output_dir=result, repo_id=dataset_id(args.name))
        path.rename(backup)
        try:
            result.rename(path)
        except BaseException:
            backup.rename(path)
            raise
    out(f'Эпизоды удалены. Резервная копия: {backup.relative_to(DATA)}', 32)


def push(args, path, info, out):
    from huggingface_hub import HfApi
    from huggingface_hub.utils import validate_repo_id
    from lerobot.datasets.utils import DatasetInfo, create_lerobot_dataset_card

    validate_repo_id(args.repo)
    if '/' not in args.repo:
        raise ValueError('Нужно полное имя репозитория: владелец/датасет.')
    if not info['total_episodes']:
        raise ValueError('В датасете нет записанных эпизодов.')
    patterns = ['meta/**', 'data/**', 'videos/**']
    if args.dry_run:
        size = sum(file.stat().st_size for folder in ('meta', 'data', 'videos')
                   for file in (path / folder).rglob('*') if file.is_file())
        out(f'{path.relative_to(DATA)} → {args.repo} · {size / 1024**2:.1f} МиБ', 37)
        return

    api = HfApi(token=True)
    revision = None
    if args.update:
        remote = api.dataset_info(args.repo)
        if not remote.private and not args.public:
            raise ValueError('Репозиторий публичный. Публикация требует явного --public.')
        if input(f'Заменить данные в {args.repo}, включая удалённые локально файлы? [y/N]: ').strip().lower() not in (
            'y', 'yes', 'д', 'да'
        ):
            out('Выгрузка отменена.', 33)
            return
        revision = remote.sha
    else:
        api.create_repo(args.repo, repo_type='dataset', private=not args.public)

    uploaded = api.upload_folder(repo_id=args.repo, folder_path=path, repo_type='dataset',
                                 allow_patterns=patterns, delete_patterns=patterns if args.update else None,
                                 parent_commit=revision)
    card = create_lerobot_dataset_card(dataset_info=DatasetInfo.from_dict(info), repo_id=args.repo)
    commit = api.upload_file(repo_id=args.repo, repo_type='dataset', path_in_repo='README.md',
                             path_or_fileobj=str(card).encode(), parent_commit=uploaded.oid)
    out(f'Датасет выгружен: https://huggingface.co/datasets/{args.repo}', 32)
    out(f'Коммит: {commit.oid}', 37)


def parse(arguments):
    parser = Parser(prog='so101 dataset', description='Запись и управление датасетами SO-101.')
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ('record', 'resume'):
        item = sub.add_parser(command)
        item.add_argument('name')
        item.add_argument('--task', required=command == 'record')
        item.add_argument('--episodes', type=int, default=1)
        item.add_argument('--episode-time', type=float, default=30)
        item.add_argument('--reset-time', type=float, default=15)
        item.add_argument('--fps', type=int)
        item.add_argument('--cameras', choices=('both', *CAMERAS))
        item.add_argument('--no-viewer', action='store_true')
    for command in ('list', 'stop'):
        sub.add_parser(command)
    for command in ('info', 'view', 'delete-episodes', 'push'):
        item = sub.add_parser(command)
        item.add_argument('name')
        if command == 'view':
            item.add_argument('--episode', type=int, default=0)
        elif command == 'delete-episodes':
            item.add_argument('indices', nargs='+', type=int)
        elif command == 'push':
            item.add_argument('--repo', required=True)
            for flag in ('public', 'update', 'dry-run'):
                item.add_argument(f'--{flag}', action='store_true')
    return parser.parse_args(arguments or ['--help'])


def main(arguments, out):
    args = parse(arguments)
    if args.command == 'stop':
        stop_recording(out)
        return 0
    with lock('operation.lock'):
        if args.command in ('record', 'resume'):
            if (args.episodes < 1 or (args.fps is not None and args.fps < 1)
                    or not math.isfinite(args.episode_time) or args.episode_time <= 0
                    or not math.isfinite(args.reset_time) or args.reset_time < 0):
                raise ValueError('Некорректное число эпизодов, FPS или время записи.')
            record(args, out)
        elif args.command == 'list':
            list_datasets(out)
        else:
            path = dataset_path(args.name)
            info = dataset_info(path)
            if args.command == 'info':
                describe(path, info, out)
            elif args.command == 'view':
                view(args, path, info['total_episodes'], out)
            elif args.command == 'delete-episodes':
                remove_episodes(args, path, info['total_episodes'], out)
            else:
                push(args, path, info, out)
    return 0
