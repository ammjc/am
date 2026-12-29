# ============================================================
# MiniBox 公网部署 · 第 1 步：在 Windows 上安装 WSL2 + Ubuntu
# 用法：右键"以管理员身份运行 PowerShell"，执行：
#   powershell -ExecutionPolicy Bypass -File 01_install_wsl2.ps1
# 说明：本脚本只负责装 WSL2 与 Ubuntu，需要管理员权限，可能要求重启。
# ============================================================

$ErrorActionPreference = 'Stop'

function Write-Step($msg) { Write-Host "`n>>> $msg" -ForegroundColor Cyan }

# 0. 检查管理员权限
Write-Step "检查管理员权限"
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "错误：请以管理员身份运行 PowerShell！" -ForegroundColor Red
    Write-Host "方法：开始菜单搜索 PowerShell -> 右键 -> 以管理员身份运行。" -ForegroundColor Red
    exit 1
}
Write-Host "OK：当前是管理员权限。" -ForegroundColor Green

# 1. 启用 WSL 与虚拟机平台
Write-Step "启用 WSL2 所需功能（适用于 Linux 的 Windows 子系统 + 虚拟机平台）"
dism.exe /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart | Out-Null
dism.exe /online /enable-feature /featurename:VirtualMachinePlatform /all /norestart | Out-Null
Write-Host "OK：功能已启用。" -ForegroundColor Green

# 2. 安装 / 更新 WSL2 内核
Write-Step "安装 WSL2 内核"
wsl.exe --update --web-download 2>&1 | Out-String | Write-Host

# 3. 设为默认版本 2
Write-Step "设置 WSL 默认版本为 2"
wsl.exe --set-default-version 2 2>&1 | Out-String | Write-Host

# 4. 检查是否已装 Ubuntu，没有则安装
Write-Step "检查 Ubuntu 发行版"
$list = wsl.exe -l -q 2>&1 | Out-String
if ($list -match 'Ubuntu') {
    Write-Host "检测到已安装 Ubuntu，跳过安装。" -ForegroundColor Green
} else {
    Write-Step "安装 Ubuntu 22.04（会弹出窗口设置用户名密码，请记住）"
    wsl.exe --install -d Ubuntu-22.04 2>&1 | Out-String | Write-Host
}

Write-Host "`n====================================================" -ForegroundColor Yellow
Write-Host "第 1 步完成。" -ForegroundColor Yellow
Write-Host "如果系统提示需要重启，请先重启电脑。" -ForegroundColor Yellow
Write-Host "重启后：打开 Ubuntu，确认能进入命令行，然后继续第 2 步。" -ForegroundColor Yellow
Write-Host "====================================================" -ForegroundColor Yellow
