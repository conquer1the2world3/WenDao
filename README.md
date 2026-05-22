# AI自动化订阅助手

基于FastAPI、OpenAI、Redis和Docker的自动化订阅管理系统，实现订阅创建、状态管理、任务调度和智能通知推送。

## 功能特性

- **订阅管理**：支持创建、更新、删除、查询订阅
- **智能通知**：集成OpenAI API生成个性化通知内容
- **任务调度**：基于Redis队列的任务调度系统
- **Webhook支持**：支持外部Webhook通知和回调
- **容器化部署**：完整的Docker和Docker Compose支持
- **健康监控**：完善的健康检查和监控端点
- **RESTful API**：标准的RESTful API设计

## 技术栈

- **后端框架**：FastAPI
- **AI集成**：OpenAI API
- **任务队列**：Redis
- **容器化**：Docker, Docker Compose
- **调度器**：APScheduler
- **监控**：Grafana（可选）

## 快速开始

### 1. 环境准备

```bash
# 克隆项目
git clone <repository-url>
cd ai-subscription-assistant

# 复制环境变量文件
cp .env.example .env

# 编辑.env文件，配置OpenAI API密钥等
```

### 2. 使用Docker Compose运行

```bash
# 启动所有服务
docker-compose up -d

# 查看日志
docker-compose logs -f app

# 停止服务
docker-compose down
```

### 3. 本地开发运行

```bash
# 安装依赖
pip install -r requirements.txt

# 启动Redis（需要先安装Redis）
# Windows: 下载Redis并启动服务
# Linux/Mac: brew install redis 或 apt-get install redis-server

# 启动应用
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

## API文档

启动服务后，访问以下地址查看API文档：

- Swagger UI: <http://localhost:8000/docs>
- ReDoc: <http://localhost:8000/redoc>

### 主要API端点

#### 订阅管理

- `POST /api/v1/subscriptions/` - 创建订阅
- `GET /api/v1/subscriptions/` - 获取订阅列表
- `GET /api/v1/subscriptions/{id}` - 获取订阅详情
- `PUT /api/v1/subscriptions/{id}` - 更新订阅
- `DELETE /api/v1/subscriptions/{id}` - 删除订阅
- `POST /api/v1/subscriptions/{id}/trigger` - 手动触发订阅
- `POST /api/v1/subscriptions/{id}/retry` - 重试订阅

#### Webhook

- `POST /api/v1/webhooks/receive` - 接收外部Webhook
- `POST /api/v1/webhooks/test` - 测试Webhook
- `GET /api/v1/webhooks/status` - Webhook服务状态

#### 健康检查

- `GET /api/v1/health/` - 基础健康检查
- `GET /api/v1/health/detailed` - 详细健康检查
- `GET /api/v1/health/readiness` - Kubernetes就绪探针
- `GET /api/v1/health/liveness` - Kubernetes存活探针
- `GET /api/v1/health/metrics` - 应用指标

## 项目结构

```
ai-subscription-assistant/
├── app/                    # 应用代码
│   ├── api/               # API路由
│   │   ├── __init__.py
│   │   ├── subscriptions.py
│   │   ├── webhooks.py
│   │   └── health.py
│   ├── core/              # 核心模块
│   │   ├── __init__.py
│   │   ├── config.py      # 配置管理
│   │   ├── redis_client.py # Redis客户端
│   │   └── scheduler.py   # 任务调度器
│   ├── models/            # 数据模型
│   │   ├── __init__.py
│   │   └── subscription.py
│   ├── schemas/           # Pydantic模式
│   │   ├── __init__.py
│   │   └── subscription.py
│   ├── services/          # 业务服务
│   │   ├── __init__.py
│   │   ├── subscription_service.py
│   │   ├── notification_service.py
│   │   └── ai_service.py
│   ├── utils/             # 工具函数
│   │   └── __init__.py
│   └── main.py            # 应用入口
├── tests/                 # 测试代码
├── scripts/               # 脚本文件
├── docs/                  # 文档
├── config/                # 配置文件
├── logs/                  # 日志目录
├── data/                  # 数据目录
├── requirements.txt       # Python依赖
├── Dockerfile            # Docker构建文件
├── docker-compose.yml    # Docker Compose配置
├── .env.example          # 环境变量示例
└── README.md             # 项目说明
```

## 配置说明

### 环境变量

| 变量名 | 说明 | 默认值 |
|--------|------|--------|
| `OPENAI_API_KEY` | OpenAI API密钥 | 必填 |
| `REDIS_HOST` | Redis主机地址 | localhost |
| `REDIS_PORT` | Redis端口 | 6379 |
| `REDIS_PASSWORD` | Redis密码 | 空 |
| `DEBUG` | 调试模式 | true |
| `HOST` | 服务监听地址 | 0.0.0.0 |
| `PORT` | 服务监听端口 | 8000 |

### 订阅类型

系统支持以下订阅类型：

1. **news** - 新闻订阅
2. **weather** - 天气订阅
3. **stock** - 股票订阅
4. **reminder** - 提醒订阅
5. **monitoring** - 监控订阅
6. **custom** - 自定义订阅

## 使用示例

### 创建订阅

```bash
curl -X POST "http://localhost:8000/api/v1/subscriptions/" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "每日新闻订阅",
    "description": "获取每日最新新闻",
    "type": "news",
    "config": {
      "keywords": ["科技", "AI"],
      "frequency": "daily"
    },
    "webhook_url": "https://your-webhook-url.com/notify"
  }'
