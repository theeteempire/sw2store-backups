#!/usr/bin/env python3
"""Mirror every direct .nro from the SW2 Store catalog into this repository's releases.

Each catalog version becomes one asset on the fixed release tag `nro-archive`, so
the file stays downloadable from this repository even when the upstream release
is deleted, archived or blocked. The small `manifest.json` and mirror
`catalog.json` committed next to this script describe what is stored.

Retention: when the archive grows past the configured cap, the oldest versions
that are not part of the current catalog are deleted first, then the oldest
remaining current versions. Nothing is deleted before reaching the cap.

Retention: only the newest two versions of each app are kept; older versions are
deleted on the next sync, and the size cap only shrinks things further.

Environment:
  GITHUB_TOKEN          token with contents:write on this repository (required)
  ARCHIVE_REPO          owner/repo that stores the assets (default: the workflow repo)
  CATALOG_URL           catalog.json to mirror
  SW2_MAX_ASSET_BYTES   skip assets larger than this (default 64 MiB, 0 = no limit)
  SW2_MAX_ARCHIVE_BYTES maximum total asset bytes (default 2 GiB)
  SW2_MAX_ARCHIVE_ASSETS maximum asset count (default 400)
  SW2_KEEP_VERSIONS     versions kept per app (default 2)
"""
from __future__ import annotations

import datetime as dt
import random
import time
import hashlib
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "manifest.json"
MIRROR = ROOT / "catalog.json"
CACHE = ROOT / "source-catalog-cache.json"
DEFAULT_CATALOG = "https://raw.githubusercontent.com/theeteempire/allnrostore-catalog/main/catalog.json"
LEGACY_CATALOG = "https://raw.githubusercontent.com/theeteempire/sw2store-catalog/main/catalog.json"
CATALOG_API = "https://api.github.com/repos/theeteempire/allnrostore-catalog/contents/catalog.json?ref=main"
MAX_CATALOG_BYTES = 1 << 20
CATALOG_URL = os.environ.get(
    "CATALOG_URL",
    DEFAULT_CATALOG,
)
REPO = os.environ.get("ARCHIVE_REPO") or os.environ.get("GITHUB_REPOSITORY", "")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
TAG = os.environ.get("ARCHIVE_TAG", "nro-archive")
RELEASE_NAME = "SW2 Store – NRO archive"
MAX_ASSET_BYTES = int(os.environ.get("SW2_MAX_ASSET_BYTES", str(32 * 1024 * 1024)))
MAX_BYTES = int(os.environ.get("SW2_MAX_ARCHIVE_BYTES", str(2 * 1024 * 1024 * 1024)))
MAX_ASSETS = int(os.environ.get("SW2_MAX_ARCHIVE_ASSETS", "400"))
KEEP_VERSIONS = max(1, int(os.environ.get("SW2_KEEP_VERSIONS", "2")))
API = "https://api.github.com"
UPLOAD_HOST = "uploads.github.com"
CHUNK = 1 << 20
UA = {"User-Agent": "sw2store-nro-archive/1.0"}


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slug(value: object, fallback: str, limit: int = 60) -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._")
    return (text or fallback)[:limit]


def asset_name(package: dict) -> str:
    return "__".join((
        slug(package.get("name"), "unknown", 48),
        slug(package.get("version"), "unknown", 24),
        slug(package.get("asset"), "app.nro", 64),
    ))


def read_retry(request, *, timeout=90, limit=MAX_CATALOG_BYTES):
    """Retry safe reads only; never blindly repeat a release mutation."""
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                declared = response.headers.get("Content-Length")
                if declared and limit and int(declared) > limit:
                    raise ValueError("response exceeds size limit")
                data = response.read(limit + 1) if limit else response.read()
                if limit and len(data) > limit:
                    raise ValueError("response exceeds size limit")
                if declared and len(data) != int(declared):
                    raise http.client.IncompleteRead(data, int(declared) - len(data))
                return data
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            if isinstance(exc, urllib.error.HTTPError):
                if exc.code not in (408, 429, 500, 502, 503, 504):
                    raise
                retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
            else:
                retry_after = ""
            if attempt == 4:
                raise
            delay = min(60, 2 ** attempt + random.random())
            if retry_after.isdigit():
                delay = min(60, max(delay, int(retry_after)))
            print(f"RETRY read {attempt + 1}/4 in {delay:.1f}s", file=sys.stderr)
            time.sleep(delay)


