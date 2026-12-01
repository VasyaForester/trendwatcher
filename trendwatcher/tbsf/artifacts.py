"""Статическая проверка артефактов. Код из репозиториев не запускается.

Статусы: verified, failed, unavailable, unknown, absent.
Сетевая ошибка и лимит API — unknown, не «артефактов нет».
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..config import DATA_DIR

_REPO_RX = re.compile(r"https?://github\.com/([\w.\-]+)/([\w.\-]+)", re.I)
_CACHE = DATA_DIR / "artifact_cache"
_UA = "TrendWatcher-TBSF/4.0 (static artifact check; no code execution)"

_CODE = {".py", ".ipynb", ".js", ".ts", ".go", ".rs"}
_DEPS = {
    "requirements.txt",
    "pyproject.toml",
    "poetry.lock",
    "pipfile",
    "package-lock.json",
    "environment.yml",
    "setup.py",
}
_DOCKER = {"dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml"}
_README = {"readme.md", "readme.rst", "readme.txt", "readme"}
_DATA = {".jsonl", ".csv", ".parquet", ".json"}


@dataclass
class ArtifactCheck:
    url: str = ""
    status: str = "absent"
    files: list[str] = field(default_factory=list)
    has_code: bool = False
    has_readme: bool = False
    has_deps: bool = False
    has_docker: bool = False
    has_tests: bool = False
    has_data: bool = False
    license: str | None = None
    error: str | None = None
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def github_urls(text: str) -> list[str]:
    found: list[str] = []
    for owner, repo in _REPO_RX.findall(text or ""):
        repo = repo.removesuffix(".git")
        url = f"https://github.com/{owner}/{repo}"
        if url not in found:
            found.append(url)
    return found


def _names(files: list[str]) -> ArtifactCheck:
    low = [f.lower().strip("/") for f in files]
    bases = [Path(f).name.lower() for f in low]
    check = ArtifactCheck(files=files, status="verified")
    check.has_code = any(Path(f).suffix.lower() in _CODE or f.endswith(".py") for f in low)
    check.has_readme = any(b in _README for b in bases)
    check.has_deps = any(b in _DEPS for b in bases)
    check.has_docker = any(b in _DOCKER or b.startswith("dockerfile") for b in bases)
    check.has_tests = any("test" in b for b in bases)
    check.has_data = any(Path(f).suffix.lower() in _DATA or "/data/" in f"/{f}" for f in low)
    return check


def inspect_files(url: str, files: list[str], *, license_name: str | None = None) -> ArtifactCheck:
    check = _names(files)
    check.url = url
    check.license = license_name
    check.evidence = [f"{url}:{name}" for name in files[:8]]
    return check


def _cache_path(owner: str, repo: str) -> Path:
    return _CACHE / f"{owner}__{repo}.json"


def _read_cache(owner: str, repo: str) -> dict | None:
    path = _cache_path(owner, repo)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _write_cache(owner: str, repo: str, payload: dict) -> None:
    _CACHE.mkdir(parents=True, exist_ok=True)
    _cache_path(owner, repo).write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def _get_json(url: str, opener) -> tuple[int, dict | list | None]:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/vnd.github+json"})
    try:
        with opener.open(req, timeout=12) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return getattr(resp, "status", 200), json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ConnectionError(str(exc)) from exc


def probe_github(url: str, *, opener=None, use_cache: bool = True) -> ArtifactCheck:
    """Метаданные GitHub API. Не клонирует репозиторий и не запускает код."""
    match = _REPO_RX.search(url or "")
    if not match:
        return ArtifactCheck(url=url, status="unknown", error="not a github url")
    owner, repo = match.group(1), match.group(2).removesuffix(".git")
    if use_cache:
        cached = _read_cache(owner, repo)
        if cached:
            return ArtifactCheck(**cached)
    opener = opener or urllib.request.build_opener()
    try:
        code, meta = _get_json(f"https://api.github.com/repos/{owner}/{repo}", opener)
    except ConnectionError as exc:
        return ArtifactCheck(url=url, status="unknown", error=str(exc)[:180])
    if code == 404:
        failed = ArtifactCheck(url=url, status="failed", error="github 404")
        if use_cache:
            _write_cache(owner, repo, failed.to_dict())
        return failed
    if code in {403, 429} or not isinstance(meta, dict):
        return ArtifactCheck(url=url, status="unknown", error=f"github http {code}")
    try:
        tree_code, tree = _get_json(
            f"https://api.github.com/repos/{owner}/{repo}/contents/", opener
        )
    except ConnectionError as exc:
        return ArtifactCheck(url=url, status="unknown", error=str(exc)[:180])
    files: list[str] = []
    if tree_code == 200 and isinstance(tree, list):
        files = [str(item.get("path") or item.get("name") or "") for item in tree]
    languages = meta.get("language")
    check = inspect_files(url, files, license_name=(meta.get("license") or {}).get("spdx_id"))
    if languages and not check.has_code:
        check.has_code = True
        check.evidence.append(f"language:{languages}")
    if use_cache and check.status in {"verified", "failed"}:
        _write_cache(owner, repo, check.to_dict())
    return check


def lookup_artifacts(text: str, *, network: bool = False, opener=None) -> ArtifactCheck:
    urls = github_urls(text)
    if not urls:
        return ArtifactCheck(status="absent")
    url = urls[0]
    if not network:
        return ArtifactCheck(url=url, status="unknown", error="not checked")
    return probe_github(url, opener=opener)
