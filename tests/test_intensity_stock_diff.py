"""Offline checks for the intensity fork.

Runs without Home Assistant: it loads color_and_brightness.py directly and
diffs it against the pristine upstream copy in this directory. Needs `astral`,
`attrs`, and homeassistant.util.color on the path.

The zone configs in zones.json are real ones, dumped from a live instance, so
the maths is exercised against configurations that actually occur -- including
one zone using sleep_rgb_or_color_temp="rgb_color" and several with
transition_until_sleep both on and off. Both values of intensity_floor are
covered, including the rule that transition_until_sleep forces the sleep floor.
"""

# Fork-only diff harness: a script against a vendored copy of upstream,
# not part of the component's lint surface.
# ruff: noqa: B905, C408, COM812, D403, E401, E402, I001, N806, PERF401, PIE808, PLR0912, PTH123, RUF007, SIM115, T201

import sys, datetime, zoneinfo, itertools

import pathlib
import importlib.util, astral


# Load the module directly: importing the package would drag in the HA helpers.
def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses looks the module up by name
    spec.loader.exec_module(mod)
    return mod


# resolve(): upstream's test runner reaches this directory through a symlink
# (core/tests/components/adaptive_lighting -> ../../../tests), and without
# resolving it the paths below land inside the core checkout instead.
_HERE = pathlib.Path(__file__).resolve().parent
_ROOT = _HERE.parent

_cab = _load(
    "cab", _ROOT / "custom_components/adaptive_lighting/color_and_brightness.py"
)
# The pristine upstream file to diff against, produced by:
#   git show v1.32.0:custom_components/adaptive_lighting/color_and_brightness.py \
#     > tests/stock_color_and_brightness.py
_stock = _load("stock_cab", _HERE / "stock_color_and_brightness.py")
SunLightSettings = _cab.SunLightSettings
StockSunLightSettings = _stock.SunLightSettings

TZ = zoneinfo.ZoneInfo("America/Halifax")
OBS = astral.Observer(44.6488, -63.5752, 0)

# The nine live zone configs, pulled straight off the running instance.
import json

ZONECFG = json.load(open(_HERE / "zones.json"))
ZONES = list(ZONECFG)


def _kw(z, mode=None, adapt_until_sleep=None):
    """Build the constructor kwargs for a zone, overriding mode/tus if asked."""
    c = ZONECFG[z]
    return dict(
        name=z,
        astral_observer=OBS,
        adapt_until_sleep=(
            c["transition_until_sleep"]
            if adapt_until_sleep is None
            else adapt_until_sleep
        ),
        max_brightness=c["max_brightness"],
        max_color_temp=c["max_color_temp"],
        min_brightness=c["min_brightness"],
        min_color_temp=c["min_color_temp"],
        sleep_brightness=c["sleep_brightness"],
        sleep_color_temp=c["sleep_color_temp"],
        sleep_rgb_color=tuple(c["sleep_rgb_color"]),
        sleep_rgb_or_color_temp=c["sleep_rgb_or_color_temp"],
        sunrise_time=None,
        min_sunrise_time=None,
        max_sunrise_time=None,
        sunset_time=None,
        min_sunset_time=None,
        max_sunset_time=None,
        brightness_mode_time_dark=datetime.timedelta(
            seconds=c["brightness_mode_time_dark"]
        ),
        brightness_mode_time_light=datetime.timedelta(
            seconds=c["brightness_mode_time_light"]
        ),
        brightness_mode=c["brightness_mode"] if mode is None else mode,
        timezone=TZ,
    )


def stock(z, mode=None, adapt_until_sleep=None):
    """The pristine v1.32.0 implementation, for regression comparison."""
    return StockSunLightSettings(**_kw(z, mode, adapt_until_sleep))


def make(
    z, mode=None, intensity=100.0, adapt_until_sleep=None, intensity_floor="sleep"
):
    return SunLightSettings(
        intensity=intensity,
        intensity_floor=intensity_floor,
        **_kw(z, mode, adapt_until_sleep),
    )


