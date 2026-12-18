import json, os, ssl, sys, time, tomllib
from pathlib import Path
import typer, httpx, keyring, tomli_w
from rich.console import Console
from rich.table import Table

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)
file = Path.home() / ".config/unhiro/config.toml"
cfg = tomllib.loads(file.read_text()) if file.exists() else {}
profiles = cfg.setdefault("profiles", {})
groups = {}
for group in (
    "me platforms credentials tasks executions workers logs audit access config".split()
):
    groups[group] = typer.Typer(no_args_is_help=True)
    app.add_typer(groups[group], name=group)


def fail(message, code=1):
    typer.echo(message, err=True)
    raise typer.Exit(code)


@app.callback()
def root(
    profile: str = "",
    url: str = "",
    no_color: bool = False,
    non_interactive: bool = False,
):
    global base, key, interactive, console
    name = profile or cfg.get("active", "default")
    if not url and profile and profile not in profiles:
        fail("Unknown profile")
    base = (
        (url or profiles.get(name, "http://localhost:8000"))
        .rstrip("/")
        .removesuffix("/api/v1")
    )
    key = json.dumps([name, base])
    interactive = not non_interactive and sys.stdin.isatty()
    console = Console(no_color=no_color)


def save():
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(tomli_w.dumps(cfg))


@groups["config"].command("set")
def configure(name: str, url: str = typer.Option(...)):
    if httpx.URL(url).scheme not in ("https", "http") or httpx.URL(url).userinfo:
        fail("Invalid URL")
    profiles[name] = url
    save()


@groups["config"].command("use")
def use(name: str):
    if name not in profiles:
        fail("Unknown profile")
    cfg["active"] = name
    save()


@groups["config"].command("remove")
def remove(name: str):
    profiles.pop(name, None)
    if cfg.get("active") == name:
        cfg.pop("active")
    save()


@groups["config"].command("list")
def settings():
    console.print(cfg)


def output(data, machine=False, lines=False):
    items = (
        data.get("items", [data])
        if isinstance(data, dict)
        else data
        if isinstance(data, list)
        else [data]
    )
    if machine:
        typer.echo(json.dumps(data))
    elif lines:
        for item in items:
            typer.echo(json.dumps(item))
    elif items and all(isinstance(i, dict) for i in items):
        cols = list(items[0])
        table = Table(*cols)
        for i in items:
            table.add_row(*(str(i.get(k, "")) for k in cols))
        console.print(table, markup=False)
    else:
        console.print(data, markup=False)


def call(path, method="GET", body=None, *, reconnect=False, **params):
    global cookie
    token = os.getenv("UNHIRO_ACCESS_TOKEN")
    auth = {}
    if not token and path not in ("auth/providers", "auth/login"):
        try:
            auth = json.loads(keyring.get_password("unhiro", key) or "{}")
        except keyring.errors.NoKeyringError:
            pass
        if auth.get("entra"):
            import msal

            entra = auth["entra"]
            cache = msal.SerializableTokenCache()
            cache.deserialize(entra["cache"])
            client = msal.PublicClientApplication(
                entra["client"],
                authority="https://login.microsoftonline.com/" + entra["tenant"],
                token_cache=cache,
            )
            accounts = client.get_accounts()
            result = (
                client.acquire_token_silent(
                    ["api://" + entra["audience"] + "/access_as_user"],
                    account=accounts[0],
                )
                if accounts
                else None
            )
            if cache.has_state_changed:
                entra["cache"] = cache.serialize()
                try:
                    keyring.set_password("unhiro", key, json.dumps(auth))
                except keyring.errors.KeyringError:
                    fail("No usable operating system credential store")
            if not result or "access_token" not in result:
                fail("Login required", 3)
            token = result["access_token"]
    token = token or auth.get("token")
    headers = {"Authorization": "Bearer " + token} if token else {}
    with httpx.Client(
        base_url=base + "/api/v1/",
        verify=ssl.create_default_context(),
        headers=headers,
        timeout=60,
    ) as client:
        try:
            if auth.get("cookie") and not token:
                client.cookies.set("unhiro", auth["cookie"])
                if method != "GET":
                    me = client.get("auth/me")
                    if me.status_code != 200:
                        fail("Login required", 3)
                    client.headers["X-CSRF-Token"] = me.json()["csrf"]
            while True:
                try:
                    r = client.request(
                        method,
                        path,
                        json=body,
                        params={k: v for k, v in params.items() if v},
                    )
                    if not reconnect or r.status_code not in (502, 503, 504):
                        break
                except httpx.TransportError:
                    if not reconnect:
                        raise
                typer.echo("Reconnecting to log stream…", err=True)
                time.sleep(2)
        except httpx.HTTPError:
            fail("Connection failed")
        if r.headers.get("X-Unhiro-Mode") == "development" and interactive:
            typer.echo("Development mode", err=True)
        if not r.is_success:
            fail(
                f"HTTP {r.status_code} on {path}",
                3 if r.status_code in (401, 403) else 1,
            )
        cookie = r.cookies.get("unhiro")
        data = r.json() if r.content else {}
        if path == "auth/me":
            data.pop("csrf", None)
        return data


