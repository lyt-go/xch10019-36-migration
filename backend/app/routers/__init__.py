"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import observation, resource

# 观测迁移专用路由含更具体的路径，必须先于通用资源路由注册，
# 否则 /api/{module}/{entry_id} 会抢先匹配。
ROUTERS = [observation, resource]
