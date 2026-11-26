"""Проверка связи с игрой. Запускать при открытой игре, тягач стоит на ручнике
(руль будет немного поворачиваться, педали — нет). Свои руль и клавиши не трогать.

    python -m tools.check_input      (или check.bat; то же есть в меню автопилота → «Сервис»)

Что проверяется:
  1. плагин загружен и шлёт телеметрию;
  2. игра опрашивает устройство автопилота;
  3. как игра понимает руль автопилота (скорость поворота колёс), ставит ли он колёса куда надо,
     доходят ли газ и тормоз (только на ручнике);
  4. поворотники автопилота работают.
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autopilot.bridge import Bridge  # noqa: E402


def _wait(b: Bridge, seconds: float, **cmd):
    end = time.time() + seconds
    while time.time() < end:
        b.send(**cmd)
        time.sleep(0.02)


def run_check(b: Bridge, out=print) -> bool:
    ts = b.read()
    if ts is None:
        out("1. НЕТ: игра не запущена или плагин не загружен (python -m tools.install)")
        return False
    f0 = ts.frame
    time.sleep(0.5)
    ts = b.read()
    out(f"1. телеметрия: {'есть' if ts.frame != f0 else 'НЕ ИДЁТ (игра на паузе?)'}; "
        f"x={ts.x:.0f} z={ts.z:.0f}, скорость {ts.speed * 3.6:.0f} км/ч, ручник {'да' if ts.parking_brake else 'нет'}, "
        f"колёсная база {ts.wheelbase:.2f} м, прицеп {'да' if ts.trailer else 'нет'}")
    if ts.speed > 1.0:
        out("остановись и поставь на ручник, потом повтори")
        return False

    # игра опрашивает устройства только когда её окно в фокусе
    _wait(b, 0.5, enabled=True)
    ts = b.read()
    if not ts.control_alive:
        out("   переключись в окно игры (Alt+Tab) — жду до 20 секунд…")
        end = time.time() + 20
        while time.time() < end and not ts.control_alive:
            _wait(b, 0.25, enabled=True)
            ts = b.read()
        if ts.control_alive:
            _wait(b, 1.0, enabled=True)   # дать переключиться
    out(f"2. игра опрашивает устройство автопилота: {'да' if ts.device_active else 'НЕТ'}; "
        f"связь с программой: {'да' if ts.control_alive else 'НЕТ'}")
    if not ts.control_alive:
        out("   игра не берёт команды: окно игры не было в фокусе или игра на паузе (Esc-меню)")
        b.release()
        out("ИТОГ: есть проблемы — пришли этот вывод")
        return False

    out("3. руль…")
    import numpy as np

    from autopilot.bridge import TruckState  # noqa: F401
    from autopilot.config import Config
    from autopilot.control import Controller, Settings

    samples = []           # (t, наш, вход игры, итог)
    t0 = time.time()

    def hold(seconds, steering=0.0, throttle=0.0, brake=0.0, follow=None):
        """Держать команду; follow(ts) -> руль — вести руль с обратной связью."""
        end = time.time() + seconds
        ts_ = b.read()
        while time.time() < end:
            u = follow(ts_) if follow else steering
            b.send(enabled=True, steering=u, throttle=throttle, brake=brake)
            time.sleep(0.02)
            ts_ = b.read()
            samples.append((time.time() - t0, u, ts_.steer_in, ts_.steer_eff))
            if ts_.speed > 0.5:
                raise RuntimeError("тягач поехал — проверка остановлена")
        return ts_

    # а) скорость поворота колёс на единицу команды
    slopes = []
    for u in (0.3, -0.3):
        ts0 = b.read()
        e0, tt0 = ts0.steer_eff, time.time()
        ts1 = hold(0.8, steering=u)
        slopes.append((ts1.steer_eff - e0) / (time.time() - tt0) / u)
    rate = float(np.mean(slopes))
    in_digital = all(abs(abs(r[2]) - 1.0) < 0.02 for r in samples if abs(r[1]) > 0.01)
    ok = True
    if rate < 0.05:
        out(f"   колёса НЕ поворачиваются от руля автопилота (скорость {rate:.3f}). Пришли этот вывод.")
        ok = False
    else:
        out(f"   руль автопилота работает как клавиши поворота: {rate:.2f} хода в секунду на единицу команды"
            f"{' (вход игры ±1)' if in_digital else ''}")
        # б) поставить колёса в заданное положение с обратной связью
        ctl = Controller(Settings(steer_mode="rate", steer_rate=rate))
        ctl.reset(b.read())
        errs = []
        for target in (0.3, -0.3, 0.0):
            ctl.prev_u = target
            ctl.steer_ff = 0.0

            def follow(ts_, _t=target):
                return ctl._steer_command(_t, ts_, 0.02)

            ts_ = hold(2.5, follow=follow)
            errs.append(abs(ts_.steer_eff - target))
            out(f"   колёса в положение {target:+.1f}: получилось {ts_.steer_eff:+.2f}")
        good = max(errs) < 0.08
        ok = ok and good
        out("   руль автопилота ставит колёса куда надо" if good else "   колёса НЕ встают в нужное положение")
        if good:
            cfg = Config.load()
            cfg.steer_mode, cfg.steer_rate = "rate", round(rate, 3)
            cfg.save()
            out(f"   записал в config.json: steer_mode = rate, steer_rate = {rate:.3f}")

    # в) педали — только на ручнике и с заведённым двигателем
    ts = b.read()
    if not ts.parking_brake or not ts.engine_on:
        out("   педали не проверяю: нужен ручник и заведённый двигатель")
    else:
        tb = hold(0.8, brake=0.5)
        tt = hold(0.8, throttle=0.15)
        hold(0.5)
        brake_seen = max(tb.brake_in, tb.brake_eff)
        thr_seen = max(tt.throttle_in, tt.throttle_eff)
        analog = abs(brake_seen - 0.5) < 0.12 and abs(thr_seen - 0.15) < 0.08
        out(f"   тормоз 0.50 → вход {tb.brake_in:.2f}, итог {tb.brake_eff:.2f}; "
            f"газ 0.15 → вход {tt.throttle_in:.2f}, итог {tt.throttle_eff:.2f} "
            f"({'плавные, как педали' if analog else 'НЕ как педали — пришли вывод'})")
        try:
            cfg = Config.load()
            cfg.pedals_analog = bool(analog)
            cfg.save()
        except Exception:
            pass
        ok = ok and analog

    try:
        log_dir = Path(__file__).resolve().parents[1] / "logs"
        log_dir.mkdir(exist_ok=True)
        with open(log_dir / "check_steer.csv", "w", encoding="utf-8") as f:
            f.write("t,ours,input,effective" + chr(10))
            for row in samples:
                f.write(",".join(f"{v:.4f}" for v in row) + chr(10))
    except OSError:
        pass

    out("4. поворотники: левый вкл/выкл…")
    for want in (1, 0):
        _wait(b, 1.2, enabled=True, lblinker=want)
        ts = b.read()
        got = bool(ts.lblinker) == bool(want)
        ok = ok and got
        out(f"   хотели {'вкл' if want else 'выкл'} → в игре {'вкл' if ts.lblinker else 'выкл'}")
    b.release()
    out("ИТОГ: всё работает" if ok else "ИТОГ: есть проблемы — пришли этот вывод")
    return ok


def main():
    log = None
    if "--log" in sys.argv:
        log = open(sys.argv[sys.argv.index("--log") + 1], "w", encoding="utf-8")

    def out(line):
        print(line, flush=True)
        if log:
            log.write(line + "\n")
            log.flush()

    b = Bridge()
    try:
        run_check(b, out)
    except Exception as exc:
        out(f"ошибка: {exc!r}")
        raise
    finally:
        b.close()
        if log:
            log.close()


if __name__ == "__main__":
    main()
