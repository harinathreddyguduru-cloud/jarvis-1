"""Native Windows UI Automation (UIAutomationCore COM) controller for desktop & Settings apps."""

from __future__ import annotations

import logging
import time
from typing import Any

import comtypes
import comtypes.client

from automation.keyboard_mouse import click_mouse, type_text
from automation.windows_control import focus_window

logger = logging.getLogger("jarvis.uia")


class UIAutomationController:
    """Reads and interacts with live Windows controls using UIAutomationCore.dll."""

    def __init__(self) -> None:
        self._uia_mod = None

    def _get_automation(self):
        comtypes.CoInitialize()
        if self._uia_mod is None:
            self._uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
        automation = comtypes.client.CreateObject(
            "{FF48DBA4-60EF-4201-AA87-54103EEF594E}",
            interface=self._uia_mod.IUIAutomation,
        )
        return self._uia_mod, automation

    def _find_window_element(self, window_hint: str = ""):
        _, uia = self._get_automation()
        root = uia.GetRootElement()
        if not window_hint.strip():
            return uia.GetFocusedElement() or root

        ok, _ = focus_window(window_hint)
        if ok:
            time.sleep(0.15)
        cond = uia.CreateTrueCondition()
        children = root.FindAll(2, cond)  # TreeScope_Children = 2
        hint_low = window_hint.strip().lower()
        for i in range(children.Length):
            el = children.GetElement(i)
            name = (el.CurrentName or "").strip()
            if hint_low in name.lower():
                return el
        return uia.GetFocusedElement()

    def inspect_controls(self, window_hint: str = "", max_elements: int = 45) -> dict[str, Any]:
        try:
            _, uia = self._get_automation()
            target = self._find_window_element(window_hint)
            if target is None:
                return {"ok": False, "controls": [], "message": f"Window matching '{window_hint}' not found."}

            cond = uia.CreateTrueCondition()
            nodes = target.FindAll(4, cond)  # TreeScope_Descendants = 4
            controls: list[dict[str, Any]] = []
            limit = min(nodes.Length, max_elements * 2)
            for i in range(limit):
                el = nodes.GetElement(i)
                name = (el.CurrentName or "").strip()
                aid = (el.CurrentAutomationId or "").strip()
                ctype = int(el.CurrentControlType or 0)
                if not name and not aid:
                    continue
                rect = el.CurrentBoundingRectangle
                controls.append(
                    {
                        "name": name[:80],
                        "automation_id": aid[:50],
                        "control_type": ctype,
                        "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
                    }
                )
                if len(controls) >= max_elements:
                    break
            win_title = (target.CurrentName or window_hint or "Active Window").strip()
            return {"ok": True, "window": win_title, "controls": controls, "message": f"Found {len(controls)} controls in '{win_title}'."}
        except Exception as exc:
            logger.warning("UIA inspect error: %s", exc)
            return {"ok": False, "controls": [], "message": f"UI Automation inspection failed: {exc}"}

    def click_control(self, window_hint: str, control_name: str) -> dict[str, Any]:
        try:
            mod, uia = self._get_automation()
            win_el = self._find_window_element(window_hint)
            if win_el is None:
                return {"ok": False, "message": f"Window '{window_hint}' not found."}

            cond = uia.CreateTrueCondition()
            nodes = win_el.FindAll(4, cond)
            target_low = control_name.strip().lower()
            matched = None
            for i in range(min(nodes.Length, 350)):
                el = nodes.GetElement(i)
                name = (el.CurrentName or "").strip()
                aid = (el.CurrentAutomationId or "").strip()
                if target_low in name.lower() or target_low == aid.lower():
                    matched = el
                    break

            if matched is None:
                return {"ok": False, "message": f"Control '{control_name}' not found inside '{window_hint}'."}

            # Method 1: InvokePattern (10000) or TogglePattern (10015)
            for pat_id, pat_iface, action_attr in (
                (10000, getattr(mod, "IUIAutomationInvokePattern", None), "Invoke"),
                (10015, getattr(mod, "IUIAutomationTogglePattern", None), "Toggle"),
            ):
                if pat_iface is None:
                    continue
                try:
                    pat = matched.GetCurrentPattern(pat_id)
                    if pat:
                        typed = pat.QueryInterface(pat_iface)
                        getattr(typed, action_attr)()
                        return {"ok": True, "method": f"UIA {action_attr}", "message": f"Activated '{matched.CurrentName}' via UI Automation."}
                except Exception:
                    continue

            # Method 2: Click center of element bounding rectangle
            rect = matched.CurrentBoundingRectangle
            cx = (int(rect.left) + int(rect.right)) // 2
            cy = (int(rect.top) + int(rect.bottom)) // 2
            if cx > 0 and cy > 0:
                click_mouse(cx, cy)
                return {"ok": True, "method": "UIA Bounds Click", "message": f"Clicked '{matched.CurrentName}' at ({cx}, {cy})."}
            return {"ok": False, "message": f"Control '{control_name}' found but cannot be clicked."}
        except Exception as exc:
            return {"ok": False, "message": f"UI Automation click failed: {exc}"}

    def set_text(self, window_hint: str, control_name: str, text: str) -> dict[str, Any]:
        try:
            mod, uia = self._get_automation()
            win_el = self._find_window_element(window_hint)
            if win_el is None:
                return {"ok": False, "message": f"Window '{window_hint}' not found."}

            cond = uia.CreateTrueCondition()
            nodes = win_el.FindAll(4, cond)
            target_low = control_name.strip().lower()
            matched = None
            for i in range(min(nodes.Length, 350)):
                el = nodes.GetElement(i)
                name = (el.CurrentName or "").strip()
                aid = (el.CurrentAutomationId or "").strip()
                if target_low in name.lower() or target_low == aid.lower():
                    matched = el
                    break

            if matched is None:
                return {"ok": False, "message": f"Input control '{control_name}' not found."}

            val_iface = getattr(mod, "IUIAutomationValuePattern", None)
            if val_iface is not None:
                try:
                    pat = matched.GetCurrentPattern(10002)
                    if pat:
                        typed = pat.QueryInterface(val_iface)
                        typed.SetValue(text)
                        return {"ok": True, "method": "UIA ValuePattern", "message": f"Entered text into '{matched.CurrentName}'."}
                except Exception:
                    pass

            matched.SetFocus()
            time.sleep(0.1)
            type_text(text)
            return {"ok": True, "method": "UIA Focus + SendInput", "message": f"Typed text into '{matched.CurrentName}'."}
        except Exception as exc:
            return {"ok": False, "message": f"UI Automation set_text failed: {exc}"}
