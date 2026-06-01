# 订阅显示效果优化

## TL;DR

> **Quick Summary**: 优化 AI 摘要生成质量，重构 Telegram 推送格式：默认只发文字消息，通过交互按钮控制风格切换和图片相册展示。
>
> **Deliverables**:
> - 4 种风格的 AI 提示词全部重写（concise/normal/detailed/humorous）
> - Telegram 推送去掉自动相册，改为按钮触发
> - 新增「🖼 查看图片」按钮回调处理
> - Telegraph 链接嵌入文字末尾
> - 新增 pytest 测试覆盖新逻辑
>
> **Estimated Effort**: Medium
> **Parallel Execution**: YES - 2 waves
> **Critical Path**: Task 1 → Task 3 → Task 4

---

## Context

### Original Request
订阅显示效果不好，需要调整：
- AI 摘要内容不对（生成无关内容/空壳）
- 文字消息和图片相册应整合
- 图片相册 10 张太乱
- Telegraph 开头 AI 总结也不对

### Interview Summary
**Key Decisions**:
- **AI 摘要**：重写4种风格为自然段落式，严格约束模型基于输入数据生成
- **推送格式**：默认只发文字消息+2个按钮，去掉自动相册发送
- **图片相册**：按钮 🖼 查看图片 触发后发送原版10张相册组
- **风格切换**：按钮 🔄 换风格 循环切换 normal→humorous→detailed→concise
- **Telegraph 链接**：放在文字末尾作为内联超链接
- **测试**：新增 pytest 测试
- **范围**：仅改 ai_service.py / notification_service.py / telegram_polling.py

**New Style Content**:
| 风格 | 温度 | 内容结构 |
|------|------|----------|
| concise | 0.3 | 📌一句话趋势 + 🔥最热 + 👀再看 |
| normal | 0.4 | 📋今日概览 + 📊热度排行Top3 + 💡一句话点评 |
| detailed | 0.5 | 📈趋势概览 + 🔍Top3深度解读 + 📌其他关注 |
| humorous | 0.7 | 😏今日槽点 + 🔥热评(3条) + 👀顺便一提 |

---

## Work Objectives

### Core Objective
重写 AI 摘要提示词 + 重构 Telegram 推送交互格式，提升订阅内容的可读性和用户体验。

### Concrete Deliverables
- `app/services/ai_service.py` — STYLE_PRESETS 全部重写
- `app/services/notification_service.py` — 推送逻辑改为"默认只发文字+按钮"
- `app/services/telegram_polling.py` — 新增 show_images 回调 + 按钮布局更新
- `tests/test_display.py` — 新增测试文件

### Definition of Done
- [ ] AI 摘要生成：运行 `pytest tests/test_display.py -v` → 全部通过
- [ ] Telegram 推送：模拟执行不再自动发相册组
- [ ] 按钮回调：change_style 循环切换4种风格
- [ ] 按钮回调：show_images 发送原始10张媒体组

### Must Have
- AI 摘要必须严格基于输入数据生成，不得编造无关内容
- 默认推送不得自动发送媒体组
- 🔄 换风格 按钮正常工作，循环所有4种风格
- 🖼 查看图片 按钮正常工作，发送10张媒体组+caption
- Telegraph 链接以内联方式放在文字末尾

### Must NOT Have (Guardrails)
- 不修改 API 响应 schema 和 CRUD 逻辑
- 不修改 Redis 客户端和队列逻辑
- 不修改 Docker 配置和部署文件
- 不修改 Telegram 轮询的 _poll_loop（只改回调处理）
- 不删除现有英文(en_)风格预设，同步更新

---

## Verification Strategy

> **ZERO HUMAN INTERVENTION** - ALL verification is agent-executed.

### Test Decision
- **Infrastructure exists**: YES (pytest + pytest-asyncio)
- **Automated tests**: YES (tests-after)
- **Framework**: pytest + pytest-asyncio
- **New test file**: `tests/test_display.py`

### QA Policy
Every task MUST include agent-executed QA scenarios.

---

## Execution Strategy

### Parallel Execution Waves

