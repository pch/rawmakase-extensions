#!/usr/bin/env python3
"""Validate extensions.toml and build dist/registry.json + dist/index.html.

Uses only the Python 3.11+ standard library. Set GITHUB_TOKEN in the
environment to avoid GitHub's 60 req/hr unauthenticated rate limit.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import io
import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

SCHEMA = 1
OFFICIAL_IDS = {"dev.pch.ai-remove"}
MAX_RELEASES = 10
MAX_ASSET_BYTES = 128 * 1024 * 1024
MAX_SUMMARY_LEN = 240
CONTRIBUTION_TABLES = (
    "command",
    "control-adapter",
    "export-destination",
    "filter",
    "mask-generator",
    "panel",
    "retouch-generator",
    "source",
)
SEGMENT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
REPO_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)


def is_extension_id(ext_id: str) -> bool:
    if not ext_id or len(ext_id) > 128 or ext_id.startswith("rawmakase."):
        return False
    parts = ext_id.split(".")
    return len(parts) >= 2 and all(SEGMENT_RE.match(p) for p in parts)


def parse_repo(url: str) -> tuple[str, str]:
    m = REPO_RE.match(url.strip())
    if not m:
        raise ValueError(
            f"invalid GitHub repository URL {url!r}; expected https://github.com/<owner>/<repo>"
        )
    owner, repo = m.group(1), m.group(2)
    if owner in {".", ".."} or repo in {".", ".."}:
        raise ValueError(f"invalid GitHub repository URL {url!r}")
    return owner, repo


class _StripAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            new_req.remove_header("Authorization")
        return new_req


_OPENER = urllib.request.build_opener(_StripAuthRedirectHandler())


def http_get(url: str, accept: str, max_bytes: int) -> bytes:
    headers = {
        "User-Agent": "rawmakase-extensions-registry",
        "Accept": accept,
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with _OPENER.open(req, timeout=60) as resp:
            cl = resp.headers.get("Content-Length")
            if cl and int(cl) > max_bytes:
                raise ValueError(f"{url} exceeds {max_bytes} bytes")
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError(f"{url} exceeds {max_bytes} bytes")
            return data
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} fetching {url}: {e.reason}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Failed to fetch {url}: {e.reason}") from e


def parse_asset_name(name: str, ext_id: str) -> tuple[str, str] | None:
    prefix = f"{ext_id}-"
    suffix = ".rmext"
    if not (name.startswith(prefix) and name.endswith(suffix)):
        return None
    middle = name[len(prefix) : -len(suffix)]
    # Target is either "any" or "<os>-<arch>" (e.g. linux-x86_64, macos-aarch64).
    if middle.endswith("-any"):
        version = middle[: -len("-any")]
        target = "any"
    else:
        parts = middle.rsplit("-", 2)
        if len(parts) != 3:
            return None
        version = parts[0]
        target = f"{parts[1]}-{parts[2]}"
    if not version or not target:
        return None
    return version, target


def read_manifest_from_rmext(data: bytes) -> dict[str, Any]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        try:
            raw = zf.read("rawmakase-extension.toml")
        except KeyError as e:
            raise ValueError("package is missing rawmakase-extension.toml") from e
    return tomllib.loads(raw.decode("utf-8"))


def inspect_extension(entry: dict[str, Any]) -> dict[str, Any]:
    ext_id = entry["id"]
    owner, repo = parse_repo(entry["repository"])
    canonical_repo = f"https://github.com/{owner}/{repo}"
    summary = entry["summary"].strip()
    if not summary or "\n" in summary or len(summary) > MAX_SUMMARY_LEN:
        raise ValueError(
            f"{ext_id}: summary must be a single non-empty line (<= {MAX_SUMMARY_LEN} chars)"
        )

    releases_raw = json.loads(
        http_get(
            f"https://api.github.com/repos/{owner}/{repo}/releases?per_page=30",
            "application/vnd.github+json",
            8 * 1024 * 1024,
        )
    )
    if not isinstance(releases_raw, list):
        raise ValueError(f"{ext_id}: unexpected GitHub releases response")

    releases_out: list[dict[str, Any]] = []
    latest_manifest: dict[str, Any] | None = None

    for rel in releases_raw:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        assets = rel.get("assets") or []
        by_version: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for asset in assets:
            parsed = parse_asset_name(asset.get("name", ""), ext_id)
            if parsed is None:
                continue
            version, target = parsed
            by_version.setdefault(version, []).append((target, asset))
        if not by_version:
            continue

        # Pick the version matching this release's assets (normally 1 version per release).
        version, target_assets = next(iter(by_version.items()))
        sample_asset = target_assets[0][1]
        dl_url = sample_asset.get("browser_download_url", "")
        if not dl_url.startswith("https://github.com/"):
            raise ValueError(f"{ext_id}: asset URL {dl_url!r} is not on github.com")
        pkg_bytes = http_get(dl_url, "application/octet-stream", MAX_ASSET_BYTES)
        manifest = read_manifest_from_rmext(pkg_bytes)
        ext_table = manifest.get("extension") or {}

        manifest_id = ext_table.get("id")
        if manifest_id != ext_id:
            raise ValueError(
                f"{ext_id}: release {rel.get('tag_name')} manifest declares id {manifest_id!r}"
            )
        manifest_version = ext_table.get("version")
        if manifest_version != version:
            raise ValueError(
                f"{ext_id}: asset version {version!r} != manifest version {manifest_version!r}"
            )
        rawmakase_req = ext_table.get("rawmakase")
        if not isinstance(rawmakase_req, str) or not rawmakase_req.strip():
            raise ValueError(f"{ext_id}: manifest is missing [extension].rawmakase")
        license_id = ext_table.get("license")
        if not isinstance(license_id, str) or not license_id.strip():
            raise ValueError(f"{ext_id}: manifest must declare [extension].license")

        targets = sorted({t for t, _ in target_assets})
        rel_record: dict[str, Any] = {
            "version": version,
            "rawmakase": rawmakase_req.strip(),
            "targets": targets,
        }
        api = ext_table.get("api")
        if isinstance(api, int):
            rel_record["api"] = api
        releases_out.append(rel_record)
        if latest_manifest is None:
            latest_manifest = manifest
        if len(releases_out) >= MAX_RELEASES:
            break

    if latest_manifest is None or not releases_out:
        raise ValueError(
            f"{ext_id}: no non-draft, non-prerelease GitHub releases with {ext_id}-*.rmext assets found"
        )

    ext_table = latest_manifest["extension"]
    name = (ext_table.get("name") or "").strip()
    if not name:
        raise ValueError(f"{ext_id}: manifest is missing [extension].name")
    authors = ext_table.get("authors") or []
    author = ", ".join(a.strip() for a in authors if isinstance(a, str) and a.strip()) or owner
    contributions = [t for t in CONTRIBUTION_TABLES if latest_manifest.get(t)]

    return {
        "id": ext_id,
        "name": name,
        "summary": summary,
        "author": author,
        "repository": canonical_repo,
        "license": ext_table["license"].strip(),
        "contributions": contributions,
        "releases": releases_out,
    }


def render_html(registry: dict[str, Any]) -> str:
    rows = []
    for ext in registry["extensions"]:
        latest = ext["releases"][0]["version"] if ext["releases"] else ""
        kinds = ", ".join(ext.get("contributions") or [])
        rows.append(
            f"""<li>
  <strong>{html.escape(ext['name'])}</strong>
  <code>{html.escape(ext['id'])}</code>
  {f'<span class="meta">{html.escape(latest)}</span>' if latest else ''}
  <span class="badge">Unofficial · Not reviewed</span>
  <p>{html.escape(ext['summary'])}</p>
  <p class="meta">by {html.escape(ext['author'])} · {html.escape(ext.get('license') or '')}{f' · {html.escape(kinds)}' if kinds else ''} · <a href="{html.escape(ext['repository'])}">GitHub</a></p>
