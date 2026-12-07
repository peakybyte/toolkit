import fcntl
import json
import os
import pwd
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

import guard
from odparse import current_value

INSTALL_DIR = Path('/etc/peaky-overclock')
UNIT_DIR = Path('/etc/systemd/system')
UNIT_FILE = UNIT_DIR / guard.UNIT
GAMING_UNIT = 'peaky-overclock-gaming'
GAMING_TIMER = b"""[Unit]
Description=Check for a new Steam or KDE Plasma session
PartOf=peaky-overclock.service
After=peaky-overclock.service

[Timer]
OnActiveSec=5s
OnUnitInactiveSec=5s
AccuracySec=1s
"""
GAMING_SERVICE = b"""[Unit]
Description=Check the Peaky GPU profile after a mode switch
PartOf=peaky-overclock.service
After=peaky-overclock.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /etc/peaky-overclock/helper.py check-session-profile
TimeoutStartSec=10
"""
UNIT_CONTENT = b"""[Unit]
Description=Peaky Byte Boot SafeGuard
After=systemd-udev-trigger.service local-fs.target
RequiresMountsFor=/var/lib/peaky-overclock
Wants=peaky-overclock-gaming.timer
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /etc/peaky-overclock/guard.py start
ExecStop=/usr/bin/python3 /etc/peaky-overclock/guard.py stop
ExecStopPost=/usr/bin/python3 /etc/peaky-overclock/guard.py cleanup
RemainAfterExit=yes
TimeoutStartSec=45
TimeoutStopSec=30
[Install]
WantedBy=multi-user.target
"""
SECTIONS = ('OD_SCLK', 'OD_MCLK', 'OD_VDDGFX_OFFSET')


def systemctl(*args):
    return subprocess.run(
        ['/usr/bin/systemctl', *args], check=True, text=True, stdout=subprocess.PIPE,
    ).stdout.strip()


def stop_previous():
    load_state = systemctl('show', '--property=LoadState', '--value', guard.UNIT)
    if load_state == 'not-found':
        return
    active_state = systemctl('show', '--property=ActiveState', '--value', guard.UNIT)
    systemctl('stop', guard.UNIT)
    if active_state not in ('failed', 'inactive'):
        result = systemctl('show', '--property=Result', '--value', guard.UNIT)
        if result != 'success':
            raise RuntimeError(f'Previous boot service failed to stop cleanly: {result}')
    systemctl('disable', guard.UNIT)


def previous_gpu(fallback=None):
    if (guard.STATE / guard.PROFILE).exists():
        profile = json.loads((guard.STATE / guard.PROFILE).read_text())
        if isinstance(profile, dict):
            pci, _ = guard.read_profile()
            return guard.device(pci)
        if not isinstance(profile, list):
            raise ValueError('Invalid boot profile')
    return fallback if fallback is not None else guard.device()


def test_marker(gpu):
    return guard.RUNTIME / f'{gpu.name}.test'


def reset_gpu(gpu):
    with guard.gpu_lock(gpu):
        guard.reset(gpu)
        test_marker(gpu).unlink(missing_ok=True)


def disable_persistent(selected=None):
    stop_previous()
    try:
        gpu = previous_gpu(selected)
    except (OSError, ValueError, RuntimeError) as error:
        if selected is None or (guard.STATE / 'dirty').exists():
            raise RuntimeError(
                f'Boot service disabled. The previous GPU could not be identified; '
                f'its recovery markers were preserved: {error}'
            ) from error
        gpu = selected
    try:
        reset_gpu(gpu)
    except OSError as error:
        raise RuntimeError(f'Boot service disabled, but GPU reset failed: {error}') from error
    guard.clear('dirty')
    guard.clear('blocked')


