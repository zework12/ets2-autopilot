"""Руль вместе с педалями: так ломалось в F8 (игра забирала за кадр одно событие).
Тягач на ручнике. Педали дёргаются каждый кадр, руль ведётся в +0.3, −0.3, 0.

    python -m tools.check_combo
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autopilot.bridge import Bridge  # noqa: E402
from autopilot.config import Config  # noqa: E402
from autopilot.control import Controller, Settings  # noqa: E402


def main():
    cfg = Config.load()
    b = Bridge()
    ctl = Controller(Settings(steer_mode="rate", steer_rate=cfg.steer_rate))
    ok = True
    t0 = time.time()
    try:
        for target in (0.3, -0.3, 0.0):
            ctl.reset(b.read())
            end = time.time() + 3.0
            thr_seen = 0.0
            while time.time() < end:
                ts = b.read()
                if ts.speed > 0.5:
                    print("тягач поехал — стоп")
                    return
                u = ctl._steer_command(target, ts, 0.02)
                ph = (time.time() - t0) * 7.0
                thr = 0.1 + 0.08 * math.sin(ph)
                brk = 0.2 + 0.15 * math.cos(ph * 1.3)
                b.send(enabled=True, steering=u, throttle=thr, brake=brk)
                thr_seen = max(thr_seen, ts.throttle_in)
                time.sleep(0.02)
            ts = b.read()
            good = abs(ts.steer_eff - target) < 0.08
            ok = ok and good and thr_seen > 0.05
            print(f"руль в {target:+.1f} при дёргающихся педалях: {ts.steer_eff:+.2f}, газ виден до {thr_seen:.2f}, "
                  f"тормоз {ts.brake_in:.2f} — {'ок' if good else 'НЕТ'}")
    finally:
        b.release()
        b.close()
    print("ИТОГ:", "всё доходит" if ok else "есть потери")


if __name__ == "__main__":
    main()
