# Build da imagem e deploy no Swarm
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$inicio = Get-Date

# Carrega .env se existir
$envFile = Join-Path $root ".env"
if (Test-Path $envFile) {
    Get-Content $envFile | Where-Object { $_ -match '^\s*[^#=]+=.+' } | ForEach-Object {
        $parts = $_ -split '=', 2
        [Environment]::SetEnvironmentVariable($parts[0].Trim(), $parts[1].Trim(), 'Process')
    }
}

# Auth obrigatória em deploy público — sem isso qualquer um acessa os dados.
# Conferido antes do build para não esperar a imagem e só então falhar.
$authEnabled = if ($env:GASTOMETRO_AUTH_ENABLED) { $env:GASTOMETRO_AUTH_ENABLED } else { "false" }
$authEnabled = $authEnabled.Trim().ToLower()
$authOn = $authEnabled -in @("1", "true", "yes", "on")
$allowedEmails = if ($env:GASTOMETRO_ALLOWED_EMAILS) { $env:GASTOMETRO_ALLOWED_EMAILS } else { "" }
$allowedEmails = $allowedEmails.Trim()
$secretsFile = Join-Path $root ".streamlit\secrets.toml"

if (-not $authOn) {
    Write-Error @"
GASTOMETRO_AUTH_ENABLED nao esta true no .env.
Deploy publico sem login Google deixa os dados abertos para qualquer visitante.
Defina GASTOMETRO_AUTH_ENABLED=true e rode de novo.
"@
}
if (-not $allowedEmails) {
    Write-Error @"
GASTOMETRO_ALLOWED_EMAILS vazio no .env.
Defina pelo menos um e-mail autorizado (ex.: voce@gmail.com).
"@
}
if (-not (Test-Path $secretsFile)) {
    Write-Error @"
Arquivo $secretsFile nao encontrado.
Copie .streamlit/secrets.toml.example, preencha OAuth Google e tente de novo.
"@
}

Write-Host "Auth Google: ON ($allowedEmails)"

# BuildKit é necessário para os cache mounts do Dockerfile (padrão no
# Docker Desktop; explícito aqui para não depender da configuração).
# O label permite limpar só as imagens antigas deste projeto no final.
$env:DOCKER_BUILDKIT = "1"
Write-Host "Construindo imagem gastometro:latest..."
docker build --label app=gastometro -t gastometro:latest $root

if ($LASTEXITCODE -ne 0) {
    Write-Error "Build falhou"
}

# Backup do banco antes de subir a versão nova: o container aplica as
# migrations ao iniciar (python -m db.seed). Mesmo padrão de nome de
# db/backup.py, então entra na rotação dos backups do app.
$dbFile = Join-Path $root "dados\gastometro.db"
if (Test-Path $dbFile) {
    $backupDir = Join-Path $root "dados\backups"
    New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
    $stamp = Get-Date -Format "yyyy-MM-dd_HHmmss"
    $backupFile = Join-Path $backupDir "gastometro_${stamp}_pre_deploy.db"
    Copy-Item $dbFile $backupFile
    Write-Host "Backup do banco: $backupFile"
}

Write-Host "Deploying stack 'gastometro'..."
# --resolve-image never: a imagem é local (sem registry); evita o aviso
# "could not be accessed on a registry" e a consulta ao Docker Hub.
docker stack deploy --resolve-image never -c (Join-Path $root "docker-compose.swarm.yml") gastometro

if ($LASTEXITCODE -ne 0) {
    Write-Error "Stack deploy falhou"
}

# Swarm não detecta rebuild local da mesma tag :latest — o spec não muda
# e o container antigo continua rodando. Força recriação com a imagem nova.
$serviceName = "gastometro_gastometro"
Write-Host "Recriando servico $serviceName com a imagem recém-buildada..."
docker service update --image gastometro:latest --force --detach=false $serviceName

if ($LASTEXITCODE -ne 0) {
    Write-Error "Atualizacao do servico falhou"
}

# Imagens antigas deste projeto ficam sem tag a cada build (~900 MB cada).
# Remove só as sem uso e com o label do gastometro.
docker image prune -f --filter "label=app=gastometro" | Out-Null

Write-Host ""
Write-Host "Status:"
docker stack services gastometro

Write-Host ""
Write-Host "Migrations aplicadas na subida (confira se aparece 'Running upgrade' ou 'Seed concluido'):"
# Logs do Alembic saem no stderr; no Windows PowerShell 5.1, redirecionar
# stderr com ErrorActionPreference=Stop abortaria o script.
$ErrorActionPreference = "Continue"
docker service logs --since 5m --raw $serviceName 2>&1 |
    ForEach-Object { "$_" } |
    Select-String -Pattern "Running upgrade|Seed conclu|Error|Traceback" |
    Select-Object -Last 10
$ErrorActionPreference = "Stop"

$duracao = [int]((Get-Date) - $inicio).TotalSeconds
Write-Host ""
Write-Host "Deploy concluido em ${duracao}s."