def install_profile(gpu, values):
    with guard.gpu_lock(gpu):
        require_no_test(gpu)
    stop_previous()
    guard.mark('blocked')
    if (guard.STATE / 'dirty').exists():
        old_gpu = previous_gpu()
        if old_gpu != gpu:
            reset_gpu(old_gpu)
    with guard.gpu_lock(gpu):
        require_no_test(gpu)
        guard.reset(gpu)
    guard.ensure_directory(INSTALL_DIR)
    for name in ('helper.py', 'odparse.py', 'guard.py'):
        source = Path(__file__).with_name(name)
        guard.write_atomic(INSTALL_DIR / name, source.read_bytes())

    profile = {'pci': gpu.name, 'values': values}
    login_uid = os.environ.get('PKEXEC_UID') or os.environ.get('SUDO_UID')
    if login_uid and int(login_uid) > 0:
        profile['gaming_user'] = pwd.getpwuid(int(login_uid)).pw_name
    profile = json.dumps(profile).encode()
    guard.write_atomic(guard.STATE / guard.PROFILE, profile)
    guard.write_atomic(UNIT_DIR / f'{GAMING_UNIT}.timer', GAMING_TIMER, mode=0o644)
    guard.write_atomic(UNIT_DIR / f'{GAMING_UNIT}.service', GAMING_SERVICE, mode=0o644)
    guard.write_atomic(UNIT_FILE, UNIT_CONTENT, mode=0o644)
    systemctl('daemon-reload')

    guard.clear('dirty')
    guard.clear('blocked')
    systemctl('enable', '--now', guard.UNIT)


def active_session(user):
    units = {
        'steam-launcher.service': 'Gaming Mode',
        'plasma-workspace.target': 'Desktop Mode',
    }
    result = subprocess.run(
        ['/usr/bin/systemctl', '--user', f'--machine={user}@.host', 'show',
         '--property=Id,ActiveState,InvocationID,ActiveEnterTimestampMonotonic', *units],
        text=True, capture_output=True, timeout=3,
    )
    if result.returncode:
        return None

    sessions = []
    for block in result.stdout.strip().split('\n\n'):
        props = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        unit = props.get('Id')
        invocation = props.get('InvocationID', '')
        started = int(props.get('ActiveEnterTimestampMonotonic') or 0)
        if (unit in units and props.get('ActiveState') == 'active' and started
                and re.fullmatch(r'[0-9a-f]{32}', invocation) and int(invocation, 16)):
            sessions.append((started, unit, invocation))

    if not sessions:
        return None
    started, unit, invocation = max(sessions)
    if time.monotonic() - started / 1_000_000 < 15:
        return None
    return units[unit], f'{unit}:{invocation}'


def check_session_profile():
    if not (guard.STATE / 'dirty').exists() or (guard.STATE / 'blocked').exists():
        return
    if systemctl('show', '--property=ActiveState', '--value', guard.UNIT) != 'active':
        return
    with (guard.STATE / 'admin.lock').open('r') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if not (guard.STATE / 'dirty').exists() or (guard.STATE / 'blocked').exists():
            return
        profile = json.loads((guard.STATE / guard.PROFILE).read_text())
        user = profile.get('gaming_user')
        if not user:
            return
        session = active_session(user)
        if session is None:
            return
        mode, session_id = session

        guard.ensure_directory(guard.RUNTIME)
        checked = guard.RUNTIME / 'checked-session'
        if checked.exists() and checked.read_text() == session_id:
            return
        pci, values = guard.read_profile()
        gpu = guard.device(pci)
        with guard.gpu_lock(gpu):
            if test_marker(gpu).exists():
                return
            overdrive = (gpu / 'pp_od_clk_voltage').read_text()
            actual = [current_value(overdrive, section) for section in SECTIONS]
            guard.write_atomic(checked, session_id.encode())
            if actual == values:
                print(f'{mode} GPU {pci}: saved profile already active {actual}')
                return
            validate_values(overdrive, values)
            try:
                apply_session(gpu, values, 'manual')
            except Exception:
                guard.mark('blocked')
                raise
            print(f'{mode} GPU {pci}: reapplied and verified {values}')


def validate_values(overdrive, values):
    for index, (key, value) in enumerate(zip(('SCLK', 'MCLK', 'VDDGFX_OFFSET'), values)):
        bounds = re.search(
            rf'^{key}:\s*(-?\d+)\s*(?:MHz|mV)\s+(-?\d+)\s*(?:MHz|mV)',
            overdrive, re.M | re.I,
        )
        if not bounds or not int(bounds[1]) <= value <= int(bounds[2]):
            raise ValueError(f'Outside range: {key}')
        if index < 2 and value == int(bounds[1]):
            raise ValueError(f'Unsafe maximum: {key}')


def apply_session(gpu, values, mode, boot=False):
    overdrive = gpu / 'pp_od_clk_voltage'
    performance = gpu / 'power_dpm_force_performance_level'
    try:
        performance.write_text('manual\n')
        for command in (f's 1 {values[0]}', f'm 1 {values[1]}', f'vo {values[2]}', 'c'):
            overdrive.write_text(command + '\n')
        if mode == 'auto':
            performance.write_text('auto\n')
        result = overdrive.read_text()
        actual = [current_value(result, key) for key in SECTIONS]
        if actual != values:
            raise RuntimeError(f'Readback mismatch: {actual} != {values}')
    except Exception:
        if not boot:
            try:
                guard.reset(gpu)
            except OSError as error:
                print(f'Reset failed: {error}', file=sys.stderr)
        raise
    print(result)


