"""Bounce tracking mitigation: redirect chains, exemptions and tracking state.

One assessment walks four ordered stages: each navigation in the chain is
parsed, the chain is classified for an immediate cross-site return, the
tracker is checked against the storage-access and user-activation exemptions,
and only then is a tracking hit recorded.  Refusals and exemptions never
mutate the state.
"""

from __future__ import annotations

ACTIVATION_TTL = 3600
MIN_CHAIN = 3
NAV_PARAMS = ("gesture",)


def _valid_host(host):
    if not host or len(host) > 253:
        return False
    for label in host.split("."):
        if not label or len(label) > 63:
            return False
        if any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789-" for ch in label):
            return False
        if label.startswith("-") or label.endswith("-"):
            return False
    return True


def _split_origin(value):
    if not isinstance(value, str):
        raise ValueError("invalid url")
    scheme, sep, rest = value.strip().partition("://")
    if not sep or scheme.lower() != "https" or not rest:
        raise ValueError("invalid url")
    # Query and fragment are dropped before anything is keyed.
    rest = rest.split("#", 1)[0].split("?", 1)[0]
    if not rest:
        raise ValueError("invalid url")
    authority = rest.split("/", 1)[0]
    if "@" in authority:
        raise ValueError("invalid url")
    host, colon, port = authority.partition(":")
    host = host.strip(".").lower()
    if not _valid_host(host):
        raise ValueError("invalid url")
    if not colon:
        return host, None
    if not (port.isascii() and port.isdigit()):
        raise ValueError("invalid url")
    number = int(port)
    if not 0 < number < 65536:
        raise ValueError("invalid url")
    return host, number


def _norm_origin(value):
    host, port = _split_origin(value)
    if port is None or port == 443:
        return "https://" + host
    return "https://" + host + ":" + str(port)


def site_of(origin):
    """Reduce one origin to its site key, ignoring the port."""
    host, _port = _split_origin(origin)
    labels = host.split(".")
    site = ".".join(labels[-2:]) if len(labels) > 2 else host
    return "https://" + site


def parse_nav(raw):
    """Parse ``<url>|<seconds>|gesture=<0|1>`` into one chain entry."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("invalid navigation")
    parts = raw.split("|")
    if len(parts) < 2:
        raise ValueError("invalid navigation")
    url = _norm_origin(parts[0].strip())
    stamp = parts[1].strip()
    if not (stamp.isascii() and stamp.isdigit()):
        raise ValueError("invalid navigation")
    warnings = []
    first_value = {}
    counts = {}
    for part in parts[2:]:
        part = part.strip()
        if not part:
            continue
        field, sep, value = part.partition("=")
        field = field.strip().lower()
        if not sep or not field:
            raise ValueError("invalid navigation")
        if field not in NAV_PARAMS:
            warnings.append("unknown:" + field)
            continue
        counts[field] = counts.get(field, 0) + 1
        if field not in first_value:
            first_value[field] = value.strip()
    for field, count in counts.items():
        if count > 1:
            warnings.append("duplicate:" + field)
    gesture = False
    if "gesture" in first_value:
        text = first_value["gesture"]
        if text == "1":
            gesture = True
        elif text == "0":
            gesture = False
        else:
            warnings.append("gesture-invalid")
    return {
        "url": url,
        "site": site_of(url),
        "time": int(stamp),
        "gesture": gesture,
        "warnings": sorted(set(warnings)),
    }


def _is_stale(deadline, now):
    return now > deadline


def _check_state(state):
    if not isinstance(state, dict):
        raise ValueError("invalid state")
    for field in ("activations", "trackers"):
        if not isinstance(state.get(field), dict):
            raise ValueError("invalid state")
    if not isinstance(state.get("storage"), (list, tuple)):
        raise ValueError("invalid state")
    for value in state["activations"].values():
        if not isinstance(value, int):
            raise ValueError("invalid state")


def _copy(state):
    return {
        "activations": dict(state["activations"]),
        "storage": list(state["storage"]),
        "trackers": dict(state["trackers"]),
    }


def classify(chain):
    """Classify one redirect chain for an immediate cross-site return."""
    if not isinstance(chain, (list, tuple)):
        raise ValueError("invalid chain")
    navs = [parse_nav(item) if isinstance(item, str) else dict(item) for item in chain]
    if len(navs) < MIN_CHAIN:
        return {"bounce": False, "tracker": "", "codes": ["chain-too-short"]}
    for index in range(1, len(navs) - 1):
        before = navs[index - 1]["site"]
        middle = navs[index]["site"]
        after = navs[index + 1]["site"]
        if middle != before and after == before:
            codes = ["cross-site-bounce"]
            if not navs[index]["gesture"]:
                codes.append("no-interaction")
            return {"bounce": True, "tracker": middle, "codes": sorted(codes)}
    return {"bounce": False, "tracker": "", "codes": ["no-bounce"]}


def activate(state, site, now):
    """Record a user activation for one site until the TTL runs out."""
    _check_state(state)
    if not isinstance(now, int) or isinstance(now, bool):
        raise ValueError("invalid time")
    key = site_of(site)
    new = _copy(state)
    new["activations"][key] = now + ACTIVATION_TTL
    return {"state": new, "codes": [], "site": key}


def assess(state, chain, now):
    """Decide whether the chain's tracker is recorded as a bounce tracker."""
    _check_state(state)
    if not isinstance(now, int) or isinstance(now, bool):
        raise ValueError("invalid time")
    verdict = classify(chain)
    if not verdict["bounce"]:
        return {
            "state": _copy(state),
            "tracker": "",
            "action": "none",
            "codes": list(verdict["codes"]),
        }
    tracker = verdict["tracker"]
    # Exemptions are checked in order and, like a non-bounce, leave no trace.
    if tracker in state["storage"]:
        return {
            "state": _copy(state),
            "tracker": tracker,
            "action": "exempt",
            "codes": sorted(verdict["codes"] + ["exempt-storage"]),
        }
    deadline = state["activations"].get(tracker)
    if deadline is not None and not _is_stale(deadline, now):
        return {
            "state": _copy(state),
            "tracker": tracker,
            "action": "exempt",
            "codes": sorted(verdict["codes"] + ["exempt-activation"]),
        }
    new = _copy(state)
    new["trackers"][tracker] = new["trackers"].get(tracker, 0) + 1
    return {
        "state": new,
        "tracker": tracker,
        "action": "tracked",
        "codes": sorted(verdict["codes"] + ["tracked"]),
    }


def advance(state, now):
    """Drop stale activations; repeats change nothing."""
    _check_state(state)
    if not isinstance(now, int) or isinstance(now, bool):
        raise ValueError("invalid time")
    new = _copy(state)
    dropped = []
    for site in sorted(new["activations"]):
        if _is_stale(new["activations"][site], now):
            del new["activations"][site]
            dropped.append(site)
    return {"state": new, "dropped": tuple(dropped)}


def summary(state):
    """Count trackers and list live activations and storage exemptions."""
    _check_state(state)
    counts = {site: state["trackers"][site] for site in sorted(state["trackers"])}
    return {
        "trackers": len(counts),
        "counts": counts,
        "activations": len(state["activations"]),
        "storage": [site for site in sorted(state["storage"])],
    }