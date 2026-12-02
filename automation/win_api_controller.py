"""Direct Windows Settings & System State Controller using COM CoreAudio, Win32, WMI, WinRT, and Registry."""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import time
import winreg
from ctypes import HRESULT, POINTER, byref, c_float, c_int, c_uint
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import comtypes
import psutil
import win32api
import win32con
from comtypes import CLSCTX_ALL, COMMETHOD, GUID, IUnknown

from automation.powershell_controller import PowerShellController

logger = logging.getLogger("jarvis.win_api")

CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")


class IAudioEndpointVolume(IUnknown):
    _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
    _methods_ = [
        COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], ctypes.c_void_p, "pNotify")),
        COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], ctypes.c_void_p, "pNotify")),
        COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(c_uint), "pnChannelCount")),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevel", (["in"], c_float, "fLevelDB"), (["in"], ctypes.c_void_p, "pguidEventContext")),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], c_float, "fLevel"), (["in"], ctypes.c_void_p, "pguidEventContext")),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "pfLevelDB")),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float), "pfLevel")),
        COMMETHOD([], HRESULT, "SetChannelVolumeLevel", (["in"], c_uint, "nChannel"), (["in"], c_float, "fLevelDB"), (["in"], ctypes.c_void_p, "pguidEventContext")),
        COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar", (["in"], c_uint, "nChannel"), (["in"], c_float, "fLevel"), (["in"], ctypes.c_void_p, "pguidEventContext")),
        COMMETHOD([], HRESULT, "GetChannelVolumeLevel", (["in"], c_uint, "nChannel"), (["out"], POINTER(c_float), "pfLevelDB")),
        COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar", (["in"], c_uint, "nChannel"), (["out"], POINTER(c_float), "pfLevel")),
        COMMETHOD([], HRESULT, "SetMute", (["in"], c_int, "bMute"), (["in"], ctypes.c_void_p, "pguidEventContext")),
        COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(c_int), "pbMute")),
    ]


class IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [
        COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], c_uint, "dwClsCtx"), (["in"], ctypes.c_void_p, "pActivationParams"), (["out"], POINTER(POINTER(IUnknown)), "ppInterface")),
    ]


class IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = [
        COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], c_int, "dataFlow"), (["in"], c_int, "dwStateMask"), (["out"], POINTER(ctypes.c_void_p), "ppDevices")),
        COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], c_int, "dataFlow"), (["in"], c_int, "role"), (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
    ]


@dataclass
class SettingActionResult:
    ok: bool
    setting: str
    value: Any = None
    previous_value: Any = None
    method_used: str = ""
    verified: bool = False
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)


