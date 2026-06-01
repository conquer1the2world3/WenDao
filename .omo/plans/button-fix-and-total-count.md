# 按钮修复 + 数量修正

## TL;DR

> **Quick Summary**: 修复 Telegram 交互按钮（换风格/查看图片）无响应问题，将展示数量修正为 10 条。
>
> **Deliverables**:
> - `app/main.py` — 在 lifespan 中启动 TelegramPolling 轮询服务
> - `app/services/subscription_service.py` — 修正 total 值为实际展示条数
>
> **Estimated Effort**: Quick
> **Parallel Execution**: NO — 2 sequential tasks

---

## Context

### Problem 1: 按钮无响应
`TelegramPolling` 轮询服务只在 `app/worker.py` 中启动，但用户通过 `uvicorn app.main:app` 或 Docker 运行主应用时，`main.py` 的 `lifespan` 没有启动轮询服务。这意味着：
- Telegram Bot 收到按钮点击（callback_query）
- 但没有服务去 `getUpdates` 拉取这些 callback
- 用户点击按钮后看不到任何反馈

### Problem 2: 显示数量不对
`_process_news_subscription()` 中 `total` 设为 `result["count"]`（20），但实际仅展示前 10 条。应改为展示 `len(items[:10])` 即 10。

### Root Cause Analysis
- `main.py:lifespan` 缺少 `TelegramPolling` 的 `start()`/`stop()` 调用
- `subscription_service.py:123` 使用了错误的计数值

---

## Work Objectives

### Core Objective
修复按钮交互和数量显示，确保用户侧体验正确。

### Definition of Done
- [ ] `main.py` 启动时自动启动 TelegramPolling，关闭时正确停止
- [ ] 消息中显示 `10 条热门话题` 而不是 20
- [ ] 按钮点击后可正常切换风格或查看图片
- [ ] 语法检查通过，测试全部通过

### Must Have
- TelegramPolling 必须在 main.py 的 lifespan 中启动（与 worker.py 一致）
- `total` 必须等于实际展示的 items 数量（10）

### Must NOT Have
- 不修改按钮格式、回调逻辑、AI 提示词
- 不修改测试文件

---

## Verification Strategy

> **ZERO HUMAN INTERVENTION**

### QA Policy
Task 1: `python3 -c "import ast; ast.parse(open('app/main.py').read())"` → OK
Task 2: `sed -n '112,133p' app/services/subscription_service.py` → total 为 10
Final: `python3 -m pytest tests/ -v` → ALL PASS

---

## TODOs

- [ ] 1. **启动 TelegramPolling 轮询服务** — `app/main.py`

  **What to do**:
  - 在 `main.py` 顶部添加 import: `from app.services.telegram_polling import TelegramPolling`
  - 在 `lifespan` 函数内（`yield` 之前）添加：
    ```python
    telegram_polling = TelegramPolling()
    await telegram_polling.start()
    ```
  - 在 `lifespan` 函数内（`yield` 之后，关闭阶段）添加：
    ```python
    await telegram_polling.stop()
    ```
  - 参考 `app/worker.py:80-98` 中的模式

  **Must NOT do**:
  - 不要修改调度器、Redis、RAG 等启动逻辑
  - 不要修改 `TelegramPolling` 类本身

  **References**:
  - `app/worker.py:80-98` — worker 模式中启动/停止轮询服务的完整代码
  - `app/main.py:20-45` — 当前 lifespan 函数

  **Acceptance Criteria**:
  - [ ] `TelegramPolling` 导入在 main.py 中
  - [ ] `telegram_polling.start()` 在 yield 前调用
  - [ ] `telegram_polling.stop()` 在 yield 后调用

  **QA**:
  ```
  Scenario: Verify main.py imports and lifespan
    Tool: Bash
    Steps:
      1. grep "TelegramPolling" app/main.py → found
      2. grep "telegram_polling.start" app/main.py → found in lifespan
      3. grep "telegram_polling.stop" app/main.py → found in lifespan
      4. python3 -c "import ast; ast.parse(open('app/main.py').read())" → OK
    Evidence: .omo/evidence/task-1-main-verified.txt
  ```

- [ ] 2. **修正 total 为实际展示条数** — `app/services/subscription_service.py`

  **What to do**:
  - 将 `_process_news_subscription()` 中的 `"total": result["count"]` 改为 `"total": len(items[:10])`
  - 优化变量名：`items = result.get("items", [])[:10]` 直接在取的时候切片
  - 确保 `total` 和 `items` 长度一致

  **Must NOT do**:
  - 不要修改抓取逻辑（仍 fetch 20 条，取前 10）
  - 不要修改 AI 提示词或通知发送逻辑

  **References**:
  - `app/services/subscription_service.py:112-133` — `_process_news_subscription()` 完整函数

  **Acceptance Criteria**:
  - [ ] `total` 值等于 `len(items)`，且 items 为前 10 条
  - [ ] `sed -n '112,133p' app/services/subscription_service.py | grep total` → 显示 `len(items)`

  **QA**:
  ```
  Scenario: Verify total matches actual items count
    Tool: Bash
    Steps:
      1. sed -n '112,133p' app/services/subscription_service.py | grep -E "total|items"
      2. Assert total = len(items)
    Evidence: .omo/evidence/task-2-total-verified.txt
  ```

---

## Final Verification

- [ ] F1. **Full test suite**
  ```bash
  python3 -m pytest tests/ -v
  ```
  28 passed expected.

- [ ] F2. **Syntax check all modified files**
  ```bash
  python3 -c "import ast; ast.parse(open('app/main.py').read())" && \
  python3 -c "import ast; ast.parse(open('app/services/subscription_service.py').read())"
  ```

---

## Commit Strategy

- **Message**: `fix(display): start Telegram polling in main app, fix total to 10 items`
- **Files**: `app/main.py app/services/subscription_service.py`
- **Pre-commit**: `python3 -m pytest tests/ -v`
