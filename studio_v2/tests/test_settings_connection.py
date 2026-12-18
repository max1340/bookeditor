import sys
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.server import routes, state


@pytest.fixture
def service(tmp_path):
    return state.StudioService(tmp_path / "settings.json", tmp_path / "library")


@pytest.mark.parametrize("lang, phrase", [("en", "Start it"), ("ru", "Запустите его")])
def test_draft_connection_failure_is_localized_and_read_only(service, lang, phrase):
    service.save_settings({"ui_lang": lang, "api_key": "mock-saved-key", "model": "saved-model"})
    url = "http://127.0.0.1:11434/v1"
    saved = service._store.load()
    connection = dict(service._connection_state)
    audit_settings = service._meta_ai_settings()
    assert audit_settings["model"] == "saved-model"

    refused = URLError(ConnectionRefusedError(10061, "Соединение отклонено"))
    with patch.object(state.aip, "fetch_provider_models", side_effect=refused) as fetch:
        result = service.test_connection(url, "", 5, "local", draft=True)

    fetch.assert_called_once_with("local", url, "", timeout=5)
    assert not result["ok"]
    assert phrase in result["message"]
    assert service._store.load() == saved
    assert service._connection_state == connection
    assert service._meta_ai_settings() == audit_settings


def test_draft_connection_success_keeps_discovered_models_out_of_saved_settings(service):
    url = "http://127.0.0.1:1234/v1"
    models = [{"id": "mock-model"}]
    with patch.object(state.aip, "fetch_provider_models", return_value=models) as fetch:
        result = routes._test_connection(service, {}, {
            "base_url": url, "api_key": "", "timeout": 5, "provider_id": "local", "draft": True,
        }, {})

    fetch.assert_called_once_with("local", url, "", timeout=5)
    assert result["ok"]
    assert result["models_meta"] == models
    assert result["selected_model"] == "mock-model"
    assert service._settings["base_url"] != url
    assert not service._settings["model"]
    assert service._meta_ai_settings() is None


def test_draft_does_not_borrow_a_saved_cloud_key(service):
    service.save_settings({"active_provider": "openrouter", "api_key": "mock-saved-key"})
    with patch.object(state.aip, "fetch_provider_models") as fetch:
        result = service.test_connection("", "", 5, "openrouter", draft=True)
    assert result["kind"] == "auth"
    fetch.assert_not_called()
