"""Forward SO-101 serial interfaces and AVFoundation cameras to Docker Desktop."""
import base64
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import signal
import socket
import struct
import subprocess
import sys
from tempfile import TemporaryFile
from threading import Event, Thread
import termios
import time
import tty

ARMS = ('leader', 'follower')
CAMERAS = ('top', 'front')
WIDTH, HEIGHT, FPS = 640, 480, 30
BAUD = 1_000_000
CAMERA_WARMUP = 8
CAMERA_ATTEMPTS = 2
HOST = 'host.docker.internal'
CLIENT_STATE = Path('/tmp/so101-mac-ready.json')
MANIFEST = Path('/workspace/config/devices.json')
SERIAL_MESSAGE = struct.Struct('!II')
# Linux amd64 termios2: last field is the output rate, including custom rates.
LINUX_TERMIOS2 = struct.Struct('=IIIIB19BII')
LINUX_TCGETS2 = 0x802C542A


def atomic_json(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)


def worker(role, errors, function, *args):
    def run():
        try:
            function(*args)
        except Exception as error:
            errors[role] = str(error)
            print(f'{role}: {error}', file=sys.stderr, flush=True)

    thread = Thread(target=run, daemon=True, name=role)
    thread.start()
    return thread


def configure_connection(connection):
    connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    connection.settimeout(2)


def receive_exactly(connection, size):
    data = bytearray()
    while len(data) < size:
        chunk = connection.recv(size - len(data))
        if not chunk:
            if data:
                raise EOFError('Неполное сообщение последовательного порта.')
            return None
        data.extend(chunk)
    return data


def relay_serial(connection, port):
    configure_connection(connection)
    fd = port.fileno()
    while True:
        readable, _, _ = select.select([connection, fd], [], [])
        if connection in readable:
            header = receive_exactly(connection, SERIAL_MESSAGE.size)
            if header is None:
                return
            baud, size = SERIAL_MESSAGE.unpack(header)
            if not (0 < baud <= 4_000_000 and 0 < size <= 8192):
                raise ValueError('Неверное сообщение последовательного порта.')
            payload = receive_exactly(connection, size)
            if payload is None:
                raise EOFError('Нет данных последовательного порта.')
            if baud != port.baudrate:
                port.baudrate = baud
                port.reset_input_buffer()
            port.write(payload)
        if fd in readable:
            data = port.read(8192)
            if not data:
                raise OSError('Последовательный порт закрыт.')
            connection.sendall(data)


def serial_server(listener, port):
    while True:
        connection, _ = listener.accept()
        with connection:
            port.reset_input_buffer()
            relay_serial(connection, port)


def jpeg_frames(stream):
    while line := stream.readline():
        if line.rstrip() != b'--ffmpeg':
            continue
        headers = {}
        while (line := stream.readline()).strip():
            name, value = line.split(b':', 1)
            headers[name.lower()] = value.strip()
        length = int(headers[b'content-length'])
        if not 0 < length <= 8 * 1024 * 1024:
            raise ValueError('Недопустимый размер кадра.')
        frame = stream.read(length)
        if len(frame) != length:
            break
        yield frame
    raise EOFError('FFmpeg перестал передавать кадры.')


