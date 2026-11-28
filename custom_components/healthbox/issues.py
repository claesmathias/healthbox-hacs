"""Repair issues for problems that need the user's attention.

Each problem must last for a grace period before it is raised, so a router
reboot or a brief network hiccup does not create a repair. Each issue removes
itself once the problem is gone.

The start of a problem is kept in hass.data rather than on the coordinator, so
it survives the setup retries Home Assistant makes while the device is down.

A refused API key is not handled here: `async_start_reauth` already raises
Home Assistant's own "Reauthentication required" repair.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .const import DOMAIN


class Problem(StrEnum):
    """A problem that can become a repair issue. The value is its translation key."""

    UNREACHABLE = "unreachable"
    UNEXPECTED_RESPONSE = "unexpected_response"
    NO_INTERNET = "no_internet"
    CLOCK_WRONG = "clock_wrong"


_GRACE: dict[Problem, timedelta] = {
    Problem.UNREACHABLE: timedelta(minutes=10),
    Problem.UNEXPECTED_RESPONSE: timedelta(minutes=10),
    Problem.NO_INTERNET: timedelta(minutes=30),
    Problem.CLOCK_WRONG: timedelta(minutes=30),
}

_SEVERITY: dict[Problem, ir.IssueSeverity] = {
    Problem.UNREACHABLE: ir.IssueSeverity.ERROR,
    Problem.UNEXPECTED_RESPONSE: ir.IssueSeverity.ERROR,
    Problem.NO_INTERNET: ir.IssueSeverity.WARNING,
    Problem.CLOCK_WRONG: ir.IssueSeverity.WARNING,
}


def issue_id(problem: Problem, entry_id: str) -> str:
    """Return the repair issue id for a problem on one entry."""
    return f"{problem}_{entry_id}"


def _started(hass: HomeAssistant) -> dict[tuple[Problem, str], datetime]:
    return hass.data.setdefault(DOMAIN, {}).setdefault("problem_since", {})


@callback
def async_report_problem(
    hass: HomeAssistant,
    entry: ConfigEntry,
    problem: Problem,
    placeholders: dict[str, str] | None = None,
) -> None:
    """Note that a problem is present, and raise its repair once it has lasted."""
    now = dt_util.utcnow()
    since = _started(hass).setdefault((problem, entry.entry_id), now)
    if now - since < _GRACE[problem]:
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id(problem, entry.entry_id),
        is_fixable=False,
        severity=_SEVERITY[problem],
        translation_key=problem.value,
        translation_placeholders={"title": entry.title, **(placeholders or {})},
    )


@callback
def async_resolve_problem(hass: HomeAssistant, entry: ConfigEntry, problem: Problem) -> None:
    """Note that a problem is gone, and drop its repair."""
    _started(hass).pop((problem, entry.entry_id), None)
    ir.async_delete_issue(hass, DOMAIN, issue_id(problem, entry.entry_id))


@callback
def async_delete_issues(hass: HomeAssistant, entry_id: str, *, forget: bool) -> None:
    """Drop every problem repair for an entry.

    On unload the start times are kept (`forget=False`): a reload or setup
    retry should not restart the grace period. On removal they are dropped.
    """
    for problem in Problem:
        ir.async_delete_issue(hass, DOMAIN, issue_id(problem, entry_id))
        if forget:
            _started(hass).pop((problem, entry_id), None)
