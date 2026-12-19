"""Set V070_KIT_WHEEL to compare with a separately installed release."""

from datetime import datetime, timedelta
import importlib.util
import os
from pathlib import Path
import random
import re
import subprocess
import sys
from unittest.mock import patch

import pytest
from parapro_aeo import bot_logs


@pytest.fixture(scope="module")
def reference(tmp_path_factory):
    wheel = os.getenv("V070_KIT_WHEEL")
    if wheel:
        root = tmp_path_factory.mktemp("baseline")
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                sys.executable,
                "--no-index",
                "--no-deps",
                "--target",
                root,
                Path(wheel),
            ],
            check=True,
        )
        spec = importlib.util.spec_from_file_location(
            "release_kit", root / "parapro_aeo/__init__.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        from release_kit import bot_logs as release

        yield release
    else:
        # CI without a wheel still exercises the legacy strptime fallback.
        class Legacy:
            @staticmethod
            def _parse_timestamp_ms(value):
                with patch.object(bot_logs, "_CLF_TIMESTAMP", re.compile("(?!)")):
                    return bot_logs._parse_timestamp_ms(value)

            _bundle_fanout_sessions = staticmethod(bot_logs._bundle_fanout_sessions)

        yield Legacy


def test_timestamp_corpus(reference):
    cases = [
        None,
        True,
        False,
        "",
        "   ",
        0,
        0.0,
        1780000000,
        1780000000.25,
        1780000000123,
        1780000000123000000,
        "0",
        "1780000000",
        "1780000000.5",
        "1780000000123",
        "1780000000123000000",
        -5,
        -0.001,
        "-1780000000",
        float("nan"),
        float("inf"),
        float("-inf"),
        10**400,
        "9" * 400,
    ]
    cases += [
        "2026-12-16" + suffix
        for suffix in (
            "T10:15:30.250Z",
            "T10:15:30.250z",
            "T10:15:30+02:00",
            "T10:15:30-05:30",
            "T10:15:30",
            "",
        )
    ]
    cases += ["18/Dec/2026:12:05:36 +0000"]
    cases += [
        "10/Oct/2026:13:55:36" + suffix
        for suffix in (
            " +00:00",
            ".250 +00:00",
            ".250 +0000",
            ".5 -0500",
            ".5 -05:00",
            " +0530",
            " +05:30",
            " -23:59",
            " +23:59",
            "",
            ".250",
            ".0",
            ".123456",
            " Z",
            " z",
            " +00:00:30",
            " +24:00",
            " +00:60",
            "\t+0000",
            "   +00:00",
            ".1234567 +0000",
            " +0000 trailing",
        )
    ]
    cases += [
        "1/Oct/2026:3:4:5 +0000",
        "29/Feb/2024:23:59:59.999999 +0000",
        "29/Feb/2026:23:59:59 +0000",
        "31/Feb/2026:12:00:00 +0000",
        "00/Oct/2026:12:00:00 +0000",
        "10/Oct/2026:24:00:00 +0000",
        "10/Oct/2026:12:60:00 +0000",
        "10/Oct/2026:12:00:60 +0000",
        "01/Jan/1970:00:00:00 +0000",
        "01/Jan/1969:00:00:00 +0000",
        "10/Xyz/2026:12:00:00 +0000",
        "10/OCT/2026:12:00:00 +0000",
        "10/oct/2026:12:00:00 +00:00",
        "not-a-timestamp",
    ]
    assert len(cases) == 67
    for value in cases:
        assert bot_logs._parse_timestamp_ms(value) == reference._parse_timestamp_ms(
            value
        ), value


def _compare_sessions(reference, values, window):
    actual = [bot_logs._parse_timestamp_ms(s) for s in values]
    expected = [reference._parse_timestamp_ms(s) for s in values]
    assert actual == expected, values

    def bundle(module, times):
        hits = [
            (stamp, f"/{i % 7}") for i, stamp in enumerate(times) if stamp is not None
        ]
        return module._bundle_fanout_sessions(
            {("ChatGPT-User", "192.0.2.1"): hits}, bundle_sessions_ms=window
        )

    report = bundle(bot_logs, actual)
    assert report == bundle(reference, expected)
    return report


def test_boundary_sweep(reference):
    regression = [
        "01/Jan/1970:00:00:00.503691 +0000",
        "01/Jan/1970:00:00:01.003691 +0000",
    ]
    assert _compare_sessions(reference, regression, 500)["session_count"] == 2
    for year in (1969, 1970, 2000, 2026, 2100):
        for micros in (0, 1, 3691, 499999, 500000, 503691, 999999):
            start = datetime(year, 1, 1, microsecond=micros)
            for window in (0, 1, 100, 500, 1000, 60000):
                for offset in (-1, 0, 1):
                    end = start + timedelta(milliseconds=window, microseconds=offset)
                    pair = [
                        s.strftime("%d/%b/%Y:%H:%M:%S.%f +0000") for s in (start, end)
                    ]
                    _compare_sessions(reference, pair, window)


def test_fuzz_120000(reference):
    rng = random.Random(20260601)
    for _ in range(1200):
        stamp = datetime(
            rng.choice([1968, 1970, 1980, 2000, 2026, 2099, 9998]), 1, 1
        ) + timedelta(days=rng.randrange(365))
        window = rng.choice((1, 100, 500, 1000, 60000))
        zone = rng.choice(
            (" +0000", " +04:30", " -0500", " Z", " +00:00:30", " -23:59")
        )
        values = []
        for i in range(100):
            stamp += timedelta(
                milliseconds=window,
                microseconds=rng.choice([-1, 0, 1, rng.randrange(1000000)]),
            )
            raw = stamp.strftime("%d/%b/%Y:%H:%M:%S.%f")[: rng.randrange(22, 28)]
            values.append(raw + zone)
        _compare_sessions(reference, values, window)
