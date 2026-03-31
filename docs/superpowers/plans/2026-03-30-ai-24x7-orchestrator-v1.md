# AI 24x7 Orchestrator v1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付一个可在 Linux 常驻运行的最小 AI 任务编排系统：Web 发布任务、串行执行 Claude/Codex、可见状态与日志、失败可重试。

**Architecture:** 双进程架构（FastAPI Web/API + Worker + SQLite）。Web 进程只负责 UI/API，Worker 进程负责调度与执行；两者共享同一数据库。调度器每轮最多抢占一个任务并执行，数据库使用 `status='doing'` 的唯一约束确保全局串行。系统通过心跳、超时与重启恢复机制保证 24h 稳定运行。

**Tech Stack:** Python 3.11+, FastAPI, Uvicorn, SQLAlchemy 2.x, Alembic, Jinja2, pytest, systemd, logrotate

---

## File Structure (先定边界)

- Create: `pyproject.toml` — Python 依赖与测试配置
- Create: `app/main.py` — FastAPI 入口与路由注册
- Create: `app/config.py` — 配置与默认值（tick/heartbeat/timeout 等）
- Create: `app/db.py` — DB 引擎、会话、初始化
- Create: `app/models.py` — `Task`/`TaskLog` ORM 与索引约束
- Create: `app/schemas.py` — 请求/响应 DTO
- Create: `app/repository.py` — 任务与日志 CRUD、抢占 SQL
- Create: `app/scheduler.py` — 调度主循环与恢复逻辑
- Create: `app/executor.py` — runner 执行与 stdout/stderr 采集
- Create: `app/routers/api.py` — REST API
- Create: `app/routers/ui.py` — HTML 页面路由
- Create: `app/templates/base.html`
- Create: `app/templates/tasks_list.html`
- Create: `app/templates/task_new.html`
- Create: `app/templates/task_detail.html`
- Create: `app/static/style.css`
- Create: `scripts/run_worker.py` — 启动调度器/执行器循环
- Create: `deploy/ai-orchestrator-web.service` — web/api systemd unit
- Create: `deploy/ai-orchestrator-worker.service` — worker systemd unit（含迁移前置）
- Create: `deploy/logrotate/ai-orchestrator` — 进程日志 daily 轮转配置
- Create: `tests/conftest.py` — pytest fixtures（`db_session/client/task_factory/...`）
- Create: `tests/test_models_constraints.py`
- Create: `tests/test_scheduler_serial.py`
- Create: `tests/test_executor_transitions.py`
- Create: `tests/test_api_tasks.py`
- Create: `tests/test_recovery.py`

---

### Task 1: 初始化项目骨架与测试基建（可执行 TDD 起点）

**Files:**
- Create: `pyproject.toml`
- Create: `app/main.py`
- Create: `app/config.py`
- Create: `tests/conftest.py`
- Test: `tests/test_api_tasks.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_api_tasks.py
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)

def test_healthz_exists():
    r = client.get("/healthz")
    assert r.status_code == 200
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_api_tasks.py::test_healthz_exists -v`
Expected: FAIL with import/module error

- [ ] **Step 3: Write minimal implementation**

```python
# app/main.py
from fastapi import FastAPI

app = FastAPI()

@app.get("/healthz")
def healthz():
    return {"ok": True}
```

并创建 `tests/conftest.py` 最小夹具：
- `client`（FastAPI TestClient）
- `db_session`（测试数据库会话）
- `task_factory`、`stale_doing_task`、`seeded_task_with_logs` 等后续用夹具占位

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_api_tasks.py::test_healthz_exists -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml app/main.py app/config.py tests/conftest.py tests/test_api_tasks.py
git commit -m "chore: bootstrap service and pytest fixtures"
```

---

### Task 2: 建模 tasks/task_logs、迁移与串行硬约束

**Files:**
- Create: `app/db.py`
- Create: `app/models.py`
- Create: `alembic.ini`
- Create: `alembic/env.py`
- Create: `alembic/versions/0001_init_tasks_and_logs.py`
- Test: `tests/test_models_constraints.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_models_constraints.py
from app.models import TaskStatus

