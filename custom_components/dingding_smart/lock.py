"""叮叮智能 - 门锁实体"""
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from homeassistant.components.lock import LockEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, Event, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import (
    DOMAIN,
    DingDingCoordinator,
    EVENT_DOOR_CALL,
    EVENT_DOOR_UNLOCK,
)
from .entity import DingDingEntity

_LOGGER = logging.getLogger(__name__)

# 伪开锁武装有效期 & 真实开锁后自动恢复已锁定的延迟时间（秒）
AUTO_LOCK_DELAY = 60
# 门铃按响后的唤醒在线窗口（秒）：此窗口内点开锁直接尝试通道A立刻开门
DOORBELL_WAKE_WINDOW = 60


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """设置门锁实体"""
    coordinator: DingDingCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    devices = coordinator.devices

    entities = []

    for device in devices:
        uid = device.get("uid", "")
        name = device.get("name", f"设备 {uid}")
        entities.append(DingDingLock(coordinator, uid, name))

    if not entities:
        _LOGGER.warning("未找到设备，未创建门锁实体")

    async_add_entities(entities)


class DingDingLock(DingDingEntity, LockEntity):
    """叮叮智能门锁实体"""

    def __init__(self, coordinator: DingDingCoordinator, uid: str, name: str) -> None:
        """初始化门锁实体"""
        super().__init__(coordinator, uid, name)
        self._attr_unique_id = f"{DOMAIN}_{uid}_lock"
        self._attr_name = f"{name} 门锁"
        self._is_locked = True
        self._armed_for_doorbell = False
        self._armed_until: Optional[datetime] = None
        self._unlocking_via_doorbell = False
        self._last_door_call_time: Optional[datetime] = None
        self._muted_share_groups: List[Dict[str, Any]] = []
        self._share_mute_lock = asyncio.Lock()
        self._last_unlock_time: Optional[datetime] = None
        self._last_unlock_method: Optional[str] = None
        self._last_unlock_message: Optional[str] = None
        self._last_unlock_alert: Optional[str] = None
        self._cancel_timer = None

    @property
    def is_locked(self) -> bool:
        """返回门锁是否已锁定"""
        return self._is_locked

    @callback
    def _handle_door_unlock_event(self, event: Event) -> None:
        """处理开门事件"""
        event_uid = event.data.get("uid")
        if event_uid != self._uid:
            return

        method = event.data.get("method", "unknown")
        message = event.data.get("message", "")
        alert = event.data.get("alert", "")

        method_map = {
            "fingerprint": "指纹开锁",
            "password": "密码开锁",
            "inside_lock": "门内开锁",
            "lock": "门锁开锁",
        }
        method_display = method_map.get(method, method)

        _LOGGER.info(
            "门锁 %s 收到开锁事件: method=%s (%s), message=%s, alert=%s",
            self._name,
            method,
            method_display,
            message,
            alert,
        )

        self._is_locked = False
        self._armed_for_doorbell = False
        self._armed_until = None
        self._last_unlock_time = datetime.now()
        self._last_unlock_method = method_display
        self._last_unlock_message = message
        self._last_unlock_alert = alert
        self.async_write_ha_state()

        # 若此前处于伪开锁静音家人通知状态，真实开门后立即恢复
        if self._muted_share_groups:
            self.hass.async_create_task(self._restore_share_alarm_push())

        # 取消之前的自动锁定定时器
        if self._cancel_timer:
            self._cancel_timer.cancel()

        # 60秒后自动恢复为已锁定状态
        self._cancel_timer = self.hass.loop.call_later(AUTO_LOCK_DELAY, self._auto_lock)

    async def _mute_share_alarm_push(self) -> None:
        """禁用该设备所有共享家人的报警/门铃通知权限"""
        async with self._share_mute_lock:
            if self._muted_share_groups or not self._armed_for_doorbell:
                return
            snapshots = await self.coordinator.api.disable_device_share_alarm_push(self._uid)
            if snapshots:
                if self._armed_for_doorbell:
                    self._muted_share_groups = snapshots
                    self.async_write_ha_state()
                else:
                    # 禁用完成时若伪开锁已被取消，立即恢复
                    await self.coordinator.api.restore_device_share_alarm_push(snapshots)

    async def _restore_share_alarm_push(self) -> None:
        """恢复被临时禁用的共享家人报警/门铃通知权限"""
        async with self._share_mute_lock:
            if not self._muted_share_groups:
                return
            snapshots = self._muted_share_groups
            self._muted_share_groups = []
            self.async_write_ha_state()
            ok = await self.coordinator.api.restore_device_share_alarm_push(snapshots)
            if not ok:
                _LOGGER.warning("门锁 %s 部分共享分组恢复报警通知失败，请检查日志", self._name)

    @callback
    def _handle_door_call_event(self, event: Event) -> None:
        """处理门铃呼叫事件：记录唤醒时间；若处于伪开锁有效期内，则通过通道A自动开锁"""
        event_uid = event.data.get("uid")
        if event_uid != self._uid:
            return

        self._last_door_call_time = datetime.now()

        if not self._armed_for_doorbell:
            return

        if self._unlocking_via_doorbell:
            _LOGGER.debug("门锁 %s 正在执行门铃自动开锁，忽略重复呼叫事件", self._name)
            return

        _LOGGER.info(
            "门锁 %s 在伪开锁有效期内收到门铃呼叫，立即通过通道A自动开锁",
            self._name,
        )
        self._armed_for_doorbell = False
        self._armed_until = None
        self._unlocking_via_doorbell = True
        self.async_write_ha_state()

        self.hass.async_create_task(self._execute_channel_a_unlock())

    async def _execute_channel_a_unlock(self) -> None:
        """通过通道A (IVIEWSAVAPIs TLS:11201) 执行远程开锁"""
        try:
            ok, msg = await self.coordinator.api.unlock_device_via_iot(self._uid)
            if ok:
                _LOGGER.info("门锁 %s 门铃触发通道A自动开锁成功: %s", self._name, msg)
                self._is_locked = False
                self._last_door_call_time = None
                self._last_unlock_time = datetime.now()
                self._last_unlock_method = "门铃自动开锁 (通道A)"
                self._last_unlock_message = msg
                self._last_unlock_alert = "门铃唤醒自动开锁"
                if self._cancel_timer:
                    self._cancel_timer.cancel()
                self._cancel_timer = self.hass.loop.call_later(
                    AUTO_LOCK_DELAY, self._auto_lock
                )
            else:
                _LOGGER.error("门锁 %s 门铃触发通道A自动开锁失败: %s", self._name, msg)
                if self._cancel_timer:
                    self._cancel_timer.cancel()
                    self._cancel_timer = None
                self._is_locked = True
        finally:
            self._unlocking_via_doorbell = False
            self.async_write_ha_state()
            await self._restore_share_alarm_push()

    @callback
    def _auto_lock(self) -> None:
        """自动恢复为已锁定状态"""
        was_armed = self._armed_for_doorbell
        self._is_locked = True
        self._armed_for_doorbell = False
        self._armed_until = None
        self._cancel_timer = None
        if was_armed:
            _LOGGER.info("门锁 %s 伪开锁状态已超时（%d秒内未收到门铃），自动恢复为已锁定", self._name, AUTO_LOCK_DELAY)
        else:
            _LOGGER.info("门锁 %s 状态已自动恢复为已锁定", self._name)
        self.async_write_ha_state()
        if self._muted_share_groups:
            self.hass.async_create_task(self._restore_share_alarm_push())

    @callback
    def _handle_coordinator_update(self) -> None:
        """处理协调器更新"""
        self.async_write_ha_state()

    async def async_lock(self, **kwargs: Any) -> None:
        """上锁门锁（同时取消伪开锁等待状态并恢复家人报警通知）"""
        if self._cancel_timer:
            self._cancel_timer.cancel()
            self._cancel_timer = None
        self._is_locked = True
        self._armed_for_doorbell = False
        self._armed_until = None
        _LOGGER.info("门锁 %s 手动设置为已锁定状态", self._name)
        self.async_write_ha_state()
        await self._restore_share_alarm_push()

    async def _enter_armed_pseudo_unlock(self) -> None:
        """进入 60 秒伪开锁状态并临时禁用共享家人报警通知"""
        if self._cancel_timer:
            self._cancel_timer.cancel()

        self._is_locked = False
        self._armed_for_doorbell = True
        self._armed_until = datetime.now() + timedelta(seconds=AUTO_LOCK_DELAY)
        self._cancel_timer = self.hass.loop.call_later(AUTO_LOCK_DELAY, self._auto_lock)

        _LOGGER.info(
            "门锁 %s 进入伪开锁状态（%d秒内收到门铃事件将通过通道A自动开锁，并临时禁用共享家人报警通知）",
            self._name,
            AUTO_LOCK_DELAY,
        )
        self.async_write_ha_state()
        await self._mute_share_alarm_push()

    async def async_unlock(self, **kwargs: Any) -> None:
        """开锁：若 60 秒内刚按过门铃则直接尝试通道A立刻开门，否则（或离线失败时）进入 60 秒伪开锁状态"""
        now = datetime.now()
        recently_called = (
            self._last_door_call_time is not None
            and (now - self._last_door_call_time).total_seconds() <= DOORBELL_WAKE_WINDOW
        )

        if recently_called and not self._unlocking_via_doorbell:
            _LOGGER.info(
                "门锁 %s 距上次门铃呼叫在 %d 秒内，直接通过通道A尝试立即远程开锁",
                self._name,
                DOORBELL_WAKE_WINDOW,
            )
            self._unlocking_via_doorbell = True
            self._is_locked = False
            self.async_write_ha_state()
            try:
                ok, msg = await self.coordinator.api.unlock_device_via_iot(
                    self._uid, max_retries=2, retry_delay=0.8
                )
            finally:
                self._unlocking_via_doorbell = False

            if ok:
                _LOGGER.info("门锁 %s 门铃唤醒窗口内通道A直接开锁成功: %s", self._name, msg)
                self._last_door_call_time = None
                self._armed_for_doorbell = False
                self._armed_until = None
                self._is_locked = False
                self._last_unlock_time = datetime.now()
                self._last_unlock_method = "门铃唤醒远程开锁 (通道A)"
                self._last_unlock_message = msg
                self._last_unlock_alert = "快捷控制远程开锁"
                if self._cancel_timer:
                    self._cancel_timer.cancel()
                self._cancel_timer = self.hass.loop.call_later(
                    AUTO_LOCK_DELAY, self._auto_lock
                )
                self.async_write_ha_state()
                await self._restore_share_alarm_push()
                return

            _LOGGER.warning(
                "门锁 %s 门铃唤醒窗口内通道A直接开锁失败 (%s)，自动降级为 %d 秒伪开锁状态等待再次按门铃",
                self._name,
                msg,
                AUTO_LOCK_DELAY,
            )

        await self._enter_armed_pseudo_unlock()

    async def async_open(self, **kwargs: Any) -> None:
        """打开门锁"""
        await self.async_unlock(**kwargs)

    async def async_added_to_hass(self) -> None:
        """当实体添加到Home Assistant时注册事件监听"""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_DOOR_UNLOCK, self._handle_door_unlock_event)
        )
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_DOOR_CALL, self._handle_door_call_event)
        )

    async def async_will_remove_from_hass(self) -> None:
        """当实体从Home Assistant移除时清理定时器并恢复家人报警通知"""
        if self._cancel_timer:
            self._cancel_timer.cancel()
            self._cancel_timer = None
        self._armed_for_doorbell = False
        self._armed_until = None
        await self._restore_share_alarm_push()
        await super().async_will_remove_from_hass()

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        """获取门锁额外属性"""
        device = self._get_device()
        attrs: Dict[str, Any] = {
            "uid": self._uid,
            "device_id": device.get("id"),
            "battery": device.get("battery"),
            "wifi_signal": device.get("rssi"),
            "current_version": device.get("current_version"),
            "online_type": device.get("online_type"),
            "armed_for_doorbell": self._armed_for_doorbell,
            "share_alarm_push_muted": bool(self._muted_share_groups),
        }
        if self._armed_until:
            attrs["armed_until"] = self._armed_until.isoformat()
        if self._last_unlock_time:
            attrs["last_unlock_time"] = self._last_unlock_time.isoformat()
        if self._last_unlock_method:
            attrs["last_unlock_method"] = self._last_unlock_method
        if self._last_unlock_message:
            attrs["last_unlock_message"] = self._last_unlock_message
        if self._last_unlock_alert:
            attrs["last_unlock_alert"] = self._last_unlock_alert
        return attrs