def validate_catalog(data):
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError("unsupported catalog schema")
    packages = data.get("packages")
    if (not isinstance(packages, list) or not packages
            or data.get("count") != len(packages)
            or not all(isinstance(p, dict) for p in packages)):
        raise ValueError("invalid or empty catalog")
    direct = current_packages(data)
    if not direct:
        raise ValueError("no direct NRO packages")
    names = set()
    for package in direct:
        name = asset_name(package)
        if name in names:
            raise ValueError(f"archive asset name collision: {name}")
        names.add(name)
        if not re.fullmatch(r"[a-fA-F0-9]{64}", str(package.get("sha256") or "")):
            raise ValueError(f"missing/invalid SHA-256 for {name}")
        if urllib.parse.urlsplit(package["download_url"]).scheme != "https":
            raise ValueError(f"non-HTTPS download for {name}")
    return data


def catalog_hash(catalog):
    return hashlib.sha256(json.dumps(catalog, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def load_catalog():
    sources = [(CATALOG_URL, UA)]
    if CATALOG_URL in (DEFAULT_CATALOG, LEGACY_CATALOG):
        sources = [(DEFAULT_CATALOG, UA),
                   (CATALOG_API, {**UA, "Accept": "application/vnd.github.raw+json"})]
    for url, headers in sources:
        try:
            catalog = validate_catalog(json.loads(read_retry(
                urllib.request.Request(url, headers=headers))))
            print("CATALOG source:", url)
            return catalog, True
        except (ValueError, OSError, http.client.HTTPException) as exc:
            print(f"CATALOG unavailable: {type(exc).__name__}: {exc}", file=sys.stderr)
    # A stale snapshot is for diagnostics only. Never prune, upload, or publish
    # a mirror based on an unconfirmed source catalog.
    try:
        cached = json.loads(CACHE.read_text(encoding="utf-8"))
        data = validate_catalog(cached["catalog"])
        if cached["source"] != CATALOG_URL or cached["sha256"] != catalog_hash(data):
            raise ValueError("cache source or checksum mismatch")
        print(f"STALE CACHE {cached['fetched_at']}: {len(current_packages(data))} NROs", file=sys.stderr)
        return data, False
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"No valid cache: {exc}", file=sys.stderr)
        raise RuntimeError("No fresh catalog; archive left untouched") from None


def verified_asset(asset, expected):
    if asset.get("state") != "uploaded" or not asset.get("browser_download_url"):
        return False
    digest = str(asset.get("digest") or "").lower()
    if digest:
        return digest == "sha256:" + expected
    # Older release assets can lack a server digest. Size alone proves nothing.
    payload, size = download(str(asset["browser_download_url"]))
    return size == int(asset.get("size") or 0) and hashlib.sha256(payload).hexdigest() == expected


def api(method: str, url: str, payload: dict | None = None, ok=(200, 201, 204)):
    data = None
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {TOKEN}",
               "X-GitHub-Api-Version": "2022-11-28", **UA}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        if method == "GET":
            body = read_retry(request, limit=8 << 20)
            return json.loads(body) if body.strip() else None
        with urllib.request.urlopen(request, timeout=90) as response:
            body = response.read()
            if response.status not in ok:
                raise RuntimeError(f"{method} {url} -> HTTP {response.status}")
            return json.loads(body) if body.strip() else None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"{method} {url} -> HTTP {exc.code}: {body[:300]}") from None


def paged(url: str) -> list[dict]:
    items: list[dict] = []
    page = 1
    while True:
        sep = "&" if "?" in url else "?"
        chunk = api("GET", f"{url}{sep}per_page=100&page={page}")
        if not isinstance(chunk, list):
            raise RuntimeError("invalid asset listing")
        items.extend(chunk)
        if len(chunk) < 100:
            break
        page += 1
    return items


def ensure_release() -> dict:
    try:
        return api("GET", f"{API}/repos/{REPO}/releases/tags/{TAG}")
    except RuntimeError as exc:
        if "HTTP 404" not in str(exc):
            raise
    body = {
        "tag_name": TAG,
        "name": RELEASE_NAME,
        "body": ("Cached .nro files from the SW2 Store catalog. The newest two versions of "
                 "each app are kept so installs keep working if an upstream release is "
                 "deleted or blocked. See manifest.json and the mirror catalog.json in "
                 "the repository root."),
        "draft": False,
        "prerelease": False,
    }
    try:
        return api("POST", f"{API}/repos/{REPO}/releases", body)
    except RuntimeError as exc:
        if "HTTP 422" not in str(exc):
            raise
        return api("GET", f"{API}/repos/{REPO}/releases/tags/{TAG}")


def download(url: str) -> tuple[bytes, int]:
    request = urllib.request.Request(url, headers=UA)
    payload = read_retry(request, timeout=180, limit=MAX_ASSET_BYTES)
    return payload, len(payload)