def kill_capture(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def camera_server(role, device, endpoints, stop):
    import zmq

    from mac_cameras import camera_capture_target

    with zmq.Context() as context, context.socket(zmq.PUB) as publisher:
        publisher.sndhwm = 1
        publisher.linger = 0
        port = publisher.bind_to_random_port('tcp://127.0.0.1')
        last_error = None
        for _ in range(CAMERA_ATTEMPTS):
            index, uid = camera_capture_target(device)
            source = ['-video_device_id', f'uid:{uid}'] if uid else []
            received_frame = False
            timed_out = Event()
            with TemporaryFile() as log, ExitStack() as cleanup:
                process = subprocess.Popen([
                    'ffmpeg', '-hide_banner', '-loglevel', 'warning', '-nostdin',
                    '-f', 'avfoundation', '-pixel_format', 'uyvy422',
                    '-framerate', str(FPS), '-video_size', f'{WIDTH}x{HEIGHT}',
                    *source, '-i', f'{index}:none', '-an', '-r', str(FPS), '-c:v', 'mjpeg',
                    '-q:v', '6', '-threads', '1', '-pix_fmt', 'yuvj420p', '-f', 'mpjpeg', 'pipe:1',
                ], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log, start_new_session=True)
                cleanup.callback(process.stdout.close)
                cleanup.callback(kill_capture, process)
                watchdog_stop = Event()

                def watchdog():
                    deadline = time.monotonic() + CAMERA_WARMUP
                    while not watchdog_stop.wait(0.2):
                        if stop.is_set():
                            kill_capture(process)
                            return
                        if not received_frame and time.monotonic() > deadline:
                            timed_out.set()
                            kill_capture(process)
                            return

                watchdog_thread = Thread(target=watchdog, daemon=True)
                watchdog_thread.start()
                cleanup.callback(watchdog_thread.join)
                cleanup.callback(watchdog_stop.set)
                try:
                    for frame in jpeg_frames(process.stdout):
                        if stop.is_set():
                            return
                        publisher.send_json({
                            'timestamps': {role: time.time()},
                            'images': {role: base64.b64encode(frame).decode('ascii')},
                        })
                        if not received_frame:
                            identity = device.get('uid')
                            detail = f', ID {identity}' if identity else ''
                            print(f'{role}: первый кадр, индекс AVFoundation {index}{detail}.', flush=True)
                            received_frame = True
                            endpoints[role] = port
                except EOFError:
                    if stop.is_set():
                        return
                    try:
                        code = process.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        code = None
                    log.seek(max(0, os.fstat(log.fileno()).st_size - 2000))
                    detail = log.read().decode(errors='replace').strip()
                    if timed_out.is_set():
                        reason = f'FFmpeg не получил первый кадр за {CAMERA_WARMUP} с'
                    elif code is None:
                        reason = 'FFmpeg закрыл поток кадров'
                    elif code < 0:
                        reason = f'FFmpeg завершён сигналом {-code}'
                    else:
                        reason = f'FFmpeg завершился с кодом {code}'
                    last_error = f'{reason}, камера AVFoundation {index}.'
                    if detail:
                        print(f'{role}: {last_error} {detail}', file=sys.stderr, flush=True)
                    if received_frame:
                        break
            if stop.wait(0.4):
                return
        raise RuntimeError(last_error or 'Камера не передаёт кадры.')


def host(runtime):
    import serial

    request = json.loads((runtime / 'request.json').read_text(encoding='utf-8'))
    devices = request['devices']
    stop = Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())

    def monitor():
        deadline = time.monotonic() + 120
        docker = request['docker']
        while not stop.wait(0.5):
            if (runtime / 'stop').exists():
                break
            if (runtime / 'active').exists():
                try:
                    result = subprocess.run([
                        *docker, 'container', 'inspect', '--format',
                        '{{.State.Running}} {{index .Config.Labels "io.so101.session"}}',
                        'so101-workspace',
                    ], capture_output=True, text=True, timeout=5)
                    if result.returncode and 'No such' not in result.stderr:
                        continue
                    if result.stdout.strip() != f'true {runtime.name}':
                        break
                except (OSError, subprocess.TimeoutExpired):
                    continue
                if stop.wait(2):
                    return
            elif time.monotonic() > deadline:
                break
        stop.set()

    monitor_thread = Thread(target=monitor, daemon=True)
    monitor_thread.start()
    endpoints, errors = {}, {}
    cameras = []
    with ExitStack() as resources:
        for role, device in devices.items():
            if stop.is_set():
                break
            if role in CAMERAS:
                continue
            try:
                with ExitStack() as serial_resources:
                    port = serial_resources.enter_context(serial.Serial(
                        device, BAUD, timeout=0, write_timeout=1, exclusive=True))
                    listener = serial_resources.enter_context(socket.socket())
                    listener.bind(('127.0.0.1', 0))
                    listener.listen(1)
                    worker(role, errors, serial_server, listener, port)
                    endpoints[role] = listener.getsockname()[1]
                    resources.enter_context(serial_resources.pop_all())
            except (OSError, ValueError) as error:
                errors[role] = str(error)
                print(f'{role}: {error}', file=sys.stderr, flush=True)

        def publish_state():
            ready = {role: port for role, port in endpoints.copy().items() if role not in errors}
            atomic_json(runtime / 'bridge.json', {'ports': ready, 'failed': errors.copy()})

        for role in CAMERAS:
            if role not in devices or stop.is_set():
                continue
            cameras.append(worker(role, errors, camera_server, role, devices[role], endpoints, stop))
            while not stop.is_set() and role not in endpoints and role not in errors:
                publish_state()
                stop.wait(0.2)

        while not stop.is_set():
            publish_state()
            stop.wait(0.2)
    for thread in cameras:
        thread.join(timeout=4)


