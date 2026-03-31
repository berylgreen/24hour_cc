# AI 24x7 Orchestrator 设计说明（v1）

## 1. 目标与范围

### 1.1 目标
构建一个可在 Linux 服务器 24 小时常驻运行的最小系统，用于：
- 发布 AI 执行任务（支持 Claude / Codex）
- 串行执行任务（同一时间仅 1 个任务）
- 可视化查看任务状态与进度
- 查看任务运行日志
- 对失败任务进行人工重试

### 1.2 非目标（v1 明确不做）
- 不做登录与权限（默认内网访问）
- 不做并行执行
- 不做复杂工作流编排
- 不做多租户
- 不做 WebSocket（先用轮询）

---

## 2. 总体架构（方案 B：Web/API 与 Worker 分离）

v1 采用双进程架构：`web` 负责 UI/API，`worker` 负责调度与执行；两者共享同一个 SQLite 数据库，优先保证运行稳定与职责清晰。

### 2.1 组件
1. **Web UI**
   - 新建任务页
   - 任务列表页
   - 任务详情页（日志与时间线）

2. **API 层**
   - 任务创建、查询、重试等接口

3. **Worker（串行调度 + 执行器）**
   - 周期扫描待执行任务
   - 若当前无运行中任务，则取最早 `todo` 任务执行
   - 按任务 runner 选择 Claude 或 Codex 执行并采集日志

4. **存储层（SQLite）**
   - `tasks` 与 `task_logs` 两张核心表（web/worker 共享）

5. **守护运行（systemd）**
   - `web` 与 `worker` 分别由 systemd 管理并自动重启
   - worker 重启后执行恢复流程

### 2.2 架构选择原因
- web 与 worker 职责解耦，运行面更清晰
- 保持最小组件数（仅双进程）同时提升运维可控性
- 为后续并行化与多 worker 扩展保留演进空间

---

## 3. 数据模型与状态机

### 3.1 tasks 表
- `id` (uuid, PK)
- `title` (text, not null)
- `prompt` (text, not null)
- `runner` (`claude` | `codex`, not null, check)
- `status` (`todo` | `doing` | `blocked` | `done`, not null, check)
- `progress_text` (text, not null, default `Queued`)
- `attempt` (int, not null, default 0)
- `max_attempts` (int, not null, default 3)
- `error_reason` (text, nullable)
- `heartbeat_at` (datetime, nullable)
- `created_at` (datetime, not null)
- `started_at` (datetime, nullable)
- `finished_at` (datetime, nullable)

### 3.2 task_logs 表
- `id` (bigint, PK autoincrement)
- `task_id` (uuid, not null)
- `ts` (datetime, not null)
- `level` (`info` | `error`, not null)
- `source` (`scheduler` | `executor` | `runner`, not null)
- `message` (text, not null)

### 3.3 必要索引与约束
- `idx_tasks_status_created_at(status, created_at)`：调度与列表
- `idx_tasks_created_at(created_at)`：列表排序
- `idx_task_logs_task_id_id(task_id, id)`：日志增量拉取
- **全局串行硬约束**：`UNIQUE INDEX ... WHERE status='doing'`（确保全局最多一个 doing）

### 3.4 状态语义
- `todo`：待执行
- `doing`：执行中（系统全局唯一）
- `blocked`：执行失败/中断，需人工处理
- `done`：执行流程完成

### 3.5 attempt 语义
- `attempt` 表示**已执行次数**（不是“重试次数”）
- 新建任务时 `attempt=0`
- 每次进入 `doing` 前，`attempt += 1`
- `max_attempts` 表示允许的总执行次数上限

### 3.6 状态迁移
- 创建任务：`todo`
- 调度启动：`todo -> doing`（同时 `attempt += 1`）
- 正常完成：`doing -> done`
- 异常退出/超时/中断：`doing -> blocked`
- 人工重试：`blocked -> todo`（前提 `attempt < max_attempts`）
- 若 `attempt >= max_attempts`：保持 `blocked`，标记 `error_reason=retry_exhausted`

---

## 4. 执行流程与稳定性机制

### 4.1 可配置参数（含默认值）
- `SCHEDULER_TICK_SEC=3`
- `HEARTBEAT_INTERVAL_SEC=10`
- `STALE_DOING_SEC=60`
- `TASK_TIMEOUT_SEC=7200`

### 4.2 调度主循环（串行）
- 每个 tick 执行：
  1. 检查当前是否存在 `doing`（并依赖 DB 唯一约束兜底）
  2. 通过单事务抢占最早 `todo` 任务（`rows_affected=1` 视为成功）
  3. 抢占成功后启动执行器
- SQLite 落地约束：
  - 设置 `busy_timeout`（如 5000ms）
  - 抢占使用 `BEGIN IMMEDIATE` 事务，避免并发写争抢造成读到旧状态
  - 发生 `database is locked` 时，采用短退避重试（最多 3 次）
