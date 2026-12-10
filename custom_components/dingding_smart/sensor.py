"""叮叮智能 - 传感器实体"""
import logging

from homeassistant.components.sensor import SensorEntity, SensorDeviceClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
)
from homeassistant.core import HomeAssistant, Event
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import (
    DOMAIN,
    DingDingCoordinator,
    EVENT_ALARM,
    EVENT_DOOR_CALL,
    EVENT_DOOR_OFFLINE,
    EVENT_DOOR_ONLINE,
    EVENT_DOOR_UNLOCK,
)
from .entity import DingDingEntity
from .lock import UNLOCK_METHOD_NAMES

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
):
    """设置传感器实体"""
    coordinator: DingDingCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    devices = coordinator.devices

    entities = []

    for device in devices:
        uid = device.get("uid", "")
        name = device.get("name", f"设备 {uid}")

        entities.extend(
            [
                LastUnlockSensor(coordinator, uid, name),
                DeviceStatusSensor(coordinator, uid, name),
                DeviceBatterySensor(coordinator, uid, name),
                DeviceWifiSignalSensor(coordinator, uid, name),
            ]
        )

    if not entities:
        _LOGGER.warning("未找到设备，未创建传感器")

    async_add_entities(entities)

    def handle_unlock_event(event: Event):
        """处理开门事件并延迟刷新设备电量/信号"""
        coordinator.update_unlock_event(event.data)
        coordinator.schedule_refresh()

    def handle_online_event(event: Event):
        """处理设备上线/门铃唤醒事件并延迟刷新设备电量/信号"""
        uid = event.data.get("uid")
        if uid:
            coordinator.update_device_online_type(uid, 21)
        coordinator.schedule_refresh()

    def handle_offline_event(event: Event):
        """处理设备离线/休眠事件"""
        uid = event.data.get("uid")
        if uid:
            coordinator.update_device_online_type(uid, 20)

    def handle_alarm_event(event: Event):
        """处理报警/低电量事件并延迟刷新设备电量"""
        coordinator.schedule_refresh()

    entry.async_on_unload(
        hass.bus.async_listen(EVENT_DOOR_UNLOCK, handle_unlock_event)
    )
    entry.async_on_unload(
        hass.bus.async_listen(EVENT_DOOR_ONLINE, handle_online_event)
    )
    entry.async_on_unload(
        hass.bus.async_listen(EVENT_DOOR_CALL, handle_online_event)
    )
    entry.async_on_unload(
        hass.bus.async_listen(EVENT_DOOR_OFFLINE, handle_offline_event)
    )
    entry.async_on_unload(
        hass.bus.async_listen(EVENT_ALARM, handle_alarm_event)
    )


class LastUnlockSensor(DingDingEntity, SensorEntity):
    """最新开门事件传感器"""

    def __init__(self, coordinator: DingDingCoordinator, uid: str, name: str):
        super().__init__(coordinator, uid, name)
        self._attr_unique_id = f"{DOMAIN}_{uid}_last_unlock"
        self._attr_name = f"{name} 最新开门"
        self._attr_icon = "mdi:door-open"

    @property
    def native_value(self):
        """获取传感器值"""
        event = self.coordinator.last_unlock_events.get(self._uid)
        if event:
            method = event.get("method", "unknown")
            method_display = UNLOCK_METHOD_NAMES.get(method, method)
            message = event.get("message", "")
            return f"{method_display}: {message}" if message else method_display
        return "无记录"

    @property
    def extra_state_attributes(self):
        """获取额外属性"""
        event = self.coordinator.last_unlock_events.get(self._uid)
        if event:
            return {
                "method": event.get("method"),
                "message": event.get("message"),
                "alert": event.get("alert"),
                "name": event.get("name"),
            }
        return {}


class DeviceStatusSensor(DingDingEntity, SensorEntity):
    """设备状态传感器（聚合在线状态、固件版本与最后上报时间）"""

    def __init__(self, coordinator: DingDingCoordinator, uid: str, name: str):
        super().__init__(coordinator, uid, name)
        self._attr_unique_id = f"{DOMAIN}_{uid}_status"
        self._attr_name = f"{name} 状态"
        self._attr_icon = "mdi:check-circle"

    @property
    def native_value(self):
        """获取传感器值"""
        device = self._get_device()
        if device:
            return "在线" if device.get("online_type") == 21 else "离线/休眠"
        return "离线"

    @property
    def extra_state_attributes(self):
        """获取额外属性"""
        device = self._get_device()
        if device:
            current_ver = device.get("current_version")
            latest_ver = device.get("latest_version")
            return {
                "uid": device.get("uid"),
                "product": device.get("product"),
                "online_type": device.get("online_type"),
                "last_update_time": device.get("dev_update_time"),
                "current_version": current_ver,
                "latest_version": latest_ver,
                "update_available": bool(current_ver and latest_ver and current_ver != latest_ver),
            }
        return {}


class DeviceBatterySensor(DingDingEntity, SensorEntity):
    """设备电池电量传感器"""

    def __init__(self, coordinator: DingDingCoordinator, uid: str, name: str):
        super().__init__(coordinator, uid, name)
        self._attr_unique_id = f"{DOMAIN}_{uid}_battery"
        self._attr_name = f"{name} 电池电量"
        self._attr_icon = "mdi:battery"
        self._attr_native_unit_of_measurement = PERCENTAGE
        self._attr_device_class = SensorDeviceClass.BATTERY

    @property
    def native_value(self):
        """获取传感器值"""
        device = self._get_device()
        if device:
            return device.get("battery")
        return None

    @property
    def extra_state_attributes(self):
        """获取额外属性"""
        device = self._get_device()
        if device:
            attrs = {"last_update_time": device.get("dev_update_time")}
            battery2 = device.get("battery2")
            if battery2 is not None and battery2 >= 0:
                attrs["battery2"] = battery2
            return attrs
        return {}


class DeviceWifiSignalSensor(DingDingEntity, SensorEntity):
    """设备WiFi信号传感器"""

    def __init__(self, coordinator: DingDingCoordinator, uid: str, name: str):
        super().__init__(coordinator, uid, name)
        self._attr_unique_id = f"{DOMAIN}_{uid}_wifi_signal"
        self._attr_name = f"{name} WiFi信号"
        self._attr_icon = "mdi:wifi"
        self._attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
        self._attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH

    @property
    def native_value(self):
        """获取传感器值"""
        device = self._get_device()
        if device:
            return device.get("rssi")
        return None

    @property
    def extra_state_attributes(self):
        """获取额外属性"""
        device = self._get_device()
        if device:
            rssi = device.get("rssi", 0)
            if rssi > -50:
                signal_quality = "优秀"
            elif rssi > -60:
                signal_quality = "良好"
            elif rssi > -70:
                signal_quality = "一般"
            else:
                signal_quality = "较差"

            return {
                "rssi": rssi,
                "signal_quality": signal_quality,
            }
        return {}
