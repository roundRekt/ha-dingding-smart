"""叮叮智能 - 二进制传感器实体"""
import logging
from datetime import datetime, timedelta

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
    EVENT_DOOR_UNLOCK,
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

    # 为每个设备创建二进制传感器
    for device in devices:
        uid = device.get("uid", "")
        name = device.get("name", f"设备 {uid}")

        entities.extend(
            [
                DoorLockSensor(coordinator, uid, name),
                OutsideDoorUnlockSensor(coordinator, uid, name),
                DoorbellCallSensor(coordinator, uid, name),
                MotionAlarmSensor(coordinator, uid, name),
            ]
        )

    async_add_entities(entities)


class DoorLockSensor(DingDingEntity, BinarySensorEntity):
    """门内开锁状态传感器"""

    def __init__(self, coordinator: DingDingCoordinator, uid: str, name: str):
        super().__init__(coordinator, uid, name)
        self._attr_unique_id = f"{DOMAIN}_{uid}_door_lock"
        self._attr_name = f"{name} 门内开锁状态"
        self._attr_icon = "mdi:door-closed"
        self._is_unlocked = False
        self._last_unlock_time = None
        self._cancel_timer = None

    @property
    def is_on(self):
        """返回门内开锁状态（True表示门内开锁）"""
        return self._is_unlocked

    @callback
    def _handle_door_unlock_event(self, event: Event):
        """处理门内开锁事件"""
        event_uid = event.data.get("uid")
        method = event.data.get("method", "unknown")
        _LOGGER.info("门内开锁传感器收到事件: uid=%s, method=%s, self._uid=%s", event_uid, method, self._uid)
        
        if event_uid == self._uid:
            _LOGGER.info("门内开锁传感器UID匹配成功")
            
            # 只处理门内开锁事件
            if method == "inside_lock":
                _LOGGER.info("门内开锁传感器方法匹配成功: %s", method)
                self._is_unlocked = True
                self._last_unlock_time = datetime.now()
                
                _LOGGER.info(
                    "门内开锁状态更新: %s - 开锁",
                    self._name
                )
                self.async_write_ha_state()
                
                # 取消之前的定时器
                if self._cancel_timer:
                    self._cancel_timer.cancel()
                
                # 5秒后自动恢复为关闭状态
                self._cancel_timer = self.hass.loop.call_later(
                    5, 
                    self._auto_lock
                )

    @callback
    def _auto_lock(self):
        """自动恢复为关闭状态"""
        self._is_unlocked = False
        _LOGGER.info("门内开锁状态更新: %s - 自动恢复为关闭", self._name)
        self.async_write_ha_state()
        self._cancel_timer = None

    @callback
    def _handle_coordinator_update(self) -> None:
        """处理协调器更新"""
        self.async_write_ha_state()

    async def async_added_to_hass(self):
        """当实体添加到Home Assistant时"""
        await super().async_added_to_hass()
        # 监听开门事件
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_DOOR_UNLOCK, self._handle_door_unlock_event)
        )

    async def async_will_remove_from_hass(self):
        """当实体从Home Assistant移除时"""
        if self._cancel_timer:
            self._cancel_timer.cancel()
            self._cancel_timer = None
        await super().async_will_remove_from_hass()


class OutsideDoorUnlockSensor(DingDingEntity, BinarySensorEntity):
    """门外开门状态传感器"""

    def __init__(self, coordinator: DingDingCoordinator, uid: str, name: str):
        super().__init__(coordinator, uid, name)
        self._attr_unique_id = f"{DOMAIN}_{uid}_outside_door_unlock"
        self._attr_name = f"{name} 门外开锁状态"
        self._attr_icon = "mdi:door-open"
        self._is_unlocked = False
        self._last_unlock_time = None
        self._cancel_timer = None

    @property
    def is_on(self):
        """返回门外开门状态（True表示门外开锁）"""
        return self._is_unlocked

    @callback
    def _handle_door_unlock_event(self, event: Event):
        """处理门外开锁事件"""
        event_uid = event.data.get("uid")
        method = event.data.get("method", "unknown")
        _LOGGER.info("门外开锁传感器收到事件: uid=%s, method=%s, self._uid=%s", event_uid, method, self._uid)
        
        if event_uid == self._uid:
            _LOGGER.info("门外开锁传感器UID匹配成功")
            
            # 只处理门外开锁事件（指纹、密码）
            if method in ["fingerprint", "password"]:
                _LOGGER.info("门外开锁传感器方法匹配成功: %s", method)
                self._is_unlocked = True
                self._last_unlock_time = datetime.now()
                
                method_display = method
                if method == "fingerprint":
                    method_display = "指纹开锁"
                elif method == "password":
                    method_display = "密码开锁"
                
                _LOGGER.info(
                    "门外开门状态更新: %s - 开锁 (方法: %s)",
                    self._name,
                    method_display
                )
                self.async_write_ha_state()
                
                # 取消之前的定时器
                if self._cancel_timer:
                    self._cancel_timer.cancel()
                
                # 5秒后自动恢复为关闭状态
                self._cancel_timer = self.hass.loop.call_later(
                    5, 
                    self._auto_reset
                )

    @callback
    def _auto_reset(self):
        """自动恢复为关闭状态"""
        self._is_unlocked = False
        _LOGGER.info("门外开门状态更新: %s - 自动恢复为关闭", self._name)
        self.async_write_ha_state()
        self._cancel_timer = None

    @callback
    def _handle_coordinator_update(self) -> None:
        """处理协调器更新"""
        self.async_write_ha_state()

    async def async_added_to_hass(self):
        """当实体添加到Home Assistant时"""
        await super().async_added_to_hass()
        # 监听开锁事件
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_DOOR_UNLOCK, self._handle_door_unlock_event)
        )

    async def async_will_remove_from_hass(self):
        """当实体从Home Assistant移除时"""
        if self._cancel_timer:
            self._cancel_timer.cancel()
            self._cancel_timer = None
        await super().async_will_remove_from_hass()

    @property
    def extra_state_attributes(self):
        """获取额外属性"""
        attrs = {}
        device = self._get_device()
        if device:
            attrs["uid"] = device.get("uid")
            attrs["name"] = device.get("name")
            if self._last_unlock_time:
                attrs["last_unlock_time"] = self._last_unlock_time.isoformat()
            attrs["last_unlock_method"] = device.get("last_unlock_method", "unknown")
        return attrs


class DoorbellCallSensor(DingDingEntity, BinarySensorEntity):
    """门铃呼叫传感器（适配 HomeKit linked_doorbell_sensor）"""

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
