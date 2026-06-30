# Agens AI 对接指南

## 概述

Agens AI 是一个 OpenAI 兼容的 API 提供商，支持文本、图像、视频模型。本文档记录在 OpenCode 中对接 Agens AI 的完整流程。

## 1. 获取 API Key

访问 https://apihub.agnes-ai.com/ 注册并获取 API Key。

## 2. 配置认证

将 API Key 存储到 OpenCode 认证文件：

```bash
# 文件位置
~/.local/share/opencode/auth.json
```

格式：
```json
{
  "agens-ai": {
    "apiKey": "your-api-key-here"
  }
}
```

## 3. 配置提供商

在 `~/.config/opencode/opencode.json` 中添加 providers 配置：

```json
{
  "provider": {
    "agens-ai": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Agens AI",
      "options": {
        "baseURL": "https://apihub.agnes-ai.com/v1"
      },
      "models": {
        "agnes-2.0-flash": {
          "name": "Agnes 2.0 Flash",
          "reasoning": true,
          "tool_call": true,
          "chat_template_kwargs": {
            "enable_thinking": true
          },
          "limit": {
            "context": 128000,
            "output": 8192
          }
        },
        "agnes-1.5-flash": {
          "name": "Agnes 1.5 Flash",
          "reasoning": true,
          "tool_call": true,
          "chat_template_kwargs": {
            "enable_thinking": true
          },
          "limit": {
            "context": 128000,
            "output": 8192
          }
        },
        "agnes-image-2.0-flash": {
          "name": "Agnes Image 2.0 Flash",
          "reasoning": false,
          "tool_call": false
        },
        "agnes-image-2.1-flash": {
          "name": "Agnes Image 2.1 Flash",
          "reasoning": false,
          "tool_call": false
        },
        "agnes-video-v2.0": {
          "name": "Agnes Video V2.0",
          "reasoning": false,
          "tool_call": false
        }
      }
    }
  }
}
```

## 4. 启用思考模式（可选）

### 方式一：模型级别（推荐用于 Agens AI）

在模型配置中添加 `chat_template_kwargs`：

```json
"chat_template_kwargs": {
  "enable_thinking": true
}
```

这会通过 OpenAI 兼容 API 传递 `chat_template_kwargs.enable_thinking` 参数。

### 方式二：Agent 级别

在 `opencode.json` 的 `agents` 部分配置：

```json
{
  "agents": {
    "build": {
      "thinking": {
        "type": "enabled",
        "budgetTokens": 4096
      }
    },
    "sisyphus": {
      "thinking": {
        "type": "enabled",
        "budgetTokens": 4096
      }
    }
  }
}
```

适用的 agent：`build`, `sisyphus`, `sisyphus-junior`, `hephaestus`

## 5. 模型能力说明

| 模型 | 类型 | Reasoning | Tool Call | 上下文 | 输出 |
|------|------|-----------|-----------|--------|------|
| agnes-2.0-flash | 文本 | ✅ | ✅ | 128K | 8192 |
| agnes-1.5-flash | 文本 | ✅ | ✅ | 128K | 8192 |
| agnes-image-2.0-flash | 图像 | ❌ | ❌ | - | - |
| agnes-image-2.1-flash | 图像 | ❌ | ❌ | - | - |
| agnes-video-v2.0 | 视频 | ❌ | ❌ | - | - |

## 6. 使用方式

配置完成后，在 OpenCode 中选择模型：

```
/model agens-ai/agnes-2.0-flash
```

或在 agent 配置中指定：

```json
{
  "agents": {
    "build": {
      "model": "agens-ai/agnes-2.0-flash"
    }
  }
}
```

## 7. 验证配置

```bash
# 检查配置文件语法
python3 -c "import json; json.load(open('$HOME/.config/opencode/opencode.json')); print('JSON valid')"

# 检查认证文件
cat ~/.local/share/opencode/auth.json | python3 -m json.tool
```

## 8. 常见问题

### Q: 思考模式没有生效？

A: 检查两点：
1. 模型配置中是否有 `"reasoning": true`
2. 是否添加了 `"chat_template_kwargs": { "enable_thinking": true }`

### Q: API Key 无效？

A: 确认：
1. API Key 已正确存储在 `~/.local/share/opencode/auth.json`
2. JSON 格式正确，没有多余逗号

### Q: 模型不支持 tool_call？

A: 图像和视频模型不支持 tool_call，仅文本模型支持。

### Q: 如何切换模型？

A: 使用 `/model` 命令或修改 agent 配置中的 `model` 字段。

## 9. 相关文件

- 全局配置: `~/.config/opencode/opencode.json`
- 认证文件: `~/.local/share/opencode/auth.json`
- 项目配置: `/mnt/e/ai-subscription-assistant/opencode.json`
- 记忆系统: `~/.claude-mem/claude-mem.db`

## 10. 更新日志

- 2026-06-27: 初始配置，启用思考模式
