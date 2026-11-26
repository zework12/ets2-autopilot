"""Следим за водителем напрямую: клавиши руля/тормоза и оси руля, педалей, геймпада.

Игра складывает наш руль с рулём водителя так, что по телеметрии вклад водителя не
выделить (наша команда для игры — как зажатая клавиша поворота). Поэтому смотрим на
сами устройства: нажал клавишу поворота или тормоза, повернул руль, нажал педаль — значит,
водитель берёт управление.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

_user32 = ctypes.windll.user32
try:
    _winmm = ctypes.windll.winmm
except OSError:
    _winmm = None

JOY_RETURNALL = 0xFF
MAX_JOYS = 16

# виртуальные коды клавиш
VK_KEYS = {"A": 0x41, "D": 0x44, "S": 0x53, "W": 0x57, "LEFT": 0x25, "RIGHT": 0x27, "UP": 0x26, "DOWN": 0x28,
           "SPACE": 0x20}


class JOYINFOEX(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("dwXpos", wintypes.DWORD), ("dwYpos", wintypes.DWORD), ("dwZpos", wintypes.DWORD),
                ("dwRpos", wintypes.DWORD), ("dwUpos", wintypes.DWORD), ("dwVpos", wintypes.DWORD),
                ("dwButtons", wintypes.DWORD), ("dwButtonNumber", wintypes.DWORD), ("dwPOV", wintypes.DWORD),
                ("dwReserved1", wintypes.DWORD), ("dwReserved2", wintypes.DWORD)]


def read_joysticks() -> dict[int, tuple[float, ...]]:
    """{номер: (x, y, z, r, u, v)} в долях 0..1 для всех подключённых устройств."""
    out = {}
    if _winmm is None:
        return out
    info = JOYINFOEX()
    for i in range(MAX_JOYS):
        info.dwSize = ctypes.sizeof(JOYINFOEX)
        info.dwFlags = JOY_RETURNALL
        if _winmm.joyGetPosEx(i, ctypes.byref(info)) == 0:
            out[i] = tuple(v / 65535.0 for v in (info.dwXpos, info.dwYpos, info.dwZpos,
                                                 info.dwRpos, info.dwUpos, info.dwVpos))
    return out


class DriverWatch:
    def __init__(self, steer_keys=("A", "D", "LEFT", "RIGHT"), brake_keys=("S", "DOWN"),
                 axis_threshold: float = 0.08):
        self.steer_keys = [VK_KEYS[k] for k in steer_keys if k in VK_KEYS]
        self.brake_keys = [VK_KEYS[k] for k in brake_keys if k in VK_KEYS]
        self.axis_threshold = axis_threshold
        self.base: dict[int, tuple[float, ...]] = {}
        self._poll_n = 0

    def arm(self):
        """Запомнить положение осей в момент включения автопилота."""
        self.base = read_joysticks()

    @staticmethod
    def _down(vk: int) -> bool:
        return bool(_user32.GetAsyncKeyState(vk) & 0x8000)

    def check(self) -> str | None:
        """Причина отключения или None."""
        if any(self._down(k) for k in self.steer_keys):
            return "водитель рулит клавишами"
        if any(self._down(k) for k in self.brake_keys):
            return "водитель тормозит"
        # оси читаем реже: joyGetPosEx не мгновенный
        self._poll_n += 1
        if self._poll_n % 3 == 0 and self.base:
            now = read_joysticks()
            for i, axes in now.items():
                base = self.base.get(i)
                if base is None:
                    continue
                for a, b in zip(axes, base):
                    if abs(a - b) > self.axis_threshold:
                        return "водитель взял руль или нажал педаль"
        return None
