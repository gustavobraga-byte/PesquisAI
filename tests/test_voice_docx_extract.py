"""Contratos da extração de anexos da conversa ao vivo — formatos de pesquisa.

Rodar:
    PYTHONPATH=/tmp/pesquisai/voice python3 -m pytest -q -o addopts='' \
      "/content/drive/My Drive/PesquisAI/outputs-ufvai-voz-docx-leitura-2026-12-09/arquivos-alterados/tests/test_voice_docx_extract.py"
"""
from __future__ import annotations

import io
import os
import zipfile

import pytest

from live import extract_attachment_text, _decode_text, _extract_docx_stdlib

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
DRIVE = "/content/drive/My Drive/PesquisAI/"


def make_docx(xml: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", xml)
        zf.writestr("[Content_Types].xml", "<Types/>")
    return buf.getvalue()


# ---------------------------------------------------------------- docx
def test_docx_com_acentos_tabela_tab_e_quebra():
    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<w:document xmlns:w="{W}"><w:body>
<w:p><w:r><w:t>Primeiro parágrafo: São Paulo, MG.</w:t></w:r></w:p>
<w:p><w:r><w:t>Coluna A</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>Coluna B</w:t></w:r></w:p>
<w:tbl>
 <w:tr><w:tc><w:p><w:r><w:t>Cabeçalho 1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Cabeçalho 2</w:t></w:r></w:p></w:tc></w:tr>
 <w:tr><w:tc><w:p><w:r><w:t>Linha &amp; um</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>valor &lt;teste&gt;</w:t></w:r></w:p></w:tc></w:tr>
</w:tbl>
<w:p><w:r><w:t>Último</w:t></w:r><w:r><w:br/></w:r><w:r><w:t>linha</w:t></w:r></w:p>
</w:body></w:document>'''
    texto = extract_attachment_text("doc.docx", make_docx(xml))
    assert "Primeiro parágrafo: São Paulo, MG." in texto
    assert "Coluna A\tColuna B" in texto
    assert "Cabeçalho 1 | Cabeçalho 2" in texto
    assert "Linha & um | valor <teste>" in texto
    assert "Último\nlinha" in texto
    assert "Não foi possível extrair" not in texto


def test_docx_sem_python_docx_usa_fallback_stdlib(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "docx":
            raise ImportError("No module named 'docx'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    xml = f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:t>Conteúdo sem dependência</w:t></w:r></w:p></w:body></w:document>'
    texto = extract_attachment_text("sem_dep.docx", make_docx(xml))
    assert "Conteúdo sem dependência" in texto
    assert "Não foi possível extrair" not in texto


def test_helper_docx_preserva_ordem():
    xml = f'''<w:document xmlns:w="{W}"><w:body>
<w:p><w:r><w:t>antes</w:t></w:r></w:p>
<w:tbl><w:tr><w:tc><w:p><w:r><w:t>tabela</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
<w:p><w:r><w:t>depois</w:t></w:r></w:p></w:body></w:document>'''
    assert _extract_docx_stdlib(make_docx(xml)).splitlines() == [
        "antes", "tabela", "depois"
    ]


# ---------------------------------------------------------------- pdf
@pytest.mark.skipif(
    not os.path.exists(DRIVE + "SUMARIO_SES_1067.pdf"),
    reason="PDF de exemplo ausente no Drive",
)
def test_pdf_sem_nulos_e_com_texto():
    from pathlib import Path
    dados = Path(DRIVE + "SUMARIO_SES_1067.pdf").read_bytes()
    texto = extract_attachment_text("SUMARIO_SES_1067.pdf", dados)
    assert "Sumário da Sessão" in texto
    assert "\x00" not in texto
    assert len(texto) > 500


# ---------------------------------------------------------------- csv/txt
def test_csv_cp1252_preserva_acentos():
    dados = "nome;cidade\nJosé;Viçosa\nJoão;Belo Horizonte\n".encode("cp1252")
    texto = extract_attachment_text("dados.csv", dados)
    assert "José" in texto and "João" in texto and "Viçosa" in texto


def test_bom_utf8_removido():
    assert _decode_text(b"\xef\xbb\xbfcaf\xc3\xa9") == "café"


def test_texto_puro_nao_regrediu():
    assert extract_attachment_text("a.txt", "olá mundo".encode()) == "olá mundo"


# ---------------------------------------------------------------- planilhas
@pytest.mark.skipif(
    not os.path.exists(DRIVE + "Notas_ERU625_20261.xlsx"),
    reason="XLSX de exemplo ausente no Drive",
)
def test_xlsx_real():
    from pathlib import Path
    dados = Path(DRIVE + "Notas_ERU625_20261.xlsx").read_bytes()
    texto = extract_attachment_text("Notas_ERU625_20261.xlsx", dados)
    assert "# Planilha:" in texto
    assert "|" in texto
    assert len(texto) > 100


# ---------------------------------------------------------------- pptx/odf/epub/rtf
def test_pptx_sintetico():
    from pptx import Presentation

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[0])
    slide.shapes.title.text = "Título da pesquisa"
    slide.placeholders[1].text = "Resultados e métodos"
    buf = io.BytesIO()
    prs.save(buf)
    texto = extract_attachment_text("slides.pptx", buf.getvalue())
    assert "Título da pesquisa" in texto
    assert "Resultados e métodos" in texto


def test_odt_sintetico_sem_dependencia():
    xml = '''<?xml version="1.0"?>
<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"><office:body><office:text><text:h>Título ODT</text:h><text:p>Parágrafo com acentuação: São Paulo.</text:p></office:text></office:body></office:document-content>'''
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        zf.writestr("content.xml", xml)
    texto = extract_attachment_text("doc.odt", buf.getvalue())
    assert "Título ODT" in texto and "São Paulo" in texto


def test_epub_sintetico():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "OEBPS/cap1.xhtml",
            "<html><body><h1>Capítulo 1</h1><p>Texto do livro &amp; notas.</p></body></html>",
        )
    texto = extract_attachment_text("livro.epub", buf.getvalue())
    assert "Capítulo 1" in texto and "Texto do livro & notas." in texto


