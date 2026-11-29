"""观测起止时间的解析与按日拆分。

只负责纯领域计算，不读写数据仓库，便于迁移服务和测试复用。

约定：
- 内部统一使用 ``YYYY-MM-DD HH:MM`` 表示带日期的分钟精度时刻。
- 区间采用半开区间 ``[start, end)``：结束边界那一刻不计入分钟数，
  因此跨午夜时落在 00:00 的边界分钟不会被前后两天重复计入。
- 只有能从文本和观测日期里反推出完整日期的记录才会生成区间；
  反推不出来的历史文本返回原因，由调用方保留原文供查看，
  绝不默认使用当天日期。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re
from typing import Any

_DATETIME_PATTERN = re.compile(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{1,2}):(\d{2})")
_TIME_PATTERN = re.compile(r"(\d{1,2}):(\d{2})")
_DATE_PATTERN = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})\s*$")


@dataclass(frozen=True)
class TimeInterval:
    """带日期的可复算区间。"""

    start: str
    end: str

    def as_datetimes(self) -> tuple[datetime, datetime]:
        return _parse_dt(self.start), _parse_dt(self.end)

    @property
    def total_minutes(self) -> int:
        start, end = self.as_datetimes()
        return int((end - start).total_seconds() // 60)


@dataclass(frozen=True)
class DailySegment:
    """区间按午夜切出的单日片段，半开区间，分钟数可直接累加。"""

    date: str
    start: str
    end: str
    minutes: int


@dataclass(frozen=True)
class ParseOutcome:
    interval: TimeInterval | None
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.interval is not None


def _parse_dt(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M")


def _format_dt(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M")


def _find_datetime(text: str) -> datetime | None:
    match = _DATETIME_PATTERN.search(text or "")
    if not match:
        return None
    year, month, day, hour, minute = (int(part) for part in match.groups())
    try:
        return datetime(year, month, day, hour, minute)
    except ValueError:
        return None


def _find_time(text: str) -> tuple[int, int] | None:
    match = _TIME_PATTERN.search(text or "")
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def _parse_anchor_date(raw: Any) -> date | None:
    if raw is None:
        return None
    text = str(raw).strip()
    match = _DATE_PATTERN.match(text)
    if not match:
        return None
    year, month, day = (int(part) for part in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_observation_interval(raw_text: Any, observation_date: Any = None) -> ParseOutcome:
    """把旧版单一起止时间文本解析成带日期的区间。

    支持两类可复算输入：
    1. 含完整日期时间的文本，如 ``2026-11-20 23:55 至 2026-11-21 00:05``；
    2. 只有时分的旧页面文本，如 ``23:55-00:05``，配合观测日期锚定首日，
       结束时刻不早于开始时刻时顺延到次日，自然支持跨午夜。

    纯日期（``2026-09-01``）或自由文本无法反推出具体时刻，返回失败原因，
    调用方必须保留原文且不得假定当天。
    """
    text = str(raw_text or "").strip()
    if not text:
        return ParseOutcome(None, "起止时间为空")

    start_dt = _find_datetime(text)
    if start_dt is not None:
        second = list(_DATETIME_PATTERN.finditer(text))
        end_dt = _parse_dt(second[1].group(0).replace("T", " ")) if len(second) > 1 else None
        if end_dt is None:
            return ParseOutcome(None, "缺少带日期的结束时刻")
        if end_dt <= start_dt:
            return ParseOutcome(None, "结束时刻必须晚于开始时刻")
        return ParseOutcome(TimeInterval(_format_dt(start_dt), _format_dt(end_dt)))

    anchor = _parse_anchor_date(observation_date)
    time_matches = list(_TIME_PATTERN.finditer(text))
    if anchor is not None and len(time_matches) >= 2:
        start_hour, start_minute = (int(value) for value in time_matches[0].groups())
        end_hour, end_minute = (int(value) for value in time_matches[1].groups())
        if max(start_hour, end_hour) > 23 or max(start_minute, end_minute) > 59:
            return ParseOutcome(None, "时刻超出合法范围")
        start_dt = datetime(anchor.year, anchor.month, anchor.day, start_hour, start_minute)
        end_dt = datetime(anchor.year, anchor.month, anchor.day, end_hour, end_minute)
        if end_dt <= start_dt:
            end_dt += timedelta(days=1)
        return ParseOutcome(TimeInterval(_format_dt(start_dt), _format_dt(end_dt)))

    if _DATE_PATTERN.match(text):
        return ParseOutcome(None, "仅含日期，缺少具体起止时刻")
    if anchor is None and time_matches:
        return ParseOutcome(None, "缺少观测日期，无法锚定起止时刻")
    return ParseOutcome(None, "无法从文本反推出带日期的起止时刻")


def split_interval_by_day(interval: TimeInterval) -> list[DailySegment]:
    """把区间在每个午夜切开。

    采用半开区间：当天片段为 ``[当日起点, 当日终点)``。
    跨午夜的区间会得到多日片段；刚好 00:00 的边界只作为前一片段的结束、
    后一片段的开始，边界分钟不会被重复计入。
    """
    start, end = interval.as_datetimes()
    segments: list[DailySegment] = []
    cursor = start
    while cursor < end:
        next_midnight = datetime(cursor.year, cursor.month, cursor.day) + timedelta(days=1)
        day_end = min(next_midnight, end)
        minutes = int((day_end - cursor).total_seconds() // 60)
        segments.append(
            DailySegment(
                date=cursor.strftime("%Y-%m-%d"),
                start=_format_dt(cursor),
                end=_format_dt(day_end),
                minutes=minutes,
            )
        )
        cursor = day_end
    return segments


def minutes_on_date(interval: TimeInterval, target_date: str) -> int:
    """单个区间在指定日期上的观察分钟数（半开区间，00:00 边界不重复计）。"""
    return sum(segment.minutes for segment in split_interval_by_day(interval)
               if segment.date == target_date)
