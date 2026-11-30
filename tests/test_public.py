"""Public smoke tests for bounce tracking mitigation."""

from __future__ import annotations

import pytest

from btk import advance, activate, assess, classify, parse_nav, site_of, summary

TRACKER = "https://tracker.example"
CHAIN = [
    "https://news.example|1000|gesture=1",
    "https://tracker.example|1010|gesture=0",
    "https://news.example|1020|gesture=0",
]


def _state():
    return {"activations": {}, "storage": [], "trackers": {}}


def test_navigation_entries_are_normalised() -> None:
    nav = parse_nav("HTTPS://Tracker.Example:443/pixel.gif?x=1|1000|gesture=1")
    assert nav == {
        "url": "https://tracker.example",
        "site": "https://tracker.example",
        "time": 1000,
        "gesture": True,
        "warnings": [],
    }
    other = parse_nav("https://tracker.example|1001|gesture=true")
    assert other["gesture"] is False
    assert other["warnings"] == ["gesture-invalid"]
    duplicate = parse_nav("https://tracker.example|1002|gesture=1|gesture=0|zz=1")
    assert duplicate["gesture"] is True
    assert duplicate["warnings"] == ["duplicate:gesture", "unknown:zz"]


def test_site_keys_ignore_ports() -> None:
    assert site_of("HTTPS://Tracker.Example:443/pixel") == "https://tracker.example"
    assert site_of("https://a.tracker.example:8443") == "https://tracker.example"
    assert site_of("https://tracker.example") == "https://tracker.example"
    with pytest.raises(ValueError):
        site_of("http://tracker.example")


def test_chain_classification_reports_a_return_visit() -> None:
    verdict = classify(CHAIN)
    assert verdict == {
        "bounce": True,
        "tracker": "https://tracker.example",
        "codes": ["cross-site-bounce", "no-interaction"],
    }
    short = classify(["https://news.example|1000", "https://tracker.example|1010"])
    assert short == {"bounce": False, "tracker": "", "codes": ["chain-too-short"]}
    same = classify(
        [
            "https://news.example|1000",
            "https://news.example|1010",
            "https://news.example|1020",
        ]
    )
    assert same == {"bounce": False, "tracker": "", "codes": ["no-bounce"]}
    gestured = classify(
        [
            "https://news.example|1000|gesture=1",
            "https://tracker.example|1010|gesture=1",
            "https://news.example|1020|gesture=0",
        ]
    )
    assert gestured["codes"] == ["cross-site-bounce"]


def test_assessment_applies_exemptions_before_recording() -> None:
    state = _state()
    tracked = assess(state, CHAIN, 1000)
    assert tracked["action"] == "tracked"
    assert tracked["codes"] == ["cross-site-bounce", "no-interaction", "tracked"]
    assert tracked["state"]["trackers"] == {TRACKER: 1}
    with_storage = {"activations": {}, "storage": [TRACKER], "trackers": {}}
    exempt = assess(with_storage, CHAIN, 1000)
    assert exempt == {
        "state": with_storage,
        "tracker": TRACKER,
        "action": "exempt",
        "codes": ["cross-site-bounce", "exempt-storage", "no-interaction"],
    }
    activated = activate(_state(), TRACKER, 1000)
    assert activated["codes"] == []
    assert activated["state"]["activations"] == {TRACKER: 4600}
    granted = assess(activated["state"], CHAIN, 1500)
    assert granted["action"] == "exempt"
    assert granted["codes"] == ["cross-site-bounce", "exempt-activation", "no-interaction"]
    assert granted["state"] == activated["state"]


def test_activations_expire_and_are_summarised() -> None:
    state = activate(_state(), TRACKER, 1000)["state"]
    assert advance(state, 4600)["dropped"] == ()
    moved = advance(state, 4601)
    assert moved["dropped"] == (TRACKER,)
    assert moved["state"]["activations"] == {}
    assert advance(moved["state"], 9000)["dropped"] == ()
    tracked = assess(_state(), CHAIN, 1000)
    again = assess(tracked["state"], CHAIN, 1100)
    assert again["state"]["trackers"] == {TRACKER: 2}
    assert summary(again["state"]) == {
        "trackers": 1,
        "counts": {TRACKER: 2},
        "activations": 0,
        "storage": [],
    }