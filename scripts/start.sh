#!/bin/bash

# AI自动化订阅助手启动脚本

set -e

# 颜色定义
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# 日志函数
log_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

log_success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

log_warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# 检查命令是否存在
check_command() {
    if ! command -v $1 &> /dev/null; then
        log_error "命令 $1 未找到，请先安装"
        exit 1
    fi
}

# 显示帮助
show_help() {
    echo "AI自动化订阅助手启动脚本"
    echo ""
    echo "用法: $0 [选项]"
    echo ""
    echo "选项:"
    echo "  start       启动服务"
    echo "  stop        停止服务"
    echo "  restart     重启服务"
    echo "  status      查看服务状态"
    echo "  logs        查看服务日志"
    echo "  update      更新代码并重启"
    echo "  test        运行测试"
    echo "  clean       清理临时文件"
    echo "  help        显示此帮助信息"
    echo ""
    echo "环境:"
    echo "  MODE        运行模式: dev/prod (默认: dev)"
    echo "  PORT        服务端口 (默认: 8000)"
}

# 检查环境
check_environment() {
    log_info "检查环境..."
    
    # 检查Python
    check_command python3
    python_version=$(python3 --version | cut -d' ' -f2)
    log_info "Python版本: $python_version"
    
    # 检查Docker
    if command -v docker &> /dev/null; then
        docker_version=$(docker --version | cut -d' ' -f3 | sed 's/,//')
        log_info "Docker版本: $docker_version"
    else
        log_warning "Docker未安装，将使用本地模式运行"
    fi
    
    # 检查Docker Compose
    if command -v docker-compose &> /dev/null; then
        log_info "Docker Compose已安装"
    fi
    
    # 检查Redis
    if command -v redis-cli &> /dev/null; then
        redis_version=$(redis-cli --version | cut -d' ' -f2)
        log_info "Redis版本: $redis_version"
    else
        log_warning "Redis未安装，将使用Docker运行Redis"
    fi
    
    # 检查环境变量文件
    if [ -f ".env" ]; then
        log_info "找到环境变量文件"
    else
        if [ -f ".env.example" ]; then
            log_warning "未找到.env文件，从.env.example创建"
            cp .env.example .env
            log_info "请编辑.env文件配置您的设置"
        else
            log_error "未找到环境变量文件"
            exit 1
        fi
    fi
}

# 安装依赖
install_dependencies() {
    log_info "安装Python依赖..."
    
    if [ -f "requirements.txt" ]; then
        pip install -r requirements.txt
        if [ $? -eq 0 ]; then
            log_success "依赖安装完成"
        else
            log_error "依赖安装失败"
            exit 1
        fi
    else
        log_error "未找到requirements.txt文件"
        exit 1
    fi
}

# 启动Redis服务
start_redis() {
    log_info "启动Redis服务..."
    
    if command -v docker &> /dev/null; then
        # 使用Docker启动Redis
        docker run -d \
            --name ai-subscription-redis \
            -p 6379:6379 \
            -v $(pwd)/data/redis:/data \
            redis:7-alpine \
            redis-server --appendonly yes
        
        if [ $? -eq 0 ]; then
            log_success "Redis容器启动成功"
        else
            log_error "Redis容器启动失败"
            exit 1
        fi
    else
        # 尝试启动本地Redis
        if command -v redis-server &> /dev/null; then
            redis-server --daemonize yes
            log_success "本地Redis启动成功"
        else
            log_error "无法启动Redis，请确保Redis已安装"
            exit 1
        fi
    fi
}

# 停止Redis服务
stop_redis() {
    log_info "停止Redis服务..."
    
    if command -v docker &> /dev/null; then
        docker stop ai-subscription-redis 2>/dev/null || true
        docker rm ai-subscription-redis 2>/dev/null || true
        log_success "Redis容器已停止"
    else
        if command -v redis-cli &> /dev/null; then
            redis-cli shutdown 2>/dev/null || true
            log_success "本地Redis已停止"
        fi
    fi
}