def test_status_enum_contains_required_states():
    assert {s.value for s in TaskStatus} == {"todo", "doing", "blocked", "done"}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_models_constraints.py::test_status_enum_contains_required_states -v`
Expected: FAIL with import error

- [ ] **Step 3: Write minimal implementation**

```python
# app/models.py
import enum

class TaskStatus(str, enum.Enum):
    TODO = "todo"
    DOING = "doing"
    BLOCKED = "blocked"
    DONE = "done"
```

再补全 ORM 模型、索引、`UNIQUE(status='doing')` 部分索引。
并补齐迁移闭环：
- 编写首个 Alembic migration（建表+索引+约束）
- 约定由 `deploy/ai-orchestrator-worker.service` 在启动前执行 `alembic upgrade head`（ExecStartPre）

- [ ] **Step 4: Run focused tests**

Run: `pytest tests/test_models_constraints.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/db.py app/models.py alembic.ini alembic/env.py alembic/versions/0001_init_tasks_and_logs.py tests/test_models_constraints.py
git commit -m "feat: add models and initial migration with serial execution constraint"
```

---

### Task 3: Repository 与原子抢占逻辑（含锁冲突重试）

**Files:**
- Create: `app/repository.py`
- Modify: `app/models.py`
- Test: `tests/test_scheduler_serial.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_scheduler_serial.py
from app.repository import claim_next_todo_task

def test_claim_returns_none_when_no_todo(db_session):
    assert claim_next_todo_task(db_session) is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_scheduler_serial.py::test_claim_returns_none_when_no_todo -v`
Expected: FAIL with import error

- [ ] **Step 3: Write minimal implementation**

实现 `claim_next_todo_task()`：
- 连接级设置 `PRAGMA busy_timeout=5000`
- `BEGIN IMMEDIATE`
- 仅抢占最早 `todo`
- 更新为 `doing` 且 `attempt += 1`
- `rows_affected == 1` 才成功
- 捕获 `database is locked`，短退避重试（最多 3 次）

- [ ] **Step 4: Run focused tests**

Run: `pytest tests/test_scheduler_serial.py -v`
Expected: PASS（包含以下场景）
- 无 todo 返回 None
- 抢占成功后状态为 doing 且 attempt+1
- 锁冲突时触发最多 3 次短退避后返回明确错误

- [ ] **Step 5: Commit**

```bash
git add app/repository.py app/models.py tests/test_scheduler_serial.py
git commit -m "feat: implement atomic todo claim with sqlite transaction semantics"
```

---

### Task 4: Executor（runner 调用、日志采集、状态收敛）

**Files:**
- Create: `app/executor.py`
- Modify: `app/repository.py`
- Test: `tests/test_executor_transitions.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_executor_transitions.py
from app.executor import finalize_status

def test_finalize_sets_done_on_zero_exit(task_factory):
    t = task_factory(status="doing")
    finalize_status(t, exit_code=0, error=None)
    assert t.status == "done"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_executor_transitions.py::test_finalize_sets_done_on_zero_exit -v`
Expected: FAIL with import error

- [ ] **Step 3: Write minimal implementation**

实现执行器：
- 调用 `subprocess.Popen`
- 逐行读取 stdout/stderr 写入 `task_logs`
- 周期更新 `heartbeat_at`
- 超时 `SIGTERM -> grace -> SIGKILL`
- 退出码 0 => `done`，非 0 => `blocked`
- 落实 Runner Contract：
  - 入参必须包含 `task_id/title/prompt/runner/timeout`
  - `runner=claude` 固定映射到 `claude code --print --output-format text`
  - `runner=codex` 固定映射到 `codex exec`
  - 使用固定 `cwd`
  - 显式构造受控 `env`/`PATH`（白名单透传）

- [ ] **Step 4: Run focused tests**

Run: `pytest tests/test_executor_transitions.py -v`
Expected: PASS（包含 Runner Contract 断言：参数完整、cwd 固定、env/PATH 受控）

- [ ] **Step 5: Commit**

```bash
git add app/executor.py app/repository.py tests/test_executor_transitions.py
git commit -m "feat: add runner executor with streaming logs and timeout handling"
```

---

### Task 5: Scheduler 主循环、stale 恢复与清理任务

**Files:**
- Create: `app/scheduler.py`
- Modify: `app/config.py`
- Modify: `app/repository.py`
- Test: `tests/test_recovery.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_recovery.py
from app.scheduler import mark_stale_doing_as_blocked

