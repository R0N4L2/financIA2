[CmdletBinding()]
param(
    # Sin preguntas: para CI o para Claude Code. Nunca instala Python sin -AllowPythonInstall.
    [switch]$NonInteractive,
    # Autoriza instalar Python 3.11 x64 solo para el usuario actual (winget, sin administrador).
    [switch]$AllowPythonInstall,
    [switch]$InstallAgents,
    [switch]$InstallResearchExtras,
    [switch]$SkipTests
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$LogDir = Join-Path $ProjectRoot 'logs'
$DataRoot = Join-Path $ProjectRoot 'data'
$RuntimeDir = Join-Path $DataRoot 'runtime'
$ReportPath = Join-Path $RuntimeDir 'installation_report.json'
$LogPath = Join-Path $LogDir 'install_windows.log'
$VenvDir = Join-Path $ProjectRoot '.venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'

function Write-Step([string]$Text) { Write-Host ''; Write-Host "==> $Text" -ForegroundColor Cyan }

function Ask-YesNo([string]$Question) {
    if ($NonInteractive) { return $false }
    $answer = Read-Host "$Question (S/N)"
    return ($answer -match '^(s|si|sí|y|yes)$')
}

function Test-PythonCandidate([string[]]$Command) {
    # Devuelve $true si el comando es Python 3.11/3.12 de 64 bits.
    $exe = $Command[0]
    $prefix = @()
    if ($Command.Length -gt 1) { $prefix = $Command[1..($Command.Length - 1)] }
    # Sin comillas dobles: Windows PowerShell 5.1 las elimina al pasar argumentos a programas nativos.
    $check = 'import sys; ok = sys.version_info[:2] in ((3,11),(3,12)) and sys.maxsize > 2**32; print(sys.executable); sys.exit(0 if ok else 1)'
    try {
        $out = & $exe @prefix -c $check 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) { return ($out | Select-Object -First 1).Trim() }
    } catch { }
    return $null
}

