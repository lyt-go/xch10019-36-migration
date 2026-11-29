"""行为观测时间迁移与日统计的端到端校验。

覆盖需求：
- 旧文本迁移为带日期区间，跨午夜在午夜拆分，00:00 边界不重复计入；
- 无法反推日期的存量文本仍可查看、不假定当天、不纳入分钟数；
- 重复装载同一观测的同一区间幂等，不产生第二笔有效区间；
- 处理期间旧客户端更正开始时刻，回执区分可否签发与是否需要重算；
- 日统计依据可复算，已签发统计冻结单一完整版本，区间更正后需重算。

以隔离的临时 SQLite 库运行，可直接：
    .venv/bin/python -I tests/test_observation_migration.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_TMP = tempfile.mkdtemp(prefix="workbench-test-")
os.environ["WORKBENCH_DB"] = str(Path(_TMP) / "test.sqlite3")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.services.observation_migration import (  # noqa: E402
    INTERVAL_ACTIVE,
    STAT_ISSUED,
    STAT_STALE,
    STATUS_CORRECTED,
    STATUS_MIGRATED,
    STATUS_UNRESOLVED,
    migration_service as svc,
)
from app.services.observation_time import (  # noqa: E402
    TimeInterval,
    minutes_on_date,
    parse_observation_interval,
    split_interval_by_day,
)

client = TestClient(app)
PASS = 0
FAIL = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def create_observation(values: dict) -> dict:
    response = client.post("/api/behavior_observe", json={"values": values})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"], payload
    return payload["entry"]


def section(title: str) -> None:
    print(f"\n=== {title} ===")


# ----------------------------------------------------------------------
section("1. 纯领域计算：解析、跨午夜拆分、边界不重复")
outcome = parse_observation_interval("23:55 至 00:05", "2026-11-20")
check("旧页面时分文本可解析", outcome.ok and outcome.interval ==
      TimeInterval("2026-11-20 23:55", "2026-11-21 00:05"))
segments = split_interval_by_day(outcome.interval)
check("跨午夜拆成两段", len(segments) == 2)
check("首日 5 分钟", segments[0].date == "2026-11-20" and segments[0].minutes == 5)
check("次日 5 分钟", segments[1].date == "2026-11-21" and segments[1].minutes == 5)
check("分钟合计 10", sum(s.minutes for s in segments) == 10)
check("00:00 是首日结束、次日开始，不重复",
      segments[0].end == "2026-11-21 00:00" and segments[1].start == "2026-11-21 00:00")

full_day = TimeInterval("2026-11-20 00:00", "2026-11-21 00:00")
fd_segments = split_interval_by_day(full_day)
check("整日 00:00-00:00 只计一天", len(fd_segments) == 1 and fd_segments[0].minutes == 1440)
check("边界分钟不在次日重复", minutes_on_date(full_day, "2026-11-21") == 0)

dt_outcome = parse_observation_interval(
    "2026-11-20 23:55 至 2026-11-21 00:05")
check("完整日期时间文本可解析", dt_outcome.ok and dt_outcome.interval.total_minutes == 10)
check("纯日期不可解析且不假定当天",
      not parse_observation_interval("2026-09-01", "2026-09-01").ok)
check("自由文本不可解析",
      not parse_observation_interval("午后观察", "2026-09-01").ok)
check("缺观测日期的时分文本不可解析",
      not parse_observation_interval("23:55-00:05").ok)
check("结束早于开始报错",
      not parse_observation_interval("2026-11-20 10:00 至 2026-11-20 09:00").ok)

# ----------------------------------------------------------------------
section("2. 旧版页面录入：兼容旧文本，不可解析项保留原文但不纳入分钟")
leg = create_observation({
    "观测对象": "雪豹A", "行为类型": "捕猎",
    "起止时间": "23:55 至 00:05", "观测日期": "2026-11-20",
})
leg_id = leg["id"]
check("旧页面录入标记待迁移", leg["migration_status"] == "待迁移")
leg_detail = client.get(f"/api/behavior_observe/{leg_id}").json()
check("旧页面录入可解析标记", leg_detail["resolvable"] is True)

bad = create_observation({
    "观测对象": "雪豹B", "行为类型": "休息",
    "起止时间": "2026-09-01", "观测日期": "2026-09-01",
})
bad_id = bad["id"]
check("纯日期录入标记无法解析", bad["migration_status"] == STATUS_UNRESOLVED)
check("无法解析原因已记录", bool(bad["migration_reason"]))
detail = client.get(f"/api/behavior_observe/{bad_id}").json()
check("无法解析存量文本仍可查看", detail["起止时间"] == "2026-09-01")
check("无法解析记录没有有效区间", detail["active_interval_count"] == 0)

# 新版带日期录入直接生成区间
new_resp = client.post("/api/behavior_observe/with-interval", json={"values": {
    "观测对象": "雪豹C", "行为类型": "巡逻",
    "起止时间": "2026-11-22 08:00 至 2026-11-22 09:30",
    "观测日期": "2026-11-22",
}}).json()
new_id = new_resp["entry"]["id"]
check("新版录入直接生成区间", new_resp["interval_meta"]["interval_created"] is True)
check("新版录入即已迁移", new_resp["entry"]["migration_status"] == STATUS_MIGRATED)

# ----------------------------------------------------------------------
section("3. 首轮迁移：装载区间、拆分日片段、不可解析项不产生分钟")
run = client.post("/api/behavior_observe/migration/runs").json()["run"]
run_id = run["id"]
check("迁移轮次开启为处理中", run["run_status"] == "处理中")
# 快照锁定开启时文本：先放一条更正用观测，稍后在处理期间更正
corr = create_observation({
    "观测对象": "雪豹D", "行为类型": "进食",
    "起止时间": "23:55 至 00:05", "观测日期": "2026-11-23",
})
corr_id = corr["id"]

done = client.post(f"/api/behavior_observe/migration/runs/{run_id}/complete").json()
check("迁移完成", done["run"]["run_status"] == "已完成")
summary = done["receipt"]["summary"]
check("回执含统计口径", {
    "total", "created", "reused", "replaced", "unresolved", "need_recompute",
} <= set(summary))

intervals = client.get("/api/behavior_observe/intervals").json()["items"]
leg_interval = next(i for i in intervals if i["observation_id"] == leg_id)
check("旧页面记录生成有效区间", leg_interval["interval_status"] == INTERVAL_ACTIVE)
check("区间总分钟 10", leg_interval["total_minutes"] == 10)
check("区间含两个日片段", len(leg_interval["daily_segments"]) == 2)
check("不可解析记录无有效区间",
      all(i["observation_id"] != bad_id for i in intervals))

basis = client.get("/api/behavior_observe/daily-basis").json()["items"]
leg_basis = [b for b in basis if b["observation_id"] == leg_id]
check("日统计依据按日给出分钟",
      {b["date"]: b["minutes"] for b in leg_basis} ==
      {"2026-11-20": 5, "2026-11-21": 5})
check("不可解析记录不进入日统计",
      all(b["observation_id"] != bad_id for b in basis))

unresolved = client.get("/api/behavior_observe/unresolved").json()["items"]
check("无法解析清单可查看原文",
      any(u["observation_id"] == bad_id and u["raw_text"] == "2026-09-01" for u in unresolved))

# ----------------------------------------------------------------------
section("4. 幂等：重复迁移同一观测的同一区间不产生第二笔有效区间")
run2 = client.post("/api/behavior_observe/migration/runs").json()["run"]
done2 = client.post(f"/api/behavior_observe/migration/runs/{run2['id']}/complete").json()
intervals2 = client.get("/api/behavior_observe/intervals").json()["items"]
leg_active = [i for i in intervals2 if i["observation_id"] == leg_id]
check("同一观测仍只有一笔有效区间", len(leg_active) == 1)
check("第二轮回执标记沿用已有区间",
      any(r["result"] == "沿用已有区间" and r["observation_id"] == leg_id
          for r in done2["receipt"]["results"]))

# ----------------------------------------------------------------------
section("5. 处理期间旧客户端更正开始时刻：回执区分可否签发 / 是否重算")
# 先对雪豹D做一轮迁移，拿到有效区间
run3 = client.post("/api/behavior_observe/migration/runs").json()["run"]
client.post(f"/api/behavior_observe/migration/runs/{run3['id']}/complete")
corr_before = client.get("/api/behavior_observe/intervals",
                         params={"observation_id": corr_id}).json()["items"]
check("更正前存在一笔有效区间", len(corr_before) == 1)
check("更正前为 23:55 起", corr_before[0]["start_at"] == "2026-11-23 23:55")

# 分析员先准备一份覆盖该观测的日统计并签发
stat_resp = client.post("/api/behavior_observe/statistics", json={
    "title": "雪豹D两日统计",
    "start_date": "2026-11-23", "end_date": "2026-11-24",
    "observation_ids": [corr_id],
}).json()
stat_id = stat_resp["stat"]["id"]
issued = client.post(f"/api/behavior_observe/statistics/{stat_id}/issue").json()
check("首轮统计可签发", issued["stat"]["issue_status"] == STAT_ISSUED)
frozen_minutes = {d["date"]: d["minutes"] for d in issued["stat"]["daily_totals"]}
check("已签发统计两日各 5 分钟", frozen_minutes == {"2026-11-23": 5, "2026-11-24": 5})

# 迁移处理期间，旧客户端把开始时刻 23:55 更正为 23:58
run4 = client.post("/api/behavior_observe/migration/runs").json()["run"]
correct = client.patch(f"/api/behavior_observe/{corr_id}/correct", json={
    "text": "23:58 至 00:05",
}).json()
check("处理期间更正被受理", correct["receipt"]["accepted"] is True)
check("回执关联处理中轮次", correct["receipt"]["during_run_id"] == run4["id"])
check("回执明确本轮不可签发", correct["receipt"]["can_issue"] is False)
check("回执明确经办人需要重算", correct["receipt"]["need_recompute"] is True)
check("回执给出受影响日期",
      set(correct["receipt"]["affected_dates"]) == {"2026-11-23", "2026-11-24"})
obs_now = client.get(f"/api/behavior_observe/{corr_id}").json()
check("观测标记待重迁移", obs_now["migration_status"] == STATUS_CORRECTED)

# 处理期间不允许签发新统计
blocked = client.post("/api/behavior_observe/statistics", json={
    "title": "处理中统计", "start_date": "2026-11-23", "end_date": "2026-11-24",
})
check("迁移处理中提交统计被拒绝", blocked.status_code == 409)

# 完成本轮（快照仍是旧文本）：已签发统计因区间即将被替代，先被标记需重算
done4 = client.post(f"/api/behavior_observe/migration/runs/{run4['id']}/complete").json()
corr_result = next(r for r in done4["receipt"]["results"] if r["observation_id"] == corr_id)
check("本轮沿用快照旧区间（更正留待下轮）", corr_result["result"] == "沿用已有区间")
stat_after_run = client.get(f"/api/behavior_observe/statistics/{stat_id}").json()
check("已签发统计在受影响后变为需重算",
      stat_after_run["issue_status"] == STAT_STALE and stat_after_run["need_recompute"] is True)
issue_again = client.post(f"/api/behavior_observe/statistics/{stat_id}/issue")
check("需重算统计不能直接再签发", issue_again.status_code == 409)

# 再跑一轮迁移结算更正
run5 = client.post("/api/behavior_observe/migration/runs").json()["run"]
done5 = client.post(f"/api/behavior_observe/migration/runs/{run5['id']}/complete").json()
corr_result2 = next(r for r in done5["receipt"]["results"] if r["observation_id"] == corr_id)
check("第二轮迁移执行更正替代", corr_result2["result"] == "更正替代")
corr_intervals = client.get("/api/behavior_observe/intervals",
                            params={"observation_id": corr_id}).json()["items"]
check("更正后仍只有一笔有效区间", len(corr_intervals) == 1)
check("新区间从 23:58 起", corr_intervals[0]["start_at"] == "2026-11-23 23:58")
check("新区间总分钟 7", corr_intervals[0]["total_minutes"] == 7)
new_daily = {b["date"]: b["minutes"]
             for b in client.get("/api/behavior_observe/daily-basis",
                                 params={"observation_id": corr_id}).json()["items"]}
check("重算依据：首日 2 分钟、次日 5 分钟", new_daily == {"2026-11-23": 2, "2026-11-24": 5})
check("两日分钟和为 7", sum(new_daily.values()) == 7)

# 已签发统计的冻结快照保持旧版本不变，可核对原始时段
frozen = client.get(f"/api/behavior_observe/statistics/{stat_id}").json()
frozen_snaps = [s for s in frozen["interval_snapshots"] if s["observation_id"] == corr_id]
check("一个观测时段在一份统计中只有一个版本", len(frozen_snaps) == 1)
frozen_days = {d["date"]: d["minutes"] for d in frozen_snaps[0]["daily_segments"]}
check("冻结快照仍是旧版 5+5 分钟", frozen_days == {"2026-11-23": 5, "2026-11-24": 5})

# 经办人按新依据重算并签发新统计
re_stat = client.post("/api/behavior_observe/statistics", json={
    "title": "雪豹D两日统计（重算）",
    "start_date": "2026-11-23", "end_date": "2026-11-24",
    "observation_ids": [corr_id],
}).json()
re_id = re_stat["stat"]["id"]
re_issued = client.post(f"/api/behavior_observe/statistics/{re_id}/issue").json()
check("重算后新统计可签发", re_issued["stat"]["issue_status"] == STAT_ISSUED)
check("重算统计反映 2+5 分钟",
      {d["date"]: d["minutes"] for d in re_issued["stat"]["daily_totals"]} ==
      {"2026-11-23": 2, "2026-11-24": 5})

# ----------------------------------------------------------------------
section("6. 分析员工作流：选取区间依据 -> 提交统计 -> 打开关联原始时段核对")
basis_pick = client.get("/api/behavior_observe/daily-basis",
                        params={"start_date": "2026-11-22", "end_date": "2026-11-22"}).json()["items"]
pick_ids = sorted({b["observation_id"] for b in basis_pick})
check("可按日期选取日统计区间依据", new_id in pick_ids)
stat_c = client.post("/api/behavior_observe/statistics", json={
    "title": "单日统计", "start_date": "2026-11-22", "end_date": "2026-11-22",
    "observation_ids": pick_ids,
}).json()["stat"]
check("统计请求登记为待签发", stat_c["issue_status"] == "待签发")
issued_c = client.post(f"/api/behavior_observe/statistics/{stat_c['id']}/issue").json()["stat"]
check("单日统计签发成功", issued_c["issue_status"] == STAT_ISSUED)
# 通过快照里的 interval_id 打开关联原始时段
snap_interval_id = issued_c["interval_snapshots"][0]["interval_id"]
linked = client.get("/api/behavior_observe/intervals").json()["items"]
linked_interval = next(i for i in linked if i["id"] == snap_interval_id)
check("结果中可打开关联原始时段", linked_interval["observation_id"] in pick_ids)
check("关联时段可核对各日分钟与签发状态",
      linked_interval["daily_segments"][0]["minutes"] == 90)
status_link = next(b for b in client.get("/api/behavior_observe/daily-basis").json()["items"]
                   if b["interval_id"] == snap_interval_id)
check("日依据带出关联统计签发状态", STAT_ISSUED in status_link["issue_status_of_stats"])

# ----------------------------------------------------------------------
section("7. 持久化：迁移集合与结果已写入 SQLite")
import json  # noqa: E402
import sqlite3  # noqa: E402

with sqlite3.connect(os.environ["WORKBENCH_DB"]) as db:
    names = {row[0] for row in db.execute("SELECT name FROM modules")}
check("迁移集合已落库",
      {"observation_intervals", "observation_migration_runs", "observation_statistics"} <= names)
with sqlite3.connect(os.environ["WORKBENCH_DB"]) as db:
    raw = db.execute(
        "SELECT records FROM modules WHERE name='observation_intervals'").fetchone()[0]
    persisted = json.loads(raw)
active_persisted = [i for i in persisted if i["interval_status"] == INTERVAL_ACTIVE]
check("有效区间数量与内存一致",
      len(active_persisted) == len(client.get("/api/behavior_observe/intervals").json()["items"]))

print(f"\n结果：{PASS} 通过，{FAIL} 失败")
sys.exit(1 if FAIL else 0)
