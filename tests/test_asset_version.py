"""O "?v=" do CSS/JS muda quando o arquivo de estilo muda (sem reiniciar o painel)."""
import os
import time

from app.web import templating


def test_versao_muda_quando_o_css_muda(tmp_path, monkeypatch):
    (tmp_path / "css").mkdir()
    (tmp_path / "js").mkdir()
    css = tmp_path / "css" / "app.css"
    css.write_text("body{}")
    old = time.time() - 1000
    os.utime(css, (old, old))
    monkeypatch.setattr(templating, "_STATIC_DIR", tmp_path)
    antes = str(templating.templates.env.globals["asset_v"])
    css.write_text("body{color:red}")
    os.utime(css, (old + 500, old + 500))
    depois = str(templating.templates.env.globals["asset_v"])
    assert antes != depois
    assert depois == str(int(old + 500))
