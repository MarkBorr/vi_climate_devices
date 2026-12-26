"""Exercise room discovery, diagnostics and the Home Assistant write path."""

from dataclasses import replace
from typing import cast
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry
from vi_api_client import FixtureViClient, GatewayDeviceRefreshResult

from custom_components.vi_climate_devices.const import DOMAIN
from custom_components.vi_climate_devices.diagnostics import (
    async_get_config_entry_diagnostics,
)


@pytest.mark.parametrize("access", ["read", "write", "missing_limits"])
async def test_room_program_control(
    hass: HomeAssistant, mock_client: FixtureViClient, access: str
) -> None:
    # Arrange: Reuse a parsed temperature command for the writable room snapshot.
    source = (await mock_client.get_full_installation_status("99999"))[0]
    level = source.get_feature(
        "heating.circuits.0.operating.programs.normalHeating.temperature"
    )
    measured = source.get_feature("heating.sensors.temperature.outside")
    assert level
    assert measured
    assert level.constraints
    current = replace(measured, name="rooms.2.sensors.temperature", value=19.5)
    target = replace(
        level if access != "read" else measured,
        name="rooms.2.temperature.levels.normal.heating.temperature",
        value=20,
    )
    if access == "missing_limits":
        target = replace(target, constraints=replace(level.constraints, max=None))
    room = replace(
        source,
        id="RoomControl-1",
        model_id="Smart_RoomControl",
        features=[current, target],
    )
    entry = MockConfigEntry(domain=DOMAIN, data={"token": {}})
    entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.vi_climate_devices.ViessmannClient",
            return_value=mock_client,
        ),
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.async_get_config_entry_implementation",
            return_value=MagicMock(),
        ),
        patch(
            "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
            return_value=None,
        ),
        patch("custom_components.vi_climate_devices.HAAuth"),
        patch.object(
            mock_client, "get_devices", return_value=[replace(room, features=[])]
        ),
        patch.object(
            mock_client,
            "refresh_gateway_devices",
            return_value=GatewayDeviceRefreshResult([room], {}),
        ),
        patch.object(
            mock_client,
            "set_feature",
            return_value=replace(room, features=[current, replace(target, value=21)]),
        ) as write,
    ):
        # Act: Load real platforms and inspect the cached diagnostics.
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)
        entities = {
            item.unique_id: item.entity_id
            for item in er.async_entries_for_config_entry(
                er.async_get(hass), entry.entry_id
            )
        }
        prefix = f"{room.gateway_serial}-{room.id}-"
        control = entities[prefix + target.name]

        # Assert: Reading the room and diagnostics never writes to the cloud.
        write.assert_not_awaited()
        assert entities[prefix + current.name].startswith("sensor.")
        features = cast(list[dict[str, object]], diagnostics["devices"][0]["features"])
        diagnostic = next(item for item in features if item["name"] == target.name)
        assert diagnostic["has_control"] is (access == "write")
        assert diagnostic["is_settable"] is (access != "read")
        assert room.gateway_serial not in str(diagnostics)
        if access == "write":
            assert control.startswith("number.")
            # Act: Set only the selected room level.
            await hass.services.async_call(
                "number",
                "set_value",
                {"entity_id": control, "value": 21},
                blocking=True,
            )
            write.assert_awaited_once_with(room, target, 21)
            state = hass.states.get(control)
            assert state
            assert float(state.state) == 21
        else:
            assert control.startswith("sensor.")
            assert not any(key.startswith("number.") for key in entities.values())
        assert await hass.config_entries.async_unload(entry.entry_id)
