@echo off
chcp 65001 >nul
title Backup — VendaFácil

:: ================== CONFIGURAÇÕES ==================
set "PASTA_BANCO=banco"
set "ARQUIVO_BD=mercadinho.db"
set "PASTA_BACKUP=..\Backups_Mercadinho"
:: ===================================================

:: Cria pasta de backup se não existir
if not exist "%PASTA_BACKUP%" mkdir "%PASTA_BACKUP%"

:: Pega data e hora no formato simples
for /f "tokens=1-3 delims=/" %%a in ("%date%") do set DIA=%%c-%%b-%%a
set "HORA=%time:~0,2%-%time:~3,2%-%time:~6,2%"
set "HORA=%HORA: =0%"

:: Nome do arquivo
set "NOME_ARQUIVO=mercadinho_%DIA%_%HORA%.db"

:: Faz a cópia
copy "%PASTA_BANCO%\%ARQUIVO_BD%" "%PASTA_BACKUP%\%NOME_ARQUIVO%" >nul

:: Apaga backups com mais de 30 dias
forfiles /p "%PASTA_BACKUP%" /s /m "mercadinho_*.db" /d:-30 /c "cmd /c del @path" 2>nul

echo.
echo ✅ Backup concluído!
echo 📁 Arquivo: Backups_Mercadinho\%NOME_ARQUIVO%
echo.
pause
