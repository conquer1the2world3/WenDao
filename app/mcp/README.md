# AI Subscription Assistant MCP Server

原生 MCP（Model Context Protocol）服务，将 `WenDao` 的订阅管理、配置热修改、预设发现、手动触发/重试、历史记录、RAG 语义检索、系统监控与阶段化运行快照（`RunStore`）以统一结构化 JSON 协议暴露给外部 AI 客户端（Claude Desktop / Cursor / Antigravity 等主流 MCP 客户端）。

## 启动方式

需要 Python 环境中安装 `pip install -r requirements-mcp.txt`（包含 `mcp>=1.0.0`，同时兼容 `mcp 1.x` 的 `FastMCP` 与 `mcp 2.x` 的 `MCPServer`）以及 `httpx`。

```bash
# 默认 stdio 传输，自动连接 http://127.0.0.1:8000 并从项目 .env 读取 API_KEY
python -m app.mcp

# 指定后端地址与认证 Key
SUBSCRIPTION_ASSISTANT_BASE_URL=http://127.0.0.1:8000 \
SUBSCRIPTION_API_KEY=your-api-key \
python -m app.mcp --transport stdio
```

### MCP 客户端配置示例（stdio）

在独立虚拟环境安装 `requirements-mcp.txt` 后，在客户端的 MCP 配置文件中添加：

**Linux / macOS：**

```json
{
  "mcpServers": {
    "wendao": {
      "command": "/path/to/mcp-venv/bin/python",
      "args": ["-m", "app.mcp"],
      "env": {
        "PYTHONPATH": "/path/to/WenDao",
        "SUBSCRIPTION_ASSISTANT_BASE_URL": "http://127.0.0.1:8000",
        "SUBSCRIPTION_API_KEY": "your-api-key"
      }
    }
  }
}
```

**Windows：**

```json
{
  "mcpServers": {
    "wendao": {
      "command": "C:\\path\\to\\mcp-venv\\Scripts\\python.exe",
      "args": ["-m", "app.mcp"],
      "env": {
        "PYTHONPATH": "C:\\path\\to\\WenDao",
        "SUBSCRIPTION_ASSISTANT_BASE_URL": "http://127.0.0.1:8000",
        "SUBSCRIPTION_API_KEY": "your-api-key"
      }
    }
  }
}
```

## 暴露的工具（16 个）

| 类别 | 工具名 | 说明 |
|---|---|---|
| 订阅管理 | `list_subscriptions` | 分页列出订阅，支持按 `status` / `type` 筛选 |
| 订阅管理 | `get_subscription` | 按 ID / 前缀 / 名称模糊查找详情与实时状态 |
| 订阅管理 | `create_subscription` | 创建自定义订阅 |
| 预设发现 | `match_presets` | 按中英文兴趣词（如 `AI 大模型` / `podcast`）匹配精选预设 |
| 预设发现 | `create_subscription_from_preset` | 一键从预设创建订阅并支持参数覆盖 |
| 配置修改 | `update_subscription_config` | 合并更新/删除 `config` 字段，或修改 `ai_style` / `cron_expression` / `status` |
| 订阅操作 | `delete_subscription` | 删除订阅 |
| 订阅操作 | `trigger_subscription` | 立即触发抓取、AI 处理与推送 |
| 订阅操作 | `retry_subscription` | 重置重试计数并重新入队 |
| 历史记录 | `get_history` | 按订阅（名称或 ID）与来源查询历史推送 |
| 历史记录 | `get_history_detail` | 查看单条历史摘要与 Telegraph 链接 |
| 知识检索 | `rag_query` | 对历史推送做语义 RAG 问答（返回 `answer`、`sources`、`tokens_used`） |
| 系统监控 | `get_system_status` | 查看基础健康或详细状态（含 AI token 用量、RAG 索引、队列与订阅统计） |
| 流水线调试 | `list_runs` | 列出最近的分阶段处理运行记录 |
| 流水线调试 | `get_run_stage` | 查看某次运行元数据或 `raw`/`scored`/`deduped`/`enriched`/`rendered` 快照 |
| 可观测性 | `get_mcp_metrics` | 查看 MCP 工具调用次数、错误码统计与耗时 |

## 暴露的资源（4 个）

- `sub://server/info` — 服务能力、工具清单与后端地址
- `sub://metrics` — MCP 内存态调用与延迟统计
- `sub://subscriptions` — 实时订阅快照
- `sub://presets` — 精选订阅预设目录
