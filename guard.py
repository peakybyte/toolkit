"""Manage the persistent marker for the GPU boot profile."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

STATE = Path('/var/lib/peaky-overclock')
UNIT = 'peaky-overclock.service'
PROFILE = 'profile.json'
RUNTIME = Path('/run/peaky-overclock')
GPU_READY_TIMEOUT = 10
GPU_READY_INTERVAL = 0.1


class GPUUnavailable(RuntimeError):
    pass


def syncdir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def ensure_directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    syncdir(path.parent)


def write_atomic(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            os.fchmod(file.fileno(), mode)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            os.replace(temporary, path)
            syncdir(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def mark(name):
    write_atomic(STATE / name, b'1\n')


def clear(name):
    (STATE / name).unlink(missing_ok=True)
    syncdir(STATE)


def device(pci=None):
    if pci is not None and not re.fullmatch(r'[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]', pci):
        raise ValueError(f'Invalid PCI address: {pci}')
    for card in sorted(Path('/sys/class/drm').glob('card[0-9]*')):
        if not re.fullmatch(r'card[0-9]+', card.name):
            continue
        gpu = (card / 'device').resolve()
        if pci is not None and gpu.name != pci:
            continue
        if (gpu / 'pp_od_clk_voltage').exists() and (gpu / 'vendor').read_text().strip() == '0x1002':
            return gpu
    raise GPUUnavailable(f'AMD GPU with overclock controls unavailable (PCI: {pci or "any"})')


def wait_for_device(pci):
    deadline = time.monotonic() + GPU_READY_TIMEOUT
    while True:
        try:
            return device(pci)
        except (GPUUnavailable, FileNotFoundError) as error:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise GPUUnavailable(
                    f'AMD GPU overclock controls did not become available within '
                    f'{GPU_READY_TIMEOUT}s (PCI: {pci})'
                ) from error
            time.sleep(min(GPU_READY_INTERVAL, remaining))


@contextmanager
def gpu_lock(gpu):
    ensure_directory(RUNTIME)
    with (RUNTIME / f'{gpu.name}.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def reset(gpu):
    overdrive = gpu / 'pp_od_clk_voltage'
    performance = gpu / 'power_dpm_force_performance_level'
    performance.write_text('manual\n')
    try:
        overdrive.write_text('r\n')
        overdrive.write_text('c\n')
    finally:
        performance.write_text('auto\n')


def read_profile():
    profile = json.loads((STATE / PROFILE).read_text())
    if not isinstance(profile, dict) or type(profile.get('pci')) is not str:
        raise ValueError('Boot profile has no GPU PCI address. Rearm it in Peaky Toolkit.')
    values = profile.get('values')
    if not isinstance(values, list) or len(values) != 3 or any(type(value) is not int for value in values):
        raise ValueError('Invalid boot profile values')
    return profile['pci'], values


def apply():
    if (STATE / 'dirty').exists() or (STATE / 'blocked').exists():
        mark('blocked')
        raise RuntimeError('Boot SafeGuard: profile blocked. Rearm it in Peaky Toolkit.')

    try:
        pci, values = read_profile()
        wait_for_device(pci)
    except GPUUnavailable:
        # A driver that is late or absent can be retried on the next boot.
        raise
    except (OSError, ValueError):
        mark('blocked')
        raise

    mark('dirty')
    subprocess.run(
        ['/usr/bin/python3', str(Path(__file__).with_name('helper.py')),
         *map(str, values), 'boot', pci],
        check=True,
    )


def stop():
    if (STATE / 'dirty').exists():
        pci, _ = read_profile()
        gpu = device(pci)
        with gpu_lock(gpu):
            reset(gpu)
        clear('dirty')


def cleanup_failed_start():
    if os.environ.get('SERVICE_RESULT') == 'success' or not (STATE / 'dirty').exists():
        return
    if (STATE / 'blocked').exists():
        return
    try:
        mark('blocked')
    finally:
        pci, _ = read_profile()
        gpu = device(pci)
        with gpu_lock(gpu):
            reset(gpu)


if __name__ == '__main__':
    ensure_directory(STATE)
    {'start': apply, 'stop': stop, 'cleanup': cleanup_failed_start}[sys.argv[1]]()
