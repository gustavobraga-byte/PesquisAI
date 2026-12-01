"""Inicialização automática do servidor de voz do UFVAI.

Para um **novo usuário**, o módulo `voice/` existe no Drive/deb mas o servidor
FastAPI (porta 8010) ainda não está rodando. Este módulo detecta isso e sobe
o servidor automaticamente, sem exigir que o usuário digite comandos.

Chamado pelo gateway `webui_server.py` quando uma rota `/voz/*` é acessada
e o servidor está offline.

v0.7.12-fix (29/11): o autostart jogava stdout/stderr em DEVNULL e devolvia
sempre a mesma mensagem ("verifique a pasta voice/"), mesmo quando a pasta
estava presente e o processo morria por falta de dependência. Agora:

1. checa as dependências de import antes de tentar (fail-fast, sem espera de 45 s);
2. grava a saída real em ``~/PesquisAI/logs/voice-server.log``;
3. detecta morte prematura do processo e devolve o código/trecho do log;
4. expõe ``last_error()`` para o gateway devolver uma mensagem acionável.
"""
from __future__ import annotations

import importlib.util
import os
import socket
import subprocess
import sys
import time
import logging
from pathlib import Path

logger = logging.getLogger("ufvai.voice")

VOICE_PORT = 8010
_LOCK = __import__("threading").Lock()
_STARTED = False
_PROC: subprocess.Popen | None = None
_LAST_ERROR = ""

# Importado no topo de voice/server.py, engine.py e live.py — sem eles o
# servidor morre antes de abrir a porta 8010.
REQUIRED_MODULES = (
    ("fastapi", "python3-fastapi"),
    ("uvicorn", "python3-uvicorn"),
    ("torch", "pip install torch"),
    ("numpy", "python3-numpy"),
    ("soundfile", "python3-soundfile"),
    ("google.genai", "pip install google-genai"),
)


def _port_open(port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _logs_dir() -> Path:
    """Pasta de logs do modo offline (.deb), criada se necessário."""
    raw = os.environ.get("UFVAI_LOG_DIR", "").strip()
    path = Path(raw) if raw else Path.home() / "PesquisAI" / "logs"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return path


def log_path() -> Path:
    """Arquivo com a saída real do servidor de voz."""
    return _logs_dir() / "voice-server.log"


def last_error() -> str:
    """Última causa conhecida de falha (vazia quando está tudo bem)."""
    return _LAST_ERROR


def _set_error(message: str) -> None:
    global _LAST_ERROR
    _LAST_ERROR = message.strip()
    logger.warning("Voz: %s", _LAST_ERROR)


def _tail_log(path: Path, lines: int = 12) -> str:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(content[-lines:]).strip()


def missing_dependencies() -> list[tuple[str, str]]:
    """Dependências de import faltantes: [(módulo, dica de instalação), ...]."""
    missing: list[tuple[str, str]] = []
    for module, hint in REQUIRED_MODULES:
        try:
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ModuleNotFoundError, ValueError):
            found = False
        if not found:
            missing.append((module, hint))
    return missing


def _find_voice_dir() -> Path | None:
    """Localiza a pasta `voice/` no projeto (Drive ou offline)."""
    here = Path(__file__).resolve().parent.parent  # raiz do projeto pesquisai
    candidates = [
        here / "voice",
        Path("/content/drive/My Drive/PesquisAI/voice"),
        Path("/content/drive/My Drive/PesquisAI/agentes/lfm3-voz"),
        Path.home() / "PesquisAI" / "voice",
    ]
    for c in candidates:
        if (c / "server.py").is_file():
            return c
    return None


def ensure_server(wait_seconds: float = 45.0) -> bool:
    """Garante que o servidor de voz está no ar. True se online."""
    global _STARTED, _PROC, _LAST_ERROR
    if _port_open(VOICE_PORT):
        _LAST_ERROR = ""
        return True
    with _LOCK:
        if _port_open(VOICE_PORT):
            _LAST_ERROR = ""
            return True
        _LAST_ERROR = ""
        voice_dir = _find_voice_dir()
        if not voice_dir:
            _set_error(
                "Pasta voice/ não encontrada (procurada em /opt/pesquisai/voice, "
                "no Drive e em ~/PesquisAI/voice)."
            )
            return False

        missing = missing_dependencies()
        if missing:
            itens = ", ".join(f"{mod} ({hint})" for mod, hint in missing)
            _set_error(
                "Dependências de voz ausentes: "
                + itens
                + f". Instale com: python3 -m pip install -r {voice_dir / 'requirements.txt'}"
            )
            return False

        # Não sobe o modelo na memória: o download é sob demanda (usuário escolhe).
        env = dict(os.environ)
        env["UFVAI_VOZ_PRELOAD"] = "0"
        # v0.7.12-fix: o servidor de voz deve usar o MESMO cofre cifrado do
        # app principal (Conectar provedor de IA), inclusive no fallback
        # offline. _keys_backup_dir() já resolve o caminho correto da sessão.
        try:
            from .launch_app import _keys_backup_dir

            env["PESQUISAI_BACKUP_DIR"] = _keys_backup_dir()
        except Exception:
            pass
        env["PYTHONPATH"] = str(voice_dir) + os.pathsep + env.get("PYTHONPATH", "")

        log_file = log_path()
        try:
            handle = log_file.open("a", encoding="utf-8")
            handle.write(
                f"\n=== voz: tentativa de startup em {time.strftime('%Y-%m-%d %H:%M:%S')} "
                f"({voice_dir}) ===\n"
            )
            handle.flush()
        except OSError:
            handle = subprocess.DEVNULL

        try:
            _PROC = subprocess.Popen(
                [sys.executable, "server.py"],
                cwd=str(voice_dir),
                env=env,
                stdout=handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
            )
            _STARTED = True
            logger.info("Servidor de voz iniciado automaticamente de %s", voice_dir)
        except Exception as exc:  # noqa: BLE001
            _set_error(f"Falha ao iniciar o processo de voz: {exc}")
            return False

    # Aguarda o servidor subir (não carrega modelo, só sobe o FastAPI).
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if _port_open(VOICE_PORT):
            _LAST_ERROR = ""
            return True
        if _PROC is not None and _PROC.poll() is not None:
            detail = _tail_log(log_file)
            _set_error(
                f"O servidor de voz encerrou com código {_PROC.returncode}."
                + (f" Trecho do log ({log_file}):\n{detail}" if detail else "")
            )
            return False
        time.sleep(0.5)

    detail = _tail_log(log_file)
    _set_error(
        f"O servidor de voz não respondeu na porta {VOICE_PORT} em "
        f"{int(wait_seconds)}s."
        + (f" Trecho do log ({log_file}):\n{detail}" if detail else "")
    )
    return False
