"""Derived timing controls: synthetic values, not measurements from a new provider."""
import json
from datetime import UTC, datetime, timedelta

import pytest

from gridhour import cli, compose, grid, keys, plan
from gridhour.state import State

START = datetime(2026, 10, 4, tzinfo=UTC)


@pytest.fixture
def quarters():
    prices = {START + timedelta(minutes=15 * i): float(i) for i in range(192)}
    return grid.Forecast(slots=grid.build_slots(START, {}, prices, slot_minutes=15), slot_minutes=15)


def test_quarter_containment_and_window_end(quarters):
    assert len(quarters.slots) == 192
    assert quarters.slots[-1].end == START + timedelta(hours=48)
    assert quarters.at(START + timedelta(minutes=14)) is quarters.slots[0]
    assert quarters.at(START + timedelta(minutes=15)) is quarters.slots[1]
    assert quarters.at(START + timedelta(hours=48)) is None
    now = START + timedelta(minutes=16)
    job = plan.Job("synthetic", 30)
    win = plan.best_window(quarters.slots, plan.scores(quarters.slots, "cheap"), job, now)
    assert win.indices == (1, 2)
    assert (win.start, win.end) == (START + timedelta(minutes=15), START + timedelta(minutes=45))
    assert plan.window_now(quarters.slots, job, now) == (None, 1.5)
    assert plan.best_window(quarters.slots, plan.scores(quarters.slots, "cheap"),
                            plan.Job("deadline", 30, "00:45"), now).indices == (1, 2)


def test_quarter_split_and_axis(quarters):
    scores = [1.0] * 192
    scores[1] = scores[3] = 0.0
    win = plan.best_window(quarters.slots, scores, plan.Job("split", 30, split=True), START)
    assert win.indices == (1, 3) and win.end == START + timedelta(hours=1)
    axis = compose.Axis(0, 192, START, slot_minutes=15)
    assert [axis.slot(i) for i in range(192)] == list(range(192))
    assert axis.col(START + timedelta(minutes=15)) == 1
    assert axis.span(1, 2) == [1, 2]
    assert axis.time(0) == START + timedelta(minutes=7, seconds=30)
    assert axis.col(START + timedelta(hours=48)) is None
    narrow = compose.Axis(0, 10, START, slot_minutes=15)
    assert narrow.span(1, 1) == [0]


def test_quarter_controls_and_render(quarters):
    st = State()
    st.persist = False
    st.fc = quarters
    st.jobs = [plan.Job("synthetic", 30)]
    keys.handle_key(st, keys.RIGHT, START + timedelta(minutes=16))
    assert st.frozen == START + timedelta(minutes=30)
    keys.handle_key(st, "+", START)
    assert st.job.minutes == 45
    # Geometry smoke check with synthetic carbon so existing UK no-carbon fallback is not exercised.
    for slot in quarters.slots:
        slot.carbon = 100
    assert len(compose.compose(120, 40, st, START, START).text()) == 40


def test_cadence_cache_isolation(monkeypatch):
    monkeypatch.setattr(grid.time, "time", lambda: 10000)
    calls = []

    def fetch(url):
        calls.append(url)
        return {"value": url}

    def parse(doc):
        return doc["value"]

    assert grid.cached_json("prices-test", "uk", parse, fetch=fetch)[1] == "uk"
    assert grid.cached_json("prices-test", "quarter", parse, fetch=fetch, slot_minutes=15)[1] == "quarter"
    assert grid.cached_json("prices-test", "ignored", parse, fetch=fetch)[1] == "uk"
    assert grid.cached_json("prices-test", "ignored", parse, fetch=fetch, slot_minutes=15)[1] == "quarter"
    assert calls == ["uk", "quarter"]
    assert grid._read_cache("prices-test")[1] == {"value": "uk"}
    assert grid._read_cache("prices-test-m15")[1] == {"value": "quarter"}
    # Resolution does not silently change the existing independent 1800-second cache policy.
    monkeypatch.setattr(grid.time, "time", lambda: 11799)
    grid.cached_json("prices-test", "ignored", parse, fetch=fetch, slot_minutes=15)
    assert len(calls) == 2
    monkeypatch.setattr(grid.time, "time", lambda: 11800)
    grid.cached_json("prices-test", "fresh", parse, fetch=fetch, slot_minutes=15)
    assert calls[-1] == "fresh"


@pytest.mark.parametrize("minutes", [0, -15, 7, 90, True, 15.0])
def test_invalid_cadence(minutes):
    with pytest.raises(ValueError):
        grid.Forecast(slot_minutes=minutes)


def test_mixed_cadence_rejected(quarters):
    with pytest.raises(ValueError, match="share"):
        grid.Forecast(slots=quarters.slots)


def test_synthetic_quarter_cli_json(quarters, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load", lambda *args, **kwargs: quarters)
    cli.main(["--json", "--mode", "cheap", "--at", "2026-10-04T00:16Z", "--best", "30m"])
    doc = json.loads(capsys.readouterr().out)
    assert len(doc["slots"]) == 192
    assert doc["slots"][0]["to"] == "2026-10-04T00:15Z"
    assert doc["best"]["from"] == "2026-10-04T00:15Z"
    assert doc["best"]["to"] == "2026-10-04T00:45Z"