def require_no_test(gpu):
    if test_marker(gpu).exists():
        raise RuntimeError('A timed test is active on this GPU. Keep it or reset the GPU first.')


def start_test(gpu, values):
    require_no_test(gpu)
    token = uuid.uuid4().hex
    unit = f'peaky-test-{token}'
    # Copy the callback to a root-owned runtime directory before scheduling it.
    callback = guard.RUNTIME / 'callback'
    guard.ensure_directory(callback)
    for name in ('helper.py', 'guard.py', 'odparse.py'):
        guard.write_atomic(callback / name, Path(__file__).with_name(name).read_bytes())
    marker = test_marker(gpu)
    guard.write_atomic(marker, token.encode())
    try:
        subprocess.run(
            ['/usr/bin/systemd-run', '--quiet', f'--unit={unit}', '--on-active=30s',
             '--timer-property=AccuracySec=1s', '--timer-property=RemainAfterElapse=no',
             '--property=TimeoutStartSec=45',
             '--service-type=oneshot', '--', '/usr/bin/python3', str(callback / 'helper.py'),
             'rollback-test', gpu.name, token],
            check=True,
        )
    except Exception:
        marker.unlink(missing_ok=True)
        raise
    apply_session(gpu, values, 'manual')
    print(unit)


def finish_test(gpu, token, restore):
    with guard.gpu_lock(gpu):
        marker = test_marker(gpu)
        if not marker.exists() or marker.read_text() != token:
            if not restore:
                raise RuntimeError('The test has already ended')
            return
        if restore:
            guard.reset(gpu)
        marker.unlink()


def main(args):
    command = args[0] if args else ''
    if command in ('check-session-profile', 'check-gaming-profile') and len(args) == 1:
        check_session_profile()
        return
    if command == 'read-boot-profile' and len(args) == 1:
        try:
            pci, values = guard.read_profile()
        except FileNotFoundError:
            print('null')
        else:
            print(json.dumps({
                'pci': pci,
                'values': values,
                'blocked': (guard.STATE / 'blocked').exists(),
            }))
        return
    persistent = len(args) in (4, 5) and args[3] == 'persistent'
    if (command == 'disable-persistent' and len(args) in (1, 2)) or persistent:
        guard.ensure_directory(guard.STATE)
        with (guard.STATE / 'admin.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not persistent:
                selected = guard.device(args[1]) if len(args) == 2 else None
                disable_persistent(selected)
            else:
                gpu = guard.device(args[4] if len(args) == 5 else None)
                values = list(map(int, args[:3]))
                overdrive = gpu / 'pp_od_clk_voltage'
                validate_values(overdrive.read_text(), values)
                install_profile(gpu, values)
                print(overdrive.read_text())
        return

    if command == 'reset' and len(args) in (1, 2):
        gpu = guard.device(args[1] if len(args) == 2 else None)
        reset_gpu(gpu)
        print((gpu / 'pp_od_clk_voltage').read_text())
        return

    if command in ('keep-test', 'rollback-test') and len(args) == 3:
        finish_test(guard.device(args[1]), args[2], restore=command == 'rollback-test')
        return

    if len(args) not in (4, 5) or args[3] not in ('manual', 'auto', 'boot', 'test'):
        raise ValueError('Expected core memory voltage mode [PCI address]')
    mode = args[3]
    if mode in ('boot', 'test') and len(args) != 5:
        raise ValueError('A PCI address is required')
    gpu = guard.device(args[4] if len(args) == 5 else None)
    values = list(map(int, args[:3]))
    if mode == 'test':
        guard.ensure_directory(guard.STATE)
        with (guard.STATE / 'admin.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with guard.gpu_lock(gpu):
                validate_values((gpu / 'pp_od_clk_voltage').read_text(), values)
                start_test(gpu, values)
        return
    with guard.gpu_lock(gpu):
        require_no_test(gpu)
        validate_values((gpu / 'pp_od_clk_voltage').read_text(), values)
        apply_session(gpu, values, 'manual' if mode == 'boot' else mode, boot=mode == 'boot')


if __name__ == '__main__':
    main(sys.argv[1:])
