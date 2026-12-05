@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title NewPostDin - Painel Local

where python >nul 2>&1
if errorlevel 1 (
    echo [ERRO] Python nao encontrado no PATH. Instale Python 3.10+ e marque "Add Python to PATH".
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Criando ambiente virtual .venv...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERRO] Falha ao criar .venv.
        pause
        exit /b 1
    )
)

echo [2/3] Verificando dependencias...
".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt
if errorlevel 1 (
    echo [ERRO] Falha ao instalar dependencias de requirements.txt.
    pause
    exit /b 1
)

if not exist ".env" if exist ".env.example" (
    copy /Y ".env.example" ".env" >nul
    echo [INFO] Arquivo .env criado a partir de .env.example.
)

echo [3/3] Iniciando painel web em http://127.0.0.1:8000 ...
".venv\Scripts\python.exe" -m src.web.app
if errorlevel 1 (
    echo [ERRO] A aplicacao encerrou com erro. Verifique os logs acima.
    pause
    exit /b 1
)
endlocal
