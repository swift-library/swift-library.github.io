#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 WITH Swift-exception
"""Shared inputs for the catalog, documentation builder, and site checks."""

import base64
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
SEMVER_TAG = re.compile(
    r"^v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)


class SiteError(RuntimeError):
    pass


def server_url(env=None):
    source = os.environ if env is None else env
    return source.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")


def api_url(env=None):
    source = os.environ if env is None else env
    if value := source.get("GITHUB_API_URL"):
        return value.rstrip("/")
    host = urlsplit(server_url(source)).netloc
    return "https://api.github.com" if host == "github.com" else f"{server_url(source)}/api/v3"


def raw_asset_url(organization, repository, ref, path, env=None):
    base = server_url(env)
    if urlsplit(base).netloc == "github.com":
        return f"https://raw.githubusercontent.com/{organization}/{repository}/{ref}/{path}"
    return f"{base}/{organization}/{repository}/raw/{ref}/{path}"


def slugify(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def semver_sort_key(tag_name):
    match = SEMVER_TAG.fullmatch(tag_name)
    if not match:
        return None
    major, minor, patch = int(match[1]), int(match[2]), int(match[3])
    prerelease = match[4]
    if prerelease is None:
        return (major, minor, patch, 1, ())
    identifiers = []
    for part in prerelease.split("."):
        if part.isdigit():
            identifiers.append((0, int(part), ""))
        else:
            identifiers.append((1, 0, part))
    return (major, minor, patch, 0, tuple(identifiers))


def parse_tag_version(tag_name):
    return semver_sort_key(tag_name)


def infer_install_kind(entry, has_package_manifest=False):
    if entry.get("install"):
        return entry["install"]
    name = entry["name"]
    if name == "homebrew-tap":
        return "tap"
    if name == "swift-sh":
        return "homebrew"
    if entry.get("kind") == "library" or has_package_manifest:
        return "swift-package"
    return "git"


def derive_configuration(profile, api=None, repositories=None, *, env=None):
    """Derive website configuration directly from the instance's .github/profile/catalog.json."""
    organization = profile["organization"]["login"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", organization):
        raise SiteError("Invalid organization login")
    site_repo = (os.environ if env is None else env).get("GITHUB_REPOSITORY", f"{organization}/{organization}.github.io").split("/")[-1]
    site_url = (profile.get("website") or f"https://{organization}.github.io/").rstrip("/") + "/"
    default_logo = raw_asset_url(organization, ".github", "master", "Documentation/Assets/Logo.svg", env=env)
    org_logo = profile.get("mark") or default_logo
    groups = []
    seen = set()
    repositories = repositories or {}
    for group in profile["groups"]:
        group_projects = []
        for entry in group["repositories"]:
            repo_name = entry["name"]
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", repo_name):
                raise SiteError("Invalid repository name")
            if repo_name in seen:
                raise SiteError("profile/catalog.json contains duplicate repositories")
            seen.add(repo_name)
            doc_config = {"kind": "readme"}
            has_package = False
            if api is not None and repo_name in repositories:
                ref = repositories[repo_name].get("default_branch", "master")
                pkg_cfg = api.optional_json(organization, repo_name, ".github/swift-package.json", ref)
                if isinstance(pkg_cfg, dict):
                    has_package = True
                    if isinstance(pkg_cfg.get("docs"), dict) and pkg_cfg["docs"].get("targets"):
                        doc_config = {
                            "kind": "docc",
                            "targets": pkg_cfg["docs"]["targets"],
                            **({"traits": pkg_cfg["docs"]["traits"]} if pkg_cfg["docs"].get("traits") is not None else {}),
                        }
            logo_entry = {}
            icon_url = entry.get("icon", "")
            if f"/{repo_name}/" in icon_url:
                logo_entry["logo_path"] = "Documentation/Assets/Logo.svg"
            else:
                logo_entry["logo_url"] = icon_url or raw_asset_url(organization, ".github", "HEAD", "Documentation/Assets/Logo.png", env=env)
            group_projects.append({
                "repository": repo_name,
                **logo_entry,
                "documentation": doc_config,
                "install": infer_install_kind(entry, has_package_manifest=has_package),
            })
        groups.append({
            "id": slugify(group["title"]),
            "name": group["title"],
            "projects": group_projects,
        })
    return {
        "organization": organization,
        "site_repository": site_repo,
        "site_url": site_url,
        "organization_logo": org_logo,
        "groups": groups,
    }


def configuration(api=None, repositories=None, profile_source=None, *, env=None):
    local_projects = ROOT / "projects.json"
    if profile_source is not None:
        profile = json.loads(Path(profile_source).read_text())
        return derive_configuration(profile, api, repositories, env=env)
    if api is not None and repositories and ".github" in repositories:
        org = (os.environ if env is None else env).get("GITHUB_REPOSITORY", "swift-library/swift-library.github.io").split("/")[0]
        content = api.text_file(org, ".github", "profile/catalog.json", repositories[".github"]["default_branch"])
        return derive_configuration(json.loads(content), api, repositories, env=env)
    if local_projects.is_file():
        config = json.loads(local_projects.read_text())
        names = [p["repository"] for g in config["groups"] for p in g["projects"]]
        if len(names) != len(set(names)):
            raise SiteError("projects.json contains duplicate repositories")
        for repository in names:
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", repository):
                raise SiteError("Invalid repository name")
        for project in projects(config):
            if project["documentation"]["kind"] not in {"docc", "readme"}:
                raise SiteError("Invalid documentation kind")
        return config
    raise SiteError("No profile/catalog.json source available to derive website configuration")


def projects(config):
    return [project for group in config["groups"] for project in group["projects"]]


def validate_navigation(navigation):
    if not isinstance(navigation, dict) or set(navigation) != {"documentation", "contributing", "security", "support"}:
        raise SiteError("Organization navigation needs documentation, contributing, security and support links")
    for link in navigation.values():
        if (not isinstance(link, dict)
                or any(not isinstance(link.get(key), str) or not link[key].strip() for key in ("label", "url"))):
            raise SiteError("Organization navigation links need a label and URL")
        url = urlsplit(link["url"])
        if url.scheme != "https" or not url.netloc:
            raise SiteError("Organization navigation links need an absolute HTTPS URL")
    return navigation


def profile_presentation(config, profile):
    expected = [(group["title"], [item["name"] for item in group["repositories"]])
                for group in profile["groups"]]
    actual = [(group["name"], [item["repository"] for item in group["projects"]])
              for group in config["groups"]]
    if profile["organization"]["login"] != config["organization"]:
        raise SiteError("Organization login must match the configured organization")
    if expected != actual:
        raise SiteError("Website catalog groups and order must match the organization profile")
    if not all(isinstance(profile.get(key), str) and profile[key].strip()
               for key in ["promise", "secondary", "description"]):
        raise SiteError("Organization profile needs promise, secondary line and description")
    if profile["promise"] != profile["description"]:
        raise SiteError("Organization heading and description must use the same promise")
    return {key: profile[key] for key in ("promise", "secondary", "description")} | {
        "navigation": validate_navigation(profile["navigation"])}


def load_presentation(config, api, repositories, source=None):
    content = (source.read_text() if source else
               api.text_file(config["organization"], ".github", "profile/catalog.json",
                             repositories[".github"]["default_branch"]))
    return profile_presentation(config, json.loads(content))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


class GitHub:
    def __init__(self, *, env=None):
        source = os.environ if env is None else env
        self.base_server_url = server_url(source)
        self.base_api_url = api_url(source)
        host = urlsplit(self.base_server_url).netloc
        self.token = (
            (source.get("GH_ENTERPRISE_TOKEN") if host != "github.com" else None)
            or source.get("GH_TOKEN")
            or source.get("GITHUB_TOKEN")
        )
        if not self.token:
            try:
                cmd = ["gh", "auth", "token"]
                if host and host != "github.com":
                    cmd += ["--hostname", host]
                result = subprocess.run(cmd, capture_output=True, text=True, check=False)
                if result.returncode == 0:
                    self.token = result.stdout.strip()
            except FileNotFoundError:
                pass

    def headers(self):
        hdrs = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "swift-library-site",
        }
        if self.token:
            hdrs["Authorization"] = "Bearer " + self.token
        return hdrs

    def get(self, endpoint, missing=False):
        request = Request(self.base_api_url + "/" + endpoint.lstrip("/"), headers=self.headers())
        try:
            with urlopen(request, timeout=60) as response:
                return json.load(response), response.headers
        except HTTPError as error:
            if missing and error.code == 404:
                return None, {}
            raise SiteError(f"GitHub API {endpoint}: HTTP {error.code}") from None
        except URLError as error:
            raise SiteError(f"GitHub API {endpoint}: {error.reason}") from None

    def pages(self, endpoint):
        page = 1
        while True:
            separator = "&" if "?" in endpoint else "?"
            values, headers = self.get(f"{endpoint}{separator}per_page=100&page={page}")
            if not isinstance(values, list):
                raise SiteError(f"GitHub API {endpoint}: expected a list")
            yield from values
            if 'rel="next"' not in headers.get("Link", ""):
                break
            page += 1

    def public_repositories(self, organization):
        return {
            repo["name"]: repo
            for repo in self.pages(f"orgs/{organization}/repos?type=public")
            if not repo["fork"] and not repo["private"]
        }

    def bytes_file(self, organization, repository, path, ref):
        endpoint = f"repos/{organization}/{repository}/contents/{quote(path)}?ref={quote(ref, safe='')}"
        value, _ = self.get(endpoint)
        if value.get("encoding") != "base64":
            raise SiteError(f"Expected file content for {repository}/{path}")
        return base64.b64decode(value["content"])

    def text_file(self, organization, repository, path, ref):
        return self.bytes_file(organization, repository, path, ref).decode("utf-8")

    def optional_json(self, organization, repository, path, ref):
        endpoint = f"repos/{organization}/{repository}/contents/{quote(path)}?ref={quote(ref, safe='')}"
        value, _ = self.get(endpoint, missing=True)
        if not value or value.get("encoding") != "base64":
            return None
        try:
            return json.loads(base64.b64decode(value["content"]).decode("utf-8"))
        except ValueError:
            return None


def latest_tag(api, organization, repository):
    """Return the highest SemVer tag (supporting both X.Y.Z and historical vX.Y.Z)."""
    tags = list(api.pages(f"repos/{organization}/{repository}/tags"))
    semver_tags = []
    for tag in tags:
        key = semver_sort_key(tag.get("name", ""))
        if key is not None:
            semver_tags.append((key, tag))
    if semver_tags:
        return max(semver_tags, key=lambda item: item[0])[1]
    return tags[0] if tags else None


def latest_release(api, organization, repository):
    published = [release for release in api.pages(f"repos/{organization}/{repository}/releases")
                 if not release.get("draft")]
    if not published:
        return None
    semver_releases = []
    for release in published:
        key = semver_sort_key(release.get("tag_name", ""))
        if key is not None:
            semver_releases.append((key, release))
    if semver_releases:
        return max(semver_releases, key=lambda item: item[0])[1]
    return published[0]


def readme_url(api, organization, repo):
    value, _ = api.get(f"repos/{organization}/{repo['name']}/readme", missing=True)
    return value["html_url"] if value else repo["html_url"]


def contributor_names(api, organization, repositories):
    names = set()
    for repository in sorted(repositories):
        repo = repositories[repository]
        if repo["size"] == 0:
            continue
        endpoint = f"repos/{organization}/{repository}/commits?sha={quote(repo['default_branch'], safe='')}"
        for commit in api.pages(endpoint):
            account = commit.get("author") or {}
            author = commit["commit"].get("author") or {}
            name = " ".join((author.get("name") or account.get("login") or "").split())
            identity = " ".join([name, account.get("login", ""), author.get("email", "")])
            if account.get("type") == "Bot" or re.search(r"\[bot\]|\bbot\b", identity, re.I):
                continue
            if not name or "@" in name or "<" in name or ">" in name:
                continue
            names.add(name)
    return sorted(names, key=lambda value: (value.casefold(), value))


def write_contributors(path, names):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(names) + "\n")
