"""Data update coordinator for the Zhida Charger integration."""

from __future__ import annotations

import logging
import random
import time
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import ZhidaApi, ZhidaError, ZhidaAuthError
from .const import (
    CHARGE_TYPE_FULL,
    CHARGE_TYPE_TIME_END,
    CHARGING_SCAN_RANGE_SECONDS,
    CODE_TO_REPEAT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    FAST_POLL_DURATION_SECONDS,
    FAST_POLL_INTERVAL_SECONDS,
    IDLE_SCAN_RANGE_MINUTES,
    REPEAT_TO_CODE,
    SETTLE_HOLD_SECONDS,
    SETTLE_MISMATCHES,
    SETTLE_TTL_SECONDS,
)
from .poll_guard import PollGuard, is_poll_blocked

_LOGGER = logging.getLogger(__name__)

SHARE_STATUS_NAMES = {
    "01": "未共享",
    "02": "共享中",
    "03": "临时下线",
}


class ZhidaCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll a Zhida charger and expose normalized helpers."""

    def __init__(self, hass: HomeAssistant, api: ZhidaApi, name: str) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{name}",
            update_interval=self._idle_interval(),
        )
        self.api = api
        self.pile_name = name
        self._h5_pile: dict[str, Any] = {}
        self._h5_stats: list[dict[str, Any]] = []
        self._h5_month: str = ""
        self._fast_until: float = 0.0
        self._poll_guard = PollGuard(hass, f"{DOMAIN}_{name}", name or "挚达充电桩")
        # field -> (期望值, hold 截止, TTL 截止, 连续不符次数)
        self._expected: dict[str, tuple[Any, float, float, int]] = {}

    @staticmethod
    def _idle_interval() -> timedelta:
        """空闲时 45~75 分钟随机。"""
        low, high = IDLE_SCAN_RANGE_MINUTES
        return timedelta(minutes=random.randint(low, high))

    @staticmethod
    def _charging_interval() -> timedelta:
        """充电中 30~60 秒随机。"""
        low, high = CHARGING_SCAN_RANGE_SECONDS
        return timedelta(seconds=random.randint(low, high))

    @staticmethod
    def _is_charging_data(data: dict[str, Any]) -> bool:
        text = " ".join(
            str(data.get(key) or "")
            for key in ("pileStatusDetailName", "pileStatusName", "workStatusName")
        )
        if any(word in text for word in ("未充电", "停止充电", "已停止")):
            return False
        return any(word in text for word in ("充电中", "正在充电", "充电状态"))

    def _start_fast_poll(self) -> None:
        """控制后短时 2 秒快轮，随后自动回到正常区间。"""
        if self._poll_guard.paused:
            return
        self._fast_until = time.monotonic() + FAST_POLL_DURATION_SECONDS
        self.update_interval = timedelta(seconds=FAST_POLL_INTERVAL_SECONDS)
        # update_interval 的 setter 不会重排已经注册的定时器，
        # 必须显式重排，否则快轮要等旧的长轮询定时器到期才生效。
        self._schedule_refresh()

    @staticmethod
    def _norm_time(value: Any) -> str:
        text = str(value or "").strip()
        if len(text) >= 5 and ":" in text:
            text = text[:5]
        return "00:00" if text in ("", "24:00") else text

    def _matches_expected(self, key: str, wanted: Any, data: dict[str, Any]) -> bool:
        if key == "charging":
            return bool(self._is_charging_data(data)) == bool(wanted)
        actual = data.get(key)
        if key in ("startChargeTime", "endChargeTime"):
            return self._norm_time(actual) == self._norm_time(wanted)
        if key == "onOff":
            return str(actual or "").upper() == str(wanted or "").upper()
        return str(actual) == str(wanted)

    def _write_expected(self, key: str, wanted: Any, data: dict[str, Any]) -> None:
        if key == "charging":
            status = "充电中" if wanted else "未充电"
            data["pileStatusDetailName"] = status
            data["pileStatusName"] = status
            data["workStatusName"] = status
        else:
            data[key] = wanted

    def _apply_expected(self, data: dict[str, Any]) -> dict[str, Any]:
        """Keep accepted control values until the cloud reports them.

        控制后立刻刷新经常拿到控制前的旧快照，直接写回会让卡片
        “变新值→闪回旧值→再变新值”。hold 窗口内保持乐观值，
        之后连续多次相反才认定设备未执行。
        """
        updated = dict(data or {})
        if not self._expected:
            return updated
        now = time.monotonic()
        for key, (wanted, hold_until, expiry, mismatches) in list(self._expected.items()):
            if self._matches_expected(key, wanted, updated):
                self._expected.pop(key, None)
                continue
            if now >= expiry:
                self._expected.pop(key, None)
                continue
            if now < hold_until:
                self._write_expected(key, wanted, updated)
                continue
            mismatches += 1
            if mismatches < SETTLE_MISMATCHES:
                self._write_expected(key, wanted, updated)
                self._expected[key] = (wanted, hold_until, expiry, mismatches)
            else:
                self._expected.pop(key, None)
        if not self._expected and self._fast_until:
            # 已确认后不再继续 2 秒快轮，下一次自动回到充电/空闲间隔。
            self._fast_until = 0.0
        return updated

    def _record_expected(self, updates: dict[str, Any]) -> None:
        now = time.monotonic()
        for key, wanted in updates.items():
            self._expected[key] = (
                wanted,
                now + SETTLE_HOLD_SECONDS,
                now + SETTLE_TTL_SECONDS,
                0,
            )

    def _publish_optimistic(self, updates: dict[str, Any]) -> dict[str, Any] | None:
        previous = self.data
        if previous is None:
            return None
        updated = dict(previous)
        for key, wanted in updates.items():
            self._write_expected(key, wanted, updated)
        self.async_set_updated_data(updated)
        return previous

    def _restore_optimistic(
        self,
        previous: dict[str, Any] | None,
        keys: tuple[str, ...],
    ) -> None:
        for key in keys:
            self._expected.pop(key, None)
        if previous is not None:
            self.async_set_updated_data(previous)

    async def _async_pause_poll(self, reason: Any) -> None:
        """拒绝/黑名单时停止自动轮询并推送告警。"""
        self._fast_until = 0.0
        self.update_interval = None
        await self._poll_guard.async_pause(reason)

    async def async_manual_refresh(self) -> None:
        """手动刷新：恢复轮询后再拉取一次。"""
        self._fast_until = 0.0
        self._poll_guard.reset()
        self.update_interval = self._idle_interval()
        await self.async_refresh()

    def _apply_next_interval(self, data: dict[str, Any] | None) -> None:
        if self._poll_guard.paused:
            self.update_interval = None
            return
        if time.monotonic() < self._fast_until:
            self.update_interval = timedelta(seconds=FAST_POLL_INTERVAL_SECONDS)
        elif data is not None and self._is_charging_data(data):
            self.update_interval = self._charging_interval()
        else:
            self.update_interval = self._idle_interval()

    async def _async_update_data(self) -> dict[str, Any]:
        if time.monotonic() >= self._fast_until and not self._poll_guard.paused:
            self.update_interval = self._idle_interval()
        try:
            data = await self.api.async_get_pile()
        except ZhidaAuthError as err:
            if is_poll_blocked(err):
                await self._async_pause_poll(err)
                raise UpdateFailed(f"挚达充电桩轮询已暂停: {err}") from err
            raise UpdateFailed(f"Authentication with Zhida cloud failed: {err}") from err
        except ZhidaError as err:
            if is_poll_blocked(err):
                await self._async_pause_poll(err)
                raise UpdateFailed(f"挚达充电桩轮询已暂停: {err}") from err
            raise UpdateFailed(f"Unable to update Zhida charger: {err}") from err

        # The 桩到家 H5 endpoints are a supplementary data source. They reuse the
        # same API client and token as the main charger API, so no second login
        # can invalidate the integration's session. A failure here must not make
        # the existing charger entities unavailable.
        try:
            pile = await self.api.async_get_h5_pile()
            month = dt_util.now().strftime("%Y-%m")
            stats = await self.api.async_get_h5_share_stats(month)
            self._h5_pile = pile
            self._h5_stats = stats
            self._h5_month = month
        except Exception as err:  # noqa: BLE001 - optional enrichment only
            if is_poll_blocked(err):
                await self._async_pause_poll(err)
                raise UpdateFailed(f"挚达充电桩轮询已暂停: {err}") from err
            _LOGGER.warning("Unable to refresh 桩到家 H5 data: %s", err)

        if self._poll_guard.paused:
            self._poll_guard.reset()
        data = self._apply_expected(data)
        self._apply_next_interval(data)
        return data

    @property
    def raw(self) -> dict[str, Any]:
        return self.data or {}

    @property
    def pile_code(self) -> str:
        return str(self.raw.get("pileCode") or self.api.pile_code or "")

    @property
    def display_name(self) -> str:
        return str(self.raw.get("pileName") or self.pile_name)

    @property
    def status_text(self) -> str:
        return str(
            self.raw.get("pileStatusDetailName")
            or self.raw.get("pileStatusName")
            or "未知"
        )

    @property
    def online(self) -> bool:
        value = str(self.raw.get("networkStatus") or "").upper()
        return value in ("Y", "1", "ON", "01", "TRUE")

    @property
    def reservation_on(self) -> bool:
        return str(self.raw.get("onOff") or "").upper() == "ON"

    @property
    def start_time(self) -> str:
        return str(self.raw.get("startChargeTime") or "22:00")

    @property
    def end_time(self) -> str:
        return str(self.raw.get("endChargeTime") or "08:00")

    @property
    def repeat(self) -> str:
        code = str(self.raw.get("repeatTypeCode") or "11")
        return CODE_TO_REPEAT.get(code, "daily")

    @property
    def charge_type(self) -> str:
        code = str(self.raw.get("chargeTypeCode") or "")
        if code == "01" or self.end_time in ("00:00", "24:00"):
            return "full"
        return "time"

    @property
    def is_charging(self) -> bool:
        text = " ".join(
            str(self.raw.get(key) or "")
            for key in ("pileStatusDetailName", "pileStatusName", "workStatusName")
        )
        if any(word in text for word in ("未充电", "停止充电", "已停止")):
            return False
        return any(word in text for word in ("充电中", "正在充电", "充电状态"))

    @property
    def soc(self) -> float | None:
        return _as_float(self.raw.get("soc"))

    @property
    def current_power(self) -> float | None:
        return _as_float(self.raw.get("currentP"))

    @property
    def current_voltage(self) -> float | None:
        return _as_float(self.raw.get("currentU"))

    @property
    def current_current(self) -> float | None:
        return _as_float(self.raw.get("currentI"))

    @property
    def energy(self) -> float | None:
        return _as_float(self.raw.get("energyVal"))

    @property
    def updated_at(self) -> str | None:
        value = self.raw.get("updateDate")
        return str(value) if value else None

    @property
    def share_status_code(self) -> str:
        return str(self._h5_pile.get("shareStatus") or "")

    @property
    def share_status_name(self) -> str:
        code = self.share_status_code
        if code:
            return SHARE_STATUS_NAMES.get(code, code)
        return "未知"

    @property
    def share_enabled(self) -> bool:
        return bool(self._h5_pile.get("isSharePile"))

    @property
    def h5_month(self) -> str:
        return self._h5_month

    @property
    def shared_month_energy(self) -> float:
        return round(sum(_as_float(item.get("chargeVal")) or 0.0 for item in self._h5_stats), 3)

    @property
    def shared_month_fee(self) -> float:
        return round(sum(_as_float(item.get("actPayFee")) or 0.0 for item in self._h5_stats), 2)

    @property
    def shared_month_count(self) -> int:
        return sum(int(_as_float(item.get("count")) or 0) for item in self._h5_stats)

    @property
    def shared_month_duration_min(self) -> int:
        return sum(int(_as_float(item.get("chargelong")) or 0) for item in self._h5_stats)

    @property
    def shared_month_last_day(self) -> str | None:
        days = sorted(
            str(item.get("chargeDay"))
            for item in self._h5_stats
            if item.get("chargeDay")
        )
        return days[-1] if days else None

    async def async_start_charging(self) -> None:
        updates = {"charging": True}
        self._record_expected(updates)
        previous = self._publish_optimistic(updates)
        try:
            await self.api.async_start_charging()
        except Exception:
            self._restore_optimistic(previous, tuple(updates))
            raise
        self._start_fast_poll()

    async def async_stop_charging(self) -> None:
        updates = {"charging": False}
        self._record_expected(updates)
        previous = self._publish_optimistic(updates)
        try:
            await self.api.async_stop_charging()
        except Exception:
            self._restore_optimistic(previous, tuple(updates))
            raise
        self._start_fast_poll()

    async def async_update_schedule(
        self,
        *,
        start_time: str | None = None,
        end_time: str | None = None,
        enabled: bool | None = None,
        repeat: str | None = None,
        charge_now: bool = False,
    ) -> str | None:
        start = start_time or self.start_time or "22:00"
        end = end_time if end_time is not None else (self.end_time or "08:00")
        end_value = "00:00" if end in ("", "24:00") else end
        turned_on = self.reservation_on if enabled is None else enabled
        repeat_value = repeat or self.repeat or "daily"
        repeat_code = REPEAT_TO_CODE.get(str(repeat_value), "11")
        updates = {
            "startChargeTime": start,
            "endChargeTime": end_value,
            "onOff": "ON" if turned_on else "OFF",
            "repeatTypeCode": repeat_code,
            "chargeTypeCode": (
                CHARGE_TYPE_FULL if end_value == "00:00" else CHARGE_TYPE_TIME_END
            ),
        }
        self._record_expected(updates)
        previous = self._publish_optimistic(updates)
        try:
            note = await self.api.async_set_schedule(
                start_time=start,
                end_time=end_value,
                enabled=turned_on,
                repeat=repeat_value,
                charge_now=charge_now,
            )
        except Exception:
            self._restore_optimistic(previous, tuple(updates))
            raise
        self._start_fast_poll()
        return note


def _as_float(value: Any) -> float | None:
    if value in (None, "", "--"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
