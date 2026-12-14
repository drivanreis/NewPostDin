#!/usr/bin/env bash
set -euo pipefail

: "${GITHUB_TOKEN:?Defina GITHUB_TOKEN no ambiente antes de executar este script.}"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE_DIR="${SCRIPT_DIR}/../.github/ISSUE_TEMPLATE"

python3 - "$TEMPLATE_DIR" <<'PY'
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request

token = os.environ["GITHUB_TOKEN"]
template_dir = pathlib.Path(sys.argv[1])
for path in sorted(template_dir.glob("*.md")):
    raw = path.read_text(encoding="utf-8")
    match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n(.*)$", raw, re.S)
    if not match:
        raise SystemExit(f"Front matter inválido em {path.name}")
    metadata, body = match.groups()
    title_match = re.search(r'^title:\s*"?(.*?)"?\s*$', metadata, re.M)
    labels_match = re.search(r"^labels:\s*(.*?)\s*$", metadata, re.M)
    if not title_match:
        raise SystemExit(f"Título ausente em {path.name}")
    labels = [label.strip() for label in labels_match.group(1).split(",")] if labels_match else []
    payload = json.dumps({"title": title_match.group(1), "body": body.strip(), "labels": labels}).encode()
    request = urllib.request.Request(
        "https://api.github.com/repos/drivanreis/NewPostDin/issues",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "NewPostDin-issue-creator",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        raise SystemExit(f"GitHub API retornou HTTP {error.code} ao criar {path.name}") from None
    print(result["html_url"])
PY
