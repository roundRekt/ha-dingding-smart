"""叮叮智能 - 二进制传感器实体"""
import logging
from datetime import datetime

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, Event, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import (
    DOMAIN,
    DingDingCoordinator,
    EVENT_ALARM,
    EVENT_DOOR_CALL,
    PUSH_TYPE_PIR,
)
from .entity import DingDingEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
):
    """设置二进制传感器实体"""
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    devices = coordinator.devices

    entities = []

    for device in devices:
        uid = device.get("uid", "")
        name = device.get("name", f"设备 {uid}")

        entities.extend(
            [
                DoorbellCallSensor(coordinator, uid, name),
                MotionAlarmSensor(coordinator, uid, name),
            ]
        )

    async_add_entities(entities)


class DoorbellCallSensor(DingDingEntity, BinarySensorEntity):
    """门铃呼叫传感器"""

    def __init__(self, coordinator: DingDingCoordinator, uid: str, name: str):
        super().__init__(coordinator, uid, name)
        self._attr_unique_id = f"{DOMAIN}_{uid}_doorbell"
        self._attr_name = f"{name} 门铃呼叫"
        self._attr_icon = "mdi:doorbell"
        self._is_ringing = False
        self._last_call_time = None
        self._cancel_timer = None

    @property
    def is_on(self):
        """返回门铃是否正在呼叫"""
        return self._is_ringing

    @callback
    def _handle_door_call_event(self, event: Event):
        """收到门铃呼叫推送时触发 ON 脉冲，5秒后自动复位"""
        if event.data.get("uid") != self._uid:
            return
        self._is_ringing = True
        self._last_call_time = datetime.now()
        self.async_write_ha_state()

        if self._cancel_timer:
            self._cancel_timer.cancel()
        self._cancel_timer = self.hass.loop.call_later(5, self._auto_reset)

    @callback
    def _auto_reset(self):
        """自动恢复为未呼叫状态"""
        self._is_ringing = False
        self._cancel_timer = None
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_DOOR_CALL, self._handle_door_call_event)
        )

    async def async_will_remove_from_hass(self):
        if self._cancel_timer:
            self._cancel_timer.cancel()
            self._cancel_timer = None
        await super().async_will_remove_from_hass()

    @property
    def extra_state_attributes(self):
        attrs = {"uid": self._uid}
        if self._last_call_time:
            attrs["last_call_time"] = self._last_call_time.isoformat()
        return attrs


class MotionAlarmSensor(DingDingEntity, BinarySensorEntity):
    """门铃 PIR 移动侦测传感器（适配 HomeKit linked_motion_sensor）"""

    def __init__(self, coordinator: DingDingCoordinator, uid: str, name: str):
        super().__init__(coordinator, uid, name)
        self._attr_unique_id = f"{DOMAIN}_{uid}_motion"
        self._attr_name = f"{name} 移动侦测"
        self._attr_device_class = BinarySensorDeviceClass.MOTION
        self._motion_detected = False
        self._last_motion_time = None
        self._cancel_timer = None

    @property
    def is_on(self):
        """返回是否检测到移动"""
        return self._motion_detected

    @callback
    def _handle_alarm_event(self, event: Event):
        """收到 PIR 移动侦测报警时触发 ON，10秒后自动复位"""
        if event.data.get("uid") != self._uid:
            return
        if event.data.get("type") != PUSH_TYPE_PIR:
            return
        self._motion_detected = True
        self._last_motion_time = datetime.now()
        self.async_write_ha_state()

        if self._cancel_timer:
            self._cancel_timer.cancel()
        self._cancel_timer = self.hass.loop.call_later(10, self._auto_reset)

    @callback
    def _auto_reset(self):
        self._motion_detected = False
        self._cancel_timer = None
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_ALARM, self._handle_alarm_event)
        )

    async def async_will_remove_from_hass(self):
        if self._cancel_timer:
            self._cancel_timer.cancel()
            self._cancel_timer = None
        await super().async_will_remove_from_hass()

    @property
    def extra_state_attributes(self):
        attrs = {"uid": self._uid}
        if self._last_motion_time:
            attrs["last_motion_time"] = self._last_motion_time.isoformat()
        return attrs