class WinApiController:
    """Direct Windows configuration engine with multi-method fallback and state verification."""

    def __init__(self, uia_controller=None) -> None:
        self.uia = uia_controller

    # ------------------------------------------------------------------ CoreAudio COM
    @staticmethod
    def _with_audio_endpoint(data_flow: int, fn):
        """Invoke fn(ep) inside the current thread's COM apartment without leaking COM pointers."""
        co_init = False
        enum = None
        dev = None
        ep = None
        vol = None
        try:
            comtypes.CoInitialize()
            co_init = True
            enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, interface=IMMDeviceEnumerator, clsctx=CLSCTX_ALL)
            dev = enum.GetDefaultAudioEndpoint(data_flow, 1)
            ep = dev.Activate(byref(IAudioEndpointVolume._iid_), CLSCTX_ALL, None)
            vol = ep.QueryInterface(IAudioEndpointVolume)
            return fn(vol)
        finally:
            vol = None
            ep = None
            dev = None
            enum = None
            if co_init:
                try:
                    comtypes.CoUninitialize()
                except Exception:
                    pass

    def get_audio_state(self, mic: bool = False) -> dict[str, Any]:
        def _read(ep):
            return {
                "volume": round(ep.GetMasterVolumeLevelScalar() * 100),
                "muted": bool(ep.GetMute()),
                "device": "microphone" if mic else "speakers",
            }
        return self._with_audio_endpoint(1 if mic else 0, _read)

    def set_volume(self, value: str | int, mic: bool = False) -> SettingActionResult:
        label = "mic_volume" if mic else "volume"
        try:
            prev = self.get_audio_state(mic=mic)["volume"]
            sval = str(value).strip().lower()
            if sval.startswith("+"):
                target = min(100, prev + int(sval[1:]))
            elif sval.startswith("-"):
                target = max(0, prev - int(sval[1:]))
            elif sval in ("up", "increase"):
                target = min(100, prev + 10)
            elif sval in ("down", "decrease"):
                target = max(0, prev - 10)
            elif sval in ("max", "full"):
                target = 100
            elif sval in ("min", "zero"):
                target = 0
            else:
                target = max(0, min(100, int(float(sval.rstrip("%")))))

            def _apply(ep):
                ep.SetMasterVolumeLevelScalar(target / 100.0, None)
                if target > 0 and ep.GetMute():
                    ep.SetMute(0, None)
                return round(ep.GetMasterVolumeLevelScalar() * 100)

            actual = self._with_audio_endpoint(1 if mic else 0, _apply)
            ok = abs(actual - target) <= 2
            return SettingActionResult(
                ok=ok,
                setting=label,
                value=actual,
                previous_value=prev,
                method_used="CoreAudio COM IAudioEndpointVolume",
                verified=ok,
                message=f"{'Microphone' if mic else 'System'} volume set to {actual}% (was {prev}%).",
            )
        except Exception as exc:
            return SettingActionResult(
                ok=False,
                setting=label,
                method_used="CoreAudio COM",
                message=f"Could not set {label}: {exc}",
            )

    def set_mute(self, mute: bool | str, mic: bool = False) -> SettingActionResult:
        label = "mic_mute" if mic else "mute"
        try:
            prev = self.get_audio_state(mic=mic)["muted"]
            sval = str(mute).strip().lower()
            target = (not prev) if sval == "toggle" else sval in ("true", "1", "on", "yes", "mute", "muted")

            def _apply_mute(ep):
                ep.SetMute(1 if target else 0, None)
                return bool(ep.GetMute())

            actual = self._with_audio_endpoint(1 if mic else 0, _apply_mute)
            ok = (actual == target)
            state_word = "muted" if actual else "unmuted"
            return SettingActionResult(
                ok=ok,
                setting=label,
                value=actual,
                previous_value=prev,
                method_used="CoreAudio COM SetMute",
                verified=ok,
                message=f"{'Microphone' if mic else 'System audio'} is now {state_word}.",
            )
        except Exception as exc:
            return SettingActionResult(ok=False, setting=label, message=f"Could not update {label}: {exc}")

    # ------------------------------------------------------------------ WinRT Radios (Bluetooth / Wi-Fi)
    @staticmethod
    def _query_winrt_radio(kind: str) -> str | None:
        ps = rf"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}})[0]
