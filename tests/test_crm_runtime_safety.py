from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import Settings
from scripts.container_runtime import build_runtime_environment


def test_background_jobs_setting_can_disable_all_workers():
    assert Settings(background_jobs_enabled=False).background_jobs_enabled is False


def test_container_safety_setting_has_priority_over_old_private_configuration():
    environment = build_runtime_environment(
        {'BACKGROUND_JOBS_ENABLED': 'false'},
        database_url='postgresql+psycopg://synthetic:synthetic@127.0.0.1:5433/propostas_db',
        auth_secret='synthetic-secret-long-enough-for-tests-only',
        runtime_json='{"EMAIL_SYNC_ENABLED":true}',
        base_config='BACKGROUND_JOBS_ENABLED=true',
    )
    assert environment['BACKGROUND_JOBS_ENABLED'] == 'false'


def test_startup_with_jobs_disabled_does_not_sync_mail_or_archive_finances(monkeypatch):
    from app import main

    calls = []

    async def fake_finance():
        calls.append('finance')

    async def fake_email(*_args):
        calls.append('email')

    monkeypatch.setattr(main, 'settings', main.settings.model_copy(update={
        'background_jobs_enabled': False, 'email_sync_enabled': True, 'auth_enabled': False,
    }))
    monkeypatch.setattr(main, 'finance_archive_loop', fake_finance)
    monkeypatch.setattr(main, 'email_sync_loop', fake_email)
    with TestClient(main.app) as client:
        assert client.get('/healthz').status_code == 200
        assert calls == []
