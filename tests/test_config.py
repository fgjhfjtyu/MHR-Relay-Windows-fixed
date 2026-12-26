import json

import pytest

from main import App, HTTP_PORT, SOCKS_PORT


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


def make_app(values):
    app = object.__new__(App)
    app.vars = {key: Value(value) for key, value in values.items()}
    return app


def test_config_splits_ids_on_spaces_commas_and_newlines():
    app = make_app({
        "script_ids": "first-id, second-id\nthird-id first-id",
        "auth_key": "12345678",
        "google_ip": "216.239.38.120",
        "front_domain": "www.google.com",
        "extra": '{"log_level":"DEBUG"}',
    })
    config = app._config()
    assert config["script_ids"] == ["first-id", "second-id", "third-id"]
    assert "script_id" not in config
    assert config["http_port"] == HTTP_PORT
    assert config["socks5_port"] == SOCKS_PORT
    assert config["listen_host"] == "127.0.0.1"
    assert config["log_level"] == "DEBUG"


def test_form_values_override_reserved_extra_settings():
    app = make_app({
        "script_ids": "real-deployment",
        "auth_key": "12345678",
        "google_ip": "1.2.3.4",
        "front_domain": "front.example.com",
        "extra": json.dumps({
            "script_id": "wrong-id",
            "auth_key": "wrong-key",
            "http_port": 9000,
            "listen_host": "0.0.0.0",
            "mode": "wrong-mode",
        }),
    })
    config = app._config()
    assert config["script_id"] == "real-deployment"
    assert config["auth_key"] == "12345678"
    assert config["http_port"] == HTTP_PORT
    assert config["listen_host"] == "127.0.0.1"
    assert config["mode"] == "apps_script"


def test_config_rejects_non_object_json():
    app = make_app({
        "script_ids": "deployment",
        "auth_key": "12345678",
        "google_ip": "",
        "front_domain": "",
        "extra": "[]",
    })
    with pytest.raises(ValueError, match="must be an object"):
        app._config()


def test_config_rejects_invalid_json():
    app = make_app({
        "script_ids": "deployment",
        "auth_key": "12345678",
        "google_ip": "",
        "front_domain": "",
        "extra": "{bad json}",
    })
    with pytest.raises(ValueError, match="JSON is invalid"):
        app._config()


def test_config_requires_deployment_id_and_auth_key():
    app = make_app({
        "script_ids": "  ,  ",
        "auth_key": "short",
        "google_ip": "",
        "front_domain": "",
        "extra": "{}",
    })
    with pytest.raises(ValueError, match="Deployment ID"):
        app._config()
