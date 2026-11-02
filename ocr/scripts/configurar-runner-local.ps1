param([switch]$Aplicar)

$aceiteConfigPython = Join-Path $PSScriptRoot 'configure_runner_docker.py'
$aceiteConfigArgs = @(
    'run', '--rm', '-i', '--network', 'none',
    '--mount', 'type=volume,source=gitlab-runner-config,target=/config',
    '--entrypoint', 'python3', 'ocr-ci-tools:20261102', '-'
)
if ($Aplicar) { $aceiteConfigArgs += '--apply' }
Get-Content -LiteralPath $aceiteConfigPython -Raw | docker @aceiteConfigArgs
if ($LASTEXITCODE -ne 0) { throw 'Falha ao validar/aplicar a configuracao do runner.' }
