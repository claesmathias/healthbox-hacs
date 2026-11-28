"""Repair issues raised for problems that need the user's attention."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.healthbox.const import DOMAIN

from .conftest import HOST, FakeHealthbox, setup_entry

ENTRY_ID = "01TESTENTRY"
# The recorded device clock: 09/07/2026 02:48:30 in Europe/Brussels (UTC+2).
DEVICE_NOW = "2026-07-09 00:48:30+00:00"


def _issue(hass: HomeAssistant, name: str) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{name}_{ENTRY_ID}")


async def _poll_after(
    hass: HomeAssistant, entry: MockConfigEntry, freezer: FrozenDateTimeFactory, minutes: float
) -> None:
    freezer.tick(timedelta(minutes=minutes))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


@pytest.fixture(autouse=True)
def _device_clock_matches(freezer: FrozenDateTimeFactory) -> None:
    """Start every test at the recorded device time, so its clock is right."""
    freezer.move_to(DEVICE_NOW)


async def test_unreachable_raises_after_grace_and_clears(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A short outage raises nothing; a long one raises a repair that clears on return."""
    await setup_entry(hass, config_entry)
    device.offline = True
    await _poll_after(hass, config_entry, freezer, 1)
    assert _issue(hass, "unreachable") is None

    await _poll_after(hass, config_entry, freezer, 10)
    issue = _issue(hass, "unreachable")
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.ERROR
    assert issue.translation_placeholders["host"] == HOST

    device.offline = False
    await _poll_after(hass, config_entry, freezer, 1)
    assert _issue(hass, "unreachable") is None


async def test_brief_outages_do_not_accumulate(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A successful poll in between restarts the grace period."""
    await setup_entry(hass, config_entry)
    device.offline = True
    await _poll_after(hass, config_entry, freezer, 1)
    device.offline = False
    await _poll_after(hass, config_entry, freezer, 8)
    device.offline = True
    await _poll_after(hass, config_entry, freezer, 8)
    assert _issue(hass, "unreachable") is None


async def test_unreachable_during_setup_retries(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """The outage is timed across setup retries, not restarted by each one."""
    device.offline = True
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert _issue(hass, "unreachable") is None

    freezer.tick(timedelta(minutes=11))
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert _issue(hass, "unreachable") is not None

    device.offline = False
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert _issue(hass, "unreachable") is None


async def test_unexpected_response_raises_after_grace(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Answers the integration cannot read raise a repair, cleared once readable."""
    await setup_entry(hass, config_entry)
    device.fail["/v2/api/data/current"] = 500
    await _poll_after(hass, config_entry, freezer, 1)
    await _poll_after(hass, config_entry, freezer, 10)
    issue = _issue(hass, "unexpected_response")
    assert issue is not None
    assert issue.translation_placeholders["error"]

    del device.fail["/v2/api/data/current"]
    await _poll_after(hass, config_entry, freezer, 1)
    assert _issue(hass, "unexpected_response") is None


async def test_revoked_key_noticed_while_data_still_answers(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """The key is rechecked periodically and a revoked one raises the reauth repair."""
    await setup_entry(hass, config_entry)
    device.key_state = "empty"  # v2 data keeps answering
    await _poll_after(hass, config_entry, freezer, 6)

    assert not config_entry.runtime_data.advanced
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]
    # Home Assistant raises its own "Reauthentication required" repair.
    assert ir.async_get(hass).async_get_issue(
        "homeassistant", f"config_entry_reauth_{DOMAIN}_{ENTRY_ID}"
    )


async def test_no_internet_raises_after_grace_and_clears(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A Wi-Fi unit offline from the internet for 30 minutes raises a warning."""
    device.wifi["internet_connection"] = False
    await setup_entry(hass, config_entry)
    await _poll_after(hass, config_entry, freezer, 20)
    assert _issue(hass, "no_internet") is None

    await _poll_after(hass, config_entry, freezer, 11)
    issue = _issue(hass, "no_internet")
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.WARNING

    device.wifi["internet_connection"] = True
    await _poll_after(hass, config_entry, freezer, 6)  # past the Wi-Fi status cache
    assert _issue(hass, "no_internet") is None


async def test_wrong_clock_raises_after_grace_and_clears(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A device clock far off raises a warning with the offset in minutes."""
    device.global_info["datetime"]["time"] = "04:00:00"  # about 71 minutes ahead
    await setup_entry(hass, config_entry)
    assert _issue(hass, "clock_wrong") is None

    await _poll_after(hass, config_entry, freezer, 31)
    issue = _issue(hass, "clock_wrong")
    assert issue is not None
    assert int(issue.translation_placeholders["minutes"]) in (40, 41)

    device.global_info["datetime"]["time"] = "03:20:00"  # right again after 31 min
    await _poll_after(hass, config_entry, freezer, 1)
    assert _issue(hass, "clock_wrong") is None


async def test_right_clock_raises_nothing(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """A clock a few minutes off is fine."""
    device.global_info["datetime"]["time"] = "02:55:00"
    await setup_entry(hass, config_entry)
    await _poll_after(hass, config_entry, freezer, 31)
    assert _issue(hass, "clock_wrong") is None


async def test_removing_the_entry_clears_repairs(
    hass: HomeAssistant, device: FakeHealthbox, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """Deleting the integration leaves no repairs behind."""
    await setup_entry(hass, config_entry)
    device.offline = True
    await _poll_after(hass, config_entry, freezer, 1)
    await _poll_after(hass, config_entry, freezer, 10)
    assert _issue(hass, "unreachable") is not None

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert _issue(hass, "unreachable") is None
