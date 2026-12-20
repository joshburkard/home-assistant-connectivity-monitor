"""Tests for the Connectivity Monitor sensor platform."""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.connectivity_monitor.const import (
    AD_DC_PORTS,
    CONF_ALERT_ACTION,
    CONF_ALERT_ACTION_DELAY,
    CONF_ALERT_DELAY,
    CONF_ALERT_GROUP,
    CONF_BLUETOOTH_ADDRESS,
    CONF_DNS_SERVER,
    CONF_ESPHOME_DEVICE_ID,
    CONF_EXPECTED_TEXT,
    CONF_HOST,
    CONF_INACTIVE_TIMEOUT,
    CONF_INTERVAL,
    CONF_MATTER_NODE_ID,
    CONF_PORT,
    CONF_PROTOCOL,
    CONF_TARGETS,
    CONF_ZHA_IEEE,
    CONF_URL,
    PROTOCOL_WEBPAGE,
    SUMMARY_UNIQUE_ID,
    DEFAULT_DNS_SERVER,
    DEFAULT_INACTIVE_TIMEOUT,
    DOMAIN,
    PROTOCOL_BLUETOOTH,
    PROTOCOL_ESPHOME,
    PROTOCOL_ICMP,
    PROTOCOL_MATTER,
    PROTOCOL_TCP,
    PROTOCOL_UDP,
    PROTOCOL_ZHA,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from custom_components.connectivity_monitor.sensor import (
    AlertHandler,
    ConnectivityCountSensor,
    ConnectivitySensor,
    OverviewSensor,
    _problem_states_for_target,
    _summary_sensor_configs,
)

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)


def _alerting_network_config_entry(
    *,
    alert_delay: int = 2,
    action_delay: int = 3,
) -> MockConfigEntry:
    """Return a network config entry with alert settings enabled."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Network Monitor",
        unique_id="connectivity_monitor_network",
        version=2,
        data={
            CONF_TARGETS: [
                {
                    CONF_HOST: "192.168.1.1",
                    CONF_PROTOCOL: "ICMP",
                    "device_name": "Router",
                    CONF_ALERT_GROUP: "family",
                    CONF_ALERT_DELAY: alert_delay,
                    CONF_ALERT_ACTION: "automation.router_recovery",
                    CONF_ALERT_ACTION_DELAY: action_delay,
                }
            ],
            CONF_INTERVAL: 30,
            CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )


@pytest.mark.parametrize(
    ("url", "text", "sensor_count", "connected"),
    [
        ("http://example.com/", "", 4, False),
        ("https://example.com/", "", 6, False),
        ("https://example.com/", "healthy", 7, False),
        ("https://example.com/", "", 6, True),
    ],
)
async def test_webpage_sensors_expose_checks_and_register_alerts(
    hass: HomeAssistant,
    url: str,
    text: str,
    sensor_count: int,
    connected: bool,
) -> None:
    """Create conditional detail sensors on one device; only overall sends alerts."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="WebPage Monitor",
        unique_id="connectivity_monitor_webpage",
        version=2,
        data={
            CONF_TARGETS: [{
                CONF_PROTOCOL: PROTOCOL_WEBPAGE,
                CONF_URL: url,
                CONF_HOST: url,
                CONF_EXPECTED_TEXT: text,
                "device_name": "Status Page",
                CONF_ALERT_GROUP: "family",
                CONF_ALERT_DELAY: 2,
            }],
            CONF_INTERVAL: 30,
            CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )
    entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.connectivity_monitor.webpage."
            "WebPageProbe.async_update_target",
            AsyncMock(return_value={
                "connected": connected,
                "dns_resolved": True,
                "resolved_ips": ["192.0.2.1"],
                "http_available": True,
                "http_status": 200,
                "text_found": False,
                "certificate_valid": True,
                "certificate_expiring_soon": True,
                "certificate_days_remaining": 7,
                "latency": 42,
                "error": None if connected else "text_missing",
            }),
        ),
        patch(
            "custom_components.connectivity_monitor.sensor."
            "AlertHandler.async_setup_alerts", AsyncMock(),
        ) as alerts,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert len(entities) == sensor_count
    assert len({entity.device_id for entity in entities}) == 1
    by_unique_id = {entity.unique_id: entity.entity_id for entity in entities}
    overall_id = by_unique_id[f"connectivity_webpage_{url}"]
    state = hass.states.get(overall_id)
    assert state is not None
    assert state.state == ("Connected" if connected else "Disconnected")
    assert state.attributes["http_available"] is True
    assert state.attributes["text_found"] is False
    assert state.attributes["monitor_type"] == "webpage"
    assert state.attributes["webpage_check"] == "overall"
    assert state.attributes["device_name"] == "Status Page"
    alerts.assert_awaited_once_with(overall_id, entry.data[CONF_TARGETS][0])
    assert hass.states.get(
        by_unique_id[f"connectivity_webpage_dns_{url}"]
    ).state == "Resolved"
    assert hass.states.get(
        by_unique_id[f"connectivity_webpage_http_{url}"]
    ).state == "Reachable"
    response_time = hass.states.get(
        by_unique_id[f"connectivity_webpage_response_time_{url}"]
    )
    assert response_time.attributes["monitor_type"] == "webpage"
    assert response_time.attributes["webpage_check"] == "response_time"
    assert response_time.state == "42"
    assert response_time.attributes["unit_of_measurement"] == "ms"
    if url.startswith("https://"):
        assert hass.states.get(
            by_unique_id[f"connectivity_webpage_certificate_{url}"]
        ).state == "Expiring Soon"
        assert hass.states.get(
            by_unique_id[f"connectivity_webpage_certificate_days_{url}"]
        ).state == "7"
    if text:
        assert hass.states.get(
            by_unique_id[f"connectivity_webpage_content_{url}"]
        ).state == "Missing"
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 1
    assert devices[0].model == "WebPage Monitor"
    assert (DOMAIN, f"webpage:{url}") in devices[0].identifiers
    summary = next(
        configured for configured in hass.config_entries.async_entries(DOMAIN)
        if configured.unique_id == SUMMARY_UNIQUE_ID
    )
    summary_entities = er.async_entries_for_config_entry(er.async_get(hass), summary.entry_id)
    assert len(summary_entities) == 3
    assert hass.states.get("sensor.connectivity_monitor_webpage_connected_devices").state == str(int(connected))
    assert hass.states.get("sensor.connectivity_monitor_webpage_disconnected_devices").state == str(int(not connected))
    assert hass.states.get("sensor.connectivity_monitor_webpage_expiring_certificates").state == "1"


async def test_clearing_webpage_text_removes_content_sensor(
    hass: HomeAssistant,
) -> None:
    """Clearing the optional text disables the check and removes its sensor."""
    url = "https://example.com/"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="WebPage Monitor",
        unique_id="connectivity_monitor_webpage",
        version=2,
        data={
            CONF_TARGETS: [{
                CONF_PROTOCOL: PROTOCOL_WEBPAGE,
                CONF_URL: url,
                CONF_HOST: url,
                CONF_EXPECTED_TEXT: "previous",
                "device_name": "Page",
            }],
            CONF_INTERVAL: 30,
            CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.connectivity_monitor.webpage.WebPageProbe.async_update_target",
        AsyncMock(return_value={"connected": True}),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        registry = er.async_get(hass)
        content_unique_id = f"connectivity_webpage_content_{url}"
        assert registry.async_get_entity_id("sensor", DOMAIN, content_unique_id)

        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"action": "webpage"}
        )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_URL: url}
        )
        validated = result["data_schema"]({CONF_URL: url})
        await hass.config_entries.options.async_configure(result["flow_id"], validated)
        await hass.async_block_till_done()

        assert not entry.data[CONF_TARGETS][0].get(CONF_EXPECTED_TEXT)
        assert registry.async_get_entity_id("sensor", DOMAIN, content_unique_id) is None
        assert entry.runtime_data.coordinator.targets[0].get(CONF_EXPECTED_TEXT) in (
            None, ""
        )


