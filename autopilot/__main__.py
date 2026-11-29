"""Запуск: python -m autopilot [--no-hud] [--menu]   (установленная программа — «ETS2 Autopilot.exe»)

Без ключей — оверлей поверх игры, меню (Insert; при первом запуске открывается само) и значок у часов.
--cleanup — убрать плагин из игры и мод автопилота (зовёт деинсталлятор).
"""

from __future__ import annotations

import sys
import threading
import traceback


def _quiet_streams():
    """Без консоли (exe, pythonw) print и ошибки уходят в logs/console.txt, а не в никуда."""
    from .paths import LOGS
    if sys.stdout is None or sys.stderr is None:
        try:
            f = open(LOGS / "console.txt", "a", encoding="utf-8", buffering=1)
        except OSError:
            import io
            f = io.StringIO()
        if sys.stdout is None:
            sys.stdout = f
        if sys.stderr is None:
            sys.stderr = f


def _single_instance() -> bool:
    """Вторую копию не запускаем: две программы дрались бы за руль."""
    import ctypes
    k = ctypes.windll.kernel32
    _single_instance.h = k.CreateMutexW(None, False, "Local\\ETS2AutopilotApp")
    return k.GetLastError() != 183          # ERROR_ALREADY_EXISTS


def _message(text: str):
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, text, "Автопилот ETS2", 0x40)


def cleanup():
    """Для деинсталлятора: плагин из папки игры и мод автопилота — прочь."""
    from pathlib import Path
    from .config import Config
    from .gamemod import MOD_FILE
    cfg = Config.load()
    for p in (Path(cfg.game_dir) / "bin" / "win_x64" / "plugins" / "ets2ap.dll", MOD_FILE):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def uninstall():
    """«Удалить» из «Установленные приложения»: плагин, мод, ярлыки, запись в реестре и папку программы."""
    import ctypes
    import os
    import shutil
    import subprocess
    from pathlib import Path
    from .paths import FROZEN, HOME
    mb = ctypes.windll.user32.MessageBoxW
    if mb(None, "Удалить «Автопилот ETS2»?", "Автопилот ETS2", 0x24) != 6:          # Да / Нет
        return
    keep = mb(None, "Оставить настройки и собранную карту? (пригодится, если поставишь снова)",
              "Автопилот ETS2", 0x24) == 6
    me = os.getpid()
    subprocess.run(["taskkill", "/F", "/IM", "ETS2 Autopilot.exe", "/FI", f"PID ne {me}"],
                   capture_output=True, creationflags=0x08000000)
    cleanup()
    name = "Автопилот ETS2.lnk"
    for d in (Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
              Path(os.environ.get("USERPROFILE", "")) / "Desktop"):
        try:
            (d / name).unlink(missing_ok=True)
        except OSError:
            pass
    try:
        import winreg
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\ETS2Autopilot")
    except OSError:
        pass
    if not keep:
        shutil.rmtree(HOME, ignore_errors=True)
    if FROZEN:
        app_dir = Path(sys.executable).parent
        # папку с самим exe удалит cmd, когда мы выйдем
        subprocess.Popen(f'cmd /c ping -n 3 127.0.0.1 >nul & rmdir /s /q "{app_dir}"',
                         creationflags=0x08000000 | 0x00000008, close_fds=True)
    mb(None, "Автопилот ETS2 удалён.", "Автопилот ETS2", 0x40)


