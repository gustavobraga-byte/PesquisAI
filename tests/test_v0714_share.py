"""Testes do compartilhamento via Google Drive e do recebimento (v0.7.13).

Tudo em diretórios temporários: nenhum arquivo real do Drive é tocado, não
há rede e nenhuma credencial é usada. O serviço do Drive é substituído por
um duplo nas chamadas `drive_share`/`drive_account` quando necessário.
"""

from __future__ import annotations

import hashlib
import json
import zipfile

import pytest

from pesquisai import share


@pytest.fixture()
def root(tmp_path, monkeypatch):
    base = tmp_path / "PesquisAI"
    (base / "outputs-x" / "sub").mkdir(parents=True)
    (base / "outputs-x" / "a.md").write_text("# Relatório X\nconteúdo\n", encoding="utf-8")
    (base / "outputs-x" / "sub" / "b.txt").write_text("tabela\n", encoding="utf-8")
    (base / "outputs-x" / "keys_store.json").write_text("{\"k\": 1}", encoding="utf-8")
    (base / "vault" / "research").mkdir(parents=True)
    (base / "vault" / "research" / "x.md").write_text(
        "---\ncreated_by: pesquisai\ntype: research\n---\n\n# Nota X\n\nprévia importante\n",
        encoding="utf-8",
    )
    (base / "vault" / ".obsidian").mkdir(parents=True)
    (base / "vault" / ".obsidian" / "app.json").write_text("{}", encoding="utf-8")
    (base / "config").mkdir(parents=True)
    (base / "config" / "prefs.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(share, "root_dir", lambda: str(base))
    return base


def test_catalogo_lista_outputs_e_memorias_sem_vazar(root):
    outputs = share.list_outputs()
    paths = [row["path"] for row in outputs]
    assert "outputs-x/a.md" in paths
    assert "outputs-x/sub/b.txt" in paths
    assert not any("keys_store" in p for p in paths)

    memories = share.list_memories()
    by_path = {row["path"]: row for row in memories}
    assert "vault/research/x.md" in by_path
    assert by_path["vault/research/x.md"]["title"] == "Nota X"
    assert "prévia importante" in by_path["vault/research/x.md"]["preview"]
    assert not any(".obsidian" in p for p in by_path)


def test_create_package_monta_manifesto_e_zip(root):
    created = share.create_package(
        outputs=["outputs-x/a.md", "outputs-x/sub"],
        memories=["vault/research/x.md"],
        note="para você",
    )
    base = root / created["path"]
    manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format"] == share.FORMAT
    assert manifest["note"] == "para você"
    assert (base / "outputs" / "outputs-x" / "a.md").is_file()
    assert (base / "outputs" / "outputs-x" / "sub" / "b.txt").is_file()
    assert (base / "memoria" / "research" / "x.md").is_file()
    assert (base / "pacote.zip").is_file()
    assert (base / "LEIA-ME.txt").is_file()

    entry = manifest["items"]["outputs"][0]
    data = (base / entry["path"]).read_bytes()
    assert hashlib.sha256(data).hexdigest() == entry["sha256"]
    assert not any("keys_store" in item["path"] for item in manifest["items"]["outputs"])


def test_create_package_recusa_travessia_e_fora_de_outputs(root):
    with pytest.raises(share.ShareError):
        share.create_package(outputs=["outputs-x/../../config/prefs.json"])
    with pytest.raises(share.ShareError):
        share.create_package(outputs=["config/prefs.json"])
    with pytest.raises(share.ShareError):
        share.create_package(memories=["vault/.obsidian/app.json"])
    with pytest.raises(share.ShareError):
        share.create_package(outputs=["outputs-x/a.md", "vault/research/x.md"])
    with pytest.raises(share.ShareError):
        share.create_package()  # nada selecionado


def test_create_package_recusa_arquivo_com_padrao_de_segredo(root):
    (root / "outputs-x" / "segredo.txt").write_text(
        "AIza" + "A" * 35, encoding="utf-8"
    )
    with pytest.raises(share.ShareError, match="Google"):
        share.create_package(outputs=["outputs-x/segredo.txt"])


def test_conversa_vira_markdown_com_ferramentas(root, monkeypatch):
    from pesquisai import webapi

    monkeypatch.setattr(webapi, "session", lambda sid: {"title": "Minha sessão"})
    monkeypatch.setattr(webapi, "messages", lambda sid, limit=500: [
        {"role": "user", "text": "pergunta", "created": 1700000000000},
        {"role": "assistant", "agent": "UFVAI", "text": "resposta",
         "reasoning": "pensei", "created": 1700000001000,
         "model": {"providerID": "opencode", "id": "big-pickle"},
         "tools": [{"name": "bash", "status": "completed",
                    "input": {"command": "ls"}, "output": "ok"}]},
    ])
    created = share.create_package(sid="ses_1", conversation=True)
    text = (root / created["path"] / "conversa" / "conversa.md").read_text(encoding="utf-8")
    assert "Minha sessão" in text
    assert "pergunta" in text and "resposta" in text
    assert "pensei" in text
    assert "bash" in text and "big-pickle" in text


def test_import_roundtrip_sem_sobrescrever(root, tmp_path, monkeypatch):
    created = share.create_package(
        outputs=["outputs-x/a.md"], memories=["vault/research/x.md"], note="oi",
    )
    zip_path = root / created["zip"]

    destiny = tmp_path / "PesquisAI-destino"
    (destiny / "vault" / "inbox").mkdir(parents=True)
    monkeypatch.setattr(share, "root_dir", lambda: str(destiny))

    result = share.import_package(str(zip_path), {"kind": "upload", "name": "pacote.zip"})
    assert result["ok"] is True
    assert result["imported"]["outputs"]
    assert result["imported"]["memories"]
    memoria = destiny / result["imported"]["memories"][0]
    text = memoria.read_text(encoding="utf-8")
    assert "created_by: pesquisai" in text
    assert "status: review" in text
    assert result["imported"]["memories"][0].startswith("vault/inbox/recebido-")

    # segunda importação do mesmo pacote: nunca sobrescreve
    first_content = memoria.read_text(encoding="utf-8")
    again = share.import_package(str(zip_path), {"kind": "upload"})
    assert again["imported"]["memories"][0] != result["imported"]["memories"][0]
    assert memoria.read_text(encoding="utf-8") == first_content


def test_import_recusa_zip_adulterado(root, tmp_path, monkeypatch):
    created = share.create_package(outputs=["outputs-x/a.md"])
    tampered = tmp_path / "adulterado.zip"
    with zipfile.ZipFile(root / created["zip"]) as zin, \
            zipfile.ZipFile(tampered, "w") as zout:
        for name in zin.namelist():
            data = zin.read(name)
            if name.endswith("a.md"):
                data = "conteúdo trocado".encode("utf-8")
            zout.writestr(name, data)
    destiny = tmp_path / "destino"
    destiny.mkdir()
    monkeypatch.setattr(share, "root_dir", lambda: str(destiny))
    with pytest.raises(share.ShareError, match="manifesto"):
        share.import_package(str(tampered))


def test_parse_drive_id():
    assert share.parse_drive_id(
        "https://drive.google.com/file/d/1AbCdefGHIJklmnopQRSTuvwxyz0123456/view?usp=sharing"
    ) == "1AbCdefGHIJklmnopQRSTuvwxyz0123456"
    assert share.parse_drive_id("1AbCdefGHIJklmnopQRSTuvwxyz0123456") == "1AbCdefGHIJklmnopQRSTuvwxyz0123456"
    with pytest.raises(share.ShareError):
        share.parse_drive_id("https://exemplo.com/abc")
    with pytest.raises(share.ShareError):
        share.parse_drive_id("")


def test_api_create_exige_escolha_de_visibilidade(root, monkeypatch):
    with pytest.raises(share.ShareError, match="como compartilhar"):
        share.api_create({"outputs": ["outputs-x/a.md"]})
    with pytest.raises(share.ShareError, match="e-mail"):
        share.api_create({
            "outputs": ["outputs-x/a.md"], "visibility": "email", "emails": [],
        })
    with pytest.raises(share.ShareError, match="inválido"):
        share.api_create({
            "outputs": ["outputs-x/a.md"], "visibility": "email",
            "emails": ["nao-e-email"],
        })
    with pytest.raises(share.ShareError, match="público"):
        share.api_create({
            "outputs": ["outputs-x/a.md"], "visibility": "anyone",
            "confirmPublic": False,
        })


def test_api_create_link_publico_e_por_email(root, monkeypatch, scoped_session):
    def fake_share(rel, visibility, emails=None):
        return {
            "ok": True, "folderId": "F1",
            "folderUrl": "https://drive.google.com/drive/folders/F1",
            "zipId": "Z1", "zipUrl": "https://drive.google.com/file/d/Z1/view",
            "applied": [visibility],
        }

    monkeypatch.setattr(share, "drive_share", fake_share)
    monkeypatch.setattr(share, "drive_account", lambda: "")

    anyone = share.api_create({
        "sid": scoped_session,
        "outputs": ["outputs-x/a.md"], "visibility": "anyone", "confirmPublic": True,
    })
    assert anyone["share"]["visibility"] == "anyone"
    assert anyone["share"]["zipUrl"].endswith("/view")
    side = json.loads(
        (root / anyone["package"]["path"] / "compartilhamento.json").read_text(encoding="utf-8")
    )
    assert side["visibility"] == "anyone"

    by_email = share.api_create({
        "sid": scoped_session,
        "outputs": ["outputs-x/a.md"], "visibility": "email",
        "emails": ["destinatario@ufv.br"],
    })
    assert by_email["share"]["emails"] == ["destinatario@ufv.br"]

    listing = share.api_list()
    assert len(listing["packages"]) == 2
    assert {row["visibility"] for row in listing["packages"]} == {"anyone", "email"}


def test_rotas_existem_nos_dois_servidores():
    from pathlib import Path

    repo = Path(__file__).resolve().parent.parent
    for name in ("pesquisai/webui_server.py", "gateway_webui_server.py"):
        src = (repo / name).read_text(encoding="utf-8")
        assert 'resource == "share"' in src, name
        assert 'sub == "catalog"' in src, name
        assert 'sub == "receive"' in src, name
        assert 'sub == "revoke"' in src, name


def _rows_scoped():
    return [
        {"role": "user", "text": "gere o relatório em outputs-x/a.md", "created": 1_700_000_000_000},
        {"role": "assistant", "text": "feito", "created": 1_700_000_100_000,
         "tools": [{"name": "write", "status": "completed",
                    "input": {"filePath": "outputs-x/sub/b.txt"}, "output": "ok"}]},
    ]


@pytest.fixture()
def scoped_session(monkeypatch):
    """Sessão falsa cujo escopo é o de ``_rows_scoped`` (sem motor real)."""
    from pesquisai import webapi

    monkeypatch.setattr(webapi, "session", lambda sid: {"title": "T"} if sid else {})
    monkeypatch.setattr(webapi, "messages", lambda sid, limit=2000: _rows_scoped())
    return "ses_escopo"


def test_escopo_da_conversa_marca_mencionados_escritos_e_pasta(root):
    (root / "outputs-x" / "c.txt").write_text("extra\n", encoding="utf-8")
    (root / "outputs-y").mkdir(parents=True)
    (root / "outputs-y" / "d.txt").write_text("longe\n", encoding="utf-8")
    (root / "vault" / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "vault" / "sessions" / "2026-12-13-x.md").write_text(
        "---\nsession_id: ses_escopo\n---\n\nlog\n", encoding="utf-8",
    )
    outputs = share.list_outputs()
    memories = share.list_memories()
    found = share.conversation_scope("ses_escopo", _rows_scoped(), outputs, memories)
    scoped = set(found["scopedOutputs"])
    assert "outputs-x/a.md" in scoped        # citado no texto
    assert "outputs-x/sub/b.txt" in scoped   # escrito por ferramenta
    assert "outputs-x/c.txt" not in scoped   # mesma pasta, SEM sinal: fora (14/12)
    assert "outputs-y/d.txt" not in scoped   # pasta alheia, sem sinal
    assert "vault/sessions/2026-12-13-x.md" in set(found["scopedMemories"])
    assert found["scope"]["folder"] == ""   # sem "pasta da conversa" (14/12)
    assert found["scope"]["start"] == 1_700_000_000_000


def test_api_catalog_traz_o_escopo_da_sessao(root, monkeypatch):
    from pesquisai import webapi

    (root / "vault" / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "vault" / "sessions" / "s.md").write_text(
        "---\nsession_id: ses_escopo\n---\n\nlog\n", encoding="utf-8",
    )
    monkeypatch.setattr(webapi, "session", lambda sid: {"title": "T"})
    monkeypatch.setattr(webapi, "messages", lambda sid, limit=500: _rows_scoped())
    cat = share.api_catalog("ses_escopo")
    assert cat["conversation"]["available"] is True
    assert "outputs-x/a.md" in cat["scopedOutputs"]
    assert "vault/sessions/s.md" in cat["scopedMemories"]
    assert cat["scope"]["folder"] == ""


def test_leia_me_regenerado_traz_o_link_real(root, monkeypatch, scoped_session):
    marker = {"zipUrl": "https://drive.google.com/file/d/ZREAL/view",
              "folderUrl": "https://drive.google.com/drive/folders/FREAL"}

    def fake_share(rel, visibility, emails=None):
        return {"ok": True, "folderId": "FREAL",
                "folderUrl": marker["folderUrl"], "zipId": "ZREAL",
                "zipUrl": marker["zipUrl"], "applied": [visibility]}

    monkeypatch.setattr(share, "drive_share", fake_share)
    monkeypatch.setattr(share, "drive_account", lambda: "")
    out = share.api_create({
        "sid": scoped_session,
        "outputs": ["outputs-x/a.md"], "visibility": "anyone", "confirmPublic": True,
        "note": "leia com atenção",
    })
    assert marker["zipUrl"] in out["message"]
    assert "Cole o link do arquivo pacote.zip:" in out["message"]
    assert "leia com atenção" in out["message"]
    assert marker["zipUrl"] in out["readme"]
    zip_path = root / out["package"]["path"] / "pacote.zip"
    with zipfile.ZipFile(zip_path) as zf:
        inside = zf.read("LEIA-ME.txt").decode("utf-8")
    assert marker["zipUrl"] in inside


def test_pacotes_ficam_dentro_de_backups_e_legado_continua_visivel(root, monkeypatch):
    """14/12: compartilhamentos/ e recebidos/ dentro de backups/ (pedido do
    autor); pacote antigo na raiz continua listável e revogável."""
    monkeypatch.setattr(share, "drive_share", lambda rel, v, e=None: {
        "ok": True, "folderId": "F", "folderUrl": "https://drive.google.com/drive/folders/F",
        "zipId": "Z", "zipUrl": "https://drive.google.com/file/d/Z/view", "applied": [v],
    })
    monkeypatch.setattr(share, "drive_account", lambda: "")
    monkeypatch.setattr(share, "drive_revoke", lambda rel: 2)

    created = share.create_package(outputs=["outputs-x/a.md"])
    assert created["path"].startswith("backups/compartilhamentos/")
    assert (root / created["path"] / "manifest.json").is_file()
    assert not (root / "compartilhamentos").exists()

    # pacote legado na raiz: continua na lista e pode ser revogado
    legacy = root / "compartilhamentos" / "legado-1"
    legacy.mkdir(parents=True)
    (legacy / "manifest.json").write_text(
        json.dumps({"format": share.FORMAT, "created": "2026-12-13T00:00:00Z",
                    "slug": "legado-1", "items": {"conversation": None,
                    "outputs": [], "memories": []}}),
        encoding="utf-8",
    )
    listed = {row["path"] for row in share.api_list()["packages"]}
    assert created["path"] in listed
    assert "compartilhamentos/legado-1" in listed

    revoked = share.api_revoke({"path": "compartilhamentos/legado-1"})
    assert revoked["revoked"] == 2
    revoked_new = share.api_revoke({"path": created["path"]})
    assert revoked_new["revoked"] == 2
    with pytest.raises(share.ShareError):
        share.api_revoke({"path": "outputs-x/a.md"})

    # recebimento também cai dentro de backups/
    result = share.import_package(str(root / created["path"] / "pacote.zip"))
    assert result["imported"]["outputs"][0].startswith("backups/recebidos/")


# ── trava de escopo (14/12): só o que ESTA conversa gerou ──────────────────


def _row(tool_name, tool_input, when_ms):
    return {"role": "assistant", "text": "", "created": when_ms,
            "tools": [{"name": tool_name, "status": "completed",
                       "input": tool_input, "output": "ok"}]}


def test_escopo_pega_arquivo_criado_por_comando(root):
    """Outputs nascem por script nesta instalação: `cp`/heredoc contam, `ls` não."""
    import time as _time

    now_ms = int(_time.time() * 1000)
    (root / "outputs-x" / "sub" / "novo.txt").write_text("novo\n", encoding="utf-8")
    rows = [
        _row("shell", {"command": "cp outputs-x/a.md outputs-x/sub/novo.txt"}, now_ms),
        _row("shell", {"command": "ls -la outputs-x"}, now_ms),
        _row("shell", {"command": "find outputs-y -type f > /tmp/lista.txt"}, now_ms),
    ]
    found = share.conversation_scope("ses_shell", rows)
    scoped = set(found["scopedOutputs"])
    assert "outputs-x/sub/novo.txt" in scoped      # `cp` (comando que escreve)
    assert "outputs-x/a.md" in scoped              # origem do `cp`
    assert "outputs-y/d.txt" not in scoped         # só listado (`find`), sem escrita


def test_escopo_ignora_arquivo_antigo_citado_em_comando(root):
    """Comando que escreve não arrasta arquivo de outra sessão: o `mtime` decide."""
    import os as _os
    import time as _time

    old = root / "outputs-x" / "velho.txt"
    old.write_text("antes\n", encoding="utf-8")
    _os.utime(old, (1_600_000_000, 1_600_000_000))
    rows = [_row("shell", {"command": "cp outputs-x/velho.txt /tmp/copia.txt"},
                 int(_time.time() * 1000))]
    found = share.conversation_scope("ses_novo", rows)
    assert "outputs-x/velho.txt" not in set(found["scopedOutputs"])


def test_escopo_inclui_nota_de_pesquisa_do_projeto(root):
    """Pesquisa/MOC do projeto entram; diário e inbox não (pedido do autor)."""
    (root / "vault" / "research" / "proj.md").write_text(
        "---\ntype: research\n---\n\n# Projeto\n\nevidence_refs: outputs-x\n",
        encoding="utf-8",
    )
    (root / "vault" / "daily").mkdir(parents=True, exist_ok=True)
    (root / "vault" / "daily" / "2026-12-14.md").write_text(
        "---\ntype: daily\n---\n\noutputs-x citado aqui\n", encoding="utf-8",
    )
    found = share.conversation_scope("ses_proj", _rows_scoped())
    memories = set(found["scopedMemories"])
    assert "vault/research/proj.md" in memories
    assert "vault/daily/2026-12-14.md" not in memories


def test_api_catalog_travado_so_devolve_o_escopo(root, monkeypatch):
    """Catálogo = escopo (nada de catálogo global atrás de "ver tudo")."""
    from pesquisai import webapi

    (root / "outputs-y").mkdir(parents=True)
    (root / "outputs-y" / "alheio.md").write_text("de outra sessão\n", encoding="utf-8")
    monkeypatch.setattr(webapi, "session", lambda sid: {"title": "T"})
    monkeypatch.setattr(webapi, "messages", lambda sid, limit=2000: _rows_scoped())
    cat = share.api_catalog("ses_escopo")
    assert cat["locked"] is True
    paths = [row["path"] for row in cat["outputs"]]
    assert paths == ["outputs-x/a.md", "outputs-x/sub/b.txt"]
    assert "outputs-y/alheio.md" not in paths
    assert all(row["path"].startswith("vault/") for row in cat["memories"])


def test_api_create_recusa_item_fora_do_escopo(root, monkeypatch, scoped_session):
    monkeypatch.setattr(share, "drive_share", lambda rel, v, e=None: {
        "ok": True, "folderId": "F", "folderUrl": "https://drive.google.com/drive/folders/F",
        "zipId": "Z", "zipUrl": "https://drive.google.com/file/d/Z/view", "applied": [v],
    })
    monkeypatch.setattr(share, "drive_account", lambda: "")
    (root / "outputs-y").mkdir(parents=True)
    (root / "outputs-y" / "alheio.md").write_text("de outra sessão\n", encoding="utf-8")

    # arquivo de outra conversa: recusado antes de montar a pasta
    with pytest.raises(share.ShareError, match="não foi gerado nesta conversa"):
        share.api_create({
            "sid": scoped_session, "outputs": ["outputs-y/alheio.md"],
            "visibility": "email", "emails": ["a@ufv.br"],
        })
    # pasta inteira: a expansão traria o arquivo alheio → recusada
    with pytest.raises(share.ShareError, match="não foi gerado nesta conversa"):
        share.api_create({
            "sid": scoped_session, "outputs": ["outputs-y"],
            "visibility": "email", "emails": ["a@ufv.br"],
        })
    # sem sessão não há como provar o escopo
    with pytest.raises(share.ShareError, match="sessão aberta"):
        share.api_create({
            "outputs": ["outputs-x/a.md"],
            "visibility": "email", "emails": ["a@ufv.br"],
        })
    # o que é da conversa continua passando
    ok = share.api_create({
        "sid": scoped_session, "outputs": ["outputs-x/a.md"],
        "visibility": "email", "emails": ["a@ufv.br"],
    })
    assert ok["ok"] is True
