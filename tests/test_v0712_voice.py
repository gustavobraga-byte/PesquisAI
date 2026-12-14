"""Testes offline da v0.7.12 — voz ao vivo, download e proxy /voz.

Não exigem GPU, chave de API nem rede: verificam contratos de código.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_versao_atual():
    import sys

    sys.path.insert(0, str(ROOT))
    from pesquisai import __version__ as v

    assert v.__version__ == "0.7.13"
    assert "voice_live" in v.__components__
    assert "voice_download_progress" in v.__components__
    assert "voice_anti_echo" in v.__components__
    assert "voice_motor_monitor" in v.__components__
    assert "voice_enqueue_confirm" in v.__components__
    assert "drive_primary" in v.__components__
    assert any("/voz/api/chat" in e for e in v.__api_endpoints__)


def test_voice_presente_no_repositorio():
    for rel in (
        "voice/server.py",
        "voice/live.py",
        "voice/engine.py",
        "voice/bridge.py",
        "voice/static/local.html",
        "voice/static/live.html",
        "voice/adapter/adapter_config.json",
        "pesquisai/voice_autostart.py",
    ):
        assert (ROOT / rel).is_file(), rel


def test_download_usa_cli_hf_moderna():
    src = (ROOT / "voice/server.py").read_text(encoding="utf-8")
    assert "def _hf_download_cmd" in src
    assert '"hf", "huggingface-cli"' in src
    assert 'python3", "-m", "huggingface_hub' not in src
    assert "proc.returncode" in src
    assert "try_to_load_from_cache" in src


def test_barra_de_progresso_na_ui():
    # v0.7.13 (sem bump): a barra de progresso do download do modelo local
    # migrou de local.html para o painel do modelo local em live.html (a
    # MESMA página do Gemini Live); /local virou redirect legado.
    html = (ROOT / "voice/static/live.html").read_text(encoding="utf-8")
    assert "localModelBar" in html
    assert "Tentar novamente" in html
    assert "checkLocalModel" in html
    assert "1200" in html
    assert "/api/local/status" in html
    legado = (ROOT / "voice/static/local.html").read_text(encoding="utf-8")
    assert "/live?engine=lfm3" in legado


def test_proxy_voz_post_sem_dupla_leitura():
    src = (ROOT / "pesquisai/webui_server.py").read_text(encoding="utf-8")
    assert "def _voice_ws_tunnel" in src
    assert "def _voice_proxy" in src
    # o despacho /voz deve vir ANTES da leitura do corpo
    import re

    m = re.search(r'if path\.startswith\("/voz"\):.*?self\._voice_proxy\(path, "POST"\)',
                  src, re.S)
    assert m, "despacho /voz não encontrado"
    read_at = src.index("body = self._read_body()", m.end())
    assert m.start() < read_at


def test_deb_inclui_voice():
    src = (ROOT / "build-deb.sh").read_text(encoding="utf-8")
    assert "pesquisai voice agents i18n" in src


def test_autostart_falha_rapido_com_erro_acionavel(tmp_path, monkeypatch):
    """v0.7.12-fix: falta de dependência não gera espera de 45 s nem erro cego."""
    import sys
    import time

    sys.path.insert(0, str(ROOT))
    from pesquisai import voice_autostart as va

    monkeypatch.setattr(va, "_port_open", lambda *a, **k: False)
    monkeypatch.setattr(va, "missing_dependencies", lambda: [("torch", "pip install torch")])
    monkeypatch.setenv("UFVAI_LOG_DIR", str(tmp_path))

    t0 = time.monotonic()
    assert va.ensure_server(wait_seconds=60) is False
    assert time.monotonic() - t0 < 2
    msg = va.last_error()
    assert "torch" in msg and "requirements.txt" in msg
    assert va.log_path().name == "voice-server.log"


def test_proxy_voz_devolve_detalhe_do_erro():
    src = (ROOT / "pesquisai/webui_server.py").read_text(encoding="utf-8")
    assert "voice_autostart.last_error()" in src
    assert '"log": str(voice_autostart.log_path())' in src


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
