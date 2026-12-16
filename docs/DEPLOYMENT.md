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

## GitHub Actions CI/CD 配置（Self-Hosted Runner）

如果部署在自托管服务器（Linux / WSL）上，不需要 SSH 部署，可通过 GitHub Actions **self-hosted runner** 直接在宿主机执行部署。

### 1. 注册 Self-Hosted Runner

去你的 GitHub 仓库：

`Settings` → `Actions` → `Runners` → `New self-hosted runner`

选择 `Linux`，会看到类似下面的注册命令，在目标主机上执行：

```bash
# 创建工作目录
mkdir -p /home/actions-runner && cd /home/actions-runner

# 下载 runner（版本号以 GitHub 页面为准）
curl -o actions-runner-linux-x64-2.322.0.tar.gz -L \
  https://github.com/actions/runner/releases/download/v2.322.0/actions-runner-linux-x64-2.322.0.tar.gz

# 解压
tar xzf actions-runner-linux-x64-2.322.0.tar.gz

# 配置（会提示输入 token，从 GitHub 页面复制）
./config.sh --url https://github.com/conquer1the2world3/WenDao --token <你的token>
```

**配置提示**：
- Runner name：默认 `<your-runner-name>`（回车即可）
- Labels：直接回车跳过（默认 label 为 `self-hosted`）
- Work folder：直接回车（默认 `_work`）

### 2. 启动 Runner

```bash
# 先前台测试
./run.sh

# 看到 "Listening for Jobs" 就成功了，Ctrl+C 退出
# 然后设为系统服务，开机自启
sudo ./svc.sh install
sudo ./svc.sh start
```

### 3. 验证 Runner 状态

回到 GitHub 仓库页面：`Settings` → `Actions` → `Runners`

应该看到你的 runner 显示为 **Idle**（绿色）。

### 4. 触发部署

推送代码到 `main` 分支，自动触发部署：

```bash
git add .
git commit -m "feat: some change"
git push origin main
```

查看部署进度：`https://github.com/conquer1the2world3/WenDao/actions`

### Workflow 说明

- **test job**：在 GitHub 云 runner 上运行测试
- **deploy job**：在 `self-hosted` runner 上执行（需在仓库 `Settings → Secrets and variables → Actions → Variables` 中配置 `DEPLOY_DIR` 指向部署目录）
  - `git pull` 拉取最新代码
  - `docker compose build` 构建镜像
  - `docker compose up -d` 启动服务
  - 健康检查验证
  - 清理旧镜像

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

### 5. GitHub Actions 失败（Self-Hosted Runner）

```bash
# 检查 runner 是否在线
cd /home/actions-runner
sudo ./svc.sh status

# 查看 runner 日志
sudo journalctl -u actions.runner.<your-runner-name>.service -n 50

# 重启 runner
sudo ./svc.sh restart

# 检查 Docker 权限（runner 用户需要能运行 docker）
sudo usermod -aG docker $USER
# 重新登录或重启 runner 后生效

# 测试 runner 是否能正常运行命令
sudo -u <runner_user> docker ps
```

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
