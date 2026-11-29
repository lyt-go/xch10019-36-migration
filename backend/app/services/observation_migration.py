"""行为观测起止时间迁移与日统计领域服务。

职责：
1. 把旧版单一「起止时间」文本迁移成带日期的观测区间（observation_intervals），
   跨午夜按半开区间 ``[start, end)`` 在午夜拆分，00:00 边界不重复计入；
2. 迁移可重复执行：同一观测的同一区间只保留一笔有效区间；
3. 保留无法反推日期的存量文本，只可查看，不假定当天、不纳入分钟数；
4. 兼容旧版页面录入与处理期间更正，回执区分本轮可否签发与是否需要重算；
5. 为数据分析提供可复算的日统计依据，并冻结每一份已签发统计的完整版本。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.observation_time import (
    DailySegment,
    TimeInterval,
    minutes_on_date,
    parse_observation_interval,
    split_interval_by_day,
)
from app.store import store

MODULE = "behavior_observe"
INTERVAL_MODULE = "observation_intervals"
RUN_MODULE = "observation_migration_runs"
STAT_MODULE = "observation_statistics"

# 观测记录上的迁移状态
STATUS_PENDING = "待迁移"
STATUS_MIGRATED = "已迁移"
STATUS_CORRECTED = "待重迁移"
STATUS_UNRESOLVED = "无法解析"

# 迁移轮次状态
RUN_PROCESSING = "处理中"
RUN_COMPLETED = "已完成"

# 区间状态
INTERVAL_ACTIVE = "有效"
INTERVAL_SUPERSEDED = "已被更正替代"
INTERVAL_INVALIDATED = "无法解析已停用"

# 统计签发状态
STAT_PENDING = "待签发"
STAT_ISSUED = "已签发"
STAT_STALE = "需重算"


class ObservationMigrationService:
    # ------------------------------------------------------------------
    # 基础读写
    # ------------------------------------------------------------------
    def _rows(self, module: str) -> list[dict[str, Any]]:
        return store.rows(module)

    @staticmethod
    def _next_id(rows: list[dict[str, Any]]) -> int:
        return max((int(row.get("id", 0)) for row in rows), default=0) + 1

    def _observations(self) -> list[dict[str, Any]]:
        return self._rows(MODULE)

    def _intervals(self) -> list[dict[str, Any]]:
        return self._rows(INTERVAL_MODULE)

    def _runs(self) -> list[dict[str, Any]]:
        return self._rows(RUN_MODULE)

    def _stats(self) -> list[dict[str, Any]]:
        return self._rows(STAT_MODULE)

    def _find_observation(self, observation_id: int) -> dict[str, Any] | None:
        return next((row for row in self._observations() if row["id"] == observation_id), None)

    def active_intervals(self, observation_id: int | None = None) -> list[dict[str, Any]]:
        rows = [row for row in self._intervals() if row.get("interval_status") == INTERVAL_ACTIVE]
        if observation_id is not None:
            rows = [row for row in rows if row.get("observation_id") == observation_id]
        return sorted(rows, key=lambda row: (row["observation_id"], row["start_at"]))

    @staticmethod
    def natural_key(observation_id: int, interval: TimeInterval) -> str:
        return f"{observation_id}|{interval.start}|{interval.end}"

    # ------------------------------------------------------------------
    # 迁移轮次：开启 / 完成（两阶段，便于模拟处理期间更正）
    # ------------------------------------------------------------------
    def current_run(self) -> dict[str, Any] | None:
        return next((row for row in self._runs() if row.get("run_status") == RUN_PROCESSING), None)

    def open_run(self) -> tuple[dict[str, Any] | None, str]:
        with store.edit(RUN_MODULE):
            if self.current_run() is not None:
                return None, "已有迁移轮次处理中，请先完成该轮迁移"
            run = {
                "id": self._next_id(self._runs()),
                "run_status": RUN_PROCESSING,
                "opened_at": _now(),
                "completed_at": None,
                # 快照记录本轮开启时每个观测的文本，处理期间的更正不会改写快照
                "snapshots": [
                    {
                        "observation_id": row["id"],
                        "raw_text": str(row.get("起止时间") or ""),
                        "observation_date": row.get("观测日期"),
                    }
                    for row in self._observations()
                ],
                "receipt": None,
            }
            self._runs().append(run)
            return run, "迁移轮次已开启，正在处理"

    def complete_run(self, run_id: int) -> tuple[dict[str, Any] | None, str]:
        # 单事务写回区间、观测、迁移轮次与统计四个集合
        with store.edit_many(INTERVAL_MODULE, MODULE, RUN_MODULE, STAT_MODULE):
            run = next((row for row in self._runs() if row["id"] == run_id), None)
            if run is None:
                return None, f"迁移轮次 {run_id} 不存在"
            if run["run_status"] != RUN_PROCESSING:
                return None, f"迁移轮次 {run_id} 已完成，不能重复结算"

            outcomes: list[dict[str, Any]] = []
            stats_rows = self._stats()
            for snapshot in run["snapshots"]:
                outcome = self._process_snapshot(snapshot, run_id, stats_rows)
                outcomes.append(outcome)

            run["run_status"] = RUN_COMPLETED
            run["completed_at"] = _now()
            run["receipt"] = self._build_receipt(run_id, outcomes)
            return run, "迁移轮次已完成"

    def _process_snapshot(
        self,
        snapshot: dict[str, Any],
        run_id: int,
        stats_rows: list[dict[str, Any]],
    ) -> dict[str, Any]:
        observation_id = snapshot["observation_id"]
        observation = self._find_observation(observation_id)
        raw_text = snapshot["raw_text"]
        outcome = parse_observation_interval(raw_text, snapshot["observation_date"])

        base = {
            "observation_id": observation_id,
            "raw_text": raw_text,
            "current_text": str(observation.get("起止时间") or "") if observation else raw_text,
            "changed_during_run": bool(
                observation and str(observation.get("起止时间") or "") != raw_text
            ),
            "affected_dates": [],
            "need_recompute": False,
            "can_issue": False,
        }

        if not outcome.ok:
            if observation is not None:
                observation["migration_status"] = STATUS_UNRESOLVED
                observation["migration_reason"] = outcome.reason
            # 解析失败时停用该观测原有有效区间，分钟数不再可复算
            retired = self._retire_active_intervals(observation_id, run_id, INTERVAL_INVALIDATED)
            affected = self._mark_stats_recompute(observation_id, reason_dates=None,
                                                  stats_rows=stats_rows)
            return {
                **base,
                "result": "无法解析",
                "reason": outcome.reason,
                "interval_id": None,
                "affected_dates": sorted(affected),
                "need_recompute": bool(affected),
                "can_issue": False,
                "retired_interval_ids": retired,
            }

        interval = outcome.interval
        key = self.natural_key(observation_id, interval)
        existing = next(
            (row for row in self._intervals()
             if row.get("natural_key") == key and row.get("interval_status") == INTERVAL_ACTIVE),
            None,
        )
        if existing is not None:
            # 幂等：重复装载同一观测的同一区间，不再产生第二笔有效区间
            if observation is not None:
                observation["migration_status"] = STATUS_MIGRATED
                observation["migration_reason"] = ""
            affected = sorted({day["date"] for day in existing["daily_segments"]})
            # 即便区间沿用，处理期间发生过更正或已有统计引用，都要让经办人核对是否重算
            need_recompute = self._mark_stats_recompute(observation_id, affected, stats_rows)
            return {
                **base,
                "result": "沿用已有区间",
                "reason": "",
                "interval_id": existing["id"],
                "affected_dates": affected,
                "need_recompute": need_recompute,
                "can_issue": not need_recompute,
                "retired_interval_ids": [],
            }

        retired = self._retire_active_intervals(observation_id, run_id, INTERVAL_SUPERSEDED)
        segments = [segment.__dict__ for segment in split_interval_by_day(interval)]
        new_interval = {
            "id": self._next_id(self._intervals()),
            "observation_id": observation_id,
            "source_text": raw_text,
            "start_at": interval.start,
            "end_at": interval.end,
            "total_minutes": interval.total_minutes,
            "daily_segments": segments,
            "natural_key": key,
            "interval_status": INTERVAL_ACTIVE,
            "source_run_id": run_id,
            "created_at": _now(),
            "superseded_run_id": None,
        }
        self._intervals().append(new_interval)
        if observation is not None:
            observation["migration_status"] = STATUS_MIGRATED
            observation["migration_reason"] = ""

        affected = sorted({segment["date"] for segment in segments})
        # 被替代的旧区间覆盖日期同样受影响，经办人需要重算
        for old_id in retired:
            old = next(row for row in self._intervals() if row["id"] == old_id)
            affected = sorted(set(affected) | {day["date"] for day in old.get("daily_segments", [])})
        need_recompute = self._mark_stats_recompute(observation_id, affected, stats_rows)
        return {
            **base,
            "result": "新增区间" if not retired else "更正替代",
            "reason": "",
            "interval_id": new_interval["id"],
            "affected_dates": affected,
            "need_recompute": need_recompute,
            "can_issue": not need_recompute,
            "retired_interval_ids": retired,
        }

    def _retire_active_intervals(self, observation_id: int, run_id: int, status: str) -> list[int]:
        retired: list[int] = []
        for row in self._intervals():
            if row.get("observation_id") == observation_id and row.get("interval_status") == INTERVAL_ACTIVE:
                row["interval_status"] = status
                row["superseded_run_id"] = run_id
                retired.append(row["id"])
        return retired

    def _stats_touch_dates(
        self,
        observation_id: int,
        dates: list[str],
        stats_rows: list[dict[str, Any]],
    ) -> bool:
        """判断该观测在这些日期上是否已有统计（任何状态都算经办人需要关注）。"""
        date_set = set(dates)
        for stat in stats_rows:
            covered = {
                day["date"]
                for snap in stat.get("interval_snapshots", [])
                if snap.get("observation_id") == observation_id
                for day in snap.get("daily_segments", [])
            }
            if covered & date_set:
                return True
        return False

    def _mark_stats_recompute(
        self,
        observation_id: int,
        reason_dates: list[str] | None,
        stats_rows: list[dict[str, Any]],
    ) -> list[str]:
        """把受影响的未签发/已签发统计标记为需重算，返回有序的受影响日期。"""
        affected: set[str] = set(reason_dates or [])
        for stat in stats_rows:
            touched_dates = {
                day["date"]
                for snap in stat.get("interval_snapshots", [])
                if snap.get("observation_id") == observation_id
                for day in snap.get("daily_segments", [])
            }
            if not touched_dates:
                continue
            affected |= touched_dates
            stat["need_recompute"] = True
            if stat["issue_status"] == STAT_ISSUED:
                stat["issue_status"] = STAT_STALE
        return sorted(affected)

    @staticmethod
    def _build_receipt(run_id: int, outcomes: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "can_issue": all(item["can_issue"] for item in outcomes if item["result"] != "无法解析"),
            "results": outcomes,
            "summary": {
                "total": len(outcomes),
                "created": sum(1 for item in outcomes if item["result"] == "新增区间"),
                "reused": sum(1 for item in outcomes if item["result"] == "沿用已有区间"),
                "replaced": sum(1 for item in outcomes if item["result"] == "更正替代"),
                "unresolved": sum(1 for item in outcomes if item["result"] == "无法解析"),
                "need_recompute": sum(1 for item in outcomes if item["need_recompute"]),
                "changed_during_run": sum(1 for item in outcomes if item["changed_during_run"]),
            },
        }

    # ------------------------------------------------------------------
    # 旧客户端更正：迁移处理期间也可受理，下一轮迁移统一结算
    # ------------------------------------------------------------------
    def correct_observation(
        self, observation_id: int, new_text: str, observation_date: Any = None
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
        # 与统计集合在同一写事务内处理，避免嵌套事务；
        # 事务上下文只负责持有连接快照，落库时把涉及的集合一并写回。
        with store.edit_many(STAT_MODULE, MODULE, INTERVAL_MODULE):
            observation = self._find_observation(observation_id)
            if observation is None:
                return None, f"观测记录 {observation_id} 不存在或已归档", {}
            new_text = str(new_text or "").strip()
            if not new_text:
                return None, "更正后的起止时间不能为空", {}

            run = self.current_run()
            previous_text = str(observation.get("起止时间") or "")
            observation["起止时间"] = new_text
            if observation_date:
                observation["观测日期"] = observation_date
            observation["migration_status"] = STATUS_CORRECTED
            observation["migration_reason"] = ""
            observation.setdefault("corrections", []).append(
                {
                    "from_text": previous_text,
                    "to_text": new_text,
                    "at": _now(),
                    "during_run_id": run["id"] if run else None,
                }
            )

            # 预解析用于回执提示；不直接改动区间，区间版本由下一轮迁移裁定
            preview = parse_observation_interval(new_text, observation.get("观测日期"))
            affected: set[str] = set()
            if preview.ok:
                affected = {segment.date for segment in split_interval_by_day(preview.interval)}
            for interval in self.active_intervals(observation_id):
                affected |= {day["date"] for day in interval.get("daily_segments", [])}
            need_recompute = self._stats_touch_dates(observation_id, sorted(affected), self._stats())
            receipt = {
                "observation_id": observation_id,
                "accepted": True,
                "during_run_id": run["id"] if run else None,
                "parse_preview_ok": preview.ok,
                "parse_reason": preview.reason,
                "affected_dates": sorted(affected),
                # 处理期间更正：本轮不能据此签发，需等下一轮迁移；是否重算看是否已有统计
                "can_issue": False,
                "need_recompute": need_recompute,
            }
            return observation, "更正已受理，将在下一轮迁移中结算", receipt

    # ------------------------------------------------------------------
    # 日统计依据（可复算）
    # ------------------------------------------------------------------
    def daily_basis(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        observation_id: int | None = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for interval in self.active_intervals(observation_id):
            for day in interval["daily_segments"]:
                if start_date and day["date"] < start_date:
                    continue
                if end_date and day["date"] > end_date:
                    continue
                rows.append(
                    {
                        "date": day["date"],
                        "observation_id": interval["observation_id"],
                        "interval_id": interval["id"],
                        "start_at": day["start"],
                        "end_at": day["end"],
                        "minutes": day["minutes"],
                        "source_text": interval["source_text"],
                        "issue_status_of_stats": self._stat_status_for_interval(interval["id"]),
                    }
                )
        return sorted(rows, key=lambda item: (item["date"], item["observation_id"], item["interval_id"]))

    def _stat_status_for_interval(self, interval_id: int) -> list[str]:
        statuses: list[str] = []
        for stat in self._stats():
            if any(snap.get("interval_id") == interval_id for snap in stat.get("interval_snapshots", [])):
                statuses.append(stat["issue_status"])
        return sorted(set(statuses))

    def unresolved_observations(self) -> list[dict[str, Any]]:
        return [
            {
                "observation_id": row["id"],
                "raw_text": row.get("起止时间", ""),
                "observation_date": row.get("观测日期"),
                "reason": row.get("migration_reason", "无法从文本反推出带日期的起止时刻"),
            }
            for row in self._observations()
            if row.get("migration_status") == STATUS_UNRESOLVED
        ]

    # ------------------------------------------------------------------
    # 数据分析：提交统计请求 / 签发 / 查看
    # ------------------------------------------------------------------
    def submit_statistics(
        self,
        *,
        title: str,
        start_date: str,
        end_date: str,
        observation_ids: list[int] | None = None,
        analyst: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        with store.edit_many(STAT_MODULE, INTERVAL_MODULE):
            if not title.strip():
                return None, "分析主题不能为空"
            if not _valid_date(start_date) or not _valid_date(end_date):
                return None, "统计日期区间必须为 YYYY-MM-DD"
            if start_date > end_date:
                return None, "开始日期不能晚于结束日期"
            if self.current_run() is not None:
                return None, "迁移轮次处理中，本轮暂不能签发统计，请等待迁移完成"

            selected = set(observation_ids or [])
            basis = [
                row for row in self.daily_basis(start_date, end_date)
                if not selected or row["observation_id"] in selected
            ]
            if not basis:
                return None, "所选日期区间内没有可复算的有效观测区间"

            snapshots = self._build_snapshots(basis)
            daily_totals = self._aggregate_daily(basis)
            run = self._runs()
            stat = {
                "id": self._next_id(self._stats()),
                "title": title.strip(),
                "start_date": start_date,
                "end_date": end_date,
                "analyst": analyst,
                "issue_status": STAT_PENDING,
                "need_recompute": False,
                "interval_snapshots": snapshots,
                "daily_totals": daily_totals,
                "basis_run_id": max((item["id"] for item in run), default=0),
                "created_at": _now(),
                "issued_at": None,
            }
            self._stats().append(stat)
            return stat, "统计请求已登记，等待签发"

    def issue_statistics(self, stat_id: int) -> tuple[dict[str, Any] | None, str]:
        with store.edit_many(STAT_MODULE, INTERVAL_MODULE):
            stat = next((row for row in self._stats() if row["id"] == stat_id), None)
            if stat is None:
                return None, f"统计 {stat_id} 不存在"
            if stat["issue_status"] == STAT_ISSUED:
                return None, "该统计已签发，不能重复签发"
            if self.current_run() is not None:
                return None, "迁移轮次处理中，本轮暂不能签发"
            if stat["need_recompute"] or stat["issue_status"] == STAT_STALE:
                return None, "依据区间已被更正，请重算后再签发"
            # 完整性校验：快照里的区间必须仍是同一有效版本
            for snap in stat["interval_snapshots"]:
                interval = next(
                    (row for row in self._intervals() if row["id"] == snap["interval_id"]),
                    None,
                )
                if interval is None or interval["interval_status"] != INTERVAL_ACTIVE:
                    stat["need_recompute"] = True
                    stat["issue_status"] = STAT_STALE
                    return None, "依据区间版本已变化，请重算后再签发"
            stat["issue_status"] = STAT_ISSUED
            stat["issued_at"] = _now()
            return stat, "统计已签发，版本已冻结"

    def list_statistics(self) -> list[dict[str, Any]]:
        return sorted(self._stats(), key=lambda row: row["id"], reverse=True)

    def get_statistics(self, stat_id: int) -> dict[str, Any] | None:
        return next((row for row in self._stats() if row["id"] == stat_id), None)

    def _build_snapshots(self, basis: list[dict[str, Any]]) -> list[dict[str, Any]]:
        grouped: dict[int, dict[str, Any]] = {}
        for row in basis:
            bucket = grouped.setdefault(
                row["observation_id"],
                {
                    "observation_id": row["observation_id"],
                    "interval_id": row["interval_id"],
                    "source_text": row["source_text"],
                    "daily_segments": [],
                },
            )
            bucket["daily_segments"].append(
                {
                    "date": row["date"],
                    "start_at": row["start_at"],
                    "end_at": row["end_at"],
                    "minutes": row["minutes"],
                }
            )
        return [grouped[key] for key in sorted(grouped)]

    @staticmethod
    def _aggregate_daily(basis: list[dict[str, Any]]) -> list[dict[str, Any]]:
        totals: dict[str, int] = {}
        for row in basis:
            totals[row["date"]] = totals.get(row["date"], 0) + row["minutes"]
        return [{"date": day, "minutes": totals[day]} for day in sorted(totals)]

    # ------------------------------------------------------------------
    # 新版录入：直接登记带日期区间（旧版录入仍走通用 create + 迁移）
    # ------------------------------------------------------------------
    def create_with_interval(
        self, values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, list[str], dict[str, Any]]:
        with store.edit_many(MODULE, INTERVAL_MODULE):
            missing = [
                field for field in ("观测对象", "行为类型", "起止时间")
                if not str(values.get(field) or "").strip()
            ]
            if missing:
                return None, missing, {}
            rows = self._observations()
            entry = {"id": self._next_id(rows)}
            for field in (
                "观测对象", "行为类型", "起止时间", "参与个体数",
                "环境条件", "观测人", "观测日期", "备注说明",
            ):
                entry[field] = values.get(field)
            entry["status"] = "待提交"
            entry["pending"] = True
            entry["abnormal"] = False

            outcome = parse_observation_interval(entry["起止时间"], entry.get("观测日期"))
            if not outcome.ok:
                # 兼容旧文本：照常保存，仅标记待迁移/无法解析，不假定当天
                entry["migration_status"] = STATUS_UNRESOLVED
                entry["migration_reason"] = outcome.reason
                rows.append(entry)
                return entry, [], {"interval_created": False, "reason": outcome.reason}

            interval = outcome.interval
            key = self.natural_key(entry["id"], interval)
            segments = [segment.__dict__ for segment in split_interval_by_day(interval)]
            interval_row = {
                "id": self._next_id(self._intervals()),
                "observation_id": entry["id"],
                "source_text": entry["起止时间"],
                "start_at": interval.start,
                "end_at": interval.end,
                "total_minutes": interval.total_minutes,
                "daily_segments": segments,
                "natural_key": key,
                "interval_status": INTERVAL_ACTIVE,
                "source_run_id": None,
                "created_at": _now(),
                "superseded_run_id": None,
            }
            self._intervals().append(interval_row)
            entry["migration_status"] = STATUS_MIGRATED
            entry["migration_reason"] = ""
            rows.append(entry)
            return entry, [], {"interval_created": True, "interval_id": interval_row["id"]}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _valid_date(text: str) -> bool:
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except (TypeError, ValueError):
        return False
    return True


migration_service = ObservationMigrationService()
