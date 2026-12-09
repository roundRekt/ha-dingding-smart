"""叮叮智能 - 门铃事件实体（自动适配 HomeKit linked_doorbell_sensor）"""
import logging

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DOMAIN, DingDingCoordinator, EVENT_DOOR_CALL
from .entity import DingDingEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """设置门铃事件实体"""
    coordinator: DingDingCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    devices = coordinator.devices

    entities = []
    for device in devices:
        uid = device.get("uid", "")
        name = device.get("name", f"设备 {uid}")
        if uid:
            entities.append(DingDingDoorbellEvent(coordinator, uid, name))

    async_add_entities(entities)


class DingDingDoorbellEvent(DingDingEntity, EventEntity):
    """门铃按响事件实体（HomeKit Bridge 会自动将其识别为 linked_doorbell_sensor）"""

    _attr_device_class = EventDeviceClass.DOORBELL
    _attr_event_types = ["ring"]

    def __init__(self, coordinator: DingDingCoordinator, uid: str, name: str) -> None:
        super().__init__(coordinator, uid, name)
        self._attr_unique_id = f"{DOMAIN}_{uid}_doorbell_event"
        self._attr_name = f"{name} 门铃按钮"
        self._attr_icon = "mdi:doorbell"

    @callback
    def _handle_door_call_event(self, event: Event) -> None:
        """收到门铃呼叫推送时触发标准 Home Assistant doorbell event"""
        if event.data.get("uid") != self._uid:
            return
        self._trigger_event(
            "ring",
            {
                "message": event.data.get("message", ""),
                "alert": event.data.get("alert", ""),
                "img_url": event.data.get("img_url", ""),
            },
        )
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_DOOR_CALL, self._handle_door_call_event)
        )