def prompt(label):
    if not interactive:
        fail("Interactive prompt disabled")
    return typer.prompt(label, hide_input=True)


@app.command()
def login(
    username: str = "admin",
    idp: str = "local",
    password_stdin: bool = typer.Option(False, "--password-stdin"),
    device_code: bool = typer.Option(False, "--device-code"),
):
    if password_stdin and idp != "local":
        fail("--password-stdin is only available for local login")
    if device_code and idp != "entra":
        fail("--device-code is only available for Entra login")
    info = call("auth/providers")
    if info["development"]:
        return typer.echo("Development administrator")
    if idp == "entra":
        import msal

        if not info["entra"] or not info["client"]:
            fail("Entra login unavailable")
        if not device_code and not interactive:
            fail("Interactive Entra login unavailable; use --device-code")
        cache = msal.SerializableTokenCache()
        client = msal.PublicClientApplication(
            info["client"],
            authority="https://login.microsoftonline.com/" + info["tenant"],
            token_cache=cache,
        )
        scopes = ["api://" + info["audience"] + "/access_as_user"]
        if device_code:
            flow = client.initiate_device_flow(scopes=scopes)
            if "user_code" not in flow:
                fail("Device code login unavailable")
            typer.echo(flow["message"], err=True)
            result = client.acquire_token_by_device_flow(flow)
        else:
            result = client.acquire_token_interactive(scopes)
        if "access_token" not in result:
            fail("Login failed")
        auth = dict(entra=dict(
            client=info["client"], tenant=info["tenant"],
            audience=info["audience"], cache=cache.serialize(),
        ))
    else:
        password = sys.stdin.readline().rstrip("\r\n") if password_stdin else prompt("Password")
        if password_stdin and not password:
            fail("Password input is empty")
        call("auth/login", "POST", dict(username=username, password=password))
        auth = dict(cookie=cookie)
    try:
        keyring.set_password("unhiro", key, json.dumps(auth))
    except keyring.errors.KeyringError:
        fail("No usable operating system credential store")


@app.command()
def logout():
    try:
        call("auth/logout", "POST")
    finally:
        try:
            if keyring.get_password("unhiro", key):
                keyring.delete_password("unhiro", key)
        except keyring.errors.NoKeyringError:
            pass


@app.command()
def version():
    typer.echo("0.1.0")


@app.command()
def status():
    output(call("auth/me"))


@groups["me"].command("change-password")
def change():
    call(
        "auth/change-password",
        "POST",
        dict(
            current_password=prompt("Current password"),
            new_password=prompt("New password"),
        ),
    )


def resolve(group, value):
    if value.isdecimal():
        return int(value)
    matches = []
    page = 1
    while True:
        result = call("settings/" + group, page=page)
        matches.extend(
            i["id"]
            for i in result["items"]
            if value
            in [
                i.get(k)
                for k in ("name", "display_name", "task_name", "task_definition_name")
            ]
        )
        if page >= result.get("total_pages", 1):
            break
        page += 1
    if len(matches) != 1:
        fail("Expected one matching " + group + " resource")
    return matches[0]


def monitor(id, follow, timeout, machine, lines):
    deadline = time.monotonic() + timeout
    path = f"settings/executions/{id}"
    cursor = 0
    while time.monotonic() < deadline:
        data = call(path)
        if follow:
            for row in call(path + "/logs", cursor=cursor):
                cursor = row["id"]
                typer.echo(row["message"], err=True)
        if data["state"] not in (
            "QUEUED",
            "STARTED",
            "PENDING",
            "RETRY",
            "RUNNING",
            "PROGRESS",
        ):
            output(data, machine, lines)
            raise typer.Exit(0 if data["state"] == "SUCCESS" else 4)
        time.sleep(2)
    fail("Monitoring timed out", 5)


