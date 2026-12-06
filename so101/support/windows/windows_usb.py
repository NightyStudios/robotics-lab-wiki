"""Executed via stdin in short-lived Docker probes, never imported by LeRobot.

scan/nodes need the launcher's privileged probe with the daemon's /dev at
/host-dev. verify runs as the normal image user with only selected --device's.
"""
import base64
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def scan():
    devices = {}
    for root in Path('/sys/bus/usb/devices').glob('*'):
        vid, pid = read(root / 'idVendor'), read(root / 'idProduct')
        if vid and pid:
            devices[root.resolve()] = dict(
                Key=root.name, Vid=vid.upper(), Pid=pid.upper(),
                Serial=read(root / 'serial'), DeviceNumber=read(root / 'devnum'), Nodes=[])
    for category, kind in [('tty', 'serial'), ('video4linux', 'camera')]:
        for node in Path('/sys/class', category).glob('*'):
            if kind == 'serial' and not node.name.startswith(('ttyACM', 'ttyUSB')):
                continue
            resolved = (node / 'device').resolve()
            for ancestor in [resolved, *resolved.parents]:
                if ancestor in devices:
                    numbers = read(node / 'dev').split(':')
                    if len(numbers) == 2:
                        devices[ancestor]['Nodes'].append(dict(
                            Name=node.name, Kind=kind,
                            Major=int(numbers[0]), Minor=int(numbers[1])))
                    break
    return list(devices.values())


def make_nodes(keys):
    current = {item['Key']: item for item in scan()}
    result = []
    for requested in keys:
        item = current.get(requested['Key'])
        if (not item or item['Vid'] != requested['Vid'] or item['Pid'] != requested['Pid']
                or item['DeviceNumber'] != requested['DeviceNumber']):
            raise RuntimeError('Устройство USB изменилось во время подготовки.')
        nodes = [n for n in item['Nodes'] if n['Kind'] == requested['Kind']]
        if not nodes:
            raise RuntimeError(f"{item['Key']}: драйвер не предоставил устройство типа {requested['Kind']}.")
        for node in nodes:
            # Dedicated device nodes in the Docker VM; never chmod a system node.
            name = f"so101-{node['Name']}-{node['Major']}-{node['Minor']}"
            path = Path('/host-dev', name)
            number = os.makedev(node['Major'], node['Minor'])
            try:
                os.mknod(path, stat.S_IFCHR | 0o660, number)
            except FileExistsError:
                actual = path.lstat()
                if not stat.S_ISCHR(actual.st_mode) or actual.st_rdev != number:
                    raise RuntimeError(f'Отказ от замены неизвестного устройства: {path}')
            os.chown(path, 0, 10001)
            os.chmod(path, 0o660)
            result.append(dict(Source=f'/dev/{name}', Target=f"/dev/{node['Name']}",
                               Kind=node['Kind'], Key=item['Key'], DeviceNumber=item['DeviceNumber'],
                               Role=requested.get('Role', '')))
    return result


def preferred_camera_format(path):
    """Prefer compressed capture when the camera supports the project's video mode."""
    try:
        result = subprocess.run(['v4l2-ctl', '-d', path, '--list-formats-ext'],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    for pixel_format in re.split(r"(?m)^\s*\[\d+\]:\s*", result.stdout):
        if not pixel_format.startswith("'MJPG'"):
            continue
        for mode in re.split(r'(?m)^\s*Size: ', pixel_format):
            size, _, intervals = mode.partition('\n')
            if size == 'Discrete 640x480' and '(30.000 fps)' in intervals:
                return 'MJPG'
    return None


def check_nodes(nodes):
    """Check driver/device access without starting camera streams during start."""
    usable = []
    for node in nodes:
        path = node['Target']
        if not os.access(path, os.R_OK | os.W_OK):
            continue
        if node['Kind'] == 'camera':
            info = subprocess.run(['v4l2-ctl', '-d', path, '--info'], capture_output=True, text=True)
            # Device Caps describes this node, unlike the global driver capabilities.
            caps = info.stdout.split('Device Caps', 1)[-1]
            if info.returncode or 'Video Capture' not in caps:
                continue
            fourcc = preferred_camera_format(path)
            if fourcc:
                node['Fourcc'] = fourcc
        usable.append(node)
    return usable


def verify(nodes):
    import cv2
    import serial
    cameras = {}
    for node in nodes:
        if node['Kind'] == 'serial':
            # Open/close only: do not send motor commands.
            with serial.Serial(node['Target'], baudrate=1_000_000, timeout=.2):
                pass
        else:
            cameras.setdefault(node['Key'], []).append(node['Target'])
    active = []
    usable = []
    try:
        for key, candidates in cameras.items():
            for path in candidates:
                cap = cv2.VideoCapture(path, cv2.CAP_V4L2)
                fourcc = preferred_camera_format(path)
                if fourcc:
                    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                cap.set(cv2.CAP_PROP_FPS, 30)
                ok, frame = cap.read() if cap.isOpened() else (False, None)
                if ok and frame is not None:
                    active.append((key, cap))
                    camera = dict(Key=key, Target=path)
                    if fourcc and int(cap.get(cv2.CAP_PROP_FOURCC)) == cv2.VideoWriter_fourcc(*fourcc):
                        camera['Fourcc'] = fourcc
                    usable.append(camera)
                    break
                cap.release()
            else:
                raise RuntimeError(f'Нет кадров с USB-камеры {key}.')
        # Keep both cameras open and read again, to catch USB bandwidth issues.
        for key, cap in active:
            ok, frame = cap.read()
            if not ok or frame is None:
                raise RuntimeError(f'Не удалось получить кадр при совместной работе камер: {key}.')
    finally:
        for _, cap in active:
            cap.release()
    return dict(SerialDevices=sum(n['Kind'] == 'serial' for n in nodes),
                Cameras=len(cameras), ActiveCameras=usable)


if __name__ == '__main__':
    mode = sys.argv[1]
    payload = json.loads(base64.b64decode(sys.argv[2])) if len(sys.argv) > 2 else None
    if mode == 'scan':
        result = scan()
    elif mode == 'nodes':
        result = make_nodes(payload)
    elif mode == 'verify':
        result = verify(payload)
    elif mode == 'check-nodes':
        result = check_nodes(payload)
    else:
        raise ValueError('Неизвестный режим проверки USB.')
    print(json.dumps(result))