</li>"""
        )
    items_html = "\n".join(rows) if rows else "<li>No community extensions listed yet.</li>"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>RAWmakase Community Extensions Registry</title>
<style>
  body {{ font: 15px/1.5 system-ui, -apple-system, sans-serif; max-width: 760px; margin: 2rem auto; padding: 0 1rem; color: #e5e7eb; background: #18181b; }}
  a {{ color: #60a5fa; }}
  code {{ background: #27272a; padding: 0.1rem 0.35rem; border-radius: 4px; font-size: 0.9em; }}
  .notice {{ background: #27272a; border-left: 3px solid #f59e0b; padding: 0.75rem 1rem; margin: 1rem 0 1.5rem; }}
  ul {{ list-style: none; padding: 0; }}
  li {{ border-top: 1px solid #27272a; padding: 1rem 0; }}
  .badge {{ font-size: 0.8em; color: #f59e0b; background: #27272a; padding: 0.15rem 0.45rem; border-radius: 4px; margin-left: 0.4rem; }}
  .meta {{ color: #9ca3af; font-size: 0.9em; }}
</style>
</head>
<body>
<h1>RAWmakase Community Extensions</h1>
<div class="notice">
  <strong>Unofficial directory:</strong> Extensions listed here are built by third parties and are not reviewed by RAWmakase.
  Install them inside RAWmakase via <strong>Preferences &gt; Extensions &gt; Browse</strong> or <code>rawmakase extensions install &lt;id&gt;</code>.
</div>
<p>Machine-readable index: <a href="registry.json"><code>registry.json</code></a> · <a href="https://github.com/pch/rawmakase-extensions">Submit an extension via pull request</a></p>
<ul>
{items_html}
</ul>
<p class="meta">Generated {html.escape(registry['generated_at'])}</p>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=Path("extensions.toml"))
    parser.add_argument("--out", type=Path, default=Path("dist"))
    parser.add_argument("--check", action="store_true", help="Validate only; do not write dist/")
    args = parser.parse_args()

    doc = tomllib.loads(args.source.read_text(encoding="utf-8"))
    if doc.get("schema") != SCHEMA:
        raise ValueError(f"extensions.toml schema must be {SCHEMA}")

    seen_ids: set[str] = set()
    seen_repos: set[tuple[str, str]] = set()
    built: list[dict[str, Any]] = []

    for raw_entry in doc.get("extension") or []:
        ext_id = raw_entry.get("id", "")
        if not is_extension_id(ext_id):
            raise ValueError(f"invalid or reserved extension id: {ext_id!r}")
        if ext_id in OFFICIAL_IDS:
            raise ValueError(f"{ext_id!r} is an official extension and cannot be listed here")
        if ext_id in seen_ids:
            raise ValueError(f"duplicate extension id: {ext_id!r}")
        seen_ids.add(ext_id)

        owner, repo = parse_repo(raw_entry.get("repository", ""))
        repo_key = (owner.lower(), repo.lower())
        if repo_key in seen_repos:
            raise ValueError(f"duplicate repository: https://github.com/{owner}/{repo}")
        seen_repos.add(repo_key)

        print(f"Inspecting {ext_id} ({owner}/{repo})...", file=sys.stderr)
        built.append(inspect_extension(raw_entry))

    built.sort(key=lambda e: e["name"].lower())
    registry = {
        "schema": SCHEMA,
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "extensions": built,
    }

    if args.check:
        print(f"OK: validated {len(built)} extension(s).", file=sys.stderr)
        return 0

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "registry.json").write_text(
        json.dumps(registry, indent=2) + "\n", encoding="utf-8"
    )
    (args.out / "index.html").write_text(render_html(registry), encoding="utf-8")
    (args.out / ".nojekyll").write_text("", encoding="utf-8")
    print(f"Wrote {args.out / 'registry.json'} ({len(built)} extension(s)).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