def register(group, verb):
    @groups[group].command(verb, help=f"{verb.title()} {group}")
    def command(
        resource: str = typer.Argument(""),
        json_output: bool = typer.Option(False, "--json"),
        jsonl: bool = False,
        file_input: str = typer.Option("", "--file"),
        yes: bool = False,
        name: str = "",
        type: str = "",
        client_id: str = "",
        tenant_id: str = "",
        credential: str = "",
        linked_platform: str = "",
        region: str = "us",
        min_records: int = 1000000,
        report_only: bool = True,
        platform: str = "",
        wait: bool = False,
        follow: bool = typer.Option(False, "--follow", "-f"),
        timeout: int = 3600,
        state: str = "",
        user: str = "",
        outcome: str = "",
        since: str = "",
        until: str = "",
        search: str = "",
        tail: int = 100,
        level: str = "",
        request_id: str = "",
        worker: str = "",
        execution_id: int = 0,
    ):
        path = "settings/" + group
        method = "GET"
        body = None
        params = {}
        if (
            verb
            in (
                "show",
                "update",
                "enable",
                "disable",
                "delete",
                "start",
                "cancel",
                "history",
                "watch",
                "logs",
                "task",
            )
            and group != "me"
        ):
            if not resource:
                fail("Resource ID or name required")
            id = resolve(group, resource)
            path += f"/{id}"
        if group == "me":
            data = call("auth/me")
            return output(data if verb == "show" else data[verb], json_output, jsonl)
        if group == "access":
            path = "access/" + verb
        if group == "audit":
            path = "audit" + (f"/{id}" if verb == "show" else "")
            params = dict(user=user, outcome=outcome, since=since)
        if verb == "catalog":
            data = call("settings/platform-catalog")
            return output(data[platform] if platform else data, json_output, jsonl)
        if verb == "stats":
            path += "/stats"
        if verb == "history":
            path = "settings/executions"
            params = dict(task_id=id)
        if verb == "list" and group == "tasks" and platform:
            params = dict(platform_id=resolve("platforms", platform))
        if group == "executions":
            params = dict(state=state)
        if verb == "watch":
            return monitor(id, True, timeout, json_output, jsonl)
        if verb in ("logs", "task") or group == "logs":
            task = verb in ("logs", "task")
            path = f"settings/executions/{id}/logs" if task else "settings/logs/" + verb
            cursor = ""
            while True:
                data = call(
                    path,
                    reconnect=follow,
                    cursor=cursor,
                    tail=tail,
                    level=level,
                    worker=worker,
                    request_id=request_id,
                    execution_id=execution_id,
                    since=since,
                    until=until,
                    search=search,
                )
                if task:
                    if data:
                        cursor = data[-1]["id"]
                else:
                    cursor = data["cursor"]
                    if data["expired"]:
                        typer.echo("Cursor expired", err=True)
                    data = data["items"]
                if data or not follow:
                    output(data, json_output, jsonl)
                if not follow:
                    return
                time.sleep(2)
        if (
            verb in ("delete", "cancel", "disable")
            and not yes
            and (not interactive or not typer.confirm(verb + " " + resource + "?"))
        ):
            fail("Confirmation required")
        if verb == "delete":
            method = "DELETE"
        if verb in ("start", "cancel"):
            method = "POST"
            path += "/" + verb
        if verb in ("enable", "disable"):
            method = "PUT"
            body = call(path)
            body["enabled"] = verb == "enable"
            if group == "tasks":
                body = {"task": body}
        if verb in ("create", "update"):
            method = "POST" if verb == "create" else "PUT"
            if file_input:
                body = json.load(sys.stdin if file_input == "-" else open(file_input))
            elif group == "credentials":
                secret = (
                    prompt("Client secret")
                    if sys.stdin.isatty()
                    else sys.stdin.readline().rstrip("\r\n")
                )
                body = dict(
                    credential=dict(
                        name=name,
                        credential_type=type,
                        client_id=client_id,
                        client_secret=secret,
                    )
                )
            elif group == "platforms":
                config = {}
                if tenant_id:
                    config["tenant_id"] = tenant_id
                if linked_platform:
                    config["linked_platform_id"] = resolve("platforms", linked_platform)
                if type == "cyera":
                    config.update(
                        region=region, min_records=min_records, report_only=report_only
                    )
                body = dict(
                    platform_type=type,
                    display_name=name,
                    config=config,
                    credential_id=resolve("credentials", credential)
                    if credential
                    else None,
                )
            else:
                fail("Supply --file PATH or --file -")
        data = call(path, method, body, **params)
        if verb == "start" and (wait or follow):
            return monitor(data["execution_id"], follow, timeout, json_output, jsonl)
        output(data, json_output, jsonl)


for group, commands in dict(
    me="show roles capabilities",
    platforms="catalog list show create update enable disable delete",
    credentials="list show create update delete",
    tasks="catalog list show create update enable disable start cancel history delete",
    executions="list show watch logs",
    workers="list stats",
    logs="api workers task all",
    audit="list show",
    access="users roles capabilities",
).items():
    for verb in commands.split():
        register(group, verb)