```
Wave 1 (Parallel — 3 tasks, AI + Notification + Polling):
├── Task 1: Rewrite AI style prompts (ai_service.py)
├── Task 2: Restructure notification flow (notification_service.py)
└── Task 3: Update callback handlers + button layout (telegram_polling.py)

Wave FINAL (Parallel — 2 tasks, test + verification):
├── Task F1: Add pytest tests
├── Task F2: Plan compliance audit
└── Task F3: Full integration verification
```

---

## TODOs

### Wave 1 — Core logic rewrite (3 tasks, fully parallel)

- [ ] 1. **Rewrite AI style prompts** — `app/services/ai_service.py`

  **What to do**:
  - Rewrite all 4 Chinese style prompts in `STYLE_PRESETS` (`concise`, `normal`, `detailed`, `humorous`) with NEW content structure:
    - **concise** (temp 0.3): 📌一句话趋势 + 🔥最热(标题+热度) + 👀再看(标题+热度)
    - **normal** (temp 0.4): 📋今日概览(2-3句趋势) + 📊热度排行Top3(标题-热度-简评) + 💡一句话点评
    - **detailed** (temp 0.5): 📈趋势概览 + 🔍Top3深度解读(背景/分析/影响各60字+) + 📌其他关注
    - **humorous** (temp 0.7): 😏今日槽点 + 🔥热评(3条趣味点评) + 👀顺便一提
  - CRITICAL: Each prompt MUST include these constraints:
    - "所有引用标题必须来自上面的数据列表，不得编造"
    - "简评必须结合热度值和内容摘要撰写"
    - Explicit output format (emojis and structure markers)
  - Update the 4 English (`en_`) variants with corresponding English translations
  - Keep existing `detect_language()` and `_fallback_content()` logic unchanged

  **Must NOT do**:
  - Do NOT change `generate_notification_content()` function signature or flow
  - Do NOT change `_fallback_content()` logic
  - Do NOT remove existing style keys from STYLE_PRESETS
  - Do NOT change temperature values for existing en_ styles

  **Recommended Agent Profile**:
  - **Category**: `unspecified-high` — Technical prompt engineering with specific format requirements
  - **Skills**: Not applicable

  **Parallelization**:
  - **Can Run In Parallel**: YES
  - **Parallel Group**: Wave 1 (with Tasks 2, 3)
  - **Blocks**: None (all Wave 1 tasks are independent)
  - **Blocked By**: None

  **References**:
  - `app/services/ai_service.py:10-115` — Current STYLE_PRESETS dict to be fully replaced
  - `app/services/ai_service.py:154-213` — `generate_notification_content()` — caller of the prompts, verify no breaking changes
  - `app/services/content_fetcher.py:45-51` — Data structure of items (title, url, hot, image, summary) — ensure prompts reference correct fields
  - `app/services/subscription_service.py:112-133` — How data flows from fetch → AI

  **Acceptance Criteria**:
  - [ ] All 8 style keys (4 zh + 4 en) present in STYLE_PRESETS
  - [ ] Each prompt includes explicit data-grounded constraint language
  - [ ] `STYLE_PRESETS["concise"]["temperature"] == 0.3`
  - [ ] `STYLE_PRESETS["normal"]["temperature"] == 0.4`
  - [ ] `STYLE_PRESETS["detailed"]["temperature"] == 0.5`
  - [ ] `STYLE_PRESETS["humorous"]["temperature"] == 0.7`

  **QA Scenarios**:
  ```
  Scenario: Verify prompt structure integrity
    Tool: Bash
    Preconditions: File app/services/ai_service.py is readable
    Steps:
      1. Parse STYLE_PRESETS dict from the file
      2. Verify all 8 keys exist: concise, normal, detailed, humorous, en_concise, en_normal, en_detailed, en_humorous
      3. For each key, verify "prompt" key exists as non-empty string
      4. Verify each prompt contains data-grounded constraints (e.g., "数据", "列表", "标题" keywords for zh; "data", "list", "title" for en)
    Expected Result: 8 style keys, each with valid prompt string containing grounding keywords
    Evidence: .omo/evidence/task-1-prompt-structure.txt
  ```

