#!/usr/bin/env bash
# Signs in to GitHub (gh) and Google Cloud application-default credentials.
#
# devcontainer.json runs this script as the postCreateCommand. You can also
# run it by hand at any time:  bash .devcontainer/login.sh
#
# Each login is skipped when its credentials already work. The gh and gcloud
# configs live in named Docker volumes, so a rebuild normally skips both.
#
# Both logins need a person at a browser. When the script has no terminal for
# input, it prints what to run instead of failing the container build.

set -u

# Docker can create a mount target as root. Hand the config folders back to
# vscode so gh and gcloud can write to them.
for dir in "$HOME/.config/gh" "$HOME/.config/gcloud"; do
	if [ -d "$dir" ] && [ ! -w "$dir" ]; then
		sudo chown -R "$(id -u):$(id -g)" "$dir"
	fi
done

interactive=true
if [ ! -t 0 ]; then
	interactive=false
fi

pending=()

# --- GitHub CLI --------------------------------------------------------------
if gh auth status --hostname github.com >/dev/null 2>&1; then
	echo "gh: already signed in to github.com."
elif $interactive; then
	echo "gh: signing in to github.com."
	# The "project" scope lets the github-workflow skills read project boards.
	gh auth login --hostname github.com --git-protocol https --web --scopes project \
		&& gh auth setup-git \
		|| pending+=("gh auth login --hostname github.com --git-protocol https --web --scopes project")
else
	pending+=("gh auth login --hostname github.com --git-protocol https --web --scopes project")
fi

# --- gcloud application-default credentials ----------------------------------
if gcloud auth application-default print-access-token >/dev/null 2>&1; then
	echo "gcloud: application-default credentials already work."
elif $interactive; then
	echo "gcloud: signing in for application-default credentials."
	gcloud auth application-default login \
		|| pending+=("gcloud auth application-default login")
else
	pending+=("gcloud auth application-default login")
fi

# --- Report ------------------------------------------------------------------
if [ ${#pending[@]} -gt 0 ]; then
	echo
	echo "Some logins still need you. Open a terminal and run:"
	echo "  bash .devcontainer/login.sh"
	echo "That script runs these commands:"
	for cmd in "${pending[@]}"; do
		echo "  $cmd"
	done
fi

# Never fail the container build because a login is missing.
exit 0