function Find-Python {
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $candidates += , @('py', '-3.11')
        $candidates += , @('py', '-3.12')
    }
    foreach ($v in @('311', '312')) {
        $candidates += , @((Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe"))
        if ($env:ProgramFiles) { $candidates += , @((Join-Path $env:ProgramFiles "Python$v\python.exe")) }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) { $candidates += , @('python') }
    foreach ($c in $candidates) {
        if ($c.Length -eq 1 -and $c[0] -like '*\*' -and -not (Test-Path $c[0])) { continue }
        $found = Test-PythonCandidate $c
        if ($found) { return $found }
    }
    return $null
}

function Select-HardwareProfile([double]$RamGB) {
    if ($RamGB -ge 64) { return 'high' }
    if ($RamGB -ge 32) { return 'recommended' }
    if ($RamGB -ge 15) { return 'balanced' }   # 16 GB reporta ~15,6 GB utilizables
    return 'minimum'
}

New-Item -ItemType Directory -Force -Path $LogDir, $RuntimeDir, (Join-Path $DataRoot 'lake\bronze'), (Join-Path $DataRoot 'lake\silver'), (Join-Path $DataRoot 'lake\gold') | Out-Null

$Authorizations = [ordered]@{}
try {
    Start-Transcript -Path $LogPath -Append | Out-Null

    Write-Host 'FinancIA2 - Instalador local para Windows' -ForegroundColor Cyan
    Write-Host 'No necesita administrador, no borra datos y no habilita trading real (solo modo paper).' -ForegroundColor Gray
    Write-Host "Carpeta: $ProjectRoot"

    Write-Step 'Revisando el computador'
    $ComputerInfo = $null; $ProcessorInfo = $null; $VideoInfo = @(); $NvidiaGpu = $null
    try { $ComputerInfo = Get-CimInstance Win32_ComputerSystem -ErrorAction Stop } catch { }
    try { $ProcessorInfo = Get-CimInstance Win32_Processor -ErrorAction Stop | Select-Object -First 1 } catch { }
    try { $VideoInfo = @(Get-CimInstance Win32_VideoController -ErrorAction Stop | Select-Object Name, AdapterRAM, DriverVersion) } catch { }
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        try { $NvidiaGpu = (& nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>$null | Select-Object -First 1) } catch { }
    }
    $TotalMemoryGB = if ($ComputerInfo) { [math]::Round($ComputerInfo.TotalPhysicalMemory / 1GB, 1) } else { 0 }
    $HwProfile = Select-HardwareProfile $TotalMemoryGB
    if ($ProcessorInfo) { Write-Host "CPU: $($ProcessorInfo.Name) ($($ProcessorInfo.NumberOfCores) núcleos)" }
    Write-Host "RAM: $TotalMemoryGB GB  ->  perfil '$HwProfile'"
    if ($NvidiaGpu) { Write-Host "GPU NVIDIA: $NvidiaGpu (opcional; el núcleo funciona sin GPU)" }

    if (-not [Environment]::Is64BitOperatingSystem) { throw 'FinancIA2 necesita Windows de 64 bits.' }

    # Espacio libre: nunca se borra nada automáticamente.
    $DriveRoot = [System.IO.Path]::GetPathRoot($ProjectRoot)
    $FreeGB = [math]::Round((New-Object System.IO.DriveInfo($DriveRoot)).AvailableFreeSpace / 1GB, 2)
    Write-Host "Espacio libre en $DriveRoot : $FreeGB GB"
    if ($FreeGB -lt 8) {
        throw "Espacio insuficiente ($FreeGB GB libres; se necesitan al menos 8 GB). No se borró nada."
    }
    if ($FreeGB -lt 20) { Write-Warning 'Queda poco espacio (menos de 20 GB). La instalación base cabe, pero evita descargar históricos grandes.' }

    Write-Step 'Buscando Python 3.11 o 3.12 (64 bits)'
    $BasePython = Find-Python
    if (-not $BasePython) {
        $Authorizations['install_python'] = 'not_requested'
        $canInstall = [bool](Get-Command winget -ErrorAction SilentlyContinue)
        if ($canInstall -and -not $AllowPythonInstall) {
            Write-Host 'Python no está instalado. FinancIA2 puede instalar Python 3.11 oficial solo para tu usuario'
            Write-Host '(sin administrador, ~100 MB, desde el catálogo winget de Microsoft).'
            $AllowPythonInstall = Ask-YesNo '¿Autorizas instalar Python 3.11?'
            $Authorizations['install_python'] = if ($AllowPythonInstall) { 'granted' } else { 'denied' }
        }
        if ($AllowPythonInstall -and $canInstall) {
            & winget install --id Python.Python.3.11 --scope user --exact --silent --accept-package-agreements --accept-source-agreements
            if ($LASTEXITCODE -ne 0) { throw 'winget no pudo instalar Python 3.11. No se modificó nada más.' }
            $BasePython = Find-Python
        }
        if (-not $BasePython) {
            throw 'Se necesita Python 3.11 o 3.12 de 64 bits. Instálalo desde https://www.python.org/downloads/windows/ (marca "Add python.exe to PATH") y vuelve a ejecutar INSTALAR_FINANCIA2.bat.'
        }
    }
    Write-Host "Python: $BasePython"

    Write-Step 'Preparando el entorno aislado (.venv)'
    if (-not (Test-Path $VenvPython)) {
        if (Test-Path $VenvDir) {
            throw 'Existe .venv pero está dañado. No se sobrescribió; pide a Claude Code que lo repare (skill financia2-recovery).'
        }
        & $BasePython -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo crear el entorno Python aislado.' }
    }
    if (-not (Test-Path $VenvPython)) { throw 'No se encontró el intérprete de .venv después de crearlo.' }

    Write-Step 'Instalando dependencias (puede tardar unos minutos)'
    & $VenvPython -m pip install --upgrade pip --quiet --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) { throw 'Falló la actualización de pip dentro de .venv.' }

    # 'speed' = Numba (~35 MB): acelera el HMM ~4x con resultados idénticos. Es opcional: si su
    # instalación falla (antivirus, wheel no disponible), se instala sin él y todo sigue funcionando.
    $Extras = @('providers', 'dev', 'app', 'speed')
    if ($InstallAgents) { $Extras += 'agents' }
    if ($InstallResearchExtras) {
        Write-Warning 'Extras de research: más tiempo, espacio y dependencias nativas.'
        $Extras += 'research'
    }
    $InstallTarget = ".[$($Extras -join ',')]"
    Push-Location $ProjectRoot
    try {
        & $VenvPython -m pip install -e $InstallTarget --quiet --disable-pip-version-check
        if ($LASTEXITCODE -ne 0) {
            Write-Warning 'No se pudo instalar la aceleración opcional (Numba); se reintenta sin ella.'
            $Extras = @($Extras | Where-Object { $_ -ne 'speed' })
            $InstallTarget = ".[$($Extras -join ',')]"
            & $VenvPython -m pip install -e $InstallTarget --quiet --disable-pip-version-check
        }
        if ($LASTEXITCODE -ne 0) { throw 'Falló la instalación de dependencias. Revisa logs\install_windows.log.' }
    } finally { Pop-Location }

    # Nunca reemplazar un .env existente.
    $EnvPath = Join-Path $ProjectRoot '.env'
    $EnvExample = Join-Path $ProjectRoot '.env.example'
    if (-not (Test-Path $EnvPath) -and (Test-Path $EnvExample)) { Copy-Item $EnvExample $EnvPath }

    # Límites conservadores de proceso.
    $env:POLARS_MAX_THREADS = '4'
    $env:OMP_NUM_THREADS = '4'
    $env:OPENBLAS_NUM_THREADS = '2'
    $env:MKL_NUM_THREADS = '2'
    $env:PYTHONUTF8 = '1'

    Write-Step 'Verificando la instalación'
    $TestSummary = 'skipped'
    Push-Location $ProjectRoot
    try {
        & $VenvPython -m financia2.cli init-db
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo inicializar DuckDB.' }
        & $VenvPython -m financia2.cli validate-config
        if ($LASTEXITCODE -ne 0) { throw 'La configuración no superó la validación.' }
        & $VenvPython -m financia2.cli doctor
        if ($LASTEXITCODE -ne 0) { throw 'El diagnóstico local reportó un error.' }
        if (-not $SkipTests) {
            $pytestOut = & $VenvPython -m pytest -p no:cacheprovider 2>&1
            $pytestCode = $LASTEXITCODE
            $pytestOut | ForEach-Object { Write-Host $_ }
            $TestSummary = (($pytestOut | Select-Object -Last 1) | Out-String).Trim()
            if ($pytestCode -ne 0) { throw "Fallaron tests ($TestSummary). Pide a Claude Code que lo repare." }
        }
    } finally { Pop-Location }

    $PythonVersionText = (& $VenvPython --version 2>&1 | Out-String).Trim()
    $Report = [ordered]@{
        project = 'FinancIA2'
        status = if ($SkipTests) { 'installed_tests_skipped' } else { 'installed_tests_passed' }
        created_at_utc = (Get-Date).ToUniversalTime().ToString('o')
        operating_system = [System.Runtime.InteropServices.RuntimeInformation]::OSDescription
        architecture = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
        cpu_name = if ($ProcessorInfo) { $ProcessorInfo.Name } else { $null }
        cpu_cores = if ($ProcessorInfo) { $ProcessorInfo.NumberOfCores } else { $null }
        cpu_logical_processors = if ($ProcessorInfo) { $ProcessorInfo.NumberOfLogicalProcessors } else { $null }
        ram_total_gb = $TotalMemoryGB
        hardware_profile = $HwProfile
        gpu_wmi = $VideoInfo
        nvidia_smi = $NvidiaGpu
        python_version = $PythonVersionText
        base_python = $BasePython
        installed_extras = $Extras
        free_disk_gb_at_install = $FreeGB
        tests = $TestSummary
        authorizations = $Authorizations
        trading_mode = 'paper'
        real_trading_enabled = $false
        optional_components_not_installed = @('Ollama/model weights', 'CUDA Toolkit', 'Docker/WSL2', '.NET LEAN runtime', 'Qlib', 'Kronos', 'FinRL')
        log_path = $LogPath
    }
    $Report | ConvertTo-Json -Depth 8 | Set-Content -Path $ReportPath -Encoding UTF8

    Write-Host ''
    Write-Host 'Instalación completada en modo paper (sin dinero real).' -ForegroundColor Green
    Write-Host "Tests: $TestSummary"
    Write-Host "Informe: $ReportPath"
}
catch {
    Write-Host ''
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'No se han borrado datos ni habilitado trading real.' -ForegroundColor Yellow
    Write-Host "Log completo: $LogPath"
    try { Stop-Transcript | Out-Null } catch { }
    exit 1
}
try { Stop-Transcript | Out-Null } catch { }
exit 0
