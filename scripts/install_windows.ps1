[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$InstallResearchExtras
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$LogDir = Join-Path $ProjectRoot 'logs'
$DataRoot = Join-Path $ProjectRoot 'data'
$RuntimeDir = Join-Path $DataRoot 'runtime'
$ReportPath = Join-Path $RuntimeDir 'installation_report.json'
$LogPath = Join-Path $LogDir 'install_windows.log'
$VenvDir = Join-Path $ProjectRoot '.venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'

New-Item -ItemType Directory -Force -Path $LogDir, $RuntimeDir, (Join-Path $DataRoot 'lake\bronze'), (Join-Path $DataRoot 'lake\silver'), (Join-Path $DataRoot 'lake\gold') | Out-Null

try {
    Start-Transcript -Path $LogPath -Append | Out-Null

    Write-Host 'FinancIA2 - Instalador local para Windows' -ForegroundColor Cyan
    Write-Host 'Este script no instala software global ni habilita trading real.' -ForegroundColor Gray
    Write-Host "Proyecto: $ProjectRoot"

    # Inventario básico de hardware para el informe. Si WMI no está disponible, continúa sin esos campos.
    $ComputerInfo = $null
    $ProcessorInfo = $null
    $VideoInfo = @()
    try { $ComputerInfo = Get-CimInstance Win32_ComputerSystem -ErrorAction Stop } catch { }
    try { $ProcessorInfo = Get-CimInstance Win32_Processor -ErrorAction Stop | Select-Object -First 1 } catch { }
    try { $VideoInfo = @(Get-CimInstance Win32_VideoController -ErrorAction Stop | Select-Object Name, AdapterRAM, DriverVersion) } catch { }
    $NvidiaSmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
    $NvidiaGpu = $null
    if ($NvidiaSmi) {
        try { $NvidiaGpu = (& nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>$null | Select-Object -First 1) } catch { }
    }

    # Verificación de espacio libre: no se borra ningún archivo automáticamente.
    $DriveName = ([System.IO.Path]::GetPathRoot($ProjectRoot)).TrimEnd(':','\')
    $Drive = Get-PSDrive -Name $DriveName -ErrorAction Stop
    $FreeGB = [math]::Round($Drive.Free / 1GB, 2)
    Write-Host "Espacio libre en la unidad: $FreeGB GB"
    if ($FreeGB -lt 8) {
        throw "Espacio insuficiente para instalar con seguridad ($FreeGB GB libres; se requieren al menos 8 GB). No se ha borrado nada. Solicita autorización para elegir otra ubicación o liberar espacio."
    }

    # Acepta Python 3.11 o 3.12 x64 mediante el launcher py.
    $PythonCommand = Get-Command py -ErrorAction SilentlyContinue
    if (-not $PythonCommand) {
        throw 'No se encontró Python Launcher (py). Claude Code debe solicitar autorización para instalar Python 3.11/3.12 x64 desde una fuente oficial. Este script no instala runtimes globales.'
    }

    $SelectedPython = $null
    foreach ($Version in @('3.11', '3.12')) {
        & py -$Version -c "import platform,sys; assert sys.maxsize > 2**32; print(sys.version)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $SelectedPython = $Version
            break
        }
    }
    if (-not $SelectedPython) {
        throw 'Se necesita Python 3.11 o 3.12 de 64 bits. No se modificó Python global.'
    }

    Write-Host "Python seleccionado: $SelectedPython"

    if (-not (Test-Path $VenvPython)) {
        if (Test-Path $VenvDir) {
            throw "Existe .venv pero no contiene un intérprete válido. No se sobrescribió. Claude Code debe diagnosticarla y solicitar autorización antes de renombrar o recrear el entorno."
        }
        & py -$SelectedPython -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo crear el entorno Python aislado.' }
    }

    if (-not (Test-Path $VenvPython)) { throw 'No se encontró el intérprete de .venv después de crear el entorno.' }

    & $VenvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw 'Falló la actualización de pip dentro de .venv.' }

    $InstallTarget = '.[providers,agents,dev]'
    if ($InstallResearchExtras) {
        Write-Warning 'Se solicitaron extras de research; estos pueden aumentar tiempo, espacio y dependencias nativas.'
        $InstallTarget = '.[providers,agents,dev,research]'
    }

    & $VenvPython -m pip install -e $InstallTarget
    if ($LASTEXITCODE -ne 0) { throw 'Falló la instalación de dependencias. Revisa logs/install_windows.log; no se modificó software global.' }

    # Nunca reemplazar un .env ya existente.
    $EnvPath = Join-Path $ProjectRoot '.env'
    $EnvExample = Join-Path $ProjectRoot '.env.example'
    if (-not (Test-Path $EnvPath) -and (Test-Path $EnvExample)) {
        Copy-Item $EnvExample $EnvPath
    }

    # Límites de proceso conservadores para el equipo objetivo.
    $env:POLARS_MAX_THREADS = '4'
    $env:OMP_NUM_THREADS = '4'
    $env:OPENBLAS_NUM_THREADS = '2'
    $env:MKL_NUM_THREADS = '2'

    Push-Location $ProjectRoot
    try {
        & $VenvPython -m financia2.cli init-db
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo inicializar DuckDB.' }

        & $VenvPython -m financia2.cli validate-config
        if ($LASTEXITCODE -ne 0) { throw 'La configuración no superó la validación.' }

        & $VenvPython -m financia2.cli doctor
        if ($LASTEXITCODE -ne 0) { throw 'El diagnóstico local reportó un error.' }

        if (-not $SkipTests) {
            & $VenvPython -m pytest
            if ($LASTEXITCODE -ne 0) { throw 'Uno o más tests fallaron. Claude Code debe diagnosticar y reparar antes de declarar la instalación completa.' }
        }
    }
    finally {
        Pop-Location
    }

    $PythonVersionText = (& $VenvPython --version 2>&1 | Out-String).Trim()
    $TotalMemoryGB = if ($ComputerInfo) { [math]::Round($ComputerInfo.TotalPhysicalMemory / 1GB, 1) } else { $null }
    $Report = [ordered]@{
        project = 'FinancIA2'
        status = if ($SkipTests) { 'installed_tests_skipped' } else { 'installed_tests_executed' }
        created_at_utc = (Get-Date).ToUniversalTime().ToString('o')
        operating_system = [System.Runtime.InteropServices.RuntimeInformation]::OSDescription
        architecture = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
        cpu_name = if ($ProcessorInfo) { $ProcessorInfo.Name } else { $null }
        cpu_cores = if ($ProcessorInfo) { $ProcessorInfo.NumberOfCores } else { $null }
        cpu_logical_processors = if ($ProcessorInfo) { $ProcessorInfo.NumberOfLogicalProcessors } else { $null }
        ram_total_gb = $TotalMemoryGB
        gpu_wmi = $VideoInfo
        nvidia_smi = $NvidiaGpu
        python_version = $PythonVersionText
        python = $SelectedPython
        python_executable = $VenvPython
        profile = 'auto_pending_claude_hardware_assessment'
        free_disk_gb_at_install = $FreeGB
        trading_mode = 'paper'
        real_trading_enabled = $false
        optional_components_not_installed = @('Ollama/model weights unless separately approved','CUDA Toolkit','Docker/WSL2','.NET LEAN runtime','Qlib','Kronos','FinRL')
        log_path = $LogPath
        tests_skipped = [bool]$SkipTests
    }
    $Report | ConvertTo-Json -Depth 8 | Set-Content -Path $ReportPath -Encoding UTF8

    Write-Host ''
    Write-Host 'Instalación base completada. Verifica el informe y los resultados de los tests.' -ForegroundColor Green
    Write-Host "Informe: $ReportPath"
    Write-Host "Log: $LogPath"
}
catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'No se han borrado datos ni habilitado trading real.' -ForegroundColor Yellow
    exit 1
}
finally {
    try { Stop-Transcript | Out-Null } catch { }
}
