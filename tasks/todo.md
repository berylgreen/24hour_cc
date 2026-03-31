# Todo

## Plan

- [x] 明确 v1 目标与边界（最小可用 + 24h 稳定）
- [x] 确认状态模型（todo/doing/blocked/done）
- [x] 确认执行策略（单任务串行）
- [x] 确认部署目标（Linux 服务器常驻）
- [x] 确认入口形态（Web 表单）
- [x] 确认权限策略（v1 无登录，内网访问）
- [x] 输出架构设计
- [x] 输出数据模型与状态机设计
- [x] 输出执行流程与恢复机制
- [x] 输出最小 UI/API 设计
- [x] 输出测试与验收标准
- [x] 写入设计文档到 specs 目录
- [x] 运行 spec 审查循环并修订
- [x] 请用户审阅 spec 并确认
- [x] 进入 implementation plan 阶段

## Task 6 Plan（API）

- [x] 先补齐 Task 6 API 契约测试（边界与状态码）并确认失败
- [x] 新增 `app/schemas.py`，落实输入边界校验（title/prompt/max_attempts/page_size）
- [x] 新增 `app/routers/api.py`，实现 tasks/list/detail/logs/retry 接口
- [x] 修改 `app/main.py` 挂载 `/api` 路由
- [x] 运行 Task 6 聚焦测试并确认通过

## Task 7 Plan（Web UI）

- [x] 先补齐 Task 7 UI 聚焦测试（页面渲染/表单/重试行为）并确认失败
- [x] 新增 `app/routers/ui.py`，实现 `/tasks`、`/tasks/new`、`/tasks/{id}`、`/tasks/{id}/retry`
- [x] 新增模板与静态资源，覆盖最小可用页面
- [x] 修改 `app/main.py` 挂载 UI 路由与静态文件
- [x] 运行 Task 7 聚焦测试并确认通过

## Task 8 Plan（waiting_input 交互闭环）

- [x] 先补齐 waiting_input 相关失败测试（models/scheduler/recovery/executor/api/ui）
- [x] 扩展模型与迁移：`waiting_input` 状态、问答字段、`task_logs.source=user`
- [x] 扩展执行器：识别 `ORCH_INPUT_REQUEST:`、进入 waiting、读取回答、恢复执行
- [x] 增加输入等待超时（10 分钟默认）：`input_timeout` 后收敛 blocked
- [x] 扩展调度器门控：`doing|waiting_input` 均视为 active
- [x] 扩展 API：`POST /api/tasks/{id}/answer`
- [x] 扩展 UI：任务详情展示问题并提交回答，轮询任务详情+日志
- [x] 回归验证：全量测试通过

## Review

- Task 6 API 已按范围完成：`POST /api/tasks`、`GET /api/tasks`、`GET /api/tasks/{id}`、`GET /api/tasks/{id}/logs`、`POST /api/tasks/{id}/retry`。
- 已实现输入边界：`max_attempts 1..10`、`title<=200`、`prompt<=20000`、`page_size 1..100`。
- retry 语义已覆盖：非 blocked 返回 409；尝试耗尽返回 422 且写入 `error_reason=retry_exhausted`。
- Task 6 聚焦测试通过（12 passed）。
- Task 7 UI 已按范围完成：任务列表、创建页、详情页（2s 日志轮询）与 blocked 重试动作。
- Task 7 聚焦测试通过（4 passed）。
- Task 8 已完成 waiting_input 交互闭环：显式标记触发暂停、用户回答继续、超时自动阻塞、调度占用门控。
- Task 8 全量测试通过（`pytest -v tests`，60 passed）。
