# Claude Code and gcloud in the dev container

The dev container keeps Claude Code working across rebuilds. Claude Code reaches the model through Vertex AI, and Vertex AI authenticates with gcloud application-default credentials (ADC). The container therefore needs three things: the gcloud credentials, the Vertex settings, and somewhere to keep Claude's own state.

## What persists, and where

| Mount | Type | Target | Holds |
|---|---|---|---|
| `gcloud-config` | named volume | `/home/vscode/.config/gcloud` | The gcloud login and `application_default_credentials.json`. |
| `claude-code-config` | named volume | `/home/vscode/.claude` | Claude Code settings, history, project memory, and trusted folders. `CLAUDE_CONFIG_DIR` points here, so `.claude.json` lives in the volume too. |
| `%USERPROFILE%\.claude\CLAUDE.md` and `style-examples.md` | read-only bind | inside `/home/vscode/.claude` | The global Claude instructions from the Windows host. |

1. Named volumes survive a rebuild. Only `docker volume rm` deletes them.
2. Both volume names are fixed. Every dev container that uses the same names shares one gcloud login and one Claude state.
3. The Windows `~/.claude` folder is not mounted as a whole. Its plugin records store Windows paths, which a Linux container cannot resolve.
4. The Windows gcloud folder is not mounted. The container keeps its own login in the volume, so the host credentials never enter the container.

## One-time setup on Windows

The Vertex project ID comes from a Windows user environment variable, because this repo is public. Run this once in PowerShell or cmd, then quit and restart VS Code so it sees the new variable.

```
setx ANTHROPIC_VERTEX_PROJECT_ID <your-gcp-project-id>
```

The other Vertex settings have defaults in `devcontainer.json`. Set `CLOUD_ML_REGION` or the `ANTHROPIC_DEFAULT_*_MODEL` variables the same way to override them.

`devcontainer.json` reads these variables when the container is created. After you change one, run **Dev Containers: Rebuild Container**.

## First start

1. Open the folder in VS Code and run **Dev Containers: Reopen in Container**.
2. In the container terminal, check the credentials.

   ```sh
   gcloud auth application-default print-access-token > /dev/null && echo ADC OK
   ```

3. If the check fails, log in. The login lands in the `gcloud-config` volume, so you do it once for every dev container that shares the volume.

   ```sh
   gcloud auth application-default login
   ```

4. Start Claude with `claude`, or open the Claude Code extension. The extension is installed in the container automatically.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Claude reports a missing Vertex project ID | `ANTHROPIC_VERTEX_PROJECT_ID` was not set when the container was created. | Run the `setx` command, restart VS Code, and rebuild the container. |
| Claude reports an authentication or `invalid_grant` error | The ADC refresh token expired or was revoked. | Run `gcloud auth application-default login` in the container. |
| The container fails to start with a bind-mount error | `CLAUDE.md` or `style-examples.md` is missing from `%USERPROFILE%\.claude`. | Restore the file, or delete its line from `mounts` in `devcontainer.json`. |
