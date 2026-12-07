# Peaky Byte Performance Toolkit v1.0.0

Disclaimer: Overclocking and undervolting may cause system instability. Use this software at your own risk.

Peaky Toolkit tunes supported AMD GPUs on SteamOS. The **GPU Tuning** tab lets you adjust the maximum GPU and VRAM clocks and the GPU voltage offset. It reads current values and supported ranges from the driver, provides presets, and saves and loads JSON profiles. Loading a JSON profile fills in the controls so you can review the values before applying them.

## Prerequisites

- SteamOS with KDE Plasma for the graphical interface and systemd for timed tests and boot profiles.
- An AMD GPU using the `amdgpu` driver. The driver must expose `pp_od_clk_voltage` and `power_dpm_force_performance_level` in sysfs, with OverDrive controls for GPU clock, VRAM clock, and voltage offset.
- Python 3 and PySide6 for the graphical interface. The privileged helper and system services use `/usr/bin/python3` and the Python standard library.
- PolicyKit (`pkexec`) and an account that can authorize administrative actions. Boot profiles require administrator write access to `/etc` and persistent storage under `/var/lib`.

## Launch

In Desktop Mode, open `Peaky Toolkit.desktop` from the application folder. Keep the launcher alongside `toolkit.py`, `helper.py`, `guard.py`, and `odparse.py`. The launcher uses `~/.venvs/peaky/bin/python` if it exists. Otherwise, it uses system Python, which must have PySide6 available.

To launch from a terminal, open it in the application folder. The first two commands create the virtual environment and install PySide6. If the Peaky environment already has PySide6, run only the last command.

```bash
python3 -m venv ~/.venvs/peaky
~/.venvs/peaky/bin/python -m pip install PySide6
~/.venvs/peaky/bin/python toolkit.py
```

Launch the interface as your regular user. The app prompts for authorization through `pkexec` when an operation requires administrator privileges. Use a trusted copy of the application because the privileged helper runs from its folder.

## Apply and test profiles

- **Apply Overclock — session only** applies the selected values for the current session and verifies them against the driver readback.
- **Test profile — 30 seconds** applies the selected values temporarily. A systemd timer restores firmware defaults after 30 seconds, even if you close the app. **Keep profile for session** cancels the rollback after authorization.
- **Reset to firmware defaults** resets the GPU. Use **Disable boot profile** to disable the boot service and reset the GPU.

## Persistent profiles and Boot SafeGuard

**Apply permanently — Boot SafeGuard** saves the values with the GPU's PCI address and installs `peaky-overclock.service`. Use a profile you have already tested. At boot, the service waits up to 10 seconds for the GPU's overclock controls. If the controls stay unavailable, the service reports the failure and can try again at the next boot.

Boot SafeGuard writes a persistent marker before it applies the profile. A normal service stop resets the GPU and clears the marker. If the marker survives an unclean shutdown, Boot SafeGuard blocks the profile at the next boot. If startup fails after writing the marker, the service attempts to reset the GPU and keeps the profile blocked. Use **Check boot service status** to inspect the service. Select **Apply permanently** again to rearm a tested profile or migrate an older profile saved without a PCI address.

### Returning from Gaming Mode

When you return from Gaming Mode to Desktop Mode, the KDE Plasma session must be active for **at least 15 seconds** before the boot service's timer checks the saved profile. At the first eligible check, it reads the GPU values and reapplies the saved profile if they differ. The timer checks roughly every 5 seconds, so the profile check can happen a few seconds after the 15-second threshold.

The same delay applies when entering Gaming Mode. The profile is checked once per session when the boot service is active and the profile is unblocked. A running timed test postpones the check.

### Boot recovery

If a profile prevents normal startup, add `systemd.mask=peaky-overclock.service` to the kernel command line for one boot. Then disable the service:

```bash
sudo systemctl disable --now peaky-overclock.service
```
