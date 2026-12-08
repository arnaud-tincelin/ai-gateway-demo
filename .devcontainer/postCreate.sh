#!/usr/bin/env bash
set -euo pipefail

# The workspace is bind-mounted from the host, so Git sees a different owner. Run Git from / because
# a Git worktree's .git file points to a host path that doesn't exist in the container.
git -C / config --global --add safe.directory "${PWD}"

az bicep install

# .venv is a container volume (see devcontainer.json), which Docker creates as root.
sudo chown "$(id -u):$(id -g)" .venv
uv venv --allow-existing .venv

# Microsoft-managed devices must download Python packages through the Central Feed Services proxy.
# Install the locked versions from it without rewriting the public uv.lock; elsewhere, use the
# public index recorded in uv.lock.
cfs_index="https://packagefeedproxy.microsoft.io/pypi/simple"
if curl -fsS -o /dev/null --max-time 20 "${cfs_index}/uv/" 2>/dev/null; then
  requirements="$(mktemp)"
  uv export --frozen --no-emit-project --format requirements-txt > "${requirements}"
  uv pip sync --python .venv/bin/python --default-index "${cfs_index}" "${requirements}"
  rm -f "${requirements}"
else
  echo "The Central Feed Services proxy is unreachable: installing from the index in uv.lock."
  uv sync --frozen
fi
