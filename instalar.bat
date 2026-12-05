@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Instalador NewPostDin

set "DRY_RUN=0"
if /I "%~1"=="--dry-run" set "DRY_RUN=1"

echo ==================================================
echo   NewPostDin - Instalador de 1 Clique (Windows)
echo ==================================================
if "%DRY_RUN%"=="1" echo [DRY-RUN] Modo de simulacao ativo. Nenhuma alteracao sera gravada.

echo [1/5] Verificando Python...
where python >nul 2>&1
if errorlevel 1 (
    echo [ERRO] Python nao encontrado no PATH. Instale Python 3.10+ e marque "Add Python to PATH".
    if "%DRY_RUN%"=="0" pause
    exit /b 1
)
for /f "delims=" %%v in ('python --version 2^>^&1') do echo       Encontrado: %%v

if not exist "requirements.txt" (
    echo [ERRO] Arquivo requirements.txt nao encontrado na raiz do projeto.
    if "%DRY_RUN%"=="0" pause
    exit /b 1
)

echo [2/5] Preparando ambiente virtual .venv...
if "%DRY_RUN%"=="1" goto :step2_dry
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    if errorlevel 1 (
        echo [ERRO] Falha ao criar ambiente virtual .venv.
        pause
        exit /b 1
    )
) else (
    echo       .venv ja existente.
)
goto :step3

:step2_dry
if exist ".venv\Scripts\python.exe" (
    echo [DRY-RUN] .venv ja existe.
) else (
    echo [DRY-RUN] Criaria .venv com: python -m venv .venv
)

:step3
echo [3/5] Instalando dependencias de requirements.txt...
if "%DRY_RUN%"=="1" (
    echo [DRY-RUN] Executaria: ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    goto :step4
)
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt
if errorlevel 1 (
    echo [ERRO] Falha ao instalar dependencias de requirements.txt.
    pause
    exit /b 1
)

:step4
echo [4/5] Verificando arquivo .env...
if exist ".env" (
    echo       .env ja existe e sera preservado sem sobrescrever.
    goto :step5
)
if not exist ".env.example" (
    echo [AVISO] .env.example nao encontrado. Configure suas chaves no painel web.
    goto :step5
)
if "%DRY_RUN%"=="1" (
    echo [DRY-RUN] Copiaria .env.example para .env
    goto :step5
)
copy /Y ".env.example" ".env" >nul
if errorlevel 1 (
    echo [ERRO] Falha ao criar .env a partir de .env.example.
    pause
    exit /b 1
)
echo       .env criado a partir de .env.example.

:step5
echo [5/5] Criando atalho na Area de Trabalho...
set "PROJECT_DIR=%CD%"
if "%DRY_RUN%"=="1" goto :step5_dry

powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $d=[Environment]::GetFolderPath('Desktop'); $lnk=Join-Path $d 'NewPostDin.lnk'; $target=Join-Path $env:PROJECT_DIR 'iniciar.bat'; $ws=New-Object -ComObject WScript.Shell; $sc=$ws.CreateShortcut($lnk); $sc.TargetPath=$target; $sc.WorkingDirectory=$env:PROJECT_DIR; $sc.Description='Iniciar NewPostDin - Painel Editorial Local'; $sc.Save(); Write-Host ('      Atalho criado em: ' + $lnk)"
if errorlevel 1 (
    echo [AVISO] Nao foi possivel criar o atalho na Area de Trabalho. Voce pode abrir iniciar.bat diretamente.
)

echo.
echo Instalacao concluida! Use o atalho "NewPostDin" na Area de Trabalho ou execute iniciar.bat.
pause
endlocal
exit /b 0

:step5_dry
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d=[Environment]::GetFolderPath('Desktop'); Write-Host ('[DRY-RUN] Criaria atalho em: ' + (Join-Path $d 'NewPostDin.lnk') + ' -> ' + (Join-Path $env:PROJECT_DIR 'iniciar.bat'))"
if errorlevel 1 (
    echo [ERRO] Falha ao validar PowerShell para criacao de atalho.
    exit /b 1
)
echo [DRY-RUN] Validacao concluida com sucesso.
endlocal
exit /b 0
