import json
import sys
from types import SimpleNamespace

import httpx
from typer.testing import CliRunner
from unhiro_cli import main


def test_watch_dispatch(monkeypatch):
    calls = []

    def request(path, method="GET", body=None, **params):
        calls.append((path, method))
        return (
            {"execution_id": 82} if method == "POST" else {"id": 82, "state": "SUCCESS"}
        )

    monkeypatch.setattr(main, "call", request)
    result = CliRunner().invoke(main.app, ["tasks", "start", "42", "--wait", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["id"] == 82
    assert calls == [
        ("settings/tasks/42/start", "POST"),
        ("settings/executions/82", "GET"),
    ]


def test_no_implicit_delete(monkeypatch):
    monkeypatch.setattr(main, "call", lambda *a, **kw: 1 / 0)
    result = CliRunner().invoke(
        main.app, ["--non-interactive", "tasks", "delete", "42"]
    )
    assert result.exit_code == 1
    assert "Confirmation required" in result.output


def test_failure(monkeypatch):
    monkeypatch.setattr(
        main,
        "call",
        lambda path, **kw: [] if path.endswith("/logs") else {"state": "FAILURE"},
    )
    result = CliRunner().invoke(main.app, ["executions", "watch", "82", "--json"])
    assert result.exit_code == 4
    assert json.loads(result.stdout)["state"] == "FAILURE"


def test_login_password_stdin(monkeypatch):
    calls = []

    def request(path, method="GET", body=None, **params):
        calls.append((path, method, body))
        if path == "auth/login":
            main.cookie = "session"
        return {"development": False} if path == "auth/providers" else {}

    stored = []
    monkeypatch.setattr(main, "call", request)
    monkeypatch.setattr(main.keyring, "set_password", lambda *args: stored.append(args))
    result = CliRunner().invoke(
        main.app, ["--non-interactive", "login", "--username", "test-user", "--password-stdin"],
        input="secret with spaces\n",
    )
    assert result.exit_code == 0, result.output
    assert calls[-1] == ("auth/login", "POST", {"username": "test-user", "password": "secret with spaces"})
    assert json.loads(stored[0][2]) == {"cookie": "session"}
    assert "secret with spaces" not in result.output


def test_login_password_stdin_rejects_empty_input(monkeypatch):
    monkeypatch.setattr(main, "call", lambda *args, **kwargs: {"development": False})
    result = CliRunner().invoke(main.app, ["login", "--password-stdin"], input="")
    assert result.exit_code == 1
    assert "Password input is empty" in result.output


def test_entra_device_code_login_and_silent_refresh(monkeypatch):
    stored = {}
    calls = []
    original_call = main.call

    class Cache:
        has_state_changed = False

        def deserialize(self, value):
            calls.append(("deserialize", value))

        def serialize(self):
            return "refreshed-cache" if self.has_state_changed else "login-cache"

    class Client:
        def __init__(self, client_id, authority, token_cache):
            calls.append(("client", client_id, authority))
            self.cache = token_cache

        def initiate_device_flow(self, scopes):
            calls.append(("flow", scopes))
            return {"user_code": "EXAMPLE", "message": "Visit example.test and enter EXAMPLE"}

        def acquire_token_by_device_flow(self, flow):
            calls.append(("device", flow["user_code"]))
            return {"access_token": "initial-token"}

        def get_accounts(self):
            return [{"home_account_id": "example-account"}]

        def acquire_token_silent(self, scopes, account):
            calls.append(("silent", scopes, account))
            self.cache.has_state_changed = True
            return {"access_token": "renewed-token"}

    monkeypatch.setitem(sys.modules, "msal", SimpleNamespace(
        SerializableTokenCache=Cache, PublicClientApplication=Client,
    ))
    monkeypatch.setattr(main.keyring, "get_password", lambda service, key: stored.get(key))
    monkeypatch.setattr(main.keyring, "set_password", lambda service, key, value: stored.__setitem__(key, value))
    monkeypatch.setattr(main, "call", lambda path: {
        "development": False, "entra": True, "client": "example-client",
        "tenant": "example-tenant", "audience": "example-audience",
    })
    result = CliRunner().invoke(main.app, ["--non-interactive", "login", "--idp", "entra", "--device-code"])
    assert result.exit_code == 0, result.output
    assert "Visit example.test" in result.output
    assert json.loads(stored[main.key])["entra"]["cache"] == "login-cache"

    class HttpClient:
        def __init__(self, **kwargs):
            assert kwargs["headers"] == {"Authorization": "Bearer renewed-token"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def request(self, *args, **kwargs):
            return httpx.Response(200, json={"ok": True}, request=httpx.Request("GET", "https://example.test/"))

    monkeypatch.setattr(main, "call", original_call)
    monkeypatch.setattr(main.httpx, "Client", HttpClient)
    assert main.call("example") == {"ok": True}
    assert json.loads(stored[main.key])["entra"]["cache"] == "refreshed-cache"
    assert ("device", "EXAMPLE") in calls
    assert ("silent", ["api://example-audience/access_as_user"], {"home_account_id": "example-account"}) in calls