async def test_network_sensors_expose_expected_state(
    hass: HomeAssistant,
    network_config_entry: MockConfigEntry,
) -> None:
    """Test the network sensors created for a simple ICMP target."""
    network_config_entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(
                return_value={
                    "connected": True,
                    "latency": 8.7,
                    "resolved_ip": "192.168.1.1",
                    "mac_address": "AA:BB:CC:DD:EE:FF",
                }
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(network_config_entry.entry_id)
        await hass.async_block_till_done()

    assert network_config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get("sensor.connectivity_monitor_router_icmp")
    assert state is not None
    assert state.state == "Connected"
    assert state.attributes["host"] == "192.168.1.1"
    assert state.attributes["protocol"] == "ICMP"
    assert state.attributes["latency_ms"] == 8.7
    assert state.attributes["resolved_ip"] == "192.168.1.1"
    assert state.attributes["mac_address"] == "AA:BB:CC:DD:EE:FF"
    assert state.attributes["icon"] == "mdi:lan-connect"

    overview_state = hass.states.get("sensor.connectivity_monitor_router_overall")
    assert overview_state is not None
    assert overview_state.state == "Connected"
    assert overview_state.attributes["device_name"] == "Router"
    assert overview_state.attributes["monitored_services"] == [
        {
            "protocol": "ICMP",
            "status": "Connected",
            "latency_ms": 8.7,
            "mac_address": "AA:BB:CC:DD:EE:FF",
        }
    ]
    assert overview_state.attributes["icon"] == "mdi:check-network"
    overview_entry = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, "connectivity_192_168_1_1_overall"
    )
    assert overview_entry == "sensor.connectivity_monitor_router_overall"


async def test_network_registry_migration_matches_device_role(
    hass: HomeAssistant,
) -> None:
    """Keep renamed and legacy network entity registrations on setup."""
    host = "192.168.1.1"
    ad_port = next(iter(AD_DC_PORTS))
    targets = [
        {CONF_HOST: host, CONF_PROTOCOL: PROTOCOL_ICMP, "device_name": "Router"},
        {
            CONF_HOST: host,
            CONF_PROTOCOL: PROTOCOL_TCP,
            CONF_PORT: ad_port,
            "device_name": "Router",
        },
    ]
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Network Monitor",
        unique_id="connectivity_monitor_network_registry_migration",
        version=2,
        data={
            CONF_TARGETS: targets,
            CONF_INTERVAL: 30,
            CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )
    entry.add_to_hass(hass)

    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "aabbccddeeff")},
        name="Router",
        manufacturer="Connectivity Monitor",
        model="Network Monitor",
        hw_version=host,
    )
    legacy_entities = {
        "sensor.custom_router_ping": "connectivity_aabbccddeeff_ICMP_ping",
        "sensor.custom_router_tcp": f"connectivity_aabbccddeeff_TCP_{ad_port}",
        "sensor.custom_router_overall": "connectivity_aabbccddeeff_overall",
        "sensor.custom_router_ad": "connectivity_aabbccddeeff_ad",
    }
    entity_registry = er.async_get(hass)
    for entity_id, unique_id in legacy_entities.items():
        entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            unique_id,
            config_entry=entry,
            device_id=device.id,
            suggested_object_id=entity_id.removeprefix("sensor."),
        )

    probe_data = {
        "connected": True,
        "latency": 8.7,
        "resolved_ip": host,
        "mac_address": "AA:BB:CC:DD:EE:FF",
    }
    changed_probe_data = {
        **probe_data,
        "resolved_ip": "192.168.1.99",
        "mac_address": "AA:BB:CC:DD:EE:99",
    }
    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(
                side_effect=[
                    probe_data,
                    probe_data,
                    changed_probe_data,
                    changed_probe_data,
                ]
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        renamed_targets = [
            {**target, "device_name": "Primary Router"} for target in targets
        ]
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_TARGETS: renamed_targets}
        )
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    for entity_id, unique_id in legacy_entities.items():
        assert entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id) == (
            entity_id
        )


async def test_coordinator_refresh_uses_default_data_on_failure(
    hass: HomeAssistant,
    network_config_entry: MockConfigEntry,
) -> None:
    """Test refresh failures fall back to the coordinator default result."""
    network_config_entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(
                return_value={
                    "connected": True,
                    "latency": 5.0,
                    "resolved_ip": "192.168.1.1",
                    "mac_address": None,
                }
            ),
        ) as mock_update_target,
    ):
        assert await hass.config_entries.async_setup(network_config_entry.entry_id)
        await hass.async_block_till_done()

        coordinator = network_config_entry.runtime_data.coordinator

        mock_update_target.side_effect = OSError("probe failed")
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    state = hass.states.get("sensor.connectivity_monitor_router_icmp")
    assert state is not None
    assert state.state == "Disconnected"
    assert state.attributes["icon"] == "mdi:lan-disconnect"

    overview_state = hass.states.get("sensor.connectivity_monitor_router_overall")
    assert overview_state is not None
    assert overview_state.state == "Disconnected"
    assert overview_state.attributes["icon"] == "mdi:close-network"


