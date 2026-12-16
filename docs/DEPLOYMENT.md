# 部署指南

本文档介绍如何使用 Docker 部署 AI 自动化订阅助手，并配置 GitHub Actions 自动化 CI/CD。

## 服务器要求

### 硬件要求

- **CPU**: 2 核以上
- **内存**: 4GB 以上（推荐 8GB）
- **存储**: 20GB 以上可用空间
- **GPU**: NVIDIA GPU（用于音频转录，可选）
  - 支持 CUDA 的 GPU（RTX 系列、Tesla 系列等）
  - 显存 4GB 以上（推荐 8GB+）

### 软件要求

- **操作系统**: Ubuntu 20.04+ / Debian 11+ / CentOS 8+
- **Docker**: 20.10+
- **Docker Compose**: v2.0+
- **NVIDIA Container Toolkit**: 仅 GPU 用户需要

## 安装依赖

### 1. 安装 Docker

```bash
# Ubuntu/Debian
curl -fsSL https://get.docker.com -o get-docker.sh
sudo sh get-docker.sh
sudo usermod -aG docker $USER

# 安装 Docker Compose
sudo apt install docker-compose-plugin
```

### 2. 安装 NVIDIA Container Toolkit（GPU 用户）

```bash
# 添加 NVIDIA 仓库
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | \
  sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | \
  sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list

# 安装工具包
sudo apt-get update
sudo apt-get install -y nvidia-container-toolkit

# 配置 Docker
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker

# 验证
nvidia-smi
docker run --rm --gpus all nvidia/cuda:12.2.0-runtime-ubuntu22.04 nvidia-smi
```

## 部署步骤

### 1. 克隆代码

```bash
git clone <your-repo-url>
cd ai-subscription-assistant
```

### 2. 配置环境变量

```bash
# 复制环境变量模板
cp .env.example .env

# 编辑 .env 文件，配置必要变量
nano .env
```

**必需变量**:

```bash
# AI 配置
OPENAI_API_KEY=ollama
OPENAI_BASE_URL=http://host.docker.internal:11434/v1/
OPENAI_MODEL=deepseek-r1:14b

# Redis 配置（Docker 内部使用）
REDIS_HOST=redis
REDIS_PORT=6379

# Telegram 配置（如需推送）
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id
```

### 3. 配置 Docker 环境变量

`.env.docker` 已配置好，用于覆盖 Docker 网络相关的变量：

```bash
# 查看 .env.docker
cat .env.docker
```

### 4. 启动服务

```bash
# 构建并启动（GPU 版本）
docker compose up -d

# 或使用监控服务
docker compose --profile monitoring up -d
```

### 5. 验证部署

```bash
# 查看服务状态
docker compose ps

# 查看日志
docker compose logs -f app

# 测试健康检查
curl http://localhost:8000/api/v1/health/
```

## GitHub Actions 纯云端 CI/CD 配置

项目所有 GitHub Actions 任务均运行在 GitHub 云端托管环境（`ubuntu-latest`），**无需自建 self-hosted runner，也无需额外配置 Secrets**（直接使用内置 `GITHUB_TOKEN`）。

### Workflow 说明

查看运行进度：`https://github.com/conquer1the2world3/WenDao/actions`

- **test job**（`ubuntu-latest`）：在 push / PR / 手动触发时安装依赖并运行全部 `pytest` 单元测试
- **deploy job**（`ubuntu-latest`，推送到 `main`、打 `v*` 标签或手动 `workflow_dispatch` 时运行）：
  - 在云端用 `.env.example` 拉起独立 `docker compose`（`app` + `redis`）栈，轮询 `/api/v1/health/` 验证 `status=healthy` 且 `redis_connected=true`
  - 验证通过后自动构建镜像并推送至 GitHub Container Registry（`ghcr.io/<owner>/<repo>`），生成 `latest` / 版本号 / `sha-` 标签
- **release job**（`ubuntu-latest`，推送 `v*` 标签时运行）：在 `test` 与 `deploy` 均通过后自动发布 GitHub Release

### 拉取云端构建的镜像

```bash
docker pull ghcr.io/conquer1the2world3/wendao:latest
```

## 常用命令

### 服务管理

```bash
# 启动服务
docker compose up -d

# 停止服务
docker compose down

# 重启服务
docker compose restart

# 查看日志
docker compose logs -f [service_name]

# 查看状态
docker compose ps
```

### 更新部署

```bash
# 拉取最新代码
git pull origin main

# 重新构建并启动
docker compose up -d --build

# 或仅重启应用
docker compose restart app
```

### 数据管理

```bash
# 查看 Redis 数据
docker compose exec redis redis-cli

# 备份 Redis
docker compose exec redis redis-cli BGSAVE

# 清理旧镜像
docker image prune -f
```

## 故障排除

### 1. 构建失败

```bash
# 查看构建日志
docker compose build --no-cache

# 检查 Dockerfile 语法
docker build -t test .
```

### 2. 服务无法启动

```bash
# 查看详细日志
docker compose logs app

# 检查端口占用
sudo lsof -i :8000

# 检查 Redis 连接
docker compose exec redis redis-cli ping
```

### 3. GPU 不可用

```bash
# 验证 NVIDIA 驱动
nvidia-smi

# 验证 Docker GPU 支持
docker run --rm --gpus all nvidia/cuda:12.2.0-runtime-ubuntu22.04 nvidia-smi

# 检查容器内 GPU
docker compose exec app nvidia-smi
```

### 4. 健康检查失败

```bash
# 手动测试健康端点
curl -v http://localhost:8000/api/v1/health/liveness

# 检查容器网络
docker compose exec app curl -v http://redis:6379
```

### 5. GitHub Actions 云端发布失败

- 确认仓库 `Settings → Actions → General → Workflow permissions` 允许读取/写入（workflow 已显式声明 `packages: write` 和 `contents: write`）
- 若 `deploy` 的冒烟测试超时，在 Actions 日志中查看 `docker compose logs` 输出定位启动异常

## 性能优化

### 1. 构建缓存

```bash
# 使用 BuildKit
DOCKER_BUILDKIT=1 docker compose build

# 清理构建缓存
docker builder prune -a
```

### 2. 镜像优化

- 使用多阶段构建（已配置）
- 仅复制必要文件（.dockerignore 已配置）
- 使用 slim 基础镜像

### 3. 资源限制

在 `docker-compose.yml` 中配置：

```yaml
services:
  app:
    deploy:
      resources:
        limits:
          cpus: '2'
          memory: 4G
        reservations:
          devices:
            - driver: nvidia
              count: 1
              capabilities: [gpu]
```

## 安全建议

1. **不要**在 `.env` 中提交敏感信息
2. **使用** GitHub Secrets 存储部署密钥
3. **限制** SSH 密钥权限（仅允许部署操作）
4. **启用**防火墙，仅开放必要端口
5. **定期**更新依赖和镜像

## 相关链接

- [Docker 官方文档](https://docs.docker.com/)
- [Docker Compose 文档](https://docs.docker.com/compose/)
- [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/)
- [GitHub Actions 文档](https://docs.github.com/en/actions)