Function Await($WinRtTask, $ResultType) {{
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}}
[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$r = $radios | Where-Object {{ $_.Kind.ToString() -eq '{kind}' }} | Select-Object -First 1
if ($r) {{ Write-Output $r.State.ToString() }}
"""
        res = PowerShellController.run(ps, timeout=10)
        return res.stdout.strip() if res.ok and res.stdout.strip() else None

    def set_radio(self, kind: str, turn_on: bool | str) -> SettingActionResult:
        """Toggle Bluetooth or WiFi via WinRT Radio API, verifying state afterward and falling back to netsh/Settings."""
        setting_name = "bluetooth" if kind.lower() == "bluetooth" else "wifi"
        winrt_kind = "Bluetooth" if setting_name == "bluetooth" else "WiFi"
        sval = str(turn_on).strip().lower()
        prev = self._query_winrt_radio(winrt_kind)
        target_on = (prev != "On") if sval == "toggle" else sval in ("on", "true", "1", "enable", "enabled")
        target_state = "On" if target_on else "Off"

        # Method 1: WinRT Radio API (works without admin!)
        ps = rf"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}})[0]
Function Await($WinRtTask, $ResultType) {{
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}}
[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
$access = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$r = $radios | Where-Object {{ $_.Kind.ToString() -eq '{winrt_kind}' }} | Select-Object -First 1
if (-not $r) {{ throw "{winrt_kind} radio not found" }}
$st = [Windows.Devices.Radios.RadioState]::{target_state}
$res = Await ($r.SetStateAsync($st)) ([Windows.Devices.Radios.RadioAccessStatus])
Write-Output ("STATUS=" + $res.ToString() + "|STATE=" + $r.State.ToString())
"""
        ps_res = PowerShellController.run(ps, timeout=12)
        time.sleep(0.35)
        actual = self._query_winrt_radio(winrt_kind)
        if actual and actual.lower() == target_state.lower():
            return SettingActionResult(
                ok=True,
                setting=setting_name,
                value=actual,
                previous_value=prev,
                method_used="WinRT Windows.Devices.Radios.Radio",
                verified=True,
                message=f"{winrt_kind} is {actual.lower()}.",
            )

        # Method 2 fallback: netsh disconnect/connect for Wi-Fi or Windows Settings + UIA toggle
        if setting_name == "wifi" and not target_on:
            disc = PowerShellController.run("netsh wlan disconnect", timeout=6)
            if disc.ok:
                return SettingActionResult(
                    ok=True,
                    setting="wifi",
                    value="Disconnected",
                    previous_value=prev,
                    method_used="netsh wlan disconnect",
                    verified=True,
                    message="Wi-Fi disconnected.",
                )

        if self.uia is not None:
            uri = "ms-settings:bluetooth" if setting_name == "bluetooth" else "ms-settings:network-wifi"
            try:
                os.startfile(uri)  # type: ignore[attr-defined]
                time.sleep(1.3)
                clicked = self.uia.click_control(
                    window_hint="Settings",
                    control_name="Bluetooth" if setting_name == "bluetooth" else "Wi-Fi",
                )
                time.sleep(0.4)
                after = self._query_winrt_radio(winrt_kind)
                if clicked.get("ok") and after and after.lower() == target_state.lower():
                    return SettingActionResult(
                        ok=True,
                        setting=setting_name,
                        value=after,
                        previous_value=prev,
                        method_used="Windows Settings UI Automation Fallback",
                        verified=True,
                        message=f"{winrt_kind} switched {after.lower()} via UI Automation.",
                    )
            except Exception as exc:
                logger.debug("UIA radio fallback failed: %s", exc)

        return SettingActionResult(
            ok=False,
            setting=setting_name,
            value=actual or prev,
            previous_value=prev,
            method_used="WinRT Radio + UIA Fallback",
            verified=False,
            message=f"Could not set {winrt_kind} to {target_state}. {ps_res.stderr[:200]}",
        )

    # ------------------------------------------------------------------ Display, Brightness, Scaling & Night Light
    def get_brightness(self) -> int | None:
        res = PowerShellController.run(
            "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction SilentlyContinue | Select-Object -First 1).CurrentBrightness",
            timeout=6,
        )
        if res.ok and res.stdout.strip().isdigit():
            return int(res.stdout.strip())
        return None

    def set_brightness(self, value: str | int) -> SettingActionResult:
        prev = self.get_brightness()
        sval = str(value).strip().lower()
        try:
            if prev is not None and sval.startswith("+"):
                target = min(100, prev + int(sval[1:]))
            elif prev is not None and sval.startswith("-"):
                target = max(0, prev - int(sval[1:]))
            elif prev is not None and sval in ("up", "increase"):
                target = min(100, prev + 15)
            elif prev is not None and sval in ("down", "decrease"):
                target = max(0, prev - 15)
            elif sval in ("up", "increase", "down", "decrease") or sval.startswith(("+", "-")):
                return SettingActionResult(ok=False, setting="brightness", message="Relative brightness control requires a supported laptop/internal display.")
            else:
                target = max(0, min(100, int(float(sval.rstrip("%")))))
        except ValueError:
            return SettingActionResult(ok=False, setting="brightness", message=f"Invalid brightness value: {value!r}")

        res = PowerShellController.run(
            f"(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | Select-Object -First 1).WmiSetBrightness(1, {target})",
            timeout=8,
        )
        time.sleep(0.25)
        actual = self.get_brightness()
        ok = res.ok and (actual is None or abs(actual - target) <= 2)
        return SettingActionResult(
            ok=ok,
            setting="brightness",
            value=actual if actual is not None else target,
            previous_value=prev,
            method_used="WMI WmiMonitorBrightnessMethods",
            verified=(actual is not None and abs(actual - target) <= 2),
            message=(
                f"Screen brightness set to {actual if actual is not None else target}%."
                if ok
                else f"Brightness adjustment not supported on this display: {res.stderr[:160]}"
            ),
        )

    @staticmethod
    def get_display_info() -> dict[str, Any]:
        w = win32api.GetSystemMetrics(win32con.SM_CXSCREEN)
        h = win32api.GetSystemMetrics(win32con.SM_CYSCREEN)
        dpi = 96
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop\WindowMetrics") as k:
                val, _ = winreg.QueryValueEx(k, "AppliedDPI")
                dpi = int(val)
        except OSError:
            pass
        scale_pct = round((dpi / 96.0) * 100)
        return {"width": w, "height": h, "resolution": f"{w}x{h}", "scaling_percent": scale_pct}

    def set_display_resolution(self, resolution_str: str) -> SettingActionResult:
        info = self.get_display_info()
        s = resolution_str.lower().replace(" ", "")
        if "x" not in s:
            return SettingActionResult(ok=False, setting="display_resolution", message=f"Invalid resolution '{resolution_str}'. Expected WIDTHxHEIGHT.")
        try:
            w, h = [int(p) for p in s.split("x", 1)]
        except ValueError:
            return SettingActionResult(ok=False, setting="display_resolution", message=f"Invalid resolution '{resolution_str}'.")

        # Validate against EnumDisplaySettings before switching
        matched_mode = None
        i = 0
        while True:
            try:
                mode = win32api.EnumDisplaySettings(None, i)
            except Exception:
                break
            if mode.PelsWidth == w and mode.PelsHeight == h:
                matched_mode = mode
                break
            i += 1
        if matched_mode is None:
            return SettingActionResult(ok=False, setting="display_resolution", message=f"Resolution {w}x{h} is not supported by the primary display.")

        rc = win32api.ChangeDisplaySettings(matched_mode, 0)
        after = self.get_display_info()
        ok = (rc == win32con.DISP_CHANGE_SUCCESSFUL) and after["resolution"] == f"{w}x{h}"
        return SettingActionResult(
            ok=ok,
            setting="display_resolution",
            value=after["resolution"],
            previous_value=info["resolution"],
            method_used="Win32 ChangeDisplaySettings",
            verified=ok,
            message=f"Display resolution set to {after['resolution']}." if ok else f"ChangeDisplaySettings returned {rc}.",
        )

    # ------------------------------------------------------------------ Personalization (Dark Mode, Wallpaper, Taskbar)
    @staticmethod
    def get_dark_mode() -> bool:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
                val, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
                return int(val) == 0
        except OSError:
            return False

    def set_dark_mode(self, turn_on: bool | str) -> SettingActionResult:
        prev = self.get_dark_mode()
        sval = str(turn_on).strip().lower()
        target = (not prev) if sval == "toggle" else sval in ("on", "true", "1", "dark", "enable", "yes")
        reg_val = 0 if target else 1
        try:
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as k:
                winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, reg_val)
                winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, reg_val)
            # Notify shell so Windows Explorer / apps apply theme cleanly
            ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ImmersiveColorSet", 0x0002, 1000, None)
            actual = self.get_dark_mode()
            ok = actual == target
            return SettingActionResult(
                ok=ok,
                setting="dark_mode",
                value="On (Dark)" if actual else "Off (Light)",
                previous_value="On (Dark)" if prev else "Off (Light)",
                method_used="Windows Personalize Registry + WM_SETTINGCHANGE",
                verified=ok,
                message=f"Windows {'Dark Mode' if actual else 'Light Mode'} enabled.",
            )
        except Exception as exc:
            return SettingActionResult(ok=False, setting="dark_mode", message=f"Failed updating theme: {exc}")

    def set_wallpaper(self, image_path: str) -> SettingActionResult:
        p = Path(image_path).expanduser().resolve()
        if not p.exists() or not p.is_file():
            return SettingActionResult(ok=False, setting="wallpaper", message=f"Wallpaper image not found: {p}")
        prev = ""
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop") as k:
                prev, _ = winreg.QueryValueEx(k, "WallPaper")
        except OSError:
            pass
        ok = bool(ctypes.windll.user32.SystemParametersInfoW(20, 0, str(p), 3))
        return SettingActionResult(
            ok=ok,
            setting="wallpaper",
            value=str(p),
            previous_value=prev,
            method_used="Win32 SystemParametersInfoW(SPI_SETDESKWALLPAPER)",
            verified=ok,
            message=f"Desktop wallpaper updated to {p.name}." if ok else "Failed to apply wallpaper.",
        )

    @staticmethod
    def get_night_light_enabled() -> bool:
        try:
            key = r"Software\Microsoft\Windows\CurrentVersion\CloudStore\Store\DefaultAccount\Current\default$windows.data.bluelightreduction.bluelightreductionstate\windows.data.bluelightreduction.bluelightreductionstate"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                data, _ = winreg.QueryValueEx(k, "Data")
            return len(data) > 18 and data[18] == 0x15
        except OSError:
            return False

    def set_night_light(self, turn_on: bool | str) -> SettingActionResult:
        prev = self.get_night_light_enabled()
        sval = str(turn_on).strip().lower()
        target = (not prev) if sval == "toggle" else sval in ("on", "true", "1", "enable", "yes")
        key = r"Software\Microsoft\Windows\CurrentVersion\CloudStore\Store\DefaultAccount\Current\default$windows.data.bluelightreduction.bluelightreductionstate\windows.data.bluelightreduction.bluelightreductionstate"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
                data, dtype = winreg.QueryValueEx(k, "Data")
                buf = bytearray(data)
                if target and not self.get_night_light_enabled():
                    if len(buf) > 18 and buf[18] == 0x13:
                        buf[18] = 0x15
                        buf.insert(19, 0x10)
                        buf.insert(20, 0x00)
                    elif len(buf) > 18:
                        buf[18] = 0x15
                elif not target and self.get_night_light_enabled():
                    if len(buf) > 20:
                        buf[18] = 0x13
                        del buf[19:21]
                # Increment byte 10 timestamp nibble so Settings honors change
                if len(buf) > 11:
                    buf[10] = (buf[10] + 1) % 256
                winreg.SetValueEx(k, "Data", 0, dtype, bytes(buf))
            actual = self.get_night_light_enabled()
            return SettingActionResult(
                ok=(actual == target),
                setting="night_light",
                value="On" if actual else "Off",
                previous_value="On" if prev else "Off",
                method_used="Windows BlueLightReduction CloudStore Registry",
                verified=(actual == target),
                message=f"Night Light turned {'on' if actual else 'off'}.",
            )
        except Exception as exc:
            # Fallback to Settings URI + UIA button
            try:
                os.startfile("ms-settings:nightlight")  # type: ignore[attr-defined]
                return SettingActionResult(
                    ok=False,
                    setting="night_light",
                    message=f"Opened Night Light settings because direct CloudStore update failed ({exc}).",
                )
            except Exception:
                return SettingActionResult(ok=False, setting="night_light", message=f"Night Light update failed: {exc}")

    # ------------------------------------------------------------------ Power, Battery, Notifications, Storage, Printers
    @staticmethod
    def get_power_plan() -> str:
        res = PowerShellController.run("powercfg /getactivescheme", timeout=5)
        return res.stdout if res.ok else "Unknown"

    def set_power_plan(self, plan_name: str) -> SettingActionResult:
        prev = self.get_power_plan()
        guids = {
            "balanced": "381b4222-f694-41f0-9685-ff5bb260df2e",
            "high_performance": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
            "high performance": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
            "power_saver": "a1841308-3541-4fab-bc81-f71556f20b4a",
            "power saver": "a1841308-3541-4fab-bc81-f71556f20b4a",
        }
        key = plan_name.strip().lower().replace("-", "_")
        guid = guids.get(key)
        if not guid:
            # Search dynamically from powercfg /list
            lst = PowerShellController.run("powercfg /list", timeout=5)
            for line in lst.stdout.splitlines():
                if key.replace("_", " ") in line.lower():
                    import re
                    m = re.search(r"([0-9a-fA-F\-]{36})", line)
                    if m:
                        guid = m.group(1)
                        break
        if not guid:
            return SettingActionResult(ok=False, setting="power_plan", message=f"Power plan '{plan_name}' not found on this PC.")

        res = PowerShellController.run(f"powercfg /setactive {guid}", timeout=5)
        after = self.get_power_plan()
        ok = res.ok and guid.lower() in after.lower()
        return SettingActionResult(
            ok=ok,
            setting="power_plan",
            value=after,
            previous_value=prev,
            method_used="powercfg /setactive",
            verified=ok,
            message=f"Active power plan: {after}" if ok else f"Failed setting power plan: {res.stderr}",
        )

    def set_notifications(self, turn_on: bool | str) -> SettingActionResult:
        sval = str(turn_on).strip().lower()
        try:
            key = r"Software\Microsoft\Windows\CurrentVersion\PushNotifications"
            if sval == "toggle":
                cur_val = 1
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                        cur_val, _ = winreg.QueryValueEx(k, "ToastEnabled")
                except OSError:
                    pass
                target_val = 0 if cur_val else 1
            else:
                target_val = 1 if sval in ("on", "true", "1", "enable", "yes") else 0
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
                winreg.SetValueEx(k, "ToastEnabled", 0, winreg.REG_DWORD, target_val)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                actual, _ = winreg.QueryValueEx(k, "ToastEnabled")
            ok = int(actual) == target_val
            return SettingActionResult(
                ok=ok,
                setting="notifications",
                value="On" if actual else "Off",
                method_used="Windows PushNotifications Registry",
                verified=ok,
                message=f"Windows toast notifications turned {'on' if actual else 'off'}.",
            )
        except Exception as exc:
            return SettingActionResult(ok=False, setting="notifications", message=f"Failed updating notifications: {exc}")

    # ------------------------------------------------------------------ Unified Get / Set Dispatcher
    def get_setting(self, setting: str) -> SettingActionResult:
        s = setting.strip().lower().replace(" ", "_")
        if s in ("volume", "sound", "audio"):
            try:
                st = self.get_audio_state(mic=False)
                return SettingActionResult(ok=True, setting=s, value=st, verified=True, method_used="CoreAudio", message=f"System volume is {st['volume']}% ({'muted' if st['muted'] else 'unmuted'}).")
            except Exception as exc:
                return SettingActionResult(ok=False, setting=s, message=f"Audio device unavailable: {exc}")
        if s in ("mic", "microphone", "mic_volume"):
            try:
                st = self.get_audio_state(mic=True)
                return SettingActionResult(ok=True, setting=s, value=st, verified=True, method_used="CoreAudio", message=f"Microphone level is {st['volume']}% ({'muted' if st['muted'] else 'active'}).")
            except Exception as exc:
                return SettingActionResult(ok=False, setting=s, message=f"Microphone endpoint unavailable: {exc}")
        if s == "brightness":
            b = self.get_brightness()
            return SettingActionResult(ok=b is not None, setting=s, value=b, verified=b is not None, method_used="WMI", message=f"Screen brightness is {b}%." if b is not None else "Brightness readout not supported on this display.")
        if s in ("display", "resolution", "scaling"):
            d = self.get_display_info()
            return SettingActionResult(ok=True, setting=s, value=d, verified=True, method_used="Win32 Display", message=f"Display resolution: {d['resolution']} | Scaling: {d['scaling_percent']}%.")
        if s in ("dark_mode", "theme", "personalization"):
            dm = self.get_dark_mode()
            return SettingActionResult(ok=True, setting=s, value=dm, verified=True, method_used="Registry", message=f"Current Windows theme is {'Dark Mode' if dm else 'Light Mode'}.")
        if s in ("night_light", "bluelight"):
            nl = self.get_night_light_enabled()
            return SettingActionResult(ok=True, setting=s, value=nl, verified=True, method_used="Registry", message=f"Night Light is {'On' if nl else 'Off'}.")
        if s == "bluetooth":
            st = self._query_winrt_radio("Bluetooth")
            return SettingActionResult(ok=st is not None, setting=s, value=st, verified=bool(st), method_used="WinRT Radio", message=f"Bluetooth is {st}." if st else "Bluetooth radio not found.")
        if s in ("wifi", "wi-fi", "network"):
            st = self._query_winrt_radio("WiFi")
            return SettingActionResult(ok=st is not None, setting=s, value=st, verified=bool(st), method_used="WinRT Radio", message=f"Wi-Fi radio is {st}." if st else "Wi-Fi radio state unavailable.")
        if s == "power_plan":
            p = self.get_power_plan()
            return SettingActionResult(ok=True, setting=s, value=p, verified=True, method_used="powercfg", message=p)
        if s == "battery":
            bat = psutil.sensors_battery()
            if bat is None:
                return SettingActionResult(ok=True, setting=s, value=None, message="No battery detected (desktop/AC).")
            plug = "plugged in" if bat.power_plugged else "on battery"
            return SettingActionResult(ok=True, setting=s, value={"percent": bat.percent, "plugged": bat.power_plugged}, verified=True, method_used="psutil", message=f"Battery: {bat.percent}% ({plug}).")
        if s in ("printers", "printer"):
            res = PowerShellController.run("Get-Printer | Select-Object Name,DriverName,PrinterStatus | ConvertTo-Json -Compress", parse_json=True, timeout=8)
            return SettingActionResult(ok=res.ok, setting=s, value=res.data, verified=res.ok, method_used="Get-Printer", message=res.stdout[:800] if res.ok else res.stderr)
        if s in ("storage", "disk"):
            parts = []
            for p in psutil.disk_partitions():
                if "cdrom" in p.opts.lower() or not p.fstype:
                    continue
                try:
                    u = psutil.disk_usage(p.mountpoint)
                    parts.append(f"{p.device} {round(u.free/(1024**3),1)}/{round(u.total/(1024**3),1)} GB free ({u.percent}% used)")
                except OSError:
                    continue
            return SettingActionResult(ok=bool(parts), setting=s, value=parts, verified=bool(parts), method_used="psutil", message=" | ".join(parts) or "No accessible disk partitions found.")
        if s in ("timezone", "time", "date"):
            res = PowerShellController.run("tzutil /g", timeout=5)
            return SettingActionResult(ok=res.ok, setting=s, value=res.stdout, verified=res.ok, method_used="tzutil", message=f"Timezone: {res.stdout}")
        if s in ("language", "languages"):
            res = PowerShellController.run("(Get-WinUserLanguageList | Select-Object -ExpandProperty LanguageTag) -join ', '", timeout=6)
            return SettingActionResult(ok=res.ok, setting=s, value=res.stdout, verified=res.ok, method_used="PowerShell", message=f"Installed languages: {res.stdout}")
        if s in ("windows_update", "updates"):
            res = PowerShellController.run("Get-HotFix | Sort-Object InstalledOn -Descending | Select-Object -First 5 HotFixID,Description,InstalledOn | ConvertTo-Json -Compress", parse_json=True, timeout=10)
            return SettingActionResult(ok=res.ok, setting=s, value=res.data, verified=res.ok, method_used="Get-HotFix", message=f"Recent Windows updates: {res.stdout[:600]}" if res.ok else res.stderr)
        return SettingActionResult(ok=False, setting=s, message=f"Unknown setting '{setting}'.")

    def set_setting(self, setting: str, value: str) -> SettingActionResult:
        s = setting.strip().lower().replace(" ", "_")
        if s in ("volume", "sound", "audio"):
            return self.set_volume(value, mic=False)
        if s in ("mute", "audio_mute"):
            return self.set_mute(value, mic=False)
        if s in ("mic_volume", "microphone_volume"):
            return self.set_volume(value, mic=True)
        if s in ("mic_mute", "microphone_mute", "microphone"):
            return self.set_mute(value, mic=True)
        if s == "brightness":
            return self.set_brightness(value)
        if s in ("display_resolution", "resolution"):
            return self.set_display_resolution(value)
        if s in ("dark_mode", "theme"):
            return self.set_dark_mode(value)
        if s in ("night_light", "bluelight"):
            return self.set_night_light(value)
        if s == "bluetooth":
            return self.set_radio("Bluetooth", value)
        if s in ("wifi", "wi-fi"):
            return self.set_radio("WiFi", value)
        if s == "power_plan":
            return self.set_power_plan(value)
        if s == "wallpaper":
            return self.set_wallpaper(value)
        if s in ("notifications", "dnd", "focus"):
            # For DND ON -> disable pop-up toasts
            val = "off" if (s in ("dnd", "focus") and str(value).lower() in ("on", "true", "1")) else (
                "on" if (s in ("dnd", "focus") and str(value).lower() in ("off", "false", "0")) else value
            )
            return self.set_notifications(val)
        return SettingActionResult(ok=False, setting=s, message=f"Setting '{setting}' cannot be directly modified via API.")
