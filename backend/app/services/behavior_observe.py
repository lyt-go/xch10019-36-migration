"""行为观测领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

迁移相关的区间与日统计逻辑在 ``observation_migration`` 服务中；
本服务负责让通用列表/详情带出迁移状态，并兼容旧版页面录入。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.observation_migration import (
    STATUS_PENDING,
    STATUS_UNRESOLVED,
    migration_service,
)
from app.services.observation_time import parse_observation_interval
from app.store import store


class BehaviorObserveService(BaseModuleService):
    MODULE = "behavior_observe"
    ENTITY = "观测记录"
    OPERATION_TERM = "提交记录"
    ACTION_HOLD = None
    LIST_FIELDS = ["观测对象", "行为类型", "起止时间", "参与个体数", "环境条件", "观测人", "观测日期", "备注说明"]
    REQUIRED_FIELDS = ["观测对象", "行为类型", "起止时间"]
    STATUS_ORDER = ["待提交", "已提交", "已审核", "待补充"]
    ACTION_RULES = {"提交记录": "已提交", "审核通过": "已审核", "退回补充": "待补充"}
    NEGATIVE_ACTIONS = []

    def _decorate(self, row: dict[str, Any]) -> dict[str, Any]:
        """补充迁移状态与有效区间数量，列表/详情共用。"""
        outcome = parse_observation_interval(row.get("起止时间"), row.get("观测日期"))
        active = migration_service.active_intervals(row["id"])
        row["migration_status"] = row.get("migration_status") or (
            STATUS_UNRESOLVED if not outcome.ok else STATUS_PENDING
        )
        row.setdefault("migration_reason", "")
        row["active_interval_count"] = len(active)
        row["resolvable"] = outcome.ok
        return row

    def list_entries(self, **kwargs):  # type: ignore[override]
        items, total = super().list_entries(**kwargs)
        return [self._decorate(dict(row)) for row in items], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        row = super().get_entry(entry_id)
        if row is None:
            return None
        return self._decorate(dict(row))

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        outcome = parse_observation_interval(values.get("起止时间"), values.get("观测日期"))
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        # 旧版页面只提交单一文本：可解析的等待迁移轮次装载，不可解析的保留原文供查看，
        # 绝不自动假定当天并纳入分钟数。
        entry["migration_status"] = STATUS_PENDING if outcome.ok else STATUS_UNRESOLVED
        entry["migration_reason"] = "" if outcome.ok else outcome.reason
        rows.append(entry)
        return entry, []
