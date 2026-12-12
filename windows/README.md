# Custom Music Player — Edición Windows

Copia autocontenida del reproductor para desarrollar, depurar y compilar en Windows **sin afectar la versión de Linux ubicada en la raíz del repositorio**.

## Instalación rápida (Windows)

```bat
cd windows
python -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python main.py
```

## Notas de dependencias en Windows

- **`winsdk` (SMTC):** En PyPI solo existen wheels precompilados hasta Python 3.11 (`winsdk>=1.0.0b10`). En Python 3.12+ se omite automáticamente y el reproductor inicia normal sin romper la instalación.
- **Traducción offline (`argostranslate`):** Es opcional (la traducción online funciona sin ella). Si quieres instalarla:
  ```bat
  python -m pip install -r requirements-optional.txt
  ```

## Compilar `.exe` portable

```bat
build_windows.bat
```

El ejecutable queda en `windows\dist\CustomMusicPlayer.exe`.
