#!/usr/bin/env bash
set -euo pipefail

az bicep install

uv venv .venv
source .venv/bin/activate
uv sync