- 即使误启动多个实例，也由数据库约束保证不会并发 `doing`

### 4.3 执行器流程
1. 更新 `progress_text=Preparing runner`
2. 启动 runner（claude/codex）
3. 持续读取 stdout/stderr 并落库到 `task_logs`
4. 每 `HEARTBEAT_INTERVAL_SEC` 更新 `heartbeat_at`
5. exit code = 0：任务 `done`
6. exit code != 0 或异常：任务 `blocked`，写 `error_reason`

### 4.4 Runner Contract（执行契约）
- **输入**：`task_id`、`title`、`prompt`、`runner`、`timeout`（通过参数或标准输入传入）
- **runner 命令映射（v1 固定）**：
  - `runner=claude` -> `claude code --print --output-format text`（以 stdin 传入 prompt）
  - `runner=codex` -> `codex exec`（以 stdin 传入 prompt）
- **执行上下文**：固定工作目录、受控环境变量、受控 PATH
- **输出**：
  - stdout/stderr 逐行采集并写入 `task_logs`
  - exit code `0` 视为成功，非 `0` 视为失败
- **终止语义**：超时先发送 SIGTERM，宽限后 SIGKILL，并记录 `error_reason=timeout`

### 4.5 崩溃恢复
服务启动时：
- stale 判定时间基准：`last_seen_at = COALESCE(heartbeat_at, started_at)`
- 若 `now - last_seen_at > STALE_DOING_SEC`，则判定为失联 `doing`
- 为避免启动瞬时误判，增加一次性宽限：服务启动后前 15 秒不执行 stale 回收
- 将失联任务批量转为 `blocked`，`error_reason=worker_interrupted`
- 写系统日志记录恢复动作

### 4.6 防卡死与保活
- 单任务超时（`TASK_TIMEOUT_SEC`）自动 `blocked`
- `systemd`：`Restart=always`、`RestartSec=3`
- 健康检查接口 `/healthz` 返回：DB 可用性、运行中任务数、stale 任务数、关键配置摘要

### 4.7 日志存储策略
- **进程日志**：文件轮转（daily）
- **任务日志（task_logs）**：双阈值保留（取更严格者）
  - 仅保留最近 14 天
  - 每个任务最多保留最近 10000 行
- 清理机制：每小时执行一次后台清理任务；清理失败仅记录错误，不影响调度主流程

---

## 5. 最小 UI / API 设计

### 5.1 UI 页面
1. **任务列表页**
   - 列：`id / title / runner / status / progress / created_at / actions`
   - 支持按状态筛选
   - 动作：查看详情、重试（仅 blocked）

2. **新建任务页**
   - 字段：`title`、`runner`、`prompt`、`max_attempts`

3. **任务详情页**
   - 基本信息 + 状态时间线
   - 日志区域每 2 秒轮询刷新

### 5.2 输入与分页约束（防无界）
- `max_attempts`：取值范围 `1..10`（默认 3）
- `title` 最大长度：200 字符
- `prompt` 最大长度：20000 字符
- `page_size`：取值范围 `1..100`（默认 20）
- `GET /api/tasks/:id/logs` 单次最多返回 500 行（按 `id asc`）

### 5.3 API 合约（最小）
- `POST /api/tasks`
  - 创建任务，返回 `201`
- `GET /api/tasks`
  - 支持 `status/page/page_size`，默认按 `created_at desc`
- `GET /api/tasks/:id`
  - 返回任务详情
- `GET /api/tasks/:id/logs?since_id=`
  - 按 `id asc` 增量返回日志
- `POST /api/tasks/:id/retry`
  - `200`：重试成功（blocked -> todo）
  - `409`：任务状态不允许重试
  - `422`：`attempt >= max_attempts`
- `GET /healthz`
  - 返回服务健康与关键运行指标

---

## 6. 测试与验收

### 6.1 测试分层
1. **单元测试**
   - 状态迁移正确性
   - attempt/max_attempts 规则
   - 调度互斥（仅一个 doing）

2. **集成测试**
   - 创建 -> 执行 -> 写日志 -> 完成
   - runner 异常 -> blocked + error_reason
   - 超时终止 -> blocked(timeout)
   - 重启恢复逻辑正确

3. **24h 冒烟测试**
   - 连续提交多任务验证串行执行
   - 人工 kill 进程验证自动恢复
   - 长时间运行无卡死/无任务丢失/无重复执行

### 6.2 验收标准（DoD）
- Web 可创建任务并在列表页看到状态变化
- 任意时刻 `doing` 数量恒为 `<= 1`
- 详情页日志可持续增量读取
- 失败任务进入 `blocked` 且可在上限内重试
- 异常重启后，僵尸 `doing` 可自动转 `blocked`
- 24h 长跑中：任务丢失=0、重复执行=0、僵尸 `doing`=0

---

## 7. 后续演进（v2+）
- 在双进程基础上支持并行执行与配额控制
- 支持 Postgres 与可观测性增强
- 增加认证、审计与权限控制
