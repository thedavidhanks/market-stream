# Base image
FROM mcr.microsoft.com/devcontainers/python:1-3.12-bullseye

# Set working directory
WORKDIR /app

# The base image ships a Yarn apt repository whose signing key has expired.
# It makes every "apt-get update" fail, which breaks the gcloud feature.
# Nothing here uses Yarn, so remove the source.
RUN rm -f /etc/apt/sources.list.d/yarn.list

# Install python dependencies. requirements-dev.txt pulls in requirements.txt
# with "-r requirements.txt", so copy both and install from the dev file. The
# dev file adds ruff and pre-commit, which postCreateCommand below relies on.
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

# COPY . .

# Start Bash shell
USER vscode

# Create the mount targets as vscode before devcontainer.json mounts anything.
#   1. ~/.claude receives the named volume that holds Claude Code's state.
#      Docker copies this directory's ownership into a new, empty volume.
#      Without this line the volume would be owned by root, and Claude Code
#      could not write to it.
#   2. ~/.config is the parent of the gcloud volume. Without this line
#      Docker would create ~/.config as root, and other tools could not write
#      their config there.
#   3. ~/.config/gh receives the named volume that holds the gh login.
#      Creating it here makes the new volume owned by vscode.
RUN mkdir -p /home/vscode/.claude /home/vscode/.config/gh

# Install the Claude Code CLI with Anthropic's native installer. It installs to
# ~/.local/bin/claude. A rebuild installs the newest version.
RUN curl -fsSL https://claude.ai/install.sh | bash
ENV PATH="/home/vscode/.local/bin:${PATH}"

# Run some code
# CMD ["python", "./main.py"]
