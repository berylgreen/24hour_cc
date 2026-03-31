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

## Review

- 已将方案从单进程调整为你确认的“双进程（Web/API + Worker）”。
- 设计文档已同步修订并消除与计划文档的架构冲突。
- 实施计划已补齐阻塞项：pytest fixtures 基建、迁移闭环（worker ExecStartPre）、runner 命令映射、日志轮转部署项。
- 当前可进入执行阶段。