def run() -> list[str]:
    """Run every assertion and return the list of failures."""
    # Sample times across two seasons, in UTC.
    TIMES = []
    for day in (datetime.date(2026, 9, 7), datetime.date(2026, 1, 15)):
        for hour in range(0, 24):
            TIMES.append(
                datetime.datetime.combine(day, datetime.time(hour), tzinfo=datetime.UTC)
            )

    MODES = ("default", "linear", "tanh")
    fails = []

    def check(cond, msg):
        if not cond:
            fails.append(msg)

    def sleep_b(z):
        return ZONECFG[z]["sleep_brightness"]

    def sleep_k(z):
        return ZONECFG[z]["sleep_color_temp"]

    def min_b(z):
        return ZONECFG[z]["min_brightness"]

    def min_k(z):
        return ZONECFG[z]["min_color_temp"]

    # ------------------------------------- 1. at 100% the fork IS pristine v1.32.0
    for z, mode, dt, aus, sleeping in itertools.product(
        ZONES, MODES, TIMES, (True, False), (True, False)
    ):
        a = stock(z, mode, aus).brightness_and_color(dt, is_sleep=sleeping)
        b = make(z, mode, 100.0, aus).brightness_and_color(dt, is_sleep=sleeping)
        check(
            a == b,
            f"100% differs from stock: {z}/{mode}/tus={aus}/sleep={sleeping}/{dt}",
        )

    # ------------------------------------------------ 2. sleep mode ignores the dial
    for z, mode, dt, i in itertools.product(ZONES, MODES, TIMES, (0, 40, 100)):
        a = stock(z, mode).brightness_and_color(dt, is_sleep=True)
        b = make(z, mode, i).brightness_and_color(dt, is_sleep=True)
        check(a == b, f"sleep mode changed by intensity {i} ({z}/{mode}/{dt})")

    # ------------------------------------------------------- 3. 0% == the sleep values
    for z, mode, dt in itertools.product(ZONES, MODES, TIMES):
        s0 = make(z, mode, 0.0).brightness_and_color(dt, is_sleep=False)
        sl = stock(z, mode).brightness_and_color(dt, is_sleep=True)
        check(
            abs(s0["brightness_pct"] - sleep_b(z)) < 1e-9,
            f"0% brightness {s0['brightness_pct']} != {sleep_b(z)} ({z}/{mode})",
        )
        check(
            s0["color_temp_kelvin"] == 5 * round(sleep_k(z) / 5),
            f"0% kelvin {s0['color_temp_kelvin']} != {sleep_k(z)} ({z}/{mode})",
        )
        # ...and the colour actually sent matches sleep mode's colour too.
        if s0["force_rgb_color"]:
            check(
                s0["rgb_color"] == sl["rgb_color"],
                f"0% rgb {s0['rgb_color']} != sleep rgb {sl['rgb_color']} ({z}/{mode})",
            )

    # ------------------------------------------- 4. monotonic, and exactly linear at 50
    for z, mode, dt in itertools.product(ZONES, MODES, TIMES):
        vals = [
            make(z, mode, i).brightness_and_color(dt, is_sleep=False)
            for i in (0, 25, 50, 75, 100)
        ]
        bs = [v["brightness_pct"] for v in vals]
        ks = [v["color_temp_kelvin"] for v in vals]
        check(
            all(a <= b + 1e-9 for a, b in zip(bs, bs[1:])),
            f"brightness not monotonic {z}/{mode}/{dt}: {bs}",
        )
        check(
            all(a <= b + 3 for a, b in zip(ks, ks[1:])),
            f"kelvin not monotonic {z}/{mode}/{dt}: {ks}",
        )
        full, half = vals[-1], vals[2]
        want_b = sleep_b(z) + (full["brightness_pct"] - sleep_b(z)) * 0.5
        want_k = 5 * round(
            round(sleep_k(z) + (full["color_temp_kelvin"] - sleep_k(z)) * 0.5) / 5
        )
        check(
            abs(half["brightness_pct"] - want_b) < 1e-9,
            f"50% brightness {half['brightness_pct']} != {want_b} ({z}/{mode})",
        )
        check(
            half["color_temp_kelvin"] == want_k,
            f"50% kelvin {half['color_temp_kelvin']} != {want_k} ({z}/{mode})",
        )

    # ------------------------- 5. never brighter than stock, never below sleep, in range
    for z, mode, dt, i in itertools.product(
        ZONES, MODES, TIMES, (0, 10, 33, 60, 90, 100)
    ):
        full = stock(z, mode).brightness_and_color(dt, is_sleep=False)
        v = make(z, mode, i).brightness_and_color(dt, is_sleep=False)
        lo, hi = sorted((sleep_b(z), full["brightness_pct"]))
        check(
            lo - 1e-9 <= v["brightness_pct"] <= hi + 1e-9,
            f"brightness {v['brightness_pct']} outside [{lo},{hi}] ({z}/{mode}/{i}%)",
        )
        check(
            0 < v["brightness_pct"] <= 100, f"brightness out of range: {v} ({z}/{i}%)"
        )
        check(
            1000 <= v["color_temp_kelvin"] <= 10000,
            f"kelvin out of range: {v['color_temp_kelvin']} ({z}/{i}%)",
        )
        check(
            all(0 <= c <= 255 for c in v["rgb_color"]),
            f"rgb out of range: {v['rgb_color']} ({z}/{i}%)",
        )

    # ------------------ 6. intensity_floor="minimum" bottoms out at the adaptive
    #                       minimum instead of the sleep settings
    for z, mode, dt in itertools.product(ZONES, MODES, TIMES):
        kw = dict(mode=mode, adapt_until_sleep=False, intensity_floor="minimum")
        full = stock(z, mode, False).brightness_and_color(dt, is_sleep=False)
        v100 = make(z, intensity=100.0, **kw).brightness_and_color(dt, is_sleep=False)
        check(
            v100 == full, f"minimum floor at 100% differs from stock ({z}/{mode}/{dt})"
        )
        v0 = make(z, intensity=0.0, **kw).brightness_and_color(dt, is_sleep=False)
        check(
            abs(v0["brightness_pct"] - min_b(z)) < 1e-9,
            f"minimum floor 0% brightness {v0['brightness_pct']} != {min_b(z)} ({z}/{mode})",
        )
        check(
            v0["color_temp_kelvin"] == 5 * round(min_k(z) / 5),
            f"minimum floor 0% kelvin {v0['color_temp_kelvin']} != {min_k(z)} ({z}/{mode})",
        )
        vals = [
            make(z, intensity=i, **kw).brightness_and_color(dt, is_sleep=False)
            for i in (0, 25, 50, 75, 100)
        ]
        bs = [x["brightness_pct"] for x in vals]
        ks = [x["color_temp_kelvin"] for x in vals]
        check(
            all(a <= b + 1e-9 for a, b in zip(bs, bs[1:])),
            f"minimum floor brightness not monotonic {z}/{mode}/{dt}: {bs}",
        )
        check(
            all(a <= b + 3 for a, b in zip(ks, ks[1:])),
            f"minimum floor kelvin not monotonic {z}/{mode}/{dt}: {ks}",
        )
        check(
            all(b >= min_b(z) - 1e-9 for b in bs),
            f"minimum floor dipped below min_brightness {bs} ({z}/{mode}/{dt})",
        )
        check(
            all(k >= 5 * round(min_k(z) / 5) - 3 for k in ks),
            f"minimum floor dipped below min_color_temp {ks} ({z}/{mode}/{dt})",
        )

    # ------------- 7. transition_until_sleep forces the sleep floor, so the option
    #                  makes no difference at all while it is on
    for z, mode, dt, i in itertools.product(ZONES, MODES, TIMES, (0, 25, 60, 100)):
        a = make(z, mode, i, True, "sleep").brightness_and_color(dt, is_sleep=False)
        b = make(z, mode, i, True, "minimum").brightness_and_color(dt, is_sleep=False)
        check(a == b, f"tus=True did not force the sleep floor ({z}/{mode}/{i}%/{dt})")

    for z in ZONES:
        check(
            make(
                z, adapt_until_sleep=True, intensity_floor="minimum"
            ).intensity_floor_is_sleep,
            f"tus=True must override intensity_floor=minimum ({z})",
        )
        check(
            not make(
                z, adapt_until_sleep=False, intensity_floor="minimum"
            ).intensity_floor_is_sleep,
            f"tus=False must honour intensity_floor=minimum ({z})",
        )
        check(
            make(
                z, adapt_until_sleep=False, intensity_floor="sleep"
            ).intensity_floor_is_sleep,
            f"intensity_floor=sleep must be the sleep floor ({z})",
        )

    # ------------ 8. the RGB path in _apply_intensity walks towards sleep_rgb_color
    #                 unconditionally; that is only sound because force_rgb_color
    #                 implies transition_until_sleep, which forces the sleep floor.
    rgb_seen = 0
    for z, mode, dt, aus, floor in itertools.product(
        ZONES, MODES, TIMES, (True, False), ("sleep", "minimum")
    ):
        st = make(z, mode, 60.0, aus, floor)
        if st.brightness_and_color(dt, is_sleep=False)["force_rgb_color"]:
            rgb_seen += 1
            check(
                st.intensity_floor_is_sleep,
                f"force_rgb_color with a non-sleep floor ({z}/{mode}/{floor}/{dt})",
            )
    check(rgb_seen > 0, "the force_rgb_color path was never exercised")

    return fails


