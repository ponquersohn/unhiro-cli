import json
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
