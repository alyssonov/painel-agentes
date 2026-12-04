"""Cópia de segurança: diária no SQLite e situação mostrada em Contas conectadas."""

import os
import sqlite3
from datetime import datetime, timedelta

from app.core import backup


def _db(tmp_path):
    db_file = tmp_path / "painel.db"
    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE t (x INTEGER)")
    return f"sqlite:///{db_file}", db_file


def test_copia_diaria_uma_vez_por_dia_e_guarda_as_ultimas(tmp_path):
    url, db_file = _db(tmp_path)
    assert backup.backup_status(url).state == "sem_copia"
    first = backup.daily_backup(url)
    assert first is not None and first.exists() and first.name.endswith("-diaria.db")
    assert backup.daily_backup(url) is None  # a última tem menos de 24 h
    status = backup.backup_status(url)
    assert status.state == "em_dia" and status.copies == 1 and status.total_bytes > 0
    # Copia de novo depois de 24 h e não passa de KEEP cópias.
    folder = db_file.parent / "backups"
    for i in range(backup.KEEP + 2):
        old = folder / f"painel-2026010{i % 10}-0000{i:02d}-manual.db"
        old.write_bytes(b"x")
        os.utime(old, (0, 0))
    os.utime(first, (0, 0))
    assert backup.daily_backup(url) is not None
    assert len(list(folder.glob("painel-*.db"))) == backup.KEEP


def test_atrasada_e_falhou(tmp_path):
    url, _ = _db(tmp_path)
    copy = backup.daily_backup(url)
    later = datetime.now() + timedelta(days=2)
    assert backup.backup_status(url, now=later).state == "atrasada"
    (copy.parent / backup.FAIL_FILE).write_text("falhou", encoding="utf-8")
    assert backup.backup_status(url).state == "falhou"


def test_quadro_em_contas_conectadas(logged_client):
    html = logged_client.get("/integracoes").text
    assert "Cópia de segurança do banco" in html