```

### 触发订阅

```bash
curl -X POST "http://localhost:8000/api/v1/subscriptions/{id}/trigger"
```

### 发送测试Webhook

```bash
curl -X POST "http://localhost:8000/api/v1/webhooks/test" \
  -H "Content-Type: application/json" \
  -d '{
    "subscription_id": "test-id",
    "event_type": "test_event",
    "data": {"message": "测试消息"}
  }'
```

## 监控与运维

### 健康检查

```bash
# 基础健康检查
curl http://localhost:8000/api/v1/health/

# 详细系统信息
curl http://localhost:8000/api/v1/health/detailed
```

### 日志查看

```bash
# Docker Compose日志
docker-compose logs -f app

# 查看特定服务日志
docker-compose logs app
```

### 性能监控

项目集成了Grafana监控（可选），启动后访问：

- Grafana: <http://localhost:3000>
- 用户名: admin
- 密码: admin

## 开发指南

### 添加新的订阅类型

1. 在 `app/models/subscription.py` 中添加新的枚举值
2. 在 `app/services/subscription_service.py` 中添加处理逻辑
3. 在 `app/schemas/subscription.py` 中更新Pydantic模式

### 扩展通知方式

1. 在 `app/models/subscription.py` 中添加新的通知方式枚举
2. 在 `app/services/notification_service.py` 中实现新的通知方法

### 测试

```bash
# 运行测试
pytest tests/

# 运行特定测试
pytest tests/test_subscriptions.py
```

## 部署说明

### Docker部署

```bash
# 构建镜像
docker build -t ai-subscription-assistant .

# 运行容器
docker run -d \
  -p 8000:8000 \
  --name ai-subscription \
  --env-file .env \
  ai-subscription-assistant
```

### Kubernetes部署

参考 `kubernetes/` 目录下的配置文件（待补充）。

## 故障排除

### 常见问题

1. **Redis连接失败**
   - 检查Redis服务是否运行
   - 验证环境变量配置
   - 检查防火墙设置

2. **OpenAI API调用失败**
   - 验证API密钥是否正确
   - 检查网络连接
   - 确认API配额是否充足

3. **Webhook发送失败**
   - 检查目标URL是否可达
   - 验证网络配置
   - 查看日志获取详细错误信息

### 日志查看

日志文件位于 `logs/` 目录，按日期分割：

- `app.log` - 应用日志
- `error.log` - 错误日志
- `access.log` - 访问日志

## 贡献指南

1. Fork项目
2. 创建功能分支 (`git checkout -b feature/AmazingFeature`)
3. 提交更改 (`git commit -m 'Add some AmazingFeature'`)
4. 推送到分支 (`git push origin feature/AmazingFeature`)
5. 创建Pull Request

## 许可证

本项目采用MIT许可证，详见LICENSE文件。

## 联系方式

如有问题或建议，请通过以下方式联系：

- 提交Issue
- 发送邮件至：<your-email@example.com>

## 更新日志

### v1.0.0 (2024-01-01)

- 初始版本发布
- 实现基础订阅管理功能
- 集成OpenAI API
- 添加Docker支持
- 完善API文档