# 启动应用服务
start_app() {
    log_info "启动AI自动化订阅助手..."
    
    MODE=${MODE:-dev}
    PORT=${PORT:-8000}
    
    if [ "$MODE" = "prod" ]; then
        log_info "生产模式启动..."
        uvicorn app.main:app \
            --host 0.0.0.0 \
            --port $PORT \
            --workers 4 \
            --log-level info
    else
        log_info "开发模式启动..."
        uvicorn app.main:app \
            --host 0.0.0.0 \
            --port $PORT \
            --reload \
            --log-level debug
    fi
}

# 使用Docker Compose启动
start_docker_compose() {
    log_info "使用Docker Compose启动所有服务..."
    
    if command -v docker-compose &> /dev/null; then
        docker-compose up -d
        if [ $? -eq 0 ]; then
            log_success "Docker Compose启动成功"
            log_info "应用运行在: http://localhost:8000"
            log_info "API文档: http://localhost:8000/docs"
        else
            log_error "Docker Compose启动失败"
            exit 1
        fi
    else
        log_error "Docker Compose未安装"
        exit 1
    fi
}

# 停止Docker Compose服务
stop_docker_compose() {
    log_info "停止Docker Compose服务..."
    
    if command -v docker-compose &> /dev/null; then
        docker-compose down
        log_success "Docker Compose服务已停止"
    fi
}

# 查看服务状态
check_status() {
    log_info "检查服务状态..."
    
    # 检查应用服务
    if curl -s http://localhost:8000/api/v1/health/ > /dev/null; then
        log_success "应用服务: 运行中"
    else
        log_error "应用服务: 未运行"
    fi
    
    # 检查Redis
    if command -v redis-cli &> /dev/null; then
        if redis-cli ping 2>/dev/null | grep -q "PONG"; then
            log_success "Redis服务: 运行中"
        else
            log_error "Redis服务: 未运行"
        fi
    fi
}

# 查看日志
show_logs() {
    log_info "查看服务日志..."
    
    if command -v docker-compose &> /dev/null; then
        docker-compose logs -f
    else
        log_info "应用日志:"
        tail -f logs/app.log 2>/dev/null || log_warning "未找到日志文件"
    fi
}

# 运行测试
run_tests() {
    log_info "运行测试..."
    
    if [ -f "requirements.txt" ]; then
        pip install -r requirements.txt
    fi
    
    python -m pytest tests/ -v
}

# 清理临时文件
cleanup() {
    log_info "清理临时文件..."
    
    # 清理Python缓存
    find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
    find . -type f -name "*.pyc" -delete 2>/dev/null || true
    find . -type f -name "*.pyo" -delete 2>/dev/null || true
    find . -type f -name "*.pyd" -delete 2>/dev/null || true
    
    # 清理日志文件
    rm -f logs/*.log 2>/dev/null || true
    
    # 清理临时目录
    rm -rf temp/* 2>/dev/null || true
    
    log_success "清理完成"
}

# 主函数
main() {
    case "$1" in
        start)
            check_environment
            if [ "$2" = "docker" ]; then
                start_docker_compose
            else
                install_dependencies
                start_redis
                start_app
            fi
            ;;
        stop)
            if [ "$2" = "docker" ]; then
                stop_docker_compose
            else
                stop_redis
                pkill -f "uvicorn app.main:app" 2>/dev/null || true
                log_success "应用服务已停止"
            fi
            ;;
        restart)
            $0 stop $2
            sleep 2
            $0 start $2
            ;;
        status)
            check_status
            ;;
        logs)
            show_logs
            ;;
        update)
            log_info "更新代码..."
            git pull origin main
            $0 restart $2
            ;;
        test)
            run_tests
            ;;
        clean)
            cleanup
            ;;
        help|--help|-h)
            show_help
            ;;
        *)
            show_help
            exit 1
            ;;
    esac
}

# 执行主函数
main "$@"