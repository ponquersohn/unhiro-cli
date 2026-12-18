# Unhiro administration CLI

Install with Python 3.11 or newer using `pipx install ./unhiro-cli`. Profiles live in ~/.config/unhiro/config.toml. Interactive sessions use the system credential store. Use UNHIRO_ACCESS_TOKEN for automation.

```sh
unhiro config set prod --url https://unhiro.example.com
unhiro config use prod
unhiro login --username admin
unhiro me show --json
unhiro tasks catalog --platform entraid
unhiro tasks start 42 --follow --timeout 3600
unhiro logs workers --since 2h --level error --jsonl
unhiro audit list --outcome denied
unhiro logout
```

Use `unhiro login --idp entra` for Microsoft browser sign-in, or `unhiro login --idp entra --device-code` in a shell without a browser. Device code login requires **Allow public client flows** on the Entra app registration. Entra sessions use the system credential store for a persistent MSAL cache and refresh silently. For local login from a script, pipe a password to `unhiro --non-interactive login --password-stdin`; the CLI reads one line and stores the resulting session in the system credential store. Development mode needs no login. Global options --profile, --url, --non-interactive and --no-color precede the command. Add --yes to confirm destructive actions. Create and update accept the API request body as JSON with --file PATH or --file - for stdin. For client_secret credentials supply --type client_secret, --client-id and --name and enter the secret at the prompt or on stdin.

Interrupting a watch leaves the task running. Use tasks cancel to stop it. Exit codes are 0 for success, 1 for a client or service error, 2 for usage, 3 for authentication or authorization failure, 4 for unsuccessful execution and 5 for monitoring timeout.

## License

Licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE).