def test_recovery_marks_stale_doing_task(db_session, stale_doing_task):
    changed = mark_stale_doing_as_blocked(db_session)
    assert changed == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_recovery.py::test_recovery_marks_stale_doing_task -v`
Expected: FAIL with import error

- [ ] **Step 3: Write minimal implementation**

实现：
- `last_seen_at = COALESCE(heartbeat_at, started_at)`
- 启动后 15s 宽限
- `STALE_DOING_SEC` 阈值转换 `doing -> blocked`
- 每小时执行日志保留清理（14天/每任务1w行）

- [ ] **Step 4: Run focused tests**

Run: `pytest tests/test_recovery.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/scheduler.py app/config.py app/repository.py tests/test_recovery.py
git commit -m "feat: add scheduler loop with stale recovery and log retention cleanup"
```

---

### Task 6: API（任务创建/列表/详情/日志/retry）

**Files:**
- Create: `app/schemas.py`
- Create: `app/routers/api.py`
- Modify: `app/main.py`
- Test: `tests/test_api_tasks.py`

- [ ] **Step 1: Write the failing test**

```python
def test_create_task_returns_201(client):
    r = client.post("/api/tasks", json={
        "title": "demo",
        "prompt": "run task",
        "runner": "claude",
        "max_attempts": 3,
    })
    assert r.status_code == 201

def test_create_task_rejects_invalid_max_attempts(client):
    r = client.post("/api/tasks", json={
        "title": "demo",
        "prompt": "run task",
        "runner": "claude",
        "max_attempts": 99,
    })
    assert r.status_code == 422

def test_create_task_rejects_oversize_title(client):
    r = client.post("/api/tasks", json={
        "title": "x" * 201,
        "prompt": "run task",
        "runner": "claude",
        "max_attempts": 3,
    })
    assert r.status_code == 422

