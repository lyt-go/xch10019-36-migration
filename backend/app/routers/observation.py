"""行为观测时间迁移、日统计依据与数据分析统计接口。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.observation_migration import (
    RUN_PROCESSING,
    migration_service,
)

router = APIRouter(prefix="/api/behavior_observe", tags=["行为观测时间迁移"])


class CorrectPayload(BaseModel):
    text: str
    observation_date: str | None = None


class IntervalCreatePayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class StatisticsPayload(BaseModel):
    title: str
    start_date: str
    end_date: str
    observation_ids: list[int] | None = None
    analyst: str = ""


@router.get("/intervals")
def list_intervals(observation_id: int | None = None) -> dict[str, Any]:
    """有效观测区间列表（日统计区间依据）。"""
    return {"items": migration_service.active_intervals(observation_id)}


@router.get("/daily-basis")
def daily_basis(
    start_date: str | None = None,
    end_date: str | None = None,
    observation_id: int | None = None,
) -> dict[str, Any]:
    """按日可复算的观察分钟数，跨午夜区间已在午夜拆分。"""
    return {"items": migration_service.daily_basis(start_date, end_date, observation_id)}


@router.get("/unresolved")
def unresolved() -> dict[str, Any]:
    """无法反推日期的存量文本：仍可查看，但不纳入分钟数。"""
    return {"items": migration_service.unresolved_observations()}


@router.post("/migration/runs")
def open_run() -> dict[str, Any]:
    run, message = migration_service.open_run()
    if run is None:
        raise HTTPException(status_code=409, detail=message)
    return {"ok": True, "message": message, "run": run}


@router.post("/migration/runs/{run_id}/complete")
def complete_run(run_id: int) -> dict[str, Any]:
    run, message = migration_service.complete_run(run_id)
    if run is None:
        raise HTTPException(status_code=409, detail=message)
    return {"ok": True, "message": message, "run": run, "receipt": run["receipt"]}


@router.get("/migration/runs")
def list_runs() -> dict[str, Any]:
    return {"items": sorted(migration_service._runs(), key=lambda row: row["id"], reverse=True)}


@router.patch("/{observation_id}/correct")
def correct(observation_id: int, payload: CorrectPayload) -> dict[str, Any]:
    """旧客户端更正开始时刻；迁移处理期间也受理，下一轮迁移结算。"""
    entry, message, receipt = migration_service.correct_observation(
        observation_id, payload.text, payload.observation_date
    )
    if entry is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, "entry": entry, "receipt": receipt}


@router.post("/with-interval")
def create_with_interval(payload: IntervalCreatePayload) -> dict[str, Any]:
    """新版录入：带日期的起止时间直接生成有效区间，旧文本仍兼容保存。"""
    entry, missing, meta = migration_service.create_with_interval(payload.values)
    if missing:
        return {"ok": False, "message": f"缺少必填字段：{'、'.join(missing)}", "entry": None}
    return {"ok": True, "message": "观测记录已登记", "entry": entry, "interval_meta": meta}


@router.post("/statistics")
def submit_statistics(payload: StatisticsPayload) -> dict[str, Any]:
    """数据分析页提交日统计请求，冻结所选区间依据的完整版本快照。"""
    stat, message = migration_service.submit_statistics(
        title=payload.title,
        start_date=payload.start_date,
        end_date=payload.end_date,
        observation_ids=payload.observation_ids,
        analyst=payload.analyst,
    )
    if stat is None:
        raise HTTPException(status_code=409, detail=message)
    return {"ok": True, "message": message, "stat": stat}


@router.post("/statistics/{stat_id}/issue")
def issue_statistics(stat_id: int) -> dict[str, Any]:
    stat, message = migration_service.issue_statistics(stat_id)
    if stat is None:
        raise HTTPException(status_code=409, detail=message)
    return {"ok": True, "message": message, "stat": stat}


@router.get("/statistics")
def list_statistics() -> dict[str, Any]:
    return {"items": migration_service.list_statistics()}


@router.get("/statistics/{stat_id}")
def get_statistics(stat_id: int) -> dict[str, Any]:
    stat = migration_service.get_statistics(stat_id)
    if stat is None:
        raise HTTPException(status_code=404, detail=f"统计 {stat_id} 不存在")
    return stat
