@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

REM AI自动化订阅助手Windows启动脚本

REM 颜色定义
set "RED=[31m"
set "GREEN=[32m"
set "YELLOW=[33m"
set "BLUE=[34m"
set "NC=[0m"

REM 日志函数
:log_info
    echo [INFO] %~1
    exit /b

:log_success
    echo [SUCCESS] %~1
    exit /b

:log_warning
    echo [WARNING] %~1
    exit /b

:log_error
    echo [ERROR] %~1
    exit /b

REM 显示帮助
:show_help
    echo AI自动化订阅助手Windows启动脚本
    echo.
    echo 用法: %~n0 [选项]
    echo.
    echo 选项:
    echo   start        启动服务
    echo   stop         停止服务
    echo   restart      重启服务
    echo   status       查看服务状态
    echo   logs         查看服务日志
    echo   update       更新代码并重启
    echo   test         运行测试
    echo   clean        清理临时文件
    echo   help         显示此帮助信息
    echo.
    echo 环境:
    echo   MODE         运行模式: dev/prod (默认: dev)
    echo   PORT         服务端口 (默认: 8000)
    goto :eof

REM 检查环境
:check_environment
    call :log_info "检查环境..."
    
    REM 检查Python
    python --version >nul 2>&1
    if errorlevel 1 (
        call :log_error "Python未安装，请先安装Python 3.8+"
        exit /b 1
    )
    python --version
    call :log_info "Python检查通过"
    
    REM 检查pip
    pip --version >nul 2>&1
    if errorlevel 1 (
        call :log_error "pip未安装"
        exit /b 1
    )
    
    REM 检查Docker
    docker --version >nul 2>&1
    if not errorlevel 1 (
        docker --version
        call :log_info "Docker已安装"
    ) else (
        call :log_warning "Docker未安装，将使用本地模式运行"
    )
    
    REM 检查Docker Compose
    docker-compose --version >nul 2>&1
    if not errorlevel 1 (
        docker-compose --version
        call :log_info "Docker Compose已安装"
    )
    
    REM 检查Redis
    where redis-cli >nul 2>&1
    if not errorlevel 1 (
        redis-cli --version
        call :log_info "Redis已安装"
    ) else (
        call :log_warning "Redis未安装，将使用Docker运行Redis"
    )
    
    REM 检查环境变量文件
    if exist ".env" (
        call :log_info "找到环境变量文件"
    ) else (
        if exist ".env.example" (
            call :log_warning "未找到.env文件，从.env.example创建"
            copy ".env.example" ".env" >nul
            call :log_info "请编辑.env文件配置您的设置"
        ) else (
            call :log_error "未找到环境变量文件"
            exit /b 1
        )
    )
    exit /b 0

REM 安装依赖
:install_dependencies
    call :log_info "安装Python依赖..."
    
    if exist "requirements.txt" (
        pip install -r requirements.txt
        if !errorlevel! equ 0 (
            call :log_success "依赖安装完成"
        ) else (
            call :log_error "依赖安装失败"
            exit /b 1
        )
    ) else (
        call :log_error "未找到requirements.txt文件"
        exit /b 1
    )
    exit /b 0

REM 启动Redis服务
:start_redis
    call :log_info "启动Redis服务..."
    
    docker --version >nul 2>&1
    if not errorlevel 1 (
        REM 使用Docker启动Redis
        docker run -d ^
            --name ai-subscription-redis ^
            -p 6379:6379 ^
            -v "%cd%\data\redis:/data" ^
            redis:7-alpine ^
            redis-server --appendonly yes
        
        if !errorlevel! equ 0 (
            call :log_success "Redis容器启动成功"
        ) else (
            call :log_error "Redis容器启动失败"
            exit /b 1
        )
    ) else (
        REM 尝试启动本地Redis
        where redis-server >nul 2>&1
        if not errorlevel 1 (
            start /B redis-server
            call :log_success "本地Redis启动成功"
        ) else (
            call :log_error "无法启动Redis，请确保Redis已安装"
            exit /b 1
        )
    )
    exit /b 0

REM 停止Redis服务
:stop_redis
    call :log_info "停止Redis服务..."
    
    docker --version >nul 2>&1
    if not errorlevel 1 (
        docker stop ai-subscription-redis 2>nul
        docker rm ai-subscription-redis 2>nul
        call :log_success "Redis容器已停止"
    ) else (
        where redis-cli >nul 2>&1
        if not errorlevel 1 (
            redis-cli shutdown 2>nul
            call :log_success "本地Redis已停止"
        )
    )
    exit /b 0

