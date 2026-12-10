"""叮叮智能 - 可视门铃抓拍摄像头实体（适配 HomeKit 可视门铃规范）"""
import asyncio
import io
import logging
import os
import tempfile
from datetime import datetime
from typing import Any, Dict, Optional

from PIL import Image

from homeassistant.components.camera import Camera
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import (
    DOMAIN,
    DingDingCoordinator,
    EVENT_ALARM,
    EVENT_DOOR_CALL,
    EVENT_DOOR_UNLOCK,
    decode_image_url,
)
from .entity import DingDingEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """设置门铃摄像头实体"""
    coordinator: DingDingCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    devices = coordinator.devices

    entities = []
    for device in devices:
        uid = device.get("uid", "")
        name = device.get("name", f"设备 {uid}")
        if uid:
            entities.append(DingDingCamera(coordinator, uid, name))

    if not entities:
        _LOGGER.warning("未找到设备，未创建门铃摄像头实体")

    async_add_entities(entities)


class DingDingCamera(DingDingEntity, Camera):
    """叮叮智能门铃抓拍摄像头实体

    说明：
    - 适配 HomeKit 可视门铃规范：提供 `async_camera_image` 实时返回最新抓拍 JPEG，
      并提供基于最新抓拍图的 `stream_source`（循环静态帧），避免苹果家庭 App 点开画面报错。
    - 配合 `binary_sensor.<name>_doorbell` 作为 HomeKit `linked_doorbell_sensor` 使用，
      即可在 iPhone / Apple TV / HomePod 上触发标准 HomeKit 可视门铃弹窗与响铃。
    """

    def __init__(self, coordinator: DingDingCoordinator, uid: str, name: str) -> None:
        DingDingEntity.__init__(self, coordinator, uid, name)
        Camera.__init__(self)
        self._attr_unique_id = f"{DOMAIN}_{uid}_camera"
        self._attr_name = f"{name} 门铃画面"
        self._attr_icon = "mdi:doorbell-video"
        self._attr_is_streaming = False
        self._attr_motion_detection_enabled = False
        self.content_type = "image/jpeg"

        self._last_image: Optional[bytes] = None
        self._last_snapshot_url: Optional[str] = None
        self._last_snapshot_time: Optional[str] = None
        self._last_snapshot_source: Optional[str] = None
        self._snapshot_path = os.path.join(
            tempfile.gettempdir(), f"{DOMAIN}_{uid}_snapshot.jpg"
        )
        self._fetch_lock = asyncio.Lock()

    async def async_added_to_hass(self) -> None:
        """实体加载时注册事件监听并拉取最新一张抓拍图"""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_DOOR_CALL, self._handle_snapshot_event)
        )
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_DOOR_UNLOCK, self._handle_snapshot_event)
        )
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_ALARM, self._handle_snapshot_event)
        )
        # 启动后异步预加载最新抓拍图
        self.hass.async_create_task(self._async_refresh_snapshot(source="init"))

    @callback
    def _handle_snapshot_event(self, event: Event) -> None:
        """收到门铃呼叫/开门/报警事件时刷新抓拍图"""
        if event.data.get("uid") != self._uid:
            return
        img_url = event.data.get("img_url") or ""
        self.hass.async_create_task(
            self._async_refresh_on_event(
                direct_url=img_url,
                source=event.event_type,
            )
        )

    async def _async_refresh_on_event(
        self, direct_url: str = "", source: str = "event"
    ) -> None:
        """事件触发时优先拉取推送直链，并延迟补拉云端最新抓拍（应对门锁异步上传 OSS 延迟）"""
        prev_url = self._last_snapshot_url
        if direct_url:
            ok = await self._async_download_and_cache(
                direct_url,
                snapshot_time=datetime.now().isoformat(),
                source=f"{source}_push",
            )
            if ok:
                return

        # 门锁上传抓拍到 OSS 可能有 2~5 秒延迟，最多尝试两次刷新
        for delay in (2.5, 4.0):
            await asyncio.sleep(delay)
            await self._async_refresh_snapshot(source=source)
            if self._last_snapshot_url and self._last_snapshot_url != prev_url:
                return

    async def _async_refresh_snapshot(self, source: str = "poll") -> Optional[bytes]:
        """从云端最新事件记录或设备信息拉取并缓存最新抓拍图"""
        async with self._fetch_lock:
            # 1. 优先拉取最新事件记录（即使设备列表 img 为空也能拿到最新抓拍）
            event_info = await self.coordinator.api.get_latest_event_snapshot(self._uid)
            if event_info and event_info.get("img_url"):
                ok = await self._async_download_and_cache(
                    event_info["img_url"],
                    snapshot_time=event_info.get("time"),
                    source=f"{source}_event_record",
                )
                if ok:
                    return self._last_image

            # 2. 兜底使用设备列表中的 img 字段
            device = self._get_device()
            raw_img = device.get("img", "") if device else ""
            fallback_url = decode_image_url(raw_img)
            if fallback_url:
                await self._async_download_and_cache(
                    fallback_url,
                    snapshot_time=device.get("dev_update_time"),
                    source=f"{source}_device_img",
                )

            return self._last_image

    async def _async_download_and_cache(
        self,
        url: str,
        snapshot_time: Optional[str] = None,
        source: str = "unknown",
    ) -> bool:
        """下载 JPEG 抓拍图并写入内存与临时文件"""
        if not url:
            return False

        # 若 URL 未变化且已有缓存图片，跳过重复下载
        if url == self._last_snapshot_url and self._last_image:
            return True

        data = await self.coordinator.api.fetch_image_bytes(url)
        if not data:
            return False

        orientation = self._get_orientation()
        data = await self.hass.async_add_executor_job(
            self._process_image_bytes, data, orientation
        )

        self._last_image = data
        self._last_snapshot_url = url
        self._last_snapshot_time = snapshot_time or datetime.now().isoformat()
        self._last_snapshot_source = source

        # 原子写入临时文件，供 HomeKit 点开视频卡片时循环展示最新抓拍
        await self.hass.async_add_executor_job(self._write_snapshot_file, data)
        self.async_write_ha_state()
        _LOGGER.debug(
            "门铃 %s 抓拍图已更新 (%d bytes, orientation=%d, source=%s)",
            self._name,
            len(data),
            orientation,
            source,
        )
        return True

    def _get_orientation(self) -> int:
        """获取设备上报的画面旋转角度（顺时针，如 90/180/270）"""
        device = self._get_device()
        if not device:
            return 0
        try:
            return int(device.get("orientation") or 0) % 360
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _process_image_bytes(data: bytes, clockwise_degrees: int) -> bytes:
        """按设备 orientation 顺时针旋转并居中裁剪为 1:1 正方形（适配 iOS 通知附图与 HomeKit）"""
        deg = clockwise_degrees % 360
        try:
            with Image.open(io.BytesIO(data)) as img:
                if deg == 90:
                    processed = img.transpose(Image.Transpose.ROTATE_270)
                elif deg == 180:
                    processed = img.transpose(Image.Transpose.ROTATE_180)
                elif deg == 270:
                    processed = img.transpose(Image.Transpose.ROTATE_90)
                elif deg != 0:
                    processed = img.rotate(-deg, expand=True)
                else:
                    processed = img

                w, h = processed.size
                target_ratio = 1.0
                if w > 0 and h > 0:
                    cur_ratio = w / h
                    if cur_ratio < target_ratio:
                        new_h = max(1, int(round(w / target_ratio)))
                        top = (h - new_h) // 2
                        processed = processed.crop((0, top, w, top + new_h))
                    elif cur_ratio > target_ratio:
                        new_w = max(1, int(round(h * target_ratio)))
                        left = (w - new_w) // 2
                        processed = processed.crop((left, 0, left + new_w, h))

                out = io.BytesIO()
                processed.convert("RGB").save(out, format="JPEG", quality=90)
                return out.getvalue()
        except Exception as err:
            _LOGGER.warning("处理门铃抓拍图失败 (orientation=%d): %s", deg, err)
            return data

    def _write_snapshot_file(self, data: bytes) -> None:
        """原子写入本地抓拍缓存文件"""
        tmp_path = f"{self._snapshot_path}.tmp"
        try:
            with open(tmp_path, "wb") as fp:
                fp.write(data)
            os.replace(tmp_path, self._snapshot_path)
        except OSError as err:
            _LOGGER.warning("写入门铃抓拍缓存文件失败: %s", err)

    async def async_camera_image(
        self, width: Optional[int] = None, height: Optional[int] = None
    ) -> Optional[bytes]:
        """返回最新抓拍图 JPEG 字节（HA 卡片与 HomeKit 快照均调用此方法）"""
        if self._last_image is None:
            await self._async_refresh_snapshot(source="on_demand")
        return self._last_image

    async def stream_source(self) -> Optional[str]:
        """为 HomeKit 提供基于最新抓拍图的静态循环流源，避免点开视频页报错"""
        if self._last_image is None:
            await self._async_refresh_snapshot(source="stream_fallback")
        if os.path.exists(self._snapshot_path):
            return f"-loop 1 -re -framerate 1 -i {self._snapshot_path}"
        return None

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        """返回抓拍相关属性"""
        return {
            "uid": self._uid,
            "orientation": self._get_orientation(),
            "snapshot_time": self._last_snapshot_time,
            "snapshot_source": self._last_snapshot_source,
            "has_snapshot": self._last_image is not None,
        }