def test_intensity_fork() -> None:
    """pytest entry point."""
    failures = run()
    assert not failures, "\n".join(failures)


def table(when, label, floor="sleep"):
    print(f"\n{label}  [intensity_floor={floor}]")
    print(f'{"zone":25s}{"100% (stock)":>18s}{"60%":>18s}{"30%":>18s}{"0%":>18s}')
    for z in ZONES:
        row = f"{z:25s}"
        for i in (100, 60, 30, 0):
            v = make(z, None, i, intensity_floor=floor).brightness_and_color(
                when, is_sleep=False
            )
            row += f'{v["brightness_pct"]:8.1f}% {v["color_temp_kelvin"]:6d}K'
        print(row)


if __name__ == "__main__":
    failures = run()
    print(f"{len(failures)} failures")
    for f in failures[:12]:
        print("  FAIL", f)
    table(
        datetime.datetime(2026, 9, 8, 0, 30, tzinfo=datetime.UTC),
        "21:30 local (evening)",
    )
    table(
        datetime.datetime(2026, 9, 8, 6, 0, tzinfo=datetime.UTC),
        "03:00 local (deep night)",
    )
    table(
        datetime.datetime(2026, 9, 7, 16, 0, tzinfo=datetime.UTC),
        "13:00 local (midday)",
    )
    table(
        datetime.datetime(2026, 9, 8, 0, 30, tzinfo=datetime.UTC),
        "21:30 local (evening)",
        floor="minimum",
    )