REM 启动应用服务
:start_app
    call :log_info "启动AI自动化订阅助手..."
    
    if "%MODE%"=="" set MODE=dev
    if "%PORT%"=="" set PORT=8000
    
    if "%MODE%"=="prod" (
        call :log_info "生产模式启动..."
        uvicorn app.main:app ^
            --host 0.0.0.0 ^
            --port %PORT% ^
            --workers 4 ^
            --log-level info
    ) else (
        call :log_info "开发模式启动..."
        uvicorn app.main:app ^
            --host 0.0.0.0 ^
            --port %PORT% ^
            --reload ^
            --log-level debug
    )
    exit /b 0

REM 使用Docker Compose启动
:start_docker_compose
    call :log_info "使用Docker Compose启动所有服务..."
    
    docker-compose --version >nul 2>&1
    if not errorlevel 1 (
        docker-compose up -d
        if !errorlevel! equ 0 (
            call :log_success "Docker Compose启动成功"
            call :log_info "应用运行在: http://localhost:8000"
            call :log_info "API文档: http://localhost:8000/docs"
        ) else (
            call :log_error "Docker Compose启动失败"
            exit /b 1
        )
    ) else (
        call :log_error "Docker Compose未安装"
        exit /b 1
    )
    exit /b 0

REM 停止Docker Compose服务
:stop_docker_compose
    call :log_info "停止Docker Compose服务..."
    
    docker-compose --version >nul 2>&1
    if not errorlevel 1 (
        docker-compose down
        call :log_success "Docker Compose服务已停止"
    )
    exit /b 0

REM 查看服务状态
:check_status
    call :log_info "检查服务状态..."
    
    REM 检查应用服务
    curl -s http://localhost:8000/api/v1/health/ >nul 2>&1
    if !errorlevel! equ 0 (
        call :log_success "应用服务: 运行中"
    ) else (
        call :log_error "应用服务: 未运行"
    )
    
    REM 检查Redis
    where redis-cli >nul 2>&1
    if not errorlevel 1 (
        redis-cli ping 2>nul | findstr "PONG" >nul
        if !errorlevel! equ 0 (
            call :log_success "Redis服务: 运行中"
        ) else (
            call :log_error "Redis服务: 未运行"
        )
    )
    exit /b 0

REM 运行测试
:run_tests
    call :log_info "运行测试..."
    
    if exist "requirements.txt" (
        pip install -r requirements.txt
    )
    
    python -m pytest tests/ -v
    exit /b 0

REM 清理临时文件
:cleanup
    call :log_info "清理临时文件..."
    
    REM 清理Python缓存
    for /d /r . %%d in (__pycache__) do @if exist "%%d" rd /s /q "%%d"
    del /s /q *.pyc 2>nul
    del /s /q *.pyo 2>nul
    del /s /q *.pyd 2>nul
    
    REM 清理日志文件
    if exist "logs\*.log" del /q "logs\*.log"
    
    REM 清理临时目录
    if exist "temp\*" del /q "temp\*"
    
    call :log_success "清理完成"
    exit /b 0

REM 主逻辑
if "%1"=="" (
    call :show_help
    exit /b 0
)

if "%1"=="start" (
    call :check_environment
    if "%2"=="docker" (
        call :start_docker_compose
    ) else (
        call :install_dependencies
        call :start_redis
        call :start_app
    )
) else if "%1"=="stop" (
    if "%2"=="docker" (
        call :stop_docker_compose
    ) else (
        call :stop_redis
        taskkill /f /im python.exe 2>nul
        call :log_success "应用服务已停止"
    )
) else if "%1"=="restart" (
    call :stop_redis
    taskkill /f /im python.exe 2>nul
    timeout /t 2 /nobreak >nul
    call :start_redis
    call :start_app
) else if "%1"=="status" (
    call :check_status
) else if "%1"=="test" (
    call :run_tests
) else if "%1"=="clean" (
    call :cleanup
) else if "%1"=="help" (
    call :show_help
) else (
    echo 未知选项: %1
    call :show_help
    exit /b 1
)

exit /b 0