def main():
    if "--settings-window" in sys.argv:          # окно настроек в своём процессе (settings_window.py)
        from .settings_window import child_main
        child_main(sys.argv[sys.argv.index("--settings-window") + 1])
        return
    from .paths import ensure_dirs
    ensure_dirs()
    _quiet_streams()
    if "--cleanup" in sys.argv:
        cleanup()
        return
    if "--uninstall" in sys.argv:
        uninstall()
        return
    if not _single_instance():
        # уже запущен (например, ещё раз по ярлыку) — пусть та копия откроет меню
        import ctypes
        k = ctypes.windll.kernel32
        ev = k.OpenEventW(0x0002, False, r"Local\ETS2AutopilotShowMenu")      # EVENT_MODIFY_STATE
        if ev:
            k.SetEvent(ev)
            k.CloseHandle(ev)
        else:
            _message("Автопилот уже запущен — его значок у часов.")
        return

    from .app import App
    from .config import CONFIG_PATH, Config
    first_run = not CONFIG_PATH.exists()
    cfg = Config.load()
    app = App(cfg)

    def worker():
        try:
            app.run()
        except Exception:
            app.status.message = "ошибка — см. журналы (значок у часов → Журналы, error.txt)"
            traceback.print_exc()
            try:
                import time as _t
                from .paths import LOGS
                with open(LOGS / "error.txt", "a", encoding="utf-8") as fh:
                    fh.write(_t.strftime("%H:%M:%S ") + traceback.format_exc())
            except Exception:
                pass

    th = threading.Thread(target=worker, daemon=True)
    th.start()
    if "--no-hud" in sys.argv:
        try:
            last = ""
            while th.is_alive():
                s = app.status
                line = (f"[{s.mode}] {s.speed_kmh:5.0f}/{s.target_kmh:3.0f} км/ч  потолок {s.max_kmh:.0f}  "
                        f"{s.lane}  {s.why}  {s.lead}  | {s.message}")
                if line != last:
                    print(line)
                    last = line
                th.join(0.5)
        except KeyboardInterrupt:
            pass
    else:
        import tkinter as tk

        from .overlay import Overlay

        root = tk.Tk()
        root.withdraw()
        Overlay(root, app)
        # меню на телефоне (свой веб-сервер в домашней сети) и вспомогательный экран на втором мониторе
        app.remote = app.screens = app.settings_ui = None
        try:
            from .remote import Remote
            app.remote = Remote(app, root)
            app.remote.start()          # первый раз Windows может спросить про брандмауэр — решает пользователь
        except Exception:
            traceback.print_exc()
        # окно настроек — обычное окно программы на WebView2; не поднялось — прежнее меню на Tk
        from .settings_window import SettingsUI
        rem = app.remote
        menu = SettingsUI(root, app, rem.local_url if rem is not None and rem.local_port else (lambda: ""))
        if rem is None or not rem.local_port:
            menu._fail()
        app.settings_ui = menu
        try:
            from .panel import Screens
            app.screens = Screens(root, app)
        except Exception:
            traceback.print_exc()
        try:
            from . import tray
            tray.start(root, menu, app)
        except Exception:
            traceback.print_exc()
        # повторный запуск программы (ярлык, «Пуск») — открыть меню у этой копии
        import ctypes
        _k32 = ctypes.windll.kernel32
        show_ev = _k32.CreateEventW(None, False, False, r"Local\ETS2AutopilotShowMenu")   # автосброс

        def _poll_show():
            if show_ev and _k32.WaitForSingleObject(show_ev, 0) == 0:
                menu.open()
            root.after(300, _poll_show)
        root.after(300, _poll_show)
        if first_run or "--menu" in sys.argv:
            root.after(600, menu.open)
        else:
            root.after(1500, menu.prebuild)     # окно настроек загрузить заранее — Insert открывает его сразу
        k = cfg.keys
        from .app import key_label
        print(f"Автопилот запущен. {key_label(k.menu)} — меню, {key_label(k.toggle)} — вкл/выкл, "
              f"{key_label(k.steer_only)} — только руль. Закрыть: значок у часов → «Выход».")
        try:
            root.mainloop()
        except KeyboardInterrupt:
            pass
        try:
            app.tray.stop()
        except Exception:
            pass
        try:
            app.remote.stop()
        except Exception:
            pass
        try:
            menu.quit()
        except Exception:
            pass
    app.stop.set()
    th.join(2.0)
    cfg.save()


if __name__ == "__main__":
    main()