def test_rtf_sem_residuo_de_tabela_de_fontes():
    dados = rb"{\rtf1\ansi{\fonttbl{\f0 Arial;}}\f0\fs24 Ol\'e1 mundo, caf\'e9.}"
    assert extract_attachment_text("a.rtf", dados) == "Olá mundo, café."


# ---------------------------------------------------------------- imagem/OCR
@pytest.mark.skipif(
    not os.path.exists("/usr/bin/tesseract"), reason="tesseract ausente"
)
def test_png_com_ocr():
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (640, 120), "white")
    ImageDraw.Draw(img).text((10, 40), "RESEARCH", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    texto = extract_attachment_text("figura.png", buf.getvalue())
    assert "OCR" in texto and "RESEARCH" in texto


# ---------------------------------------------------------------- contrato geral
def test_binario_desconhecido_nao_inventa_conteudo():
    texto = extract_attachment_text("a.bin", b"\x00\x01\x02")
    assert "Não foi possível extrair" in texto
    assert "Peça ao usuário que cole o texto" in texto


def test_parametro_api_key_e_opcional():
    texto = extract_attachment_text("a.txt", "ok".encode(), api_key=None)
    assert texto == "ok"


# ------------------------------------------------ explorador de arquivos
@pytest.mark.skipif(
    not os.path.exists("/tmp/pesquisai/pesquisai/explorer.py"),
    reason="explorador do UFVAI ausente",
)
def test_reaproveita_leitor_do_explorador():
    from live import _explorer_office_text
    from pathlib import Path

    dados = Path(DRIVE + "Briefing_DER-UFV_MAD.docx").read_bytes()
    texto = _explorer_office_text(dados, ".docx")
    assert "BRIEFING INICIAL" in texto
    assert len(texto) > 1000


def test_explorador_e_usado_quando_extratores_primarios_falham(monkeypatch):
    import builtins
    import live
    from pathlib import Path

    dados = Path(DRIVE + "Briefing_DER-UFV_MAD.docx").read_bytes()
    monkeypatch.setattr(
        live, "_extract_docx_stdlib",
        lambda data: (_ for _ in ()).throw(RuntimeError("forçado")),
    )
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "docx":
            raise ImportError("forçado")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    texto = extract_attachment_text("briefing.docx", dados)
    assert "BRIEFING INICIAL" in texto
    assert "Não foi possível extrair" not in texto
