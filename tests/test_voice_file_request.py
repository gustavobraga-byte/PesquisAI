"""Contratos do painel de arquivo/texto na conversa ao vivo.

O painel só pode ser ativado por uma solicitação explícita do bot
(tool ``solicitar_arquivo`` → evento ``request_file``).
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_ferramenta_declarada_e_registrada():
    src = (ROOT / "voice/live.py").read_text(encoding="utf-8")
    assert "SOLICITAR_ARQUIVO_TOOL = {" in src
    assert '"name": "solicitar_arquivo"' in src
    # Registrada entre as function_declarations da sessão Gemini Live.
    bloco = re.search(r"function_declarations=\[(.*?)\]", src, re.S).group(1)
    assert "SOLICITAR_ARQUIVO_TOOL" in bloco


def test_instrucao_vincula_painel_a_pedido_do_bot():
    src = (ROOT / "voice/live.py").read_text(encoding="utf-8")
    assert "10b." in src and "solicitar_arquivo" in src
    assert "NÃO chame essa ferramenta a menos que" in src
    assert "NUNCA invente o conteúdo de um arquivo" in src


def test_backend_abre_painel_e_recebe_anexo():
    src = (ROOT / "voice/live.py").read_text(encoding="utf-8")
    assert '"type": "request_file"' in src
    assert 'kind in ("attachment", "file")' in src
    assert "send_client_content" in src
    assert "attachment_received" in src
    assert "self.awaiting_attachment = True" in src
    assert "self.awaiting_attachment = False" in src


def test_extracao_sem_fabricacao():
    import sys

    sys.path.insert(0, str(ROOT / "voice"))
    from live import extract_attachment_text

    assert extract_attachment_text("dados.csv", "a,b\n1,2\n".encode()) == "a,b\n1,2\n"
    fallback = extract_attachment_text("misterio.bin", b"\x00\x01\x02")
    assert "Não foi possível extrair" in fallback
    assert "misterio.bin" in fallback


def test_anexo_vai_junto_com_comando_enviado_ao_ufvai():
    import sys
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    sys.path.insert(0, str(ROOT / "voice"))
    from live import LiveSession

    class FakeWS:
        def __init__(self):
            self.sent = []

        async def send_text(self, s):
            import json

            self.sent.append(json.loads(s))

        async def close(self):
            pass

    session = LiveSession(FakeWS(), api_key="fake")
    session.attachments.append({
        "filename": "dados.csv", "mime": "text/csv",
        "text": "a,b\n1,2\n", "truncated": False,
    })
    final = session._command_with_attachments("Analise os dados.")
    assert "Analise os dados." in final
    assert "dados.csv" in final and "a,b\n1,2" in final
    assert "=== ANEXO 1 — MATERIAL FORNECIDO PELO USUÁRIO ===" in final
    # Chamada duas vezes não duplica o anexo.
    assert session._command_with_attachments(final) == final

    # apresentar_comando mostra o conteúdo já anexado no cartão.
    session.cmd_presented = True
    session.user_approved = True
    enviados_ao_motor = []

    def fake_dispatch(texto, *a, **k):
        enviados_ao_motor.append(texto)
        return {"ok": True, "sid": "ses_teste", "msg_id": "msg_1"}

    session.bridge.dispatch = fake_dispatch
    session.bridge.ensure_session = lambda *a, **k: "ses_teste"
    session.bridge.wait_result = lambda *a, **k: ""
    session.bridge.andamento = lambda *a, **k: {"ok": True, "resumo": ""}

    async def rodar():
        fc = SimpleNamespace(
            name="apresentar_comando", id="1", args={"comando": "Analise os dados."}
        )
        await session._handle_tool_call(AsyncMock(), SimpleNamespace(function_calls=[fc]))
        shown = [m for m in session.ws.sent if m["type"] == "show_command"][-1]
        assert "dados.csv" in shown["command"] and "a,b\n1,2" in shown["command"]
        # executar_comando: o que vai para a área de transferência e para o
        # motor UFVAI contém o anexo.
        session.ws.sent.clear()
        fc2 = SimpleNamespace(name="executar_comando", id="2", args={
            "comando": "Analise os dados.",
            "modelo": {"id": "m", "providerID": "p"},
        })
        await session._handle_tool_call(AsyncMock(), SimpleNamespace(function_calls=[fc2]))
        copied = [m for m in session.ws.sent if m["type"] == "execute_command"][-1]
        assert "dados.csv" in copied["command"] and "a,b\n1,2" in copied["command"]
        assert len(enviados_ao_motor) == 1
        assert "dados.csv" in enviados_ao_motor[0] and "a,b\n1,2" in enviados_ao_motor[0]
        # Encerra as tarefas de acompanhamento criadas em segundo plano.
        for tarefa in (session._monitor_task, session._result_task):
            if tarefa:
                tarefa.cancel()
        await asyncio.sleep(0)

    import asyncio

    asyncio.run(rodar())


def test_ui_so_mostra_painel_apos_request_file():
    html = (ROOT / "voice/static/live.html").read_text(encoding="utf-8")
    assert "id=\"fileCard\"" in html
    assert "#fileCard { display:none;" in html
    assert "Subir arquivo" in html and "Colar texto" in html
    assert "if(!fileRequested||!connected)return;" in html
    # Única abertura do painel: dentro do branch request_file.
    branch = re.search(
        r"else if\(m\.type==='request_file'\)\{(.*?)\n    \}", html, re.S
    ).group(1)
    assert "fileRequested=true" in branch
    assert "fileCard').style.display='block'" in branch
    assert html.count("fileCard').style.display='block'") == 1


def test_agente_documenta_recurso():
    for rel in ("agents/UFVAI.md", "agents/AGENTS.pt.md"):
        doc = (ROOT / rel).read_text(encoding="utf-8")
        assert "solicitar_arquivo" in doc
        assert "Subir arquivo" in doc and "Colar texto" in doc
        assert "MATERIAL FORNECIDO PELO USUÁRIO" in doc


if __name__ == "__main__":
    raise SystemExit(__import__("pytest").main([__file__]))
