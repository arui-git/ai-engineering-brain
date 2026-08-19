# ai-engineering-brain 一键安装 (Windows PowerShell)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "==> 检查依赖"
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { Write-Error "未安装 docker"; exit 1 }
docker compose version | Out-Null
if (-not (Test-Path .env)) { Copy-Item .env.example .env }

function New-Key { -join ((1..48) | ForEach-Object { '{0:x}' -f (Get-Random -Max 16) }) }
function New-FernetKey { $bytes = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Fill($bytes); [Convert]::ToBase64String($bytes).Replace('+','-').Replace('/','_').TrimEnd('=') }
function Get-Env($key) { $line = Get-Content .env | Where-Object { $_ -match "^$key=" } | Select-Object -First 1; if ($line) { return $line.Substring($key.Length + 1) }; return "" }
function Set-Env($key, $value) {
    $content = @(Get-Content .env)
    $found = $false
    $content = $content | ForEach-Object { if ($_ -match "^$key=") { $found = $true; "$key=$value" } else { $_ } }
    if (-not $found) { $content += "$key=$value" }
    Set-Content .env $content
}

if (-not (Get-Env "POSTGRES_PASSWORD")) { Set-Env "POSTGRES_PASSWORD" (New-Key) }
if (-not (Get-Env "ADMIN_KEY")) { Set-Env "ADMIN_KEY" (New-Key) }
if (-not (Get-Env "API_KEYS")) { Set-Env "API_KEYS" "$(New-Key):admin" }

if (Get-Env "MCP_KEY_ENCRYPTION_KEY") {
    Write-Host "MCP Key 加密密钥已存在，保持不变。"
} else {
    $fernet = Read-Host "请输入 MCP Key 加密密钥（直接回车自动随机生成）"
    if (-not $fernet) { $fernet = New-FernetKey }
    Set-Env "MCP_KEY_ENCRYPTION_KEY" $fernet
    Remove-Variable fernet -ErrorAction SilentlyContinue
}

$bootstrapUser = Get-Env "ADMIN_BOOTSTRAP_USER"
if (-not $bootstrapUser) { $bootstrapUser = "admin" }
$generatedPassword = $false
if (-not (Get-Env "ADMIN_BOOTSTRAP_PASSWORD")) {
    $inputUser = Read-Host "Admin 初始用户名（直接回车使用 $bootstrapUser）"
    if ($inputUser) { $bootstrapUser = $inputUser }
    $securePassword = Read-Host "Admin 初始密码（直接回车自动随机生成）" -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
    try { $bootstrapPassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    if (-not $bootstrapPassword) { $bootstrapPassword = New-Key; $generatedPassword = $true }
    Set-Env "ADMIN_BOOTSTRAP_USER" $bootstrapUser
    Set-Env "ADMIN_BOOTSTRAP_PASSWORD" $bootstrapPassword
}

Write-Host @"

首次启动提示：
- 将下载 embedding/BM25 模型，首次启动可能需要较长时间和较大磁盘空间。
- 如果无法访问 Hugging Face，请在 .env 填写 KB_HTTP_PROXY / KB_HTTPS_PROXY。
- bge-reranker 模型较大，可设置 RERANKER_ENABLED=0，使用 RRF fallback。
"@

Write-Host "==> 构建并启动服务"
docker compose up -d --build
Write-Host "==> 等待 Gateway 就绪"
$ready = $false
foreach ($i in 1..90) {
    try { $r = Invoke-WebRequest -Uri "http://localhost:8000/healthz" -UseBasicParsing -TimeoutSec 3; if ($r.StatusCode -eq 200) { $ready = $true; break } } catch {}
    Start-Sleep -Seconds 2
}
if (-not $ready) { Write-Error "Gateway 未就绪，请执行 docker compose logs gateway"; exit 1 }

$lanIp = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike "127.*" -and $_.PrefixOrigin -ne "WellKnown" } | Select-Object -First 1).IPAddress
if (-not $lanIp) { $lanIp = "127.0.0.1" }
Write-Host "Admin 页面: http://${lanIp}:9001/"
Write-Host "MCP 地址:   http://${lanIp}:8000/mcp"
Write-Host "请登录 Admin → MCP 密钥 创建账户归属的 MCP Key。"
Write-Host "模型状态可查看: docker compose logs -f kb-mcp"
if ($generatedPassword) { Write-Host "Admin 初始用户名: $bootstrapUser"; Write-Host "Admin 初始密码: $bootstrapPassword"; Write-Host "请立即登录并保存/修改密码。" }
