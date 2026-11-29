"""按需求描述的完整业务剧本做一次真实 HTTP 验证。

剧本：
1. 用旧页面录入 23:55 至 00:05（观测日期 2026-11-20）；
2. 跑迁移，同步查看两天的日统计分钟；
3. 分析员准备日统计并签发；
4. 迁移处理期间，旧客户端把开始时刻更正为 23:58；
5. 重跑一轮迁移后，核对两日分钟和以及已签发统计是否需要重做。
"""
from __future__ import annotations

import sys

import httpx

BASE = "http://127.0.0.1:8011"
ok = True


def expect(name: str, condition: bool, detail: str = "") -> None:
    global ok
    mark = "PASS" if condition else "FAIL"
    if not condition:
        ok = False
    print(f"{mark}  {name}  {detail}")


with httpx.Client(base_url=BASE, timeout=10) as http:
    # 1. 旧版页面录入（通用资源接口，只提交单一文本）
    r = http.post("/api/behavior_observe", json={"values": {
        "观测对象": "雪豹-剧本", "行为类型": "夜巡",
        "起止时间": "23:55 至 00:05", "观测日期": "2026-11-20",
    }})
    obs = r.json()["entry"]
    obs_id = obs["id"]
    expect("旧页面录入成功且待迁移", obs["migration_status"] == "待迁移", str(obs_id))

    # 2. 首轮迁移
    run = http.post("/api/behavior_observe/migration/runs").json()["run"]
    done = http.post(f"/api/behavior_observe/migration/runs/{run['id']}/complete").json()
    expect("首轮迁移完成", done["run"]["run_status"] == "已完成")

    basis = http.get("/api/behavior_observe/daily-basis",
                     params={"observation_id": obs_id}).json()["items"]
    day_minutes = {b["date"]: b["minutes"] for b in basis}
    expect("两天结果 5 + 5", day_minutes == {"2026-11-20": 5, "2026-11-21": 5}, str(day_minutes))
    expect("分钟合计 10", sum(day_minutes.values()) == 10)
    expect("00:00 边界不重复（恰好两段）", len(basis) == 2)

    # 3. 分析员选取依据并提交、签发统计
    stat = http.post("/api/behavior_observe/statistics", json={
        "title": "剧本两日统计",
        "start_date": "2026-11-20", "end_date": "2026-11-21",
        "observation_ids": [obs_id],
    }).json()["stat"]
    stat_id = stat["id"]
    issued = http.post(f"/api/behavior_observe/statistics/{stat_id}/issue").json()["stat"]
    expect("统计已签发", issued["issue_status"] == "已签发")
    expect("一份统计中该观测只有一个完整版本",
           len([s for s in issued["interval_snapshots"] if s["observation_id"] == obs_id]) == 1)

    # 4. 处理期间更正开始时刻 23:55 -> 23:58
    run_b = http.post("/api/behavior_observe/migration/runs").json()["run"]
    correct = http.patch(f"/api/behavior_observe/{obs_id}/correct",
                         json={"text": "23:58 至 00:05"}).json()
    receipt = correct["receipt"]
    expect("处理期间更正已受理", receipt["accepted"] is True)
    expect("回执：本轮不可以签发", receipt["can_issue"] is False)
    expect("回执：经办人需要重算", receipt["need_recompute"] is True)
    expect("回执受影响日期为两天",
           set(receipt["affected_dates"]) == {"2026-11-20", "2026-11-21"},
           str(receipt["affected_dates"]))

    # 本轮快照仍是旧文本：完成后区间沿用，已签发统计转为需重算
    http.post(f"/api/behavior_observe/migration/runs/{run_b['id']}/complete")
    stale = http.get(f"/api/behavior_observe/statistics/{stat_id}").json()
    expect("已签发统计已标记需重算",
           stale["issue_status"] == "需重算" and stale["need_recompute"] is True,
           stale["issue_status"])
    blocked = http.post(f"/api/behavior_observe/statistics/{stat_id}/issue")
    expect("需重算统计无法直接再签发", blocked.status_code == 409)

    # 5. 重跑一轮迁移结算更正
    run_c = http.post("/api/behavior_observe/migration/runs").json()["run"]
    done_c = http.post(f"/api/behavior_observe/migration/runs/{run_c['id']}/complete").json()
    result = next(x for x in done_c["receipt"]["results"] if x["observation_id"] == obs_id)
    expect("重跑后执行更正替代", result["result"] == "更正替代", result["result"])

    intervals = http.get("/api/behavior_observe/intervals",
                         params={"observation_id": obs_id}).json()["items"]
    expect("只有一笔有效区间（不重复装载）", len(intervals) == 1)
    expect("新区间 23:58 起、总分钟 7",
           intervals[0]["start_at"] == "2026-11-20 23:58"
           and intervals[0]["total_minutes"] == 7,
           f"{intervals[0]['start_at']} / {intervals[0]['total_minutes']}")

    new_basis = http.get("/api/behavior_observe/daily-basis",
                         params={"observation_id": obs_id}).json()["items"]
    new_minutes = {b["date"]: b["minutes"] for b in new_basis}
    expect("重算后两日分钟 2 + 5", new_minutes == {"2026-11-20": 2, "2026-11-21": 5},
           str(new_minutes))
    expect("两日分钟和为 7", sum(new_minutes.values()) == 7)

    # 幂等：再跑一轮，不新增第二笔有效区间
    run_d = http.post("/api/behavior_observe/migration/runs").json()["run"]
    http.post(f"/api/behavior_observe/migration/runs/{run_d['id']}/complete")
    intervals_again = http.get("/api/behavior_observe/intervals",
                               params={"observation_id": obs_id}).json()["items"]
    expect("再次重跑仍只有一笔有效区间", len(intervals_again) == 1)

    # 旧统计冻结快照不变；重算新统计可签发
    frozen = http.get(f"/api/behavior_observe/statistics/{stat_id}").json()
    frozen_days = {d["date"]: d["minutes"]
                   for s in frozen["interval_snapshots"] if s["observation_id"] == obs_id
                   for d in s["daily_segments"]}
    expect("旧统计冻结版本仍是 5+5", frozen_days == {"2026-11-20": 5, "2026-11-21": 5},
           str(frozen_days))
    re_stat = http.post("/api/behavior_observe/statistics", json={
        "title": "剧本两日统计（重算）",
        "start_date": "2026-11-20", "end_date": "2026-11-21",
        "observation_ids": [obs_id],
    }).json()["stat"]
    re_issued = http.post(f"/api/behavior_observe/statistics/{re_stat['id']}/issue").json()["stat"]
    expect("重算后新统计可签发且为 2+5",
           re_issued["issue_status"] == "已签发"
           and {d["date"]: d["minutes"] for d in re_issued["daily_totals"]}
           == {"2026-11-20": 2, "2026-11-21": 5})

print("\n剧本验证", "全部通过" if ok else "存在失败")
sys.exit(0 if ok else 1)