def test_logs_endpoint_limits_batch_size(client, seeded_task_with_logs):
    r = client.get(f"/api/tasks/{seeded_task_with_logs}/logs?since_id=0")
    assert r.status_code == 200
    assert len(r.json()["items"]) <= 500
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_api_tasks.py::test_create_task_returns_201 -v`
Expected: FAIL with 404

- [ ] **Step 3: Write minimal implementation**

实现接口：
- `POST /api/tasks`
- `GET /api/tasks`（默认 `created_at desc`，并校验 `page/page_size` 边界）
- `GET /api/tasks/{id}`
- `GET /api/tasks/{id}/logs?since_id=`
- `POST /api/tasks/{id}/retry`（200/409/422，且 `attempt >= max_attempts` 时写入 `error_reason=retry_exhausted`）
- 严格实现输入边界：
  - `max_attempts: 1..10`
  - `title <= 200`
  - `prompt <= 20000`
  - `page_size: 1..100`
  - `logs` 单次最多 500 行

- [ ] **Step 4: Run API tests**

Run: `pytest tests/test_api_tasks.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/schemas.py app/routers/api.py app/main.py tests/test_api_tasks.py
git commit -m "feat: implement task lifecycle APIs with validation and retry guards"
```

---

### Task 7: 最小 Web UI（三页）

**Files:**
- Create: `app/routers/ui.py`
- Create: `app/templates/base.html`
- Create: `app/templates/tasks_list.html`
- Create: `app/templates/task_new.html`
- Create: `app/templates/task_detail.html`
- Create: `app/static/style.css`
- Modify: `app/main.py`
- Test: `tests/test_api_tasks.py`

- [ ] **Step 1: Write the failing test**

```python
def test_tasks_page_renders(client):
    r = client.get("/tasks")
    assert r.status_code == 200
    assert "任务" in r.text
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_api_tasks.py::test_tasks_page_renders -v`
Expected: FAIL with 404

- [ ] **Step 3: Write minimal implementation**

实现页面：
- `/tasks` 列表页（状态筛选）
- `/tasks/new` 新建页
- `/tasks/{id}` 详情页（2s 轮询日志）

- [ ] **Step 4: Run focused tests**

Run: `pytest tests/test_api_tasks.py::test_tasks_page_renders -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/routers/ui.py app/templates app/static/style.css app/main.py tests/test_api_tasks.py
git commit -m "feat: add minimal web console for task submission and monitoring"
```

---

### Task 8: Web/Worker 启动与 systemd 双进程部署验证

**Files:**
- Create: `scripts/run_worker.py`
- Create: `deploy/ai-orchestrator-web.service`
- Create: `deploy/ai-orchestrator-worker.service`
- Create: `deploy/logrotate/ai-orchestrator`
- Modify: `app/main.py`
- Test: `tests/test_scheduler_serial.py`
- Test: `tests/test_api_tasks.py`

- [ ] **Step 1: Write the failing test**

```python
def test_scheduler_tick_does_not_start_second_doing(db_session, two_todo_tasks):
    # 第一次 tick 抢占一个任务后，第二次 tick 不应再抢占
    ...

def test_healthz_returns_required_runtime_metrics(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert "db_ok" in body
    assert "doing_count" in body
    assert "stale_doing_count" in body
    assert "config" in body
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_scheduler_serial.py::test_scheduler_tick_does_not_start_second_doing -v`
Expected: FAIL

- [ ] **Step 3: Write minimal implementation**

实现：
- `scripts/run_worker.py` 周期执行 scheduler tick
- `deploy/ai-orchestrator-web.service` 仅启动 web/api
- `deploy/ai-orchestrator-worker.service` 仅启动 worker，且 `ExecStartPre=alembic upgrade head`
- 两个 unit 均启用 `Restart=always` 与环境变量加载
- `/healthz` 增加运行指标字段（web 返回 DB 可用性 + 任务统计）
- 增加进程日志轮转配置（daily），并在部署说明中给出启用方式

- [ ] **Step 4: Run full test suite + smoke**

Run: `pytest -v`
Expected: 全部 PASS

Run: `uvicorn app.main:app --host 0.0.0.0 --port 8000`
Expected: `/healthz` 正常、可创建任务、任务可推进到 `done/blocked`

- [ ] **Step 5: Commit**

```bash
git add scripts/run_worker.py deploy/ai-orchestrator-web.service deploy/ai-orchestrator-worker.service app/main.py tests/test_scheduler_serial.py tests/test_api_tasks.py
git commit -m "feat: add dual-process runtime and systemd deployment units"
```

---

## Cross-Task Verification Checklist

- [ ] 使用 `@superpowers:test-driven-development` 执行每个任务（先测后改）
- [ ] 每个任务完成后运行对应最小测试集
- [ ] 至少在 Task 8 前运行一次全量 `pytest -v`
- [ ] 手动验证：
  - [ ] 连续提交 5 个任务，始终只有 1 个 `doing`
  - [ ] 人工终止 worker 进程后自动恢复
  - [ ] stale `doing` 能被回收为 `blocked`
  - [ ] `retry` 在达到上限后返回 422

## Suggested Implementation Order

1) Task 1 -> 2 -> 3（先把模型与串行抢占闭环打通）
2) Task 4 -> 5（执行与恢复）
3) Task 6 -> 7（API 与 UI）
4) Task 8（部署与验收）
