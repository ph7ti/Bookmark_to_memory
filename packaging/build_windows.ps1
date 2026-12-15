# Empacota o Bookmark-to-Memory como executável desktop único para Windows (.exe)
# contendo a API local, o tray icon, a GUI de configuração e a extensão embutida.
#
# Pré-requisitos no Windows de build:
#   - Python 3.11+ (tkinter já vem incluído no instalador oficial do Python)
#   - pip install -e ".[desktop]" pyinstaller
$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $RootDir

$PythonBin = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }

Write-Host "==> Verificando PyInstaller em $PythonBin..."
try {
    & $PythonBin -m PyInstaller --version | Out-Null
} catch {
    Write-Host "Instalando pyinstaller..."
    & $PythonBin -m pip install --upgrade pyinstaller
}

Write-Host "==> Gerando executável Windows (dist\Bookmark_to_memory.exe)..."
& $PythonBin -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "Bookmark_to_memory" `
    --paths "src" `
    --add-data "extension;extension" `
    --collect-data "trafilatura" `
    --collect-data "certifi" `
    --hidden-import "uvicorn.logging" `
    --hidden-import "uvicorn.loops.auto" `
    --hidden-import "uvicorn.protocols.http.auto" `
    --hidden-import "uvicorn.protocols.websockets.auto" `
    --hidden-import "uvicorn.lifespan.on" `
    --hidden-import "pystray._win32" `
    --hidden-import "PIL._tkinter_finder" `
    packaging\desktop_entry.py

Write-Host ""
Write-Host "Build concluído com sucesso:"
Write-Host "  $RootDir\dist\Bookmark_to_memory.exe"
Write-Host "Execute com '--show' na primeira vez para abrir a tela de configuração:"
Write-Host "  .\dist\Bookmark_to_memory.exe --show"
