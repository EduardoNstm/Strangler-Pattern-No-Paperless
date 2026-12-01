param([string[]]$PytestArgs = @())

# Native Windows counterpart of test-opensearch.sh. The host port must stay fixed
# across Docker restarts; publishing 127.0.0.1::9200 allocates a new port on restart.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$projectDirectory = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$runName = 'run-' + [guid]::NewGuid().ToString('N')
$ownerToken = [guid]::NewGuid().ToString('N')
$stateRoot = Join-Path $projectDirectory '.ci-opensearch'
$stateDirectory = Join-Path $stateRoot $runName
$containerName = 'search03-opensearch-' + $runName
$containerId = $null
$resultCode = 1
$savedEnvironment = @{}
$testEnvironment = @{
    OPENSEARCH_TEST_USERNAME = 'admin'
    OPENSEARCH_TEST_PASSWORD = 'Search-CI-only-83!password'
    OPENSEARCH_TEST_CONTAINER = $containerName
    OPENSEARCH_TEST_OWNER = $ownerToken
    OPENSEARCH_REQUIRED = '1'
    OPENSEARCH_TEST_CA_CERTS = (Join-Path $stateDirectory 'ca.pem')
}

Push-Location -LiteralPath $projectDirectory
try {
    docker info --format '{{.ServerVersion}}' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Docker is unavailable.' }
    $pythonPath = Join-Path $projectDirectory '.venv/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $pythonPath)) {
        throw 'Initialize the SEARCH environment with uv sync --locked first.'
    }
    if (-not $env:EMBEDDING_TEST_MODEL_PATH) {
        $env:EMBEDDING_TEST_MODEL_PATH = Join-Path $projectDirectory '.models/minilm'
    }
    if (-not (Test-Path -LiteralPath (Join-Path $env:EMBEDDING_TEST_MODEL_PATH 'manifest.json'))) {
        & $pythonPath scripts/prepare-model.py $env:EMBEDDING_TEST_MODEL_PATH
        if ($LASTEXITCODE -ne 0) { throw 'The required semantic model is unavailable.' }
    }

    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    try {
        $listener.Start()
        $testPort = $listener.LocalEndpoint.Port
    } finally {
        $listener.Stop()
    }
    $testEnvironment.OPENSEARCH_TEST_URL = "https://127.0.0.1:$testPort"
    foreach ($key in $testEnvironment.Keys) {
        $savedEnvironment[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, $testEnvironment[$key], 'Process')
    }

    New-Item -ItemType Directory -Path $stateDirectory | Out-Null
    $bootstrapScript = Join-Path $projectDirectory 'scripts/start-test-opensearch.sh'
    $dockerArguments = @(
        'run', '--detach', '--name', $containerName,
        '--label', "search.test.owner=$ownerToken",
        '--publish', "127.0.0.1:${testPort}:9200", '--memory', '2g', '--cpus', '2',
        '--env', 'OPENSEARCH_JAVA_OPTS=-Xms512m -Xmx512m',
        '--env', "OPENSEARCH_INITIAL_ADMIN_PASSWORD=$($testEnvironment.OPENSEARCH_TEST_PASSWORD)",
        '--env', 'OPENSEARCH_TEST_STATE_DIR=/test-state',
        '--mount', "type=bind,source=$bootstrapScript,target=/test-start.sh,readonly",
        '--mount', "type=bind,source=$stateDirectory,target=/test-state",
        '--entrypoint', 'bash', 'opensearchproject/opensearch:3.2.0', '/test-start.sh'
    )
    $createdId = docker @dockerArguments
    if ($LASTEXITCODE -ne 0 -or $createdId -notmatch '^[0-9a-f]{64}$') {
        throw 'Could not start the disposable OpenSearch container.'
    }
    $containerId = $createdId.Trim()
    & $pythonPath scripts/check-search.py wait
    if ($LASTEXITCODE -ne 0) { throw 'Disposable OpenSearch did not become ready.' }
    & $pythonPath -m pytest -m integration `
        "--basetemp=reports/tmp/$runName" `
        -o "cache_dir=reports/pytest-cache-$runName" `
        '--junitxml=reports/junit-integration.xml' @PytestArgs
    $resultCode = $LASTEXITCODE
} catch {
    Write-Error $_ -ErrorAction Continue
} finally {
    if ($null -ne $containerId) {
        if ($resultCode -ne 0) { docker logs --tail 60 $containerId }
        docker rm --force $containerId | Out-Null
        if ($LASTEXITCODE -ne 0) { $resultCode = 1 }
    }
    if (Test-Path -LiteralPath $stateDirectory) {
        $resolvedState = (Resolve-Path -LiteralPath $stateDirectory).ProviderPath
        $allowedPrefix = [IO.Path]::GetFullPath($stateRoot) + [IO.Path]::DirectorySeparatorChar
        if (-not $resolvedState.StartsWith($allowedPrefix, [StringComparison]::OrdinalIgnoreCase) `
            -or [IO.Path]::GetFileName($resolvedState) -notmatch '^run-[0-9a-f]{32}$') {
            throw 'Refusing cleanup outside the generated SEARCH test directory.'
        }
        Remove-Item -LiteralPath $resolvedState -Recurse -Force
    }
    foreach ($key in $savedEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($key, $savedEnvironment[$key], 'Process')
    }
    Pop-Location
}
exit $resultCode