def upload(release_id: int, name: str, payload: bytes) -> dict:
    connection = http.client.HTTPSConnection(UPLOAD_HOST, timeout=900)
    path = f"/repos/{REPO}/releases/{release_id}/assets?name={urllib.parse.quote(name)}"
    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/octet-stream",
        "Content-Length": str(len(payload)),
        "X-GitHub-Api-Version": "2022-11-28",
        **UA,
    }
    try:
        connection.request("POST", path, body=payload, headers=headers)
        response = connection.getresponse()
        body = response.read().decode("utf-8", "replace")
        if response.status not in (200, 201):
            raise RuntimeError(f"upload {name} -> HTTP {response.status}: {body[:300]}")
        return json.loads(body)
    finally:
        connection.close()


def current_packages(catalog: dict) -> list[dict]:
    return [p for p in catalog.get("packages", [])
            if isinstance(p, dict) and not p.get("local_only") and not p.get("member")
            and str(p.get("download_url") or "").lower().endswith(".nro")]


def main() -> int:
    if not TOKEN or "/" not in REPO:
        print("GITHUB_TOKEN and ARCHIVE_REPO/GITHUB_REPOSITORY are required", file=sys.stderr)
        return 2

    try:
        catalog, fresh = load_catalog()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if not fresh:
        print("Stale cache: leaving releases, manifest and mirror unchanged", file=sys.stderr)
        return 1
    packages = current_packages(catalog)
    release = ensure_release()
    release_id = int(release["id"])
    assets = paged(f"{API}/repos/{REPO}/releases/{release_id}/assets")
    by_name = {str(a.get("name")): a for a in assets}
    print(f"CATALOG {len(packages)} nro packages; archive has {len(assets)} assets")

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.is_file() else {}
    entries = manifest.get("nros") if isinstance(manifest.get("nros"), dict) else {}
    errors: list[str] = []
    uploaded: list[str] = []
    verified: set[str] = set()
    skipped_large: list[dict] = []

    for package in packages:
        name = asset_name(package)
        expected = str(package.get("sha256") or "").lower()
        existing = by_name.get(name)
        try:
            if existing is not None:
                if not verified_asset(existing, expected):
                    raise ValueError("existing asset mismatch; retained for manual review")
                entries[name] = record(package, existing, name)
                verified.add(name)
                continue
            if MAX_ASSET_BYTES > 0:
                try:
                    size = probe_size(str(package["download_url"]))
                except Exception:  # noqa: BLE001 - some hosts reject HEAD
                    size = 0
                if size > MAX_ASSET_BYTES:
                    skipped_large.append({
                        "name": str(package.get("name") or ""),
                        "version": str(package.get("version") or ""),
                        "size": size,
                    })
                    print(f"SKIP-LARGE {package.get('name')} {size} bytes")
                    continue
            payload, size = download(str(package["download_url"]))
            digest = hashlib.sha256(payload).hexdigest()
            if expected and digest != expected:
                raise ValueError(f"sha256 mismatch upstream: {digest}")
            asset = upload(release_id, name, payload)
            if int(asset.get("size") or 0) != size or not verified_asset(asset, digest):
                raise ValueError("uploaded asset failed verification; retained for manual review")
            verified.add(name)
            entries[name] = record(package, asset, name)
            uploaded.append(name)
            by_name[name] = asset
            print(f"ARCHIVED {name} {size} bytes")
        except (urllib.error.URLError, OSError, ValueError, RuntimeError, http.client.HTTPException) as exc:
            errors.append(f"{package.get('name')}: {type(exc).__name__}: {exc}")
            print(f"FAIL {package.get('name')}: {exc}", file=sys.stderr)

    assets = paged(f"{API}/repos/{REPO}/releases/{release_id}/assets")
    protected = {asset_name(p) for p in packages}
    # Also protect links from the previously published mirror until a new
    # successful mirror has been committed; do not prune on a partial run.
    if MIRROR.is_file():
        prior = json.loads(MIRROR.read_text(encoding="utf-8"))
        protected.update(asset_name(p) for p in prior.get("packages", []))
    pruned = prune(assets, protected) if not errors else []
    for item in pruned:
        entries.pop(str(item.get("name")), None)

    live = {str(a.get("name")): a for a in paged(f"{API}/repos/{REPO}/releases/{release_id}/assets")}
    entries = {name: entry for name, entry in entries.items() if name in live}
    mirrored = []
    for package in catalog.get("packages", []):
        if not isinstance(package, dict):
            continue
        name = asset_name(package)
        asset = live.get(name)
        if asset is None or name not in verified or package.get("local_only") or package.get("member"):
            continue
        clone = dict(package)
        clone["download_url"] = str(asset.get("browser_download_url"))
        clone["backup_url"] = str(asset.get("browser_download_url"))
        mirrored.append(clone)

    write_json(MANIFEST, {
        "schema_version": 1,
        "updated_at": now(),
        "archive_repo": REPO,
        "release_tag": TAG,
        "release_url": f"https://github.com/{REPO}/releases/tag/{TAG}",
        "max_bytes": MAX_BYTES,
        "max_assets": MAX_ASSETS,
        "max_asset_bytes": MAX_ASSET_BYTES,
        "keep_versions": KEEP_VERSIONS,
        "total_bytes": sum(int(e.get("size") or 0) for e in entries.values()),
        "cached_count": len(entries),
        "catalog_count": len(packages),
        "uploaded_now": uploaded,
        "skipped_large": skipped_large,
        "pruned": [a.get("name") for a in pruned],
        "failures": errors,
        "nros": dict(sorted(entries.items())),
    })
    # Do not replace a known-good public mirror with an incomplete snapshot.
    # Record partial failures in the manifest; retry on the next scheduled run.
    if not errors or not MIRROR.is_file():
        write_json(MIRROR, {
            "schema_version": 1,
            "catalog_version": "backup-mirror-1.0",
            "updated_at": now(),
            "count": len(mirrored),
            "description": ("SW2 Store mirror backed by this repository's release assets. "
                            "Use it when an upstream .nro link no longer works."),
            "packages": mirrored,
        })
    if errors:
        print("PARTIAL: previous mirror retained when present; pruning disabled", file=sys.stderr)
    write_json(CACHE, {"source": CATALOG_URL, "fetched_at": now(),
                       "sha256": catalog_hash(catalog), "catalog": catalog})
    print(f"CACHED {len(entries)} nros, mirrored={len(mirrored)}, uploaded={len(uploaded)}, "
          f"pruned={len(pruned)}")
    expected = len(packages) - len(skipped_large)
    missing = expected - len(mirrored)
    if missing:
        print(f"WARNING {missing} catalog packages are not archived (see failures)",
              file=sys.stderr)
    # Individual download failures are recorded in the manifest; they must not fail
    # the job, otherwise the manifest would never be committed.
    return 0


