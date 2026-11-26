"""Перехват мыши и пары клавиш на время открытого меню — чтобы меню работало, не забирая фокус у игры.

Игра берёт команды автопилота только пока её окно в фокусе, поэтому окно меню не активируется
вовсе, а мышь до него «не доходит» обычным путём. Вместо этого:

  * низкоуровневый хук мыши (WH_MOUSE_LL) глотает все события мыши — игра не крутит камеру и
    не кликает; по движению копится смещение и двигается СВОЙ курсор (его рисует меню),
    запертый в рамке меню; нажатия и колесо складываются в очередь;
  * низкоуровневый хук клавиатуры (WH_KEYBOARD_LL) глотает только клавишу меню, Esc и — пока
    меню ждёт новую клавишу для функции — нажатую клавишу. Всё остальное идёт в игру как обычно,
    водитель может перехватить управление.

Очередь разбирает поток Tk (Menu._grab_pump). Колбэки хуков ничего тяжёлого не делают.

Камера. Хук мыши прячет движение от обычных окон, но ETS2 читает мышь «сырой» (Raw Input /
DirectInput) мимо хука — камера в игре всё равно крутится. Поэтому (cancel=True) третий поток
с невидимым окном-получателем сообщений сам подписывается на сырую мышь и на каждое настоящее
смещение (dx, dy) тут же шлёт встречное SendInput(-dx, -dy): игра получает оба, в сумме ноль.
Свои встречные движения узнаём по hDevice = 0 (и по метке MAGIC) и повторно не гасим.
Свой курсор меню тогда двигается по тем же сырым смещениям. Если сырая мышь не подключилась
или что-то пошло не так — встречные движения выключаются (raw_reason), меню работает как раньше.

Защиты:
  * хуки живут в своём потоке со своим циклом сообщений и ставятся только на время меню;
  * сторож: поток Tk отмечается в .alive; не отмечался дольше STALL_S — хуки снимаются сами
    (проверка и в колбэках, и по таймеру 5 раз в секунду);
  * любая ошибка в колбэке — хуки снимаются;
  * после .dead колбэки сразу пропускают всё дальше, даже если хук ещё не успели снять.

Логика (on_mouse / on_key) отделена от WinAPI — её можно проверять без настоящих хуков.
"""

from __future__ import annotations

import collections
import ctypes
import threading
import time
from ctypes import wintypes

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_QUIT = 0x0012
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN, WM_XBUTTONUP = 0x020B, 0x020C
WM_INPUT = 0x00FF
RID_INPUT = 0x10000003
RIDEV_REMOVE, RIDEV_INPUTSINK = 0x00000001, 0x00000100
RIM_TYPEMOUSE = 0
MOUSE_MOVE_ABSOLUTE = 0x01
MOUSEEVENTF_MOVE = 0x0001
INPUT_MOUSE = 0
HWND_MESSAGE = -3
MAGIC = 0x41504D4E       # метка наших встречных движений (dwExtraInfo)
RATE_MAX = 10000         # встречных движений в секунду; больше — что-то раскачалось, выключаем
ECHO_WAIT = 30           # столько встречных без отклика в сырой мыши — перестаём глотать их в хуке
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01
VK_ESC = 0x1B
VK_MBUTTON, VK_XBUTTON1, VK_XBUTTON2 = 0x04, 0x05, 0x06
# модификаторы и Caps Lock не глотаем никогда
MODIFIERS = {0x10, 0x11, 0x12, 0x14, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}
STALL_S = 1.0            # поток Tk молчит дольше — снимаем хуки
TIMER_MS = 200
_BUTTONS = {WM_LBUTTONDOWN: "ldown", WM_LBUTTONUP: "lup", WM_RBUTTONDOWN: "rdown", WM_RBUTTONUP: "rup"}

LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_void_p)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_void_p)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD), ("hDevice", ctypes.c_void_p),
                ("wParam", wintypes.WPARAM)]


