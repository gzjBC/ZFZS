# 追番助手 · 一键外网访问（本机内网穿透）
# 用法：右键“使用 PowerShell 运行”，或在 PowerShell 中执行 ./一键外网访问.ps1
# 前置：把 cpolar authtoken 写入同目录 authtoken.txt（只需一次）
# 窗口保持打开即隧道在线；关闭窗口则隧道断开

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$backend = Resolve-Path (Join-Path $root "..\backend")
$cpolar = Join-Path $root "tools\cpolar_bin\cpolar\cpolar.exe"
$tokenFile = Join-Path $root "authtoken.txt"

if (-not (Test-Path $cpolar)) { throw "未找到 cpolar.exe：$cpolar" }

# 1. 确保 uvicorn 后端在 8000 端口运行
$port = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if (-not $port) {
    Write-Host "[1/3] 后端未运行，正在启动 uvicorn ..." -ForegroundColor Cyan
    Start-Process -FilePath "uv" `
        -ArgumentList "run","uvicorn","app.main:app","--host","127.0.0.1","--port","8000" `
        -WorkingDirectory $backend -WindowStyle Minimized
    for ($i = 0; $i -lt 10; $i++) {
        Start-Sleep -Seconds 1
        if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) { break }
    }
} else {
    Write-Host "[1/3] 后端已在 8000 端口运行" -ForegroundColor Green
}
Write-Host "健康检查：" -NoNewline
curl.exe -s http://127.0.0.1:8000/health
Write-Host ""

# 2. 配置 authtoken（authtoken.txt 或环境变量 CPOLAR_AUTHTOKEN，二选一）
Write-Host "[2/3] 检查 cpolar 令牌 ..." -ForegroundColor Cyan
if (Test-Path $tokenFile) {
    $token = (Get-Content $tokenFile -Raw).Trim()
    if ($token) { & $cpolar authtoken $token | Out-Null; Write-Host "已从 authtoken.txt 配置令牌" -ForegroundColor Green }
} elseif ($env:CPOLAR_AUTHTOKEN) {
    & $cpolar authtoken $env:CPOLAR_AUTHTOKEN | Out-Null
    Write-Host "已从环境变量 CPOLAR_AUTHTOKEN 配置令牌" -ForegroundColor Green
}

# 3. 前台启动隧道，公网地址会显示在界面中
Write-Host "[3/3] 启动公网隧道（关闭本窗口即断开）..." -ForegroundColor Cyan
& $cpolar http 8000
