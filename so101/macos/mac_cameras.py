"""Resolve a saved AVFoundation camera identity to the current FFmpeg input."""
from collections import Counter
import json
from pathlib import Path
import re
import subprocess

NATIVE_HELPER = Path(__file__).with_name('avfoundation-cameras.js')


def ffmpeg_entries(output):
    if 'AVFoundation video devices:' not in output:
        raise RuntimeError('Не удалось получить список камер AVFoundation.')
    video = output.split('AVFoundation video devices:', 1)[1].split('AVFoundation audio devices:', 1)[0]
    entries = []
    for index, description in re.findall(r'\] \[(\d+)\] ([^\r\n]+)', video):
        description = description.strip()
        if description.startswith('Capture screen '):
            continue
        detail = re.fullmatch(r'(.*?)\s+\[uid:([^\]]+)\](?:\s+\[serial:[^\]]+\])?', description)
        name, uid = detail.groups() if detail else (description, None)
        entries.append((int(index), name, uid))
    return entries


def native_layouts():
    try:
        result = subprocess.run(['/usr/bin/osascript', '-l', 'JavaScript', str(NATIVE_HELPER)],
                                capture_output=True, text=True, check=True, timeout=5)
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def reconcile(entries, layouts):
    """Accept the ordered AVFoundation list only when it matches FFmpeg in full."""
    if [index for index, _, _ in entries] != list(range(len(entries))):
        return {}
    names = [name for _, name, _ in entries]
    matches = set()
    for devices in layouts:
        if [device['name'] for device in devices] != names:
            continue
        ids = tuple(device['uid'] for device in devices)
        if all(ids) and all(not uid or ids[index] == uid for index, _, uid in entries):
            matches.add(ids)
    if len(matches) != 1:
        return {}
    return dict(enumerate(matches.pop()))


def camera_key(device):
    return ('uid', device['uid']) if device.get('uid') else ('name', device['name'], device['occurrence'])


def camera_inventory():
    result = subprocess.run(['ffmpeg', '-hide_banner', '-f', 'avfoundation', '-list_devices', 'true', '-i', ''],
                            capture_output=True, text=True, timeout=8)
    entries = ffmpeg_entries(result.stderr)
    native_ids = reconcile(entries, native_layouts()) if any(not uid for _, _, uid in entries) else {}
    counts = Counter(name for _, name, _ in entries)
    occurrences = Counter()
    inventory = {}
    for index, name, ffmpeg_uid in entries:
        occurrences[name] += 1
        device = {'name': name, 'occurrence': occurrences[name], 'count': counts[name], 'index': index}
        if uid := ffmpeg_uid or native_ids.get(index):
            device['uid'] = uid
        if ffmpeg_uid:
            device['ffmpeg_uid'] = ffmpeg_uid
        inventory.setdefault(camera_key(device), device)
    return inventory


def resolve_camera(saved, inventory):
    if saved.get('uid'):
        return inventory.get(camera_key(saved))
    for device in inventory.values():
        if (device['name'], device['occurrence'], device['count']) == (
            saved['name'], saved['occurrence'], saved['count']
        ):
            return device
    return None


def camera_capture_target(saved):
    camera = resolve_camera(saved, camera_inventory())
    if camera is None:
        raise RuntimeError('Назначенная камера не найдена в списке FFmpeg.')
    return camera['index'], camera.get('ffmpeg_uid')
