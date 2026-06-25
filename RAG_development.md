# RAG 检索增强生成 — 实现文档

## 概述

AI自动化订阅助手的 RAG（Retrieval-Augmented Generation）系统，允许用户用自然语言检索历史推送内容。当用户提问时，系统将问题转为向量，在历史推送记录中做语义相似度搜索，找到最相关的内容，再由 LLM 生成回答。

```
用户问题 → Embedding → 余弦相似度搜索 → Top-K 相关记录 → LLM 生成回答
```

## 数据流

```
推送通知生成
  │
  ├─ 保存历史记录到 Redis (redis_client.save_history)
  │
  └─ 异步加入 RAG 索引 (rag_service.add_to_index)
       │
       ├─ _prepare_text(record) → 构建可搜索文本
       ├─ _get_embedding(text, task="document") → Ollama embedding
       └─ 存入内存索引 + Redis 持久化 (rag:embeddings, rag:metadata)

用户查询
  │
  ├─ Telegram: /rag <问题>
  │    └─ _cmd_rag → POST /api/v1/rag/query
  │
  └─ API: POST /api/v1/rag/query
       │
       ├─ _get_embedding(question, task="query") → Ollama embedding
       ├─ 余弦相似度遍历所有索引向量
       ├─ 取 Top-K 构建 LLM 上下文
       ├─ LLM 生成回答
       └─ 返回 {answer, sources, tokens_used}
```

## 核心组件

### 1. RAGService (`app/services/rag_service.py`)

全局单例，在应用启动时初始化。

```python
rag_service = RAGService()  # 模块级别全局实例
```

**内部状态：**

| 属性 | 类型 | 说明 |
|------|------|------|
| `embeddings` | `Dict[str, List[float]]` | hid → 4096维向量 |
| `metadata` | `Dict[str, Dict]` | hid → {source, ai_summary, created_at, items_count} |
| `initialized` | `bool` | 标记索引是否就绪 |

**核心方法：**

#### `initialize()`
从 Redis 拉取全部历史记录，逐条生成 embedding，建立内存索引。重建完成后 `initialized = True`。

```python
async def initialize(self):
    history = await redis_client.get_all_history()
    for record in history:
        await self.add_to_index(record, save_to_redis=True)
    self.initialized = True
```

#### `add_to_index(record, save_to_redis=True)`
增量加入一条记录。被 `initialize()` 和 `notification_service.py` 调用。

流程：
1. 提取 `record["id"]` 作为 hid
2. `_prepare_text()` 将记录转为纯文本
3. `_get_embedding(text, task="document")` 生成向量
4. 写入 `self.embeddings[hid]` 和 `self.metadata[hid]`
5. 如果 `save_to_redis=True`，持久化到 Redis（hash key: `rag:embeddings` 和 `rag:metadata`）

#### `rebuild_from_redis()`
应用启动时调用。优先从 Redis 恢复已有 embedding：

1. 读取 `rag:embeddings` 和 `rag:metadata` 两个 hash
2. 检查向量维度是否匹配当前模型（4096），不匹配则清空重建
3. 如果 Redis 无缓存，调用 `initialize()` 从历史记录重建

#### `query(question, top_k=5)`
RAG 查询主流程：

1. 如未初始化，自动初始化
2. `_get_embedding(question, task="query")` 生成问题向量
3. 遍历 `self.embeddings`，计算余弦相似度（纯 Python，无 numpy）
4. 取 Top-K 相似记录
5. 拼接 LLM prompt 上下文
6. 调用 `AIService.call_openai_api()` 生成回答
7. 返回 `{answer, sources, tokens_used}`

**LLM Prompt 模板：**

```
你是一个智能问答助手。根据以下历史推送内容回答用户的问题。
如果历史内容不足以回答，请如实说明。

历史推送内容：
[来源名 日期]
摘要内容...

---

[来源名 日期]
摘要内容...

用户问题：{question}

请用中文回答，简洁准确。
```

#### `_prepare_text(record)`
将历史记录转为可搜索文本。包含：

- 来源名称
- AI 摘要全文
- 前 10 个 item 的 title + 热度 + 摘要（摘要截取前 100 字）

#### `_get_embedding(text, task="query")`
调用 Ollama `/api/embeddings` 端点生成向量。

- **模型：** `qwen3-embedding:8b`
- **维度：** 4096
- **Task prefix：**
  - `task="document"` → 添加 `"search_document: "` 前缀
  - `task="query"` → 添加 `"search_query: "` 前缀
- **超时：** 60 秒
- **Ollama 端口：** localhost:11434（通过 settings.OPENAI_BASE_URL 推导）

### 2. API 路由 (`app/api/rag.py`)

前缀 `/api/v1/rag`，三个端点：

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/v1/rag/query` | POST | RAG 自然语言查询 |
| `/api/v1/rag/rebuild` | POST | 手动重建索引 |
| `/api/v1/rag/status` | GET | 查询索引状态 |

### 3. Schema (`app/schemas/rag.py`)

```python
class RAGQueryRequest(BaseModel):
    question: str      # 1-500 字
    top_k: int = 5     # 1-20