- [ ] 2. **Restructure Telegram notification flow** — `app/services/notification_service.py`

  **What to do**:
  - Modify `_send_telegram_notification()` method:
    1. Remove the call to `_send_media_group()` — media group should NOT be auto-sent
    2. Only call `_send_summary_text()` to send the text message
    3. Pass telegraph_url to message formatting for inline link at bottom
  - Modify `_send_summary_text()` to include inline Telegraph link:
    - Update text format: add `\n📖 <a href="{telegraph_url}">查看全文详情</a>` at bottom of message
    - Keep the rest of the format: header + AI summary + count + Telegraph link
  - Modify `_build_inline_keyboard()` to produce 2 buttons:
    - Row 1: `🔄 换风格` (callback_data: `change_style:{sub_id}:{style}`) | `🖼 查看图片` (callback_data: `show_images:{sub_id}`)
    - Remove "📖 查看全文" button (it's now inline in text)
  - Update `send_notification()` result — remove `media_result` from return dict since media group is not auto-sent

  **Must NOT do**:
  - Do NOT modify `_send_media_group()` — keep it intact, it's still used by show_images callback
  - Do NOT modify `_save_history()` — history should still work
  - Do NOT modify `_call_telegram_api()` — Telegram API call remains same
  - Do NOT modify `_create_telegraph_page()` — Telegraph page creation remains same

  **Recommended Agent Profile**:
  - **Category**: `unspecified-high` — Medium complexity refactoring of notification flow
  - **Skills**: Not applicable

  **Parallelization**:
  - **Can Run In Parallel**: YES
  - **Parallel Group**: Wave 1 (with Tasks 1, 3)
  - **Blocks**: None
  - **Blocked By**: None

  **References**:
  - `app/services/notification_service.py:61-97` — `_send_telegram_notification()` — main target for restructuring
  - `app/services/notification_service.py:99-111` — `_send_summary_text()` — modify to add inline Telegraph link and 2-button keyboard
  - `app/services/notification_service.py:153-162` — `_build_inline_keyboard()` — change to 2 buttons
  - `app/services/notification_service.py:113-151` — `_send_media_group()` — keep intact for callback use
  - `app/services/telegram_polling.py:171-188` — Current `_build_keyboard()` in polling — reference for button pattern consistency

  **Acceptance Criteria**:
  - [ ] `_send_telegram_notification()` no longer calls `_send_media_group()`
  - [ ] `_send_summary_text()` includes inline Telegraph link at bottom
  - [ ] `_build_inline_keyboard()` returns exactly 2 buttons (换风格 + 查看图片)
  - [ ] `_send_media_group()` still exists and is fully functional

  **QA Scenarios**:
  ```
  Scenario: Verify notification flow change
    Tool: Bash (grep + python syntax check)
    Preconditions: File modified
    Steps:
      1. grep for "_send_media_group" in notification_service.py — verify it only appears in function definition, not in _send_telegram_notification
      2. grep for "查看全文详情" — verify it appears in _send_summary_text as inline link
      3. grep for "show_images" in _build_inline_keyboard — verify callback_data exists
      4. python -c "import ast; ast.parse(open('app/services/notification_service.py').read())" — verify syntax
    Expected Result: Media group not auto-called, telegraph link inline, 2 buttons configured
    Evidence: .omo/evidence/task-2-flow-verification.txt
  ```

- [ ] 3. **Update callback handlers and button layout** — `app/services/telegram_polling.py`

  **What to do**:
  - Add `show_images` callback handler in `_handle_update()`:
    - Parse `show_images:{sub_id}` callback data
    - Call new method `_handle_show_images(cq_id, chat_id, sub_id)`
  - Implement `_handle_show_images()`:
    1. Answer callback query with "正在加载图片..."
    2. Fetch history item by sub_id from Redis (`redis_client.get_history_ids()` + `get_history_item()`)
    3. Get items list from history record
    4. Build media group payload (same logic as `notification_service._send_media_group()`)
    5. Send media group via Telegram API (`sendMediaGroup`)
    6. Answer callback query with "已发送"
  - Update `_build_keyboard()` to match notification_service's 2-button layout:
    - `🔄 换风格` (callback_data: `change_style:{sub_id}:{style}`)
    - `🖼 查看图片` (callback_data: `show_images:{sub_id}`)
  - Update `_send_message()` — add telegraph_url as inline text link
  - Update `_handle_change_style()` — integrate telegraph URL inline in text
  - Add import for `json` at top (for media group payload building)

  **Must NOT do**:
  - Do NOT modify `_poll_loop()` or `_poll_once()` — polling infrastructure is solid
  - Do NOT modify `_answer_callback()` — standard callback response
  - Do NOT modify `_get_last_sub_id()` — fallback logic is fine

  **Recommended Agent Profile**:
  - **Category**: `unspecified-high` — New callback handler + integration with Redis
  - **Skills**: Not applicable

  **Parallelization**:
  - **Can Run In Parallel**: YES
  - **Parallel Group**: Wave 1 (with Tasks 1, 2)
  - **Blocks**: None
  - **Blocked By**: None

  **References**:
  - `app/services/telegram_polling.py:70-89` — `_handle_update()` — add new `show_images` branch
  - `app/services/telegram_polling.py:91-150` — `_handle_change_style()` — keep as model for new handler
  - `app/services/telegram_polling.py:171-188` — `_build_keyboard()` — update to 2 buttons
  - `app/services/notification_service.py:113-151` — `_send_media_group()` — copy media group building logic for `_handle_show_images()`
  - `app/core/redis_client.py` — Redis client methods `get_history_ids()` and `get_history_item()` — understand their return types
  - `app/services/telegram_polling.py:16` — `STYLE_CYCLE` — style cycling list (keep as-is)

  **Acceptance Criteria**:
  - [ ] `_handle_update()` recognizes `show_images` callback action
  - [ ] `_handle_show_images()` method exists and sends media group
  - [ ] `_build_keyboard()` returns 2 buttons matching notification service
  - [ ] Telegraph URL appears inline in message text
  - [ ] Syntax check passes: `python -c "import ast; ast.parse(open('app/services/telegram_polling.py').read())"`

  **QA Scenarios**:
  ```
  Scenario: Verify callback handler structure
    Tool: Bash (grep + python syntax)
    Preconditions: File modified
    Steps:
      1. grep for "show_images" in telegram_polling.py
      2. Verify _handle_update has "show_images" in the if-elif chain
      3. Verify _handle_show_images method exists
      4. Verify _build_keyboard contains "show_images" callback_data
      5. python -c "import ast; ast.parse(open('app/services/telegram_polling.py').read())" — verify syntax
    Expected Result: All required callback structures present and syntactically valid
    Evidence: .omo/evidence/task-3-callback-structure.txt
  ```

---

## Final Verification Wave

- [ ] F1. **Add pytest tests for display/polling logic**

  **What to do**:
  - Create `tests/test_display.py` with the following test cases:
    1. `test_style_presets_structure()` — Verify all 8 STYLE_PRESETS keys exist with valid prompt/temperature/max_tokens
    2. `test_style_presets_grounding()` — Verify each prompt contains data-grounding keywords (必须/数据/标题 for zh, must/data/title for en)
    3. `test_notification_keyboard_buttons()` — Mock `_build_inline_keyboard()` and verify it returns exactly 2 buttons with correct callback_data format
    4. `test_notification_no_media_group_auto()` — Verify `_send_telegram_notification()` no longer calls `_send_media_group()` (mock-based approach)
    5. `test_telegraph_link_inline()` — Verify `_send_summary_text()` includes Telegraph URL in text, NOT in keyboard
    6. `test_polling_show_images_handler()` — Mock Redis history and verify `_handle_show_images()` calls `sendMediaGroup`
    7. `test_polling_change_style_cycle()` — Verify style cycling: normal→humorous→detailed→concise→normal
    8. `test_polling_build_keyboard()` — Verify telegram_polling's `_build_keyboard()` returns 2-button layout

  - Use `pytest-asyncio` for async tests (`@pytest.mark.asyncio`)
  - Mock Redis calls (`redis_client.get_history_ids`, `redis_client.get_history_item`)
  - Mock aiohttp sessions for Telegram API calls

  **Must NOT do**:
  - Do NOT modify existing tests in `tests/test_subscriptions.py`
  - Do NOT remove existing test fixtures from `tests/conftest.py`

  **Recommended Agent Profile**:
  - **Category**: `unspecified-high` — Test infrastructure and async mocking
  - **Skills**: Not applicable

  **Parallelization**:
  - **Can Run In Parallel**: NO (runs after Wave 1 implementation)
  - **Parallel Group**: Final Wave
  - **Blocks**: None
  - **Blocked By**: Tasks 1, 2, 3 (must run against implemented code)

  **References**:
  - `tests/test_subscriptions.py` — Existing test patterns (mock Redis, async setup)
  - `tests/conftest.py` — Test fixtures
  - `app/services/notification_service.py:153-162` — `_build_inline_keyboard()` — target for keyboard tests
  - `app/services/notification_service.py:61-97` — `_send_telegram_notification()` — target for media group test
  - `app/services/telegram_polling.py:91-150` — `_handle_change_style()` — target for style cycle test
  - `app/services/telegram_polling.py:171-188` — `_build_keyboard()` — target for polling keyboard test
  - `app/services/ai_service.py:10-115` — STYLE_PRESETS — target for structure tests

  **Acceptance Criteria**:
  - [ ] `tests/test_display.py` created with ≥8 test functions
  - [ ] `pytest tests/test_display.py -v` → ALL PASS
  - [ ] `pytest tests/ -v` → ALL PASS (no regressions)

  **QA Scenarios**:
  ```
  Scenario: Run new display tests
    Tool: Bash
    Preconditions: All Wave 1 tasks completed
    Steps:
      1. pytest tests/test_display.py -v
      2. Assert all tests pass
      3. pytest tests/ -v
      4. Assert no existing tests broken
    Expected Result: All 8 new tests pass, existing tests pass
    Evidence: .omo/evidence/task-F1-test-results.txt
  ```

- [ ] F2. **Plan compliance audit** — `unspecified-high`

  Read the plan end-to-end. For each "Must Have": verify implementation exists (read file, grep for key signatures). For each "Must NOT Have": search codebase for forbidden patterns. Check evidence files in .omo/evidence/. Compare deliverables against plan.

  **Expected Output**:
  ```
  Must Have [N/N] | Must NOT Have [N/N] | Tasks [N/N] | VERDICT: APPROVE/REJECT
  ```

- [ ] F3. **Full integration verification** — `unspecified-high`

  Run ALL tests and do a manual code review:
  1. `pytest tests/ -v` — All tests pass
  2. `python -c "import ast; ast.parse(open('app/services/ai_service.py').read())"` — Syntax OK
  3. Same syntax check for notification_service.py and telegram_polling.py
  4. Verify no accidental removal of `_send_media_group()` in notification_service.py
  5. Verify import of `json` in telegram_polling.py for media group payload building
  6. Verify each file's line count didn't decrease dramatically (no accidental deletions)
  7. Verify `grep "sendMediaGroup" app/services/telegram_polling.py` — exists in show_images handler

  **Expected Output**:
  ```
  Tests [N pass/N fail] | Syntax [PASS/FAIL] | Files [N/N checked] | VERDICT
  ```

---

## Commit Strategy

- **1-3**: Group commit
  - Message: `feat(display): rewrite AI prompts, restructure Telegram push, add image album callback`
  - Files: `app/services/ai_service.py app/services/notification_service.py app/services/telegram_polling.py`
  - Pre-commit: `pytest tests/ -v`

- **F1**: Separate commit
  - Message: `test(display): add display/polling test suite`
  - Files: `tests/test_display.py`
  - Pre-commit: `pytest tests/ -v`

---

## Success Criteria

### Verification Commands
```bash
pytest tests/test_display.py -v   # New display tests pass
pytest tests/ -v                   # All tests pass (no regressions)
```

### Final Checklist
- [ ] All "Must Have" present
- [ ] All "Must NOT Have" absent
- [ ] All tests pass