def pty_baudrate(fd):
    raw = fcntl.ioctl(fd, LINUX_TCGETS2, bytes(LINUX_TERMIOS2.size))
    return LINUX_TERMIOS2.unpack(raw)[-1]


def pty_client(connection, master):
    try:
        configure_connection(connection)
        while True:
            readable, _, _ = select.select([connection, master], [], [])
            if connection in readable:
                data = connection.recv(8192)
                if not data:
                    raise OSError('Соединение с macOS закрыто.')
                view = memoryview(data)
                while view:
                    view = view[os.write(master, view):]
            if master in readable:
                data = os.read(master, 8192)
                if not data:
                    raise EOFError('Виртуальный последовательный порт закрыт.')
                baud = pty_baudrate(master)
                connection.sendall(SERIAL_MESSAGE.pack(baud, len(data)) + data)
    finally:
        os.close(master)


def client(endpoints, host_address=HOST):
    errors = {}
    directory = Path('/tmp/so101-mac')
    directory.mkdir(mode=0o700)
    with ExitStack() as devices:
        manifest = []
        for role, port in endpoints.items():
            try:
                if role in ARMS:
                    with ExitStack() as serial_resources:
                        connection = serial_resources.enter_context(
                            socket.create_connection((host_address, port), timeout=3))
                        master, slave = pty.openpty()
                        serial_resources.callback(os.close, slave)
                        try:
                            tty.setraw(slave)
                            attributes = termios.tcgetattr(slave)
                            attributes[4] = attributes[5] = termios.B1000000
                            termios.tcsetattr(slave, termios.TCSANOW, attributes)
                            path = directory / role
                            path.symlink_to(os.ttyname(slave))
                            worker(role, errors, pty_client, connection, master)
                        except BaseException:
                            os.close(master)
                            raise
                        devices.enter_context(serial_resources.pop_all())
                    manifest.append({'Role': role, 'Path': str(path), 'Transport': 'pty'})
                else:
                    with socket.create_connection((host_address, port), timeout=2):
                        pass
                    manifest.append({'Role': role, 'Camera': {
                        'type': 'zmq', 'server_address': host_address, 'port': port,
                        'camera_name': role, 'fps': FPS, 'width': WIDTH, 'height': HEIGHT,
                    }})
            except OSError as error:
                print(f'{role}: {error}', file=sys.stderr, flush=True)

        MANIFEST.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(MANIFEST, {'Devices': manifest})
        subprocess.run(['so101', 'generate-configs'], check=True)
        atomic_json(CLIENT_STATE, [entry['Role'] for entry in manifest])
        while True:
            time.sleep(1)


if __name__ == '__main__':
    if sys.argv[1] == 'host':
        runtime = Path(sys.argv[2])
        try:
            host(runtime)
        finally:
            (runtime / 'closed').touch()
    else:
        client(json.loads(sys.argv[2]))