async def test_zha_sensor_exposes_expected_state_and_attributes(
    hass: HomeAssistant,
) -> None:
    """Test ZHA sensor state, attributes, and icon."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ZigBee Monitor",
        unique_id="connectivity_monitor_zha",
        version=2,
        data={
            CONF_TARGETS: [
                {
                    CONF_PROTOCOL: PROTOCOL_ZHA,
                    CONF_HOST: "zha:00:11:22:33:44:55:66:77",
                    CONF_ZHA_IEEE: "00:11:22:33:44:55:66:77",
                    "device_name": "Hallway Sensor",
                }
            ],
            CONF_INTERVAL: 30,
            CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )
    entry.add_to_hass(hass)

    last_seen = datetime.now().timestamp()
    with patch(
        "custom_components.connectivity_monitor.coordinator.async_get_zha_device_last_seen",
        AsyncMock(return_value=last_seen),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get("sensor.connectivity_monitor_zha_hallway_sensor")
    assert state is not None
    assert state.state == "Active"
    assert state.attributes["ieee"] == "00:11:22:33:44:55:66:77"
    assert state.attributes["device_name"] == "Hallway Sensor"
    assert state.attributes["monitor_type"] == "zha"
    assert state.attributes["timeout_minutes"] == 60
    assert state.attributes["last_seen"] is not None
    assert state.attributes["icon"] == "mdi:zigbee"


@pytest.mark.parametrize(
    (
        "protocol",
        "entry_unique_id",
        "target",
        "entity_id",
        "patch_path",
        "patch_value",
        "expected_state",
        "expected_icon",
        "expected_attr_key",
        "expected_attr_value",
    ),
    [
        (
            PROTOCOL_MATTER,
            "connectivity_monitor_matter",
            {
                CONF_PROTOCOL: PROTOCOL_MATTER,
                CONF_HOST: "matter:1-1234",
                CONF_MATTER_NODE_ID: "1-1234",
                "device_name": "Thermostat",
            },
            "sensor.connectivity_monitor_matter_thermostat",
            "custom_components.connectivity_monitor.coordinator.async_get_matter_device_active",
            True,
            "Active",
            "mdi:chip",
            "node_id",
            "1-1234",
        ),
        (
            PROTOCOL_ESPHOME,
            "connectivity_monitor_esphome",
            {
                CONF_PROTOCOL: PROTOCOL_ESPHOME,
                CONF_HOST: "esphome:node-1",
                CONF_ESPHOME_DEVICE_ID: "node-1",
                "device_name": "Garage Node",
                "manufacturer": "Espressif",
                "model": "ESP32",
                "sw_version": "2026.1",
            },
            "sensor.connectivity_monitor_esphome_garage_node",
            "custom_components.connectivity_monitor.coordinator.async_get_esphome_device_active",
            True,
            "Active",
            "mdi:chip",
            "device_id",
            "node-1",
        ),
        (
            PROTOCOL_BLUETOOTH,
            "connectivity_monitor_bluetooth",
            {
                CONF_PROTOCOL: PROTOCOL_BLUETOOTH,
                CONF_HOST: "bluetooth:AA:BB:CC:DD:EE:FF",
                CONF_BLUETOOTH_ADDRESS: "AA:BB:CC:DD:EE:FF",
                "device_name": "Tracker",
            },
            "sensor.connectivity_monitor_bluetooth_tracker",
            "custom_components.connectivity_monitor.coordinator.async_get_bluetooth_device_details",
            {
                "active": True,
                "device_found": True,
                "rssi": -55,
                "source": "local",
                "connectable": True,
            },
            "Active",
            "mdi:bluetooth",
            "bt_address",
            "AA:BB:CC:DD:EE:FF",
        ),
    ],
)
async def test_protocol_specific_sensors_expose_expected_state(
    hass: HomeAssistant,
    protocol: str,
    entry_unique_id: str,
    target: dict[str, str],
    entity_id: str,
    patch_path: str,
    patch_value: bool | dict[str, object],
    expected_state: str,
    expected_icon: str,
    expected_attr_key: str,
    expected_attr_value: str,
) -> None:
    """Test Matter, ESPHome, and Bluetooth sensor state and attributes."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"{protocol} Monitor",
        unique_id=entry_unique_id,
        version=2,
        data={
            CONF_TARGETS: [target],
            CONF_INTERVAL: 30,
            CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )
    entry.add_to_hass(hass)

    with patch(patch_path, AsyncMock(return_value=patch_value)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == expected_state
    assert state.attributes[expected_attr_key] == expected_attr_value
    assert state.attributes["device_name"] == target["device_name"]
    assert state.attributes["monitor_type"] == protocol.lower()
    assert state.attributes["icon"] == expected_icon

    if protocol == PROTOCOL_BLUETOOTH:
        assert state.attributes["rssi"] == -55
        assert state.attributes["source"] == "local"
        assert state.attributes["connectable"] is True
    elif protocol == PROTOCOL_ESPHOME:
        device = next(
            device
            for device in dr.async_get(hass).devices
            if ("esphome", "node-1") in device.identifiers
        )
        assert device.name == "Garage Node"
        assert device.manufacturer == "Espressif"
        assert device.model == "ESP32"
        assert device.sw_version == "2026.1"


async def test_esphome_sensor_does_not_clear_existing_firmware_version(
    hass: HomeAssistant,
) -> None:
    """An absent target version must not erase known device metadata."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ESPHome Monitor",
        unique_id="connectivity_monitor_esphome_existing_firmware",
        version=2,
        data={
            CONF_TARGETS: [
                {
                    CONF_PROTOCOL: PROTOCOL_ESPHOME,
                    CONF_HOST: "esphome:node-1",
                    CONF_ESPHOME_DEVICE_ID: "node-1",
                    "esphome_identifier": "aa:bb:cc:dd:ee:ff",
                    "device_name": "Garage Node",
                }
            ],
            CONF_INTERVAL: 30,
            CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )
    entry.add_to_hass(hass)
    device_registry = dr.async_get(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("esphome", "aa:bb:cc:dd:ee:ff")},
        name="Garage Node",
        manufacturer="Espressif",
        model="ESP32",
        sw_version="2025.9",
    )

    with patch(
        "custom_components.connectivity_monitor.coordinator."
        "async_get_esphome_device_active",
        AsyncMock(return_value=True),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert device_registry.async_get(device.id).sw_version == "2025.9"


async def test_summary_entity_registry_entry_survives_reload(
    hass: HomeAssistant,
    network_config_entry: MockConfigEntry,
) -> None:
    """Reloading does not remove customized summary entity registry entries."""
    network_config_entry.add_to_hass(hass)
    unique_id = (
        f"connectivity_count_{network_config_entry.entry_id}_"
        "network_connected_devices"
    )
    entity_registry = er.async_get(hass)
    original = entity_registry.async_get_or_create(
        "sensor", DOMAIN, unique_id,
        config_entry=network_config_entry,
        suggested_object_id="custom_network_count",
    )
    entity_registry.async_update_entity(original.entity_id, name="Pinned count name")
    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(
                return_value={
                    "connected": True,
                    "latency": 8.7,
                    "resolved_ip": "192.168.1.1",
                    "mac_address": None,
                }
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(network_config_entry.entry_id)
        await hass.async_block_till_done()

        entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        assert entity_id == original.entity_id

        assert await hass.config_entries.async_reload(network_config_entry.entry_id)
        await hass.async_block_till_done()

    restored = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
    assert restored == entity_id
    assert entity_registry.async_get(restored).name == "Pinned count name"
    summary = next(
        entry for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.unique_id == SUMMARY_UNIQUE_ID
    )
    assert entity_registry.async_get(restored).config_entry_id == summary.entry_id
    assert entity_registry.async_get(restored).device_id is not None


@pytest.mark.parametrize(
    ("count_key", "indices"),
    [
        ("network_connected_devices", [0]),
        ("network_partially_connected_devices", [2]),
        ("network_disconnected_devices", [4]),
        ("network_connected_ports", [0, 1, 2]),
        ("network_disconnected_ports", [3, 4, 5]),
    ],
)
def test_summary_lists_matching_network_devices_and_ports(
    count_key: str, indices: list[int],
) -> None:
    """Device lists group hosts while port lists identify individual checks."""
    targets = [
        {
            CONF_HOST: host,
            CONF_PROTOCOL: PROTOCOL_TCP,
            CONF_PORT: port,
            **({"device_name": name} if name else {}),
        }
        for host, name in (
            ("192.0.2.1", "Connected"),
            ("192.0.2.2", "Partial"),
            ("192.0.2.3", ""),
        )
        for port in (80, 443)
    ]
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_TARGETS: targets})
    config = next(
        config for config in _summary_sensor_configs(entry)
        if config["count_key"] == count_key
    )
    coordinator = MagicMock()
    coordinator.get_target_data.side_effect = lambda target: {
        "connected": targets.index(target) < 3,
    }
    sensor = ConnectivityCountSensor(coordinator, **config)
    expected = [
        {
            "name": targets[index].get("device_name") or targets[index][CONF_HOST],
            CONF_HOST: targets[index][CONF_HOST],
            **(
                {CONF_PROTOCOL: PROTOCOL_TCP, CONF_PORT: targets[index][CONF_PORT]}
                if count_key.endswith("_ports") else {}
            ),
        }
        for index in indices
    ]
    assert sensor.native_value == len(expected)
    assert sensor.extra_state_attributes == {"affected_devices": expected}
    coordinator.get_target_data.return_value = {"connected": True}
    coordinator.get_target_data.side_effect = None
    if "disconnected" in count_key or "partially_connected" in count_key:
        assert sensor.native_value == 0
        assert sensor.extra_state_attributes == {"affected_devices": []}


def test_unconfigured_udp_requires_configuration_and_is_excluded_from_summary() -> None:
    """Unconfigured UDP does not appear connected or generate outage counts."""
    udp = {CONF_HOST: "192.0.2.1", CONF_PROTOCOL: PROTOCOL_UDP, CONF_PORT: 123}
    tcp = {CONF_HOST: "192.0.2.1", CONF_PROTOCOL: PROTOCOL_TCP, CONF_PORT: 80}
    targets = [udp, tcp]
    coordinator = MagicMock()
    coordinator.get_target_data.side_effect = lambda target: (
        {"connected": None, "error": "udp_configuration_required"}
        if target is udp
        else {"connected": True}
    )
    sensor = ConnectivitySensor(coordinator, udp)
    overview = OverviewSensor(coordinator, udp, targets)
    assert sensor.native_value == "Configuration Required"
    assert sensor.extra_state_attributes["error"] == "udp_configuration_required"
    assert overview.native_value == "Configuration Required"
    assert overview.native_value not in _problem_states_for_target(udp)
    assert (
        overview.extra_state_attributes["monitored_services"][0]["status"]
        == "Configuration Required"
    )

    entry = MockConfigEntry(domain=DOMAIN, data={CONF_TARGETS: targets})
    counts = {
        config["count_key"]: ConnectivityCountSensor(coordinator, **config).native_value
        for config in _summary_sensor_configs(entry)
    }
    assert counts["network_connected_ports"] == 1
    assert counts["network_disconnected_ports"] == 0
    assert counts["network_connected_devices"] == 0
    assert counts["network_partially_connected_devices"] == 0
    assert counts["network_disconnected_devices"] == 0


@pytest.mark.parametrize(
    ("protocol", "identity_key"),
    [
        (PROTOCOL_ZHA, CONF_ZHA_IEEE),
        (PROTOCOL_MATTER, CONF_MATTER_NODE_ID),
        (PROTOCOL_ESPHOME, CONF_ESPHOME_DEVICE_ID),
        (PROTOCOL_BLUETOOTH, CONF_BLUETOOTH_ADDRESS),
    ],
)
def test_summary_lists_active_inactive_and_missing_devices(
    protocol: str, identity_key: str,
) -> None:
    """Inactive lists include missing devices and targets without polling data."""
    targets = [
        {CONF_PROTOCOL: protocol, identity_key: str(index), "device_name": name}
        for index, name in enumerate(("Active", "Inactive", "Missing", "Unknown"))
    ]
    data = [
        {"active": True},
        {"active": False},
        {"device_found": False, "active": True},
        {},
    ]
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_TARGETS: targets})
    coordinator = MagicMock()
    coordinator.get_target_data.side_effect = lambda target: data[targets.index(target)]
    for config in _summary_sensor_configs(entry):
        sensor = ConnectivityCountSensor(coordinator, **config)
        indices = [0] if config["status_to_count"] == "active" else [1, 2, 3]
        expected = [
            {
                "name": targets[index]["device_name"],
                identity_key: str(index),
                CONF_PROTOCOL: protocol,
            }
            for index in indices
        ]
        assert sensor.native_value == len(expected)
        assert sensor.extra_state_attributes == {"affected_devices": expected}


async def test_summary_shares_device_and_updates_webpage_counts(
    hass: HomeAssistant,
    network_config_entry: MockConfigEntry,
) -> None:
    """All counters share one device and webpage counts follow overall health."""
    network_config_entry.add_to_hass(hass)
    targets = [
        {
            CONF_PROTOCOL: PROTOCOL_WEBPAGE,
            CONF_URL: f"https://example.com/{path}",
            CONF_HOST: f"https://example.com/{path}",
            "device_name": path,
        }
        for path in ("healthy", "unhealthy")
    ]
    webpage_entry = MockConfigEntry(
        domain=DOMAIN, title="WebPage Monitor", unique_id="connectivity_monitor_webpage",
        version=2, data={
            CONF_TARGETS: targets, CONF_INTERVAL: 30, CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )
    with (
        patch(
            "custom_components.connectivity_monitor.coordinator.NetworkProbe.async_prepare_host",
            AsyncMock(),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator.NetworkProbe.async_update_target",
            AsyncMock(return_value={"connected": True}),
        ),
        patch(
            "custom_components.connectivity_monitor.webpage.WebPageProbe.async_update_target",
            AsyncMock(side_effect=[
                {
                    "connected": True,
                    "certificate_valid": True,
                    "certificate_expiring_soon": True,
                },
                {"connected": False},
            ]),
        ),
    ):
        assert await hass.config_entries.async_setup(network_config_entry.entry_id)
        await hass.async_block_till_done()
        webpage_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(webpage_entry.entry_id)
        await hass.async_block_till_done()
    summary = next(
        entry for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.unique_id == SUMMARY_UNIQUE_ID
    )
    registry = er.async_get(hass)
    counters = er.async_entries_for_config_entry(registry, summary.entry_id)
    assert len(counters) == 8
    assert len({counter.device_id for counter in counters}) == 1
    summary_devices = dr.async_entries_for_config_entry(dr.async_get(hass), summary.entry_id)
    assert len(summary_devices) == 1
    assert summary_devices[0].name == "Connectivity Monitor Summary"
    connected_id = "sensor.connectivity_monitor_webpage_connected_devices"
    disconnected_id = "sensor.connectivity_monitor_webpage_disconnected_devices"
    expiring_id = "sensor.connectivity_monitor_webpage_expiring_certificates"
    assert hass.states.get(connected_id).state == "1"
    assert hass.states.get(disconnected_id).state == "1"
    assert hass.states.get(expiring_id).state == "1"

    from custom_components.connectivity_monitor.coordinator import _target_key

    coordinator = webpage_entry.runtime_data.coordinator
    coordinator.async_set_updated_data({
        _target_key(targets[0]): {"connected": False},
        _target_key(targets[1]): {
            "connected": True,
            "certificate_valid": True,
            "certificate_expiring_soon": True,
        },
    })
    await hass.async_block_till_done()
    for entity_id, target in (
        (connected_id, targets[1]),
        (disconnected_id, targets[0]),
        (expiring_id, targets[1]),
    ):
        state = hass.states.get(entity_id)
        assert state.state == "1"
        assert state.attributes["affected_devices"] == [{
            "name": target["device_name"],
            CONF_HOST: target[CONF_HOST],
            CONF_URL: target[CONF_URL],
            CONF_PROTOCOL: PROTOCOL_WEBPAGE,
        }]
    coordinator.async_set_updated_data({
        _target_key(target): {"connected": True} for target in targets
    })
    await hass.async_block_till_done()
    assert hass.states.get(connected_id).state == "2"
    assert hass.states.get(disconnected_id).state == "0"
    assert hass.states.get(expiring_id).state == "0"
    assert hass.states.get(expiring_id).attributes["affected_devices"] == []
    for certificate_valid, expected in ((True, "2"), (False, "0"), (None, "0")):
        coordinator.async_set_updated_data({
            _target_key(target): {
                "connected": False,
                "certificate_valid": certificate_valid,
                "certificate_expiring_soon": True,
            }
            for target in targets
        })
        await hass.async_block_till_done()
        assert hass.states.get(expiring_id).state == expected
        assert len(hass.states.get(expiring_id).attributes["affected_devices"]) == int(expected)
    assert await hass.config_entries.async_remove(webpage_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(connected_id) is None
    assert hass.states.get(disconnected_id) is None
    assert hass.states.get(expiring_id) is None
    remaining = er.async_entries_for_config_entry(registry, summary.entry_id)
    assert len(remaining) == 5
    assert {counter.device_id for counter in remaining} == {summary_devices[0].id}


@pytest.mark.parametrize(
    ("entry_unique_id", "target", "entity_id", "patch_path", "patch_value"),
    [
        (
            "connectivity_monitor_zha",
            {
                CONF_PROTOCOL: PROTOCOL_ZHA,
                CONF_HOST: "zha:00:11:22:33:44:55:66:77",
                CONF_ZHA_IEEE: "00:11:22:33:44:55:66:77",
                "device_name": "Hallway Sensor",
            },
            "sensor.connectivity_monitor_zha_hallway_sensor",
            "custom_components.connectivity_monitor.sensor."
            "ConnectivityMonitorCoordinator._async_update_data",
            {},
        ),
        (
            "connectivity_monitor_matter",
            {
                CONF_PROTOCOL: PROTOCOL_MATTER,
                CONF_HOST: "matter:1-1234",
                CONF_MATTER_NODE_ID: "1-1234",
                "device_name": "Thermostat",
            },
            "sensor.connectivity_monitor_matter_thermostat",
            "custom_components.connectivity_monitor.coordinator.async_get_matter_device_active",
            None,
        ),
        (
            "connectivity_monitor_esphome",
            {
                CONF_PROTOCOL: PROTOCOL_ESPHOME,
                CONF_HOST: "esphome:node-1",
                CONF_ESPHOME_DEVICE_ID: "node-1",
                "device_name": "Garage Node",
            },
            "sensor.connectivity_monitor_esphome_garage_node",
            "custom_components.connectivity_monitor.coordinator.async_get_esphome_device_active",
            None,
        ),
        (
            "connectivity_monitor_bluetooth",
            {
                CONF_PROTOCOL: PROTOCOL_BLUETOOTH,
                CONF_HOST: "bluetooth:AA:BB:CC:DD:EE:FF",
                CONF_BLUETOOTH_ADDRESS: "AA:BB:CC:DD:EE:FF",
                "device_name": "Tracker",
            },
            "sensor.connectivity_monitor_bluetooth_tracker",
            "custom_components.connectivity_monitor.coordinator.async_get_bluetooth_device_details",
            {"active": False, "device_found": False},
        ),
    ],
)
async def test_protocol_specific_sensors_show_unknown_when_device_missing(
    hass: HomeAssistant,
    entry_unique_id: str,
    target: dict[str, str],
    entity_id: str,
    patch_path: str,
    patch_value: object,
) -> None:
    """Test ZHA, Matter, ESPHome, and Bluetooth show Unknown when device data is absent."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Typed Monitor",
        unique_id=entry_unique_id,
        version=2,
        data={
            CONF_TARGETS: [target],
            CONF_INTERVAL: 30,
            CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )
    entry.add_to_hass(hass)

    with patch(patch_path, AsyncMock(return_value=patch_value)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "Unknown"


async def test_alert_handler_triggers_notification_and_action_after_delays(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test delayed notification and action alerts for a network overview sensor."""
    entry = _alerting_network_config_entry(alert_delay=2, action_delay=3)
    entry.add_to_hass(hass)

    notify_calls = async_mock_service(hass, "notify", "family")
    alert_events = async_capture_events(hass, "connectivity_monitor_alert")

    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(
                return_value={
                    "connected": True,
                    "latency": 5.0,
                    "resolved_ip": "192.168.1.1",
                    "mac_address": None,
                }
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    await entry.runtime_data.coordinator.async_shutdown()
    entity_id = "sensor.connectivity_monitor_router_overall"
    hass.states.async_set(entity_id, "Disconnected")
    await hass.async_block_till_done()

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 0
    assert len(alert_events) == 0

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 1
    assert notify_calls[0].data["message"] == (
        "❌ Device Router (192.168.1.1) has been disconnected for 2 minutes"
    )
    assert len(alert_events) == 0

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 1
    assert len(alert_events) == 1
    assert alert_events[0].data["action_entity_id"] == "automation.router_recovery"
    assert alert_events[0].data["device_name"] == "Router"
    assert alert_events[0].data["device_address"] == "192.168.1.1"
    assert alert_events[0].data["minutes_offline"] == 3


async def test_alert_handler_tracks_initial_unknown_state(hass: HomeAssistant) -> None:
    """An entity already Unknown at setup starts outage tracking."""
    entity_id = "sensor.connectivity_monitor_missing_device"
    target = {
        CONF_HOST: "192.168.1.22",
        CONF_PROTOCOL: PROTOCOL_ICMP,
        CONF_ALERT_GROUP: "family",
    }
    hass.states.async_set(entity_id, "Unknown")
    alert_handler = AlertHandler(hass)

    await alert_handler.async_setup_alerts(entity_id, target)

    assert entity_id in alert_handler._last_disconnected
    await alert_handler.async_cleanup()


async def test_alert_handler_alerts_after_persistent_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Treat unavailable as an outage and respect the configured delay."""
    entity_id = "sensor.connectivity_monitor_unavailable_device"
    target = {
        CONF_HOST: "192.168.1.22",
        CONF_PROTOCOL: PROTOCOL_ICMP,
        CONF_ALERT_GROUP: "family",
        CONF_ALERT_DELAY: 2,
    }
    hass.states.async_set(entity_id, "unavailable")
    notify_calls = async_mock_service(hass, "notify", "family")
    alert_handler = AlertHandler(hass)
    await alert_handler.async_setup_alerts(entity_id, target)

    freezer.tick(timedelta(minutes=1))
    await alert_handler._check_alerts()
    assert len(notify_calls) == 0

    freezer.tick(timedelta(minutes=1))
    await alert_handler._check_alerts()

    assert len(notify_calls) == 1
    assert "unavailable for 2 minutes" in notify_calls[0].data["message"]
    await alert_handler.async_cleanup()


async def test_alert_handler_sends_recovery_after_confirmed_reconnect(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test recovery notification and recovery action after the device stays recovered."""
    entry = _alerting_network_config_entry(alert_delay=1, action_delay=1)
    entry.add_to_hass(hass)

    notify_calls = async_mock_service(hass, "notify", "family")
    alert_events = async_capture_events(hass, "connectivity_monitor_alert")

    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(
                return_value={
                    "connected": True,
                    "latency": 5.0,
                    "resolved_ip": "192.168.1.1",
                    "mac_address": None,
                }
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    await entry.runtime_data.coordinator.async_shutdown()
    entity_id = "sensor.connectivity_monitor_router_overall"
    hass.states.async_set(entity_id, "Disconnected")
    await hass.async_block_till_done()

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 1
    assert len(alert_events) == 1

    hass.states.async_set(entity_id, "Connected")
    await hass.async_block_till_done()

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert len(notify_calls) == 2
    assert notify_calls[1].data["message"] == (
        "✅ Device Router (192.168.1.1) has recovered and is now connected"
    )
    assert len(alert_events) == 2
    assert alert_events[1].data["action_entity_id"] == "automation.router_recovery"
    assert alert_events[1].data["recovered"] is True


async def test_alert_handler_cancels_recovery_when_device_flaps(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a brief reconnect does not emit recovery alerts if the device drops again."""
    entry = _alerting_network_config_entry(alert_delay=2, action_delay=2)
    entry.add_to_hass(hass)

    notify_calls = async_mock_service(hass, "notify", "family")
    alert_events = async_capture_events(hass, "connectivity_monitor_alert")

    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(
                return_value={
                    "connected": True,
                    "latency": 5.0,
                    "resolved_ip": "192.168.1.1",
                    "mac_address": None,
                }
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    await entry.runtime_data.coordinator.async_shutdown()
    entity_id = "sensor.connectivity_monitor_router_overall"
    hass.states.async_set(entity_id, "Disconnected")
    await hass.async_block_till_done()

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 0
    assert len(alert_events) == 0

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 1
    assert len(alert_events) == 1

    hass.states.async_set(entity_id, "Connected")
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    hass.states.async_set(entity_id, "Disconnected")
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert len(notify_calls) == 1
    assert notify_calls[0].data["message"] == (
        "❌ Device Router (192.168.1.1) has been disconnected for 2 minutes"
    )
    assert len(alert_events) == 1
    assert "recovered" not in alert_events[0].data


async def test_alert_handler_preserves_timer_when_entity_id_changes(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a renamed entity keeps its alert countdown and state tracking."""
    entry = _alerting_network_config_entry(alert_delay=2, action_delay=3)
    entry.add_to_hass(hass)

    notify_calls = async_mock_service(hass, "notify", "family")
    alert_events = async_capture_events(hass, "connectivity_monitor_alert")

    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(
                return_value={
                    "connected": True,
                    "latency": 5.0,
                    "resolved_ip": "192.168.1.1",
                    "mac_address": None,
                }
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    await entry.runtime_data.coordinator.async_shutdown()
    old_entity_id = "sensor.connectivity_monitor_router_overall"
    new_entity_id = "sensor.router_overall"
    hass.states.async_set(old_entity_id, "Disconnected")
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    alert_handler = entry.runtime_data.alert_handler
    disconnect_time = alert_handler._last_disconnected[old_entity_id]
    alert_handler.async_move_alerts(old_entity_id, new_entity_id)
    hass.states.async_remove(old_entity_id)
    hass.states.async_set(new_entity_id, "Disconnected")
    await hass.async_block_till_done()

    assert old_entity_id not in alert_handler._targets
    assert alert_handler._last_disconnected[new_entity_id] == disconnect_time
    assert old_entity_id not in alert_handler._callbacks
    assert new_entity_id in alert_handler._callbacks

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 0

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 1
    assert "disconnected for 2 minutes" in notify_calls[0].data["message"]

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(alert_events) == 1
    assert alert_events[0].data["minutes_offline"] == 3


async def test_alert_handler_does_not_repeat_notification_or_action(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test repeated timer checks do not emit duplicate outage side effects."""
    entry = _alerting_network_config_entry(alert_delay=1, action_delay=1)
    entry.add_to_hass(hass)

    notify_calls = async_mock_service(hass, "notify", "family")
    alert_events = async_capture_events(hass, "connectivity_monitor_alert")

    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(
                return_value={
                    "connected": True,
                    "latency": 5.0,
                    "resolved_ip": "192.168.1.1",
                    "mac_address": None,
                }
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    await entry.runtime_data.coordinator.async_shutdown()
    entity_id = "sensor.connectivity_monitor_router_overall"
    hass.states.async_set(entity_id, "Disconnected")
    await hass.async_block_till_done()

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert len(notify_calls) == 1
    assert len(alert_events) == 1

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert len(notify_calls) == 1
    assert notify_calls[0].data["message"] == (
        "❌ Device Router (192.168.1.1) has been disconnected for 1 minutes"
    )
    assert len(alert_events) == 1
    assert alert_events[0].data["action_entity_id"] == "automation.router_recovery"
    assert alert_events[0].data["minutes_offline"] == 1


async def test_alert_handler_handles_startup_offline_entity(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an entity already offline at setup still triggers alerts after the delay."""
    entry = _alerting_network_config_entry(alert_delay=1, action_delay=5)
    entry.add_to_hass(hass)

    notify_calls = async_mock_service(hass, "notify", "family")

    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(
                return_value={
                    "connected": False,
                    "latency": None,
                    "resolved_ip": None,
                    "mac_address": None,
                }
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        state = hass.states.get("sensor.connectivity_monitor_router_overall")
        assert state is not None
        assert state.state == "Disconnected"

        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert len(notify_calls) == 1
    assert notify_calls[0].data["message"] == (
        "❌ Device Router (192.168.1.1) has been disconnected for 1 minutes"
    )


def _zha_config_entry(
    *,
    inactive_timeout: int = DEFAULT_INACTIVE_TIMEOUT,
) -> MockConfigEntry:
    """Return a ZHA config entry for a single device."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="ZigBee Monitor",
        unique_id="connectivity_monitor_zha",
        version=2,
        data={
            CONF_TARGETS: [
                {
                    CONF_PROTOCOL: PROTOCOL_ZHA,
                    CONF_HOST: "zha:00:11:22:33:44:55:66:77",
                    CONF_ZHA_IEEE: "00:11:22:33:44:55:66:77",
                    "device_name": "Back Door Sensor",
                    CONF_INACTIVE_TIMEOUT: inactive_timeout,
                }
            ],
            CONF_INTERVAL: 30,
            CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )


async def test_zha_sensor_shows_inactive_when_last_seen_exceeds_timeout(
    hass: HomeAssistant,
) -> None:
    """Test ZHA sensor shows Inactive when the device has not been seen within the timeout."""
    entry = _zha_config_entry(inactive_timeout=5)
    entry.add_to_hass(hass)

    # last_seen is 10 minutes ago — exceeds the 5-minute timeout
    old_timestamp = (datetime.now() - timedelta(minutes=10)).timestamp()

    with patch(
        "custom_components.connectivity_monitor.coordinator.async_get_zha_device_last_seen",
        AsyncMock(return_value=old_timestamp),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get("sensor.connectivity_monitor_zha_back_door_sensor")
    assert state is not None
    assert state.state == "Inactive"
    assert state.attributes["ieee"] == "00:11:22:33:44:55:66:77"
    assert state.attributes["monitor_type"] == "zha"
    assert state.attributes["timeout_minutes"] == 5
    assert state.attributes["last_seen"] is not None
    assert state.attributes["minutes_ago"] >= 10.0
    assert state.attributes["icon"] == "mdi:lan-disconnect"


async def test_zha_sensor_shows_inactive_when_device_not_found_in_zha(
    hass: HomeAssistant,
) -> None:
    """Test ZHA sensor shows Inactive when last_seen returns None (device absent from ZHA)."""
    entry = _zha_config_entry()
    entry.add_to_hass(hass)

    with patch(
        "custom_components.connectivity_monitor.coordinator.async_get_zha_device_last_seen",
        AsyncMock(return_value=None),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get("sensor.connectivity_monitor_zha_back_door_sensor")
    assert state is not None
    assert state.state == "Inactive"
    assert state.attributes["ieee"] == "00:11:22:33:44:55:66:77"
    assert state.attributes["monitor_type"] == "zha"
    # last_seen and minutes_ago are absent when the device has never reported
    assert "last_seen" not in state.attributes
    assert "minutes_ago" not in state.attributes
    assert state.attributes["icon"] == "mdi:lan-disconnect"


async def test_zha_sensor_shows_unknown_when_coordinator_has_no_data(
    hass: HomeAssistant,
) -> None:
    """Test ZHA sensor shows Unknown when the coordinator returns no data for the target."""
    entry = _zha_config_entry()
    entry.add_to_hass(hass)

    with patch(
        "custom_components.connectivity_monitor.sensor."
        "ConnectivityMonitorCoordinator._async_update_data",
        AsyncMock(return_value={}),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    state = hass.states.get("sensor.connectivity_monitor_zha_back_door_sensor")
    assert state is not None
    assert state.state == "Unknown"
    assert state.attributes["icon"] == "mdi:lan-disconnect"


# ---------------------------------------------------------------------------
# Parametrized alert logic tests for non-network protocols
# ---------------------------------------------------------------------------

_PROTO_ALERT_PARAMS = [
    pytest.param(
        PROTOCOL_ZHA,
        "connectivity_monitor_zha",
        {
            CONF_PROTOCOL: PROTOCOL_ZHA,
            CONF_HOST: "zha:AA:BB:CC:11:22:33:44:55",
            CONF_ZHA_IEEE: "AA:BB:CC:11:22:33:44:55",
            "device_name": "Door Sensor",
            CONF_INACTIVE_TIMEOUT: DEFAULT_INACTIVE_TIMEOUT,
            CONF_ALERT_GROUP: "family",
            CONF_ALERT_DELAY: 2,
            CONF_ALERT_ACTION: "automation.door_recovery",
            CONF_ALERT_ACTION_DELAY: 3,
        },
        "sensor.connectivity_monitor_zha_door_sensor",
        "custom_components.connectivity_monitor.coordinator.async_get_zha_device_last_seen",
        # active_patch_value: recent timestamp → Active
        None,  # replaced per-test using datetime.now()
        "AA:BB:CC:11:22:33:44:55",
        id="zha",
    ),
    pytest.param(
        PROTOCOL_MATTER,
        "connectivity_monitor_matter",
        {
            CONF_PROTOCOL: PROTOCOL_MATTER,
            CONF_HOST: "matter:1-9999",
            CONF_MATTER_NODE_ID: "1-9999",
            "device_name": "Smart Plug",
            CONF_ALERT_GROUP: "family",
            CONF_ALERT_DELAY: 2,
            CONF_ALERT_ACTION: "automation.plug_recovery",
            CONF_ALERT_ACTION_DELAY: 3,
        },
        "sensor.connectivity_monitor_matter_smart_plug",
        "custom_components.connectivity_monitor.coordinator.async_get_matter_device_active",
        True,
        "1-9999",
        id="matter",
    ),
    pytest.param(
        PROTOCOL_ESPHOME,
        "connectivity_monitor_esphome",
        {
            CONF_PROTOCOL: PROTOCOL_ESPHOME,
            CONF_HOST: "esphome:esp-node-1",
            CONF_ESPHOME_DEVICE_ID: "esp-node-1",
            "device_name": "ESP Node",
            CONF_ALERT_GROUP: "family",
            CONF_ALERT_DELAY: 2,
            CONF_ALERT_ACTION: "automation.esp_recovery",
            CONF_ALERT_ACTION_DELAY: 3,
        },
        "sensor.connectivity_monitor_esphome_esp_node",
        "custom_components.connectivity_monitor.coordinator.async_get_esphome_device_active",
        True,
        "esp-node-1",
        id="esphome",
    ),
    pytest.param(
        PROTOCOL_BLUETOOTH,
        "connectivity_monitor_bluetooth",
        {
            CONF_PROTOCOL: PROTOCOL_BLUETOOTH,
            CONF_HOST: "bluetooth:11:22:33:44:55:66",
            CONF_BLUETOOTH_ADDRESS: "11:22:33:44:55:66",
            "device_name": "BT Tag",
            CONF_ALERT_GROUP: "family",
            CONF_ALERT_DELAY: 2,
            CONF_ALERT_ACTION: "automation.bt_recovery",
            CONF_ALERT_ACTION_DELAY: 3,
        },
        "sensor.connectivity_monitor_bluetooth_bt_tag",
        "custom_components.connectivity_monitor.coordinator.async_get_bluetooth_device_details",
        {"active": True, "device_found": True},
        "11:22:33:44:55:66",
        id="bluetooth",
    ),
]


def _make_alerting_proto_entry(
    protocol: str,
    entry_unique_id: str,
    target: dict,
    *,
    alert_delay: int = 2,
    action_delay: int = 3,
) -> MockConfigEntry:
    """Return a protocol-specific config entry with alert settings."""
    patched_target = {
        **target,
        CONF_ALERT_DELAY: alert_delay,
        CONF_ALERT_ACTION_DELAY: action_delay,
    }
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"{protocol} Monitor",
        unique_id=entry_unique_id,
        version=2,
        data={
            CONF_TARGETS: [patched_target],
            CONF_INTERVAL: 30,
            CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )


@pytest.mark.parametrize(
    (
        "protocol",
        "entry_unique_id",
        "target",
        "entity_id",
        "patch_path",
        "active_patch_value",
        "expected_identifier",
    ),
    _PROTO_ALERT_PARAMS,
)
async def test_protocol_alert_triggers_notification_and_action_after_delays(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    protocol: str,
    entry_unique_id: str,
    target: dict,
    entity_id: str,
    patch_path: str,
    active_patch_value: object,
    expected_identifier: str,
) -> None:
    """Test that notification and action fire after their respective delays for non-network sensors."""
    # ZHA uses a timestamp; supply a recent one so the sensor starts Active.
    if protocol == PROTOCOL_ZHA:
        active_patch_value = datetime.now().timestamp()

    entry = _make_alerting_proto_entry(
        protocol, entry_unique_id, target, alert_delay=2, action_delay=3
    )
    entry.add_to_hass(hass)

    notify_calls = async_mock_service(hass, "notify", "family")
    alert_events = async_capture_events(hass, "connectivity_monitor_alert")

    with patch(patch_path, AsyncMock(return_value=active_patch_value)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    # Drive sensor to Inactive
    hass.states.async_set(entity_id, "Inactive")
    await hass.async_block_till_done()

    # Tick 1 min — before alert_delay=2, nothing fires
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 0
    assert len(alert_events) == 0

    # Tick 1 more min — hits alert_delay=2, notification fires
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 1
    assert (
        f"❌ Device {target['device_name']} ({expected_identifier})"
        in notify_calls[0].data["message"]
    )
    assert "inactive for 2 minutes" in notify_calls[0].data["message"]
    assert len(alert_events) == 0

    # Tick 1 more min — hits action_delay=3, action event fires
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 1
    assert len(alert_events) == 1
    assert alert_events[0].data["device_name"] == target["device_name"]
    assert alert_events[0].data["device_address"] == expected_identifier
    assert alert_events[0].data["minutes_offline"] == 3


@pytest.mark.parametrize(
    (
        "protocol",
        "entry_unique_id",
        "target",
        "entity_id",
        "patch_path",
        "active_patch_value",
        "expected_identifier",
    ),
    _PROTO_ALERT_PARAMS,
)
async def test_protocol_alert_sends_recovery_after_confirmed_reactivation(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    protocol: str,
    entry_unique_id: str,
    target: dict,
    entity_id: str,
    patch_path: str,
    active_patch_value: object,
    expected_identifier: str,
) -> None:
    """Test recovery notification and action fire after the device sustains Active state."""
    if protocol == PROTOCOL_ZHA:
        active_patch_value = datetime.now().timestamp()

    entry = _make_alerting_proto_entry(
        protocol, entry_unique_id, target, alert_delay=1, action_delay=1
    )
    entry.add_to_hass(hass)

    notify_calls = async_mock_service(hass, "notify", "family")
    alert_events = async_capture_events(hass, "connectivity_monitor_alert")

    with patch(patch_path, AsyncMock(return_value=active_patch_value)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    hass.states.async_set(entity_id, "Inactive")
    await hass.async_block_till_done()

    # Trigger outage notification + action
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 1
    assert len(alert_events) == 1

    # Device recovers
    hass.states.async_set(entity_id, "Active")
    await hass.async_block_till_done()

    # One more minute sustained → recovery fires
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert len(notify_calls) == 2
    assert (
        f"✅ Device {target['device_name']} ({expected_identifier})"
        in notify_calls[1].data["message"]
    )
    assert "active again" in notify_calls[1].data["message"]
    assert len(alert_events) == 2
    assert alert_events[1].data["recovered"] is True


@pytest.mark.parametrize(
    (
        "protocol",
        "entry_unique_id",
        "target",
        "entity_id",
        "patch_path",
        "active_patch_value",
        "expected_identifier",
    ),
    _PROTO_ALERT_PARAMS,
)
async def test_protocol_alert_does_not_repeat_notification_or_action(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    protocol: str,
    entry_unique_id: str,
    target: dict,
    entity_id: str,
    patch_path: str,
    active_patch_value: object,
    expected_identifier: str,
) -> None:
    """Test that repeated timer ticks do not emit duplicate outage notifications or actions."""
    if protocol == PROTOCOL_ZHA:
        active_patch_value = datetime.now().timestamp()

    entry = _make_alerting_proto_entry(
        protocol, entry_unique_id, target, alert_delay=1, action_delay=1
    )
    entry.add_to_hass(hass)

    notify_calls = async_mock_service(hass, "notify", "family")
    alert_events = async_capture_events(hass, "connectivity_monitor_alert")

    with patch(patch_path, AsyncMock(return_value=active_patch_value)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    hass.states.async_set(entity_id, "Inactive")
    await hass.async_block_till_done()

    # First tick — notification + action fire
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(notify_calls) == 1
    assert len(alert_events) == 1

    # Additional ticks — nothing more should fire
    for _ in range(3):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert len(notify_calls) == 1
    assert len(alert_events) == 1


# ---------------------------------------------------------------------------
# ADOverviewSensor tests
# ---------------------------------------------------------------------------


def _ad_dc_config_entry() -> MockConfigEntry:
    """Return a network config entry with all AD DC ports for a domain controller."""
    ad_ports = list(AD_DC_PORTS.keys())  # [88, 139, 389, 445, 464, 636, 3268, 3269]
    return MockConfigEntry(
        domain=DOMAIN,
        title="Network Monitor",
        unique_id="connectivity_monitor_network",
        version=2,
        data={
            CONF_TARGETS: [
                {
                    CONF_HOST: "192.168.1.30",
                    CONF_PROTOCOL: PROTOCOL_TCP,
                    CONF_PORT: port,
                    "device_name": "Domain Controller",
                }
                for port in ad_ports
            ],
            CONF_INTERVAL: 30,
            CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )


async def test_ad_overview_sensor_shows_connected_when_all_ports_up(
    hass: HomeAssistant,
) -> None:
    """Test AD overview sensor reports Connected when all AD DC ports respond."""
    entry = _ad_dc_config_entry()
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(
                return_value={
                    "connected": True,
                    "latency": 1.5,
                    "resolved_ip": "192.168.1.30",
                    "mac_address": None,
                }
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.connectivity_monitor_domain_controller_ad")
    assert state is not None
    assert state.state == "Connected"
    assert state.attributes["icon"] == "mdi:domain"
    assert state.attributes["host"] == "192.168.1.30"
    assert state.attributes["device_name"] == "Domain Controller"
    ad_services = state.attributes["ad_services"]
    assert len(ad_services) == len(AD_DC_PORTS)
    assert all(svc["status"] == "Connected" for svc in ad_services)
    assert all(svc["latency_ms"] == 1.5 for svc in ad_services)
    assert {svc["port"] for svc in ad_services} == set(AD_DC_PORTS.keys())


async def test_ad_overview_sensor_shows_partially_connected_when_some_ports_down(
    hass: HomeAssistant,
) -> None:
    """Test AD overview sensor reports Partially Connected when only some ports respond."""
    entry = _ad_dc_config_entry()
    entry.add_to_hass(hass)

    ad_ports = list(AD_DC_PORTS.keys())
    # First half connected, second half not
    connected_ports = set(ad_ports[: len(ad_ports) // 2])

    def _update_side_effect(target: dict) -> dict:
        port = target.get(CONF_PORT)
        connected = port in connected_ports
        return {
            "connected": connected,
            "latency": 2.0 if connected else None,
            "resolved_ip": "192.168.1.30",
            "mac_address": None,
        }

    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(side_effect=_update_side_effect),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.connectivity_monitor_domain_controller_ad")
    assert state is not None
    assert state.state == "Partially Connected"
    assert state.attributes["icon"] == "mdi:domain-remove"
    ad_services = state.attributes["ad_services"]
    assert len(ad_services) == len(AD_DC_PORTS)
    connected_count = sum(1 for svc in ad_services if svc["status"] == "Connected")
    not_connected_count = sum(
        1 for svc in ad_services if svc["status"] == "Not Connected"
    )
    assert connected_count == len(connected_ports)
    assert not_connected_count == len(ad_ports) - len(connected_ports)


async def test_ad_overview_sensor_shows_not_connected_when_all_ports_down(
    hass: HomeAssistant,
) -> None:
    """Test AD overview sensor reports Not Connected when no AD DC port responds."""
    entry = _ad_dc_config_entry()
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(
                return_value={
                    "connected": False,
                    "latency": None,
                    "resolved_ip": None,
                    "mac_address": None,
                }
            ),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.connectivity_monitor_domain_controller_ad")
    assert state is not None
    assert state.state == "Not Connected"
    assert state.attributes["icon"] == "mdi:domain-off"
    ad_services = state.attributes["ad_services"]
    assert len(ad_services) == len(AD_DC_PORTS)
    assert all(svc["status"] == "Not Connected" for svc in ad_services)
    assert all("latency_ms" not in svc for svc in ad_services)


async def test_overview_sensor_shows_partially_connected(
    hass: HomeAssistant,
) -> None:
    """Test OverviewSensor reports Partially Connected when only some targets are up."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Network Monitor",
        unique_id="connectivity_monitor_network",
        version=2,
        data={
            CONF_TARGETS: [
                {
                    CONF_HOST: "192.168.1.1",
                    CONF_PROTOCOL: PROTOCOL_ICMP,
                    "device_name": "Router",
                },
                {
                    CONF_HOST: "192.168.1.1",
                    CONF_PROTOCOL: PROTOCOL_TCP,
                    CONF_PORT: 443,
                    "device_name": "Router",
                },
            ],
            CONF_INTERVAL: 30,
            CONF_DNS_SERVER: DEFAULT_DNS_SERVER,
        },
    )
    entry.add_to_hass(hass)

    call_count = 0

    async def _varying_update(target: dict) -> dict:
        """Return connected for the first call (ICMP), disconnected for the second (TCP)."""
        nonlocal call_count
        call_count += 1
        connected = call_count == 1
        return {
            "connected": connected,
            "latency": 3.0 if connected else None,
            "resolved_ip": "192.168.1.1",
            "mac_address": None,
        }

    with (
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_prepare_host",
            AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.connectivity_monitor.coordinator."
            "NetworkProbe.async_update_target",
            AsyncMock(side_effect=_varying_update),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.connectivity_monitor_router_overall")
    assert state is not None
    assert state.state == "Partially Connected"
    assert state.attributes["icon"] == "mdi:network-strength-2"
    services = state.attributes["monitored_services"]
    assert len(services) == 2
    connected_svcs = [s for s in services if s["status"] == "Connected"]
    disconnected_svcs = [s for s in services if s["status"] == "Disconnected"]
    assert len(connected_svcs) == 1
    assert len(disconnected_svcs) == 1
    assert connected_svcs[0]["protocol"] == PROTOCOL_ICMP
    assert disconnected_svcs[0]["protocol"] == PROTOCOL_TCP