class RAWMOUSE(ctypes.Structure):
    _fields_ = [("usFlags", wintypes.USHORT), ("_pad", wintypes.USHORT), ("usButtonFlags", wintypes.USHORT),
                ("usButtonData", wintypes.USHORT), ("ulRawButtons", wintypes.ULONG), ("lLastX", wintypes.LONG),
                ("lLastY", wintypes.LONG), ("ulExtraInformation", wintypes.ULONG)]


class RAWINPUT(ctypes.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("mouse", RAWMOUSE)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT), ("dwFlags", wintypes.DWORD),
                ("hwndTarget", wintypes.HWND)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("mi", MOUSEINPUT)]


_api = None


def _winapi():
    """Свои экземпляры библиотек — чтобы описания аргументов не задели остальной код."""
    global _api
    if _api is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        u.SetWindowsHookExW.restype = ctypes.c_void_p
        u.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        u.UnhookWindowsHookEx.restype = wintypes.BOOL
        u.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        u.CallNextHookEx.restype = LRESULT
        u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u.GetMessageW.restype = ctypes.c_int
        u.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PostThreadMessageW.restype = wintypes.BOOL
        u.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        u.SetTimer.restype = ctypes.c_size_t
        u.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                      ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        u.CreateWindowExW.restype = ctypes.c_void_p
        u.DestroyWindow.argtypes = [wintypes.HWND]
        u.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT]
        u.RegisterRawInputDevices.restype = wintypes.BOOL
        u.GetRawInputData.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p,
                                      ctypes.POINTER(wintypes.UINT), wintypes.UINT]
        u.GetRawInputData.restype = wintypes.UINT
        u.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        u.SendInput.restype = wintypes.UINT
        u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.DispatchMessageW.restype = LRESULT
        k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k.GetModuleHandleW.restype = ctypes.c_void_p
        k.GetCurrentThreadId.restype = wintypes.DWORD
        _api = (u, k)
    return _api