class RAGSource(BaseModel):
    history_id: str
    source: str
    created_at: str
    ai_summary: str
    score: float

class RAGQueryResponse(BaseModel):
    answer: str
    sources: List[RAGSource]
    tokens_used: int
```

### 4. 增量索引 (`app/services/notification_service.py`)

每次新推送通知生成时，保存历史记录后异步加入 RAG 索引：

```python
await redis_client.save_history(record)
asyncio.ensure_future(rag_service.add_to_index(record))
```

`asyncio.ensure_future` 确保通知发送不被 embedding 生成阻塞。

### 5. Telegram 交互 (`app/services/telegram_polling.py`)

**命令：** `/rag <问题>`

**交互流程（两阶段消息）：**

1. 立即发送进度消息 `"🔍 正在搜索历史记录..."`，获取 `message_id`
2. 调用 `POST /api/v1/rag/query` 查询（可能耗时 10-30 秒）
3. 用 `editMessageText` 原地替换进度消息为查询结果
4. 异常时编辑为错误信息

**来源显示处理：**
- 过滤空 source 值
- `dict.fromkeys(source_names)` 去重保留顺序

### 6. 应用启动生命周期 (`app/main.py`)

```python
async def lifespan(app):
    # 启动时
    await redis_client.connect()
    scheduler.start()
    await rag_service.rebuild_from_redis()  # <-- RAG 索引恢复
    await telegram_polling.start()
    yield
    # 关闭时
    await telegram_polling.stop()
    await redis_client.disconnect()
    scheduler.shutdown()
```

## Embedding 模型

### 当前：qwen3-embedding:8b

| 属性 | 值 |
|------|-----|
| 模型 | `qwen3-embedding:8b` |
| 参数量 | 8B |
| 向量维度 | 4096 |
| 上下文长度 | 40K tokens |
| MTEB 多语言评分 | 70.58（开源第一） |
| 显存占用 | ~5GB |
| 部署方式 | Ollama (localhost:11434) |
| 拉取命令 | `curl -X POST http://localhost:11434/api/pull -d '{"model": "qwen3-embedding:8b"}'` |
| Task prefix | `search_document:` / `search_query:` |

### 历史：nomic-embed-text v1.5（已迁移）

之前使用 `nomic-embed-text`（137M 参数，768 维）。迁移到 qwen3-embedding:8b 时，`rebuild_from_redis()` 自动检测维度不匹配（768 ≠ 4096），清空 Redis 缓存重新生成索引。

## Redis 存储

| Key | 类型 | 说明 |
|-----|------|------|
| `rag:embeddings` | Hash | hid → JSON(4096维浮点数组) |
| `rag:metadata` | Hash | hid → JSON({source, ai_summary, created_at, items_count}) |

Redis 作为持久化层，应用重启时优先从 Redis 恢复内存索引，避免重新调用 Ollama。

## 余弦相似度

纯 Python 实现，无 numpy 依赖：

```python
def cosine_similarity(a: List[float], b: List[float]) -> float:
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)
```

暴力搜索（flat nearest neighbor），无近似索引（ANN）。索引规模 ~130 条，暴力搜索性能足够。

## 启动耗时

使用 qwen3-embedding:8b 时，首次启动（或维度变化）需要重建索引。每条历史记录需要一次 embedding API 调用，130 条记录耗时约 40-60 秒。

```
日志示例：
2026-06-12 23:43:59,333 - 旧embedding维度(768)与当前模型(4096)不匹配，重建索引
2026-06-12 23:44:41,122 - RAG索引重建完成，共 130 条
```

后续启动如果 Redis 缓存了同维度 embedding，则直接从 Redis 恢复，耗时 < 1 秒。

## 已知限制

1. **暴力搜索**：余弦相似度遍历全量向量，索引规模大时性能下降（当前 130 条无影响）
2. **无分块**：每条历史记录整体作为单个文档嵌入，长文档的局部细节可能被稀释
3. **单模型**：固定使用 qwen3-embedding:8b，不支持多模型切换或 Ensemble
4. **无重排序**：Top-K 结果直接基于向量相似度，无交叉编码器重排序
5. **Top-K 固定**：当前硬编码 top_k=3（Telegram）或默认=5（API），无动态阈值
6. **无缓存**：相同问题每次重新计算 embedding 和 LLM 调用
7. **Embedding 失败静默**：`_get_embedding` 返回 None 时查询返回空结果，无重试

## 改进方向

- 引入重排序模型（如 `BGE-reranker-v2` 或 `qwen3-reranker`）提升 Top-K 准确率
- 对长文档做分块（chunking），减少信息稀释
- 缓存常见问题的 embedding 和回答
- 支持多模型切换（配置化 embedding model）
- 添加 embedding 生成的重试机制