def record(package: dict, asset: dict, name: str) -> dict:
    return {
        "asset_name": name,
        "name": str(package.get("name") or ""),
        "version": str(package.get("version") or ""),
        "sha256": str(package.get("sha256") or "").lower(),
        "size": int(asset.get("size") or 0),
        "published": int(package.get("published") or 0),
        "source_url": str(package.get("download_url") or ""),
        "backup_url": str(asset.get("browser_download_url") or ""),
        "created_at": str(asset.get("created_at") or ""),
        "download_count": int(asset.get("download_count") or 0),
    }


def probe_size(url: str) -> int:
    request = urllib.request.Request(url, method="HEAD", headers=UA)
    with urllib.request.urlopen(request, timeout=90) as response:
        return int(response.headers.get("Content-Length") or 0)


def total_bytes(items: list[dict]) -> int:
    return sum(int(item.get("size") or 0) for item in items)


def delete_asset(asset: dict) -> None:
    api("DELETE", f"{API}/repos/{REPO}/releases/assets/{int(asset['id'])}")


def prune(assets: list[dict], protected: set[str]) -> list[dict]:
    """Keep only the newest KEEP_VERSIONS versions per app, then honour the size cap.

    Current catalog versions are deleted last; older versions go first.
    """
    removed: list[dict] = []
    groups: dict[str, dict[str, list[dict]]] = {}
    for asset in assets:
        parts = str(asset.get("name") or "").split("__")
        app = parts[0] or "unknown"
        version = parts[1] if len(parts) > 1 else ""
        groups.setdefault(app, {}).setdefault(version, []).append(asset)

    for app, versions in groups.items():
        ordered = sorted(
            versions.items(),
            key=lambda item: max(str(a.get("created_at") or "") for a in item[1]),
            reverse=True,
        )
        for version, group in ordered[KEEP_VERSIONS:]:
            for asset in group:
                if str(asset.get("name")) in protected:
                    continue
                delete_asset(asset)
                removed.append(asset)
                print(f"PRUNED old version {app} {version} -> {asset.get('name')}")

    removed_ids = {id(a) for a in removed}
    remaining = [a for a in assets if id(a) not in removed_ids]
    while remaining and (total_bytes(remaining) > MAX_BYTES or len(remaining) > MAX_ASSETS):
        remaining.sort(key=lambda a: str(a.get("created_at") or ""))
        victim = next((a for a in remaining if str(a.get("name")) not in protected), None)
        if victim is None:
            print("WARNING: archive is over its cap and only current versions are left",
                  file=sys.stderr)
            break
        delete_asset(victim)
        remaining.remove(victim)
        removed.append(victim)
        print(f"PRUNED over cap {victim.get('name')} ({victim.get('size')} bytes)")
    return removed


def write_json(path: Path, data: dict) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")
    os.replace(temp, path)


if __name__ == "__main__":
    sys.exit(main())