class Grab:
    """Перехват на время меню. rect — рамка для своего курсора (x1, y1, x2, y2) в пикселях экрана."""

    def __init__(self, rect, menu_vk: int | None, held=(), clock=time.monotonic, cancel=False, sens=1.0):
        self.rect = tuple(int(v) for v in rect)
        x1, y1, x2, y2 = self.rect
        self.pos = ((x1 + x2) // 2, (y1 + y2) // 2)   # свой курсор; меняется только целиком (кортеж)
        self.menu_vk = menu_vk
        self.capture = False           # меню ждёт новую клавишу: глотаем и отдаём её меню
        self.q: collections.deque = collections.deque(maxlen=256)
        self.clock = clock
        self.alive = clock()           # сюда отмечается поток Tk
        self.dead = False
        self.reason = ""
        self.ok = False
        self.eaten: set[int] = set()   # клавиши, чьё нажатие проглочено — глотаем до отпускания
        self.ignore = set(held)        # были зажаты, когда меню открылось — ждём отпускания
        self._hooks: list = []
        self._tid = 0
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._procs = None
        # гашение поворота камеры: сырая мышь + встречные движения
        self.cancel = bool(cancel)
        self.sens = float(sens)        # пикселей своего курсора на единицу сырого смещения
        self.raw_on = False            # сырая мышь подключена: курсор ведёт она, встречные движения идут
        self.raw_reason = ""           # почему гашение выключилось (пусто — работает или не просили)
        self.pass_own = False          # не глотать свои встречные движения в хуке (если иначе они не доходят)
        self.inj_seen = False          # видели событие с hDevice = 0 — признак «своё» работает
        self.echo_seen = False
        self.sent = 0
        self._pending: collections.deque = collections.deque(maxlen=256)
        self._fx = self._fy = 0.0
        self._rate_t, self._rate_n = clock(), 0
        self._raw_tid = 0
        self._raw_thread: threading.Thread | None = None
        self._raw_ready = threading.Event()

    # ---------------- логика (без WinAPI)
    def stale(self) -> bool:
        return self.clock() - self.alive > STALL_S

    def on_mouse(self, msg: int, px: int, py: int, data: int, cur) -> bool:
        """Событие мыши: (px, py) — куда система хотела поставить курсор, cur — где он стоит.

        Возвращает True — проглотить."""
        if self.dead:
            return False
        if msg == WM_MOUSEMOVE:
            if self.raw_on:                    # курсор ведёт сырая мышь; настоящий курсор гуляет от встречных
                return True
            dx, dy = px - cur[0], py - cur[1]
            if dx or dy:
                x1, y1, x2, y2 = self.rect
                x, y = self.pos
                self.pos = (min(x2 - 1, max(x1, x + dx)), min(y2 - 1, max(y1, y + dy)))
            return True
        x, y = self.pos
        kind = _BUTTONS.get(msg)
        if kind:
            self.q.append((kind, x, y))
        elif msg == WM_MOUSEWHEEL:
            delta = ctypes.c_short((data >> 16) & 0xFFFF).value
            if delta:
                self.q.append(("wheel", x, y, delta))
        elif self.capture and msg == WM_MBUTTONDOWN:
            self.q.append(("key", VK_MBUTTON))
        elif self.capture and msg == WM_XBUTTONDOWN:
            self.q.append(("key", VK_XBUTTON2 if (data >> 16) & 0xFFFF == 2 else VK_XBUTTON1))
        return True

    def on_injected(self, msg: int, extra: int) -> bool:
        """Программное событие мыши. Свои встречные движения глотаем: игре они нужны сырыми,
        а настоящий курсор Windows пусть стоит (иначе под ним мигают подсветки меню)."""
        return msg == WM_MOUSEMOVE and extra == MAGIC and not self.pass_own and not self.dead

    def move_by(self, dx: float, dy: float):
        """Сдвинуть свой курсор на сырое смещение (с чувствительностью), не выходя из рамки."""
        fx, fy = self._fx + dx * self.sens, self._fy + dy * self.sens
        ix, iy = int(fx), int(fy)
        self._fx, self._fy = fx - ix, fy - iy
        if ix or iy:
            x1, y1, x2, y2 = self.rect
            x, y = self.pos
            self.pos = (min(x2 - 1, max(x1, x + ix)), min(y2 - 1, max(y1, y + iy)))

    def on_raw(self, hdevice: int, flags: int, dx: int, dy: int, extra: int = 0):
        """Сырое событие мыши. Возвращает встречное смещение (dx, dy), которое надо послать, или None."""
        if self.dead or not self.raw_on:
            return None
        if flags & MOUSE_MOVE_ABSOLUTE or (not dx and not dy):
            return None                            # планшеты и удалённый стол не трогаем
        if not hdevice or extra == MAGIC:          # программное (наше встречное или чужое) — не гасим
            self.inj_seen = self.echo_seen = True
            try:
                self._pending.remove((dx, dy))
            except ValueError:
                pass
            return None
        if not self.inj_seen and (dx, dy) in self._pending:
            # признак hDevice = 0 пока не подтвердился: своё встречное узнаём по совпадению — без раскачки
            self._pending.remove((dx, dy))
            self.echo_seen = True
            return None
        self.move_by(dx, dy)
        t = self.clock()
        if t - self._rate_t > 1.0:
            self._rate_t, self._rate_n = t, 0
        self._rate_n += 1
        if self._rate_n > RATE_MAX:
            self._raw_fail("слишком много событий мыши")
            return None
        self.sent += 1
        if not self.echo_seen and not self.pass_own and self.sent >= ECHO_WAIT:
            self.pass_own = True                   # проглоченные в хуке встречные до сырой мыши не доходят
            self._pending.clear()
        self._pending.append((-dx, -dy))
        return (-dx, -dy)

    def _raw_fail(self, reason: str):
        """Выключить встречные движения (меню при этом остаётся)."""
        self.raw_on = False
        if not self.raw_reason:
            self.raw_reason = reason

    def on_key(self, msg: int, vk: int) -> bool:
        """Событие клавиатуры. Возвращает True — проглотить."""
        if self.dead:
            return False
        if msg not in (WM_KEYDOWN, WM_SYSKEYDOWN):           # отпускание
            self.ignore.discard(vk)
            if vk in self.eaten:
                self.eaten.discard(vk)
                return True
            return False
        if vk in self.eaten:                                 # автоповтор уже проглоченной
            return True
        if vk in self.ignore:
            return False
        if vk == self.menu_vk:                               # клавиша меню закрывает меню всегда
            self.eaten.add(vk)
            self.q.append(("menu",))
            return True
        if self.capture:
            if vk in MODIFIERS:
                return False
            self.eaten.add(vk)
            self.q.append(("key", vk))
            return True
        if vk == VK_ESC:
            self.eaten.add(vk)
            self.q.append(("esc",))
            return True
        return False

    # ---------------- WinAPI
    def start(self) -> bool:
        """Поставить хуки. False — не вышло (меню тогда открывается по-старому)."""
        self.alive = self.clock()
        self._thread = threading.Thread(target=self._run, name="menu-grab", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)
        if not self.ok:
            self.stop()
            return False
        if self.cancel and not self.dead:
            self._raw_thread = threading.Thread(target=self._raw_run, name="menu-rawmouse", daemon=True)
            self._raw_thread.start()
            self._raw_ready.wait(2.0)          # не подключилась — не беда: меню работает, камера не гасится
        return self.ok and not self.dead

    def stop(self):
        """Снять хуки (можно звать сколько угодно раз и из любого потока)."""
        self.dead = True
        self.raw_on = False
        for tid in (self._raw_tid, self._tid):
            if tid:
                try:
                    _winapi()[0].PostThreadMessageW(tid, WM_QUIT, 0, 0)
                except Exception:
                    pass
        for t in (self._raw_thread, self._thread):
            if t is not None and t is not threading.current_thread():
                t.join(1.5)

    def _kill(self, reason: str):
        """Вызывается в потоке хуков: всё снять и выйти из цикла."""
        if not self.reason:
            self.reason = reason
        self.dead = True
        self._unhook()
        if self._tid:
            try:
                _winapi()[0].PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            except Exception:
                pass

    def _unhook(self):
        hooks, self._hooks = self._hooks, []
        for h in hooks:
            try:
                _winapi()[0].UnhookWindowsHookEx(h)
            except Exception:
                pass

    def _mouse_cb(self, n_code, w_param, l_param):
        u = _winapi()[0]
        eat = False
        try:
            if n_code == 0 and not self.dead:
                if self.stale():
                    self._kill("меню не отвечало дольше секунды")
                else:
                    ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    if ms.flags & LLMHF_INJECTED:
                        eat = self.on_injected(int(w_param), int(ms.dwExtraInfo or 0))
                    else:
                        cur = wintypes.POINT()
                        u.GetCursorPos(ctypes.byref(cur))
                        eat = self.on_mouse(int(w_param), ms.pt.x, ms.pt.y, int(ms.mouseData), (cur.x, cur.y))
        except Exception as exc:                             # что угодно пошло не так — отпускаем мышь
            eat = False
            try:
                self._kill(f"ошибка перехвата мыши: {exc}")
            except Exception:
                self.dead = True
        if eat:
            return 1
        return u.CallNextHookEx(None, n_code, w_param, l_param)

    def _key_cb(self, n_code, w_param, l_param):
        u = _winapi()[0]
        eat = False
        try:
            if n_code == 0 and not self.dead:
                if self.stale():
                    self._kill("меню не отвечало дольше секунды")
                else:
                    kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if not kb.flags & LLKHF_INJECTED:
                        eat = self.on_key(int(w_param), int(kb.vkCode))
        except Exception as exc:
            eat = False
            try:
                self._kill(f"ошибка перехвата клавиш: {exc}")
            except Exception:
                self.dead = True
        if eat:
            return 1
        return u.CallNextHookEx(None, n_code, w_param, l_param)

    def _run(self):
        timer = 0
        try:
            u, k = _winapi()
            self._tid = k.GetCurrentThreadId()
            self._procs = (HOOKPROC(self._mouse_cb), HOOKPROC(self._key_cb))   # держим ссылки, пока живы хуки
            hmod = k.GetModuleHandleW(None)
            timer = u.SetTimer(None, 0, TIMER_MS, None)      # будит цикл для сторожа (и создаёт очередь потока)
            hm = u.SetWindowsHookExW(WH_MOUSE_LL, self._procs[0], hmod, 0)
            if hm:
                self._hooks.append(hm)
            hk = u.SetWindowsHookExW(WH_KEYBOARD_LL, self._procs[1], hmod, 0)
            if hk:
                self._hooks.append(hk)
            if not hm or not hk:
                raise OSError(f"SetWindowsHookEx: ошибка {ctypes.get_last_error()}")
            self.ok = not self.dead
        except Exception as exc:
            self.reason = self.reason or f"перехват не поставился: {exc}"
            self.dead = True
        finally:
            self._ready.set()
        try:
            if self.ok:
                msg = wintypes.MSG()
                while not self.dead:
                    r = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if r <= 0:
                        break
                    if self.stale():
                        self.reason = self.reason or "меню не отвечало дольше секунды"
                        break
        finally:
            self.dead = True
            self._unhook()
            if timer:
                try:
                    _winapi()[0].KillTimer(None, timer)
                except Exception:
                    pass

    def _raw_run(self):
        """Поток сырой мыши: невидимое окно-получатель, WM_INPUT → встречное движение."""
        u = k = None
        hwnd = timer = 0
        registered = False
        try:
            u, k = _winapi()
            self._raw_tid = k.GetCurrentThreadId()
            hwnd = u.CreateWindowExW(0, "STATIC", "ets2ap-rawmouse", 0, 0, 0, 0, 0,
                                     wintypes.HWND(HWND_MESSAGE), None, k.GetModuleHandleW(None), None)
            if not hwnd:
                raise OSError(f"окно-получатель не создалось: ошибка {ctypes.get_last_error()}")
            rid = RAWINPUTDEVICE(1, 2, RIDEV_INPUTSINK, hwnd)          # мышь; получать и без фокуса
            if not u.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(rid)):
                raise OSError(f"сырая мышь не подключилась: ошибка {ctypes.get_last_error()}")
            registered = True
            timer = u.SetTimer(None, 0, TIMER_MS, None)
            self.raw_on = not self.dead
        except Exception as exc:
            self._raw_fail(str(exc))
        finally:
            self._raw_ready.set()
        try:
            if self.raw_on:
                msg = wintypes.MSG()
                raw = RAWINPUT()
                size = wintypes.UINT()
                head = ctypes.sizeof(RAWINPUTHEADER)
                inp = INPUT()
                inp.type = INPUT_MOUSE
                inp.mi.dwFlags = MOUSEEVENTF_MOVE
                inp.mi.dwExtraInfo = MAGIC
                while self.raw_on and not self.dead:
                    r = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if r <= 0 or self.stale():
                        break
                    if msg.message == WM_INPUT:
                        size.value = ctypes.sizeof(raw)
                        n = u.GetRawInputData(msg.lParam, RID_INPUT, ctypes.byref(raw), ctypes.byref(size), head)
                        if n != 0xFFFFFFFF and n >= ctypes.sizeof(raw) and raw.header.dwType == RIM_TYPEMOUSE:
                            m = raw.mouse
                            out = self.on_raw(raw.header.hDevice or 0, m.usFlags, m.lLastX, m.lLastY,
                                              m.ulExtraInformation)
                            if out:
                                inp.mi.dx, inp.mi.dy = out
                                if u.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp)) != 1:
                                    raise OSError("встречное движение не отправилось")
                    u.DispatchMessageW(ctypes.byref(msg))             # дальше — DefWindowProc, он освобождает WM_INPUT
        except Exception as exc:
            self._raw_fail(f"ошибка сырой мыши: {exc}")
        finally:
            self.raw_on = False
            try:
                if registered:
                    rid = RAWINPUTDEVICE(1, 2, RIDEV_REMOVE, None)
                    u.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(rid))
                if timer:
                    u.KillTimer(None, timer)
                if hwnd:
                    u.DestroyWindow(hwnd)
            except Exception:
                pass
