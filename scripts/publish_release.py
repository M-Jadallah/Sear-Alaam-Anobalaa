"""Publish verified images, then fast-forward production with an immutable manifest."""
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request

OWNER = "M-Jadallah"
OWNER_LOWER = OWNER.lower()
REPO_FULL_NAME = "M-Jadallah/Sear-Alaam-Anobalaa"
PACKAGE_NAMES = {
    "api": "sear-alaam-anobalaa-api",
    "web": "sear-alaam-anobalaa-web",
}
ALLOWED_PACKAGES = frozenset(PACKAGE_NAMES.values())
RELEASE_COMPOSE_TEMPLATE = Path("deploy/docker-compose.release.yml")
PUBLISHED_COMPOSE = Path("docker-compose.yml")
EXPECTED_PLACEHOLDER_COUNTS = {"api": 3, "web": 1}
MANIFEST_ACCEPT = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, capture_output=True, **kwargs).stdout.strip()


def github(path, method="GET"):
    req = urllib.request.Request(
        "https://api.github.com/" + path,
        method=method,
        headers={
            "Authorization": "Bearer " + os.environ["GH_TOKEN"],
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "siyar-release",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        return None if response.status == 204 else json.load(response)


def _package_ownership_error(package, details):
    """Validate strict allowlist ownership for both linked and unlinked private packages."""
    if package not in ALLOWED_PACKAGES:
        return "Package is outside the release allowlist: " + package
    if details.get("visibility") != "private":
        return "Refusing to publish to a non-private package: " + package
    name = details.get("name")
    if name is not None and name != package:
        return f"Unexpected package name {name!r} for {package}"
    owner_login = (details.get("owner") or {}).get("login")
    if owner_login is not None and owner_login.lower() != OWNER_LOWER:
        return f"Package {package} is owned by unexpected account: {owner_login}"
    repo_name = (details.get("repository") or {}).get("full_name")
    if repo_name is not None and repo_name.lower() != REPO_FULL_NAME.lower():
        return f"Refusing package {package} linked to another repository: {repo_name}"
    return None


def require_private_packages():
    for kind in ("api", "web"):
        package = PACKAGE_NAMES[kind]
        try:
            details = github(f"users/{OWNER}/packages/container/" + package)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise RuntimeError("A private GHCR package must exist before uploading application data: " + package) from error
            raise
        failure = _package_ownership_error(package, details)
        if failure:
            raise RuntimeError(failure)


def verify_anonymous_pull_denied(kind, reference):
    """Confirm GHCR denies anonymous pull (401/403) for a published tag or digest."""
    package = PACKAGE_NAMES[kind]
    scope = urllib.parse.quote(f"repository:{OWNER_LOWER}/{package}:pull", safe=":")
    token_req = urllib.request.Request(
        f"https://ghcr.io/token?service=ghcr.io&scope={scope}",
        headers={"User-Agent": "siyar-release-privacy-check"},
    )
    try:
        with urllib.request.urlopen(token_req, timeout=30) as response:
            token = json.load(response).get("token")
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            return {"package": package, "reference": reference, "anonymous_status": error.code, "stage": "token"}
        raise
    if not token:
        raise RuntimeError(f"Unexpected empty anonymous GHCR token response for {package}")
    manifest_req = urllib.request.Request(
        f"https://ghcr.io/v2/{OWNER_LOWER}/{package}/manifests/{reference}",
        method="HEAD",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": MANIFEST_ACCEPT,
            "User-Agent": "siyar-release-privacy-check",
        },
    )
    try:
        with urllib.request.urlopen(manifest_req, timeout=30) as response:
            raise RuntimeError(
                f"Refusing release: anonymous GHCR pull succeeded for {package} ({reference}) with HTTP {response.status}"
            )
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            return {"package": package, "reference": reference, "anonymous_status": error.code, "stage": "manifest"}
        raise


def render_release_compose(template_text, images):
    """Replace all flattened :unreleased placeholders with immutable image digests."""
    text = template_text
    for kind in ("api", "web"):
        placeholder = f"ghcr.io/{OWNER_LOWER}/{PACKAGE_NAMES[kind]}:unreleased"
        count = text.count(placeholder)
        expected = EXPECTED_PLACEHOLDER_COUNTS[kind]
        if count < expected:
            raise ValueError(
                f"Compose release placeholder count for {kind} is {count}; expected at least {expected}"
            )
        text = text.replace(placeholder, images[kind])
    if ":unreleased" in text:
        raise ValueError("Rendered release compose still contains an :unreleased placeholder")
    return text


def prune_images(images, previous):
    """Delete only this repository's SHA tags, retaining the two deployed releases."""
    deleted = []
    for kind in ("api", "web"):
        package = PACKAGE_NAMES[kind]
        path = f"users/{OWNER}/packages/container/" + package
        details = github(path)
        if _package_ownership_error(package, details) is not None:
            continue
        keep = {images[kind].split("@", 1)[1]}
        if previous.get(kind):
            keep.add(previous[kind].split("@", 1)[1])
        for version in github(path + "/versions?per_page=100"):
            tags = version.get("metadata", {}).get("container", {}).get("tags", [])
            if version["name"] in keep or not tags or not all(re.fullmatch(r"sha-[a-f0-9]{40}", tag) for tag in tags):
                continue
            github(path + "/versions/" + str(int(version["id"])), "DELETE")
            deleted.append({"package": package, "id": version["id"]})
    return deleted


def main():
    sha = os.environ["RELEASE_SHA"]
    if not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("Invalid source revision")
    if not RELEASE_COMPOSE_TEMPLATE.is_file():
        raise FileNotFoundError(f"Release compose template missing: {RELEASE_COMPOSE_TEMPLATE}")
    template_text = RELEASE_COMPOSE_TEMPLATE.read_text(encoding="utf-8")
    # Fail fast before pushing images if release template placeholders are broken.
    render_release_compose(
        template_text,
        {kind: f"ghcr.io/{OWNER_LOWER}/{PACKAGE_NAMES[kind]}@sha256:" + "0" * 64 for kind in ("api", "web")},
    )
    run("git", "fetch", "origin", "main")
    if run("git", "rev-parse", "origin/main") != sha or run("git", "rev-parse", "HEAD") != sha:
        raise RuntimeError("A newer source revision exists; release the latest verified main commit.")
    evaluation = json.loads(Path("deploy/test-output/semantic-evaluation.json").read_text(encoding="utf-8"))
    if evaluation.get("goals", {}).get("descriptive_hit_at_10_at_least_80_percent") is not True:
        raise RuntimeError("Retrieval release gate failed")
    container_qa = json.loads(Path("deploy/test-output/container-qa.json").read_text(encoding="utf-8"))
    if (container_qa["stack_peak_mib"] > 1229 or container_qa["cgroup_peak_sum_mib"] > 1229
            or container_qa["runtime_probe"]["warm_p95_seconds"] > 30
            or container_qa.get("recreate_and_restore") != "passed"):
        raise RuntimeError("Container acceptance gate failed")
    if any(item["events"].get(event, 0) for item in container_qa["cgroups"].values() for event in ("oom", "oom_kill", "oom_group_kill")):
        raise RuntimeError("A process was OOM-killed in the tested container group")
    for kind in ("api", "web"):
        image = f"ghcr.io/{OWNER_LOWER}/{PACKAGE_NAMES[kind]}:sha-" + sha
        if container_qa["image_ids"][kind] != run("docker", "image", "inspect", image, "--format", "{{.Id}}"):
            raise RuntimeError("The image differs from the container tested by QA")
    require_private_packages()
    images = {}
    for kind in ("api", "web"):
        name = f"ghcr.io/{OWNER_LOWER}/{PACKAGE_NAMES[kind]}"
        image = name + ":sha-" + sha
        run("docker", "push", image)
        digests = json.loads(run("docker", "image", "inspect", image, "--format", "{{json .RepoDigests}}"))
        immutable = next(value for value in digests if value.startswith(name + "@sha256:"))
        images[kind] = immutable
    require_private_packages()
    anonymous_checks = {}
    for kind in ("api", "web"):
        digest = images[kind].split("@", 1)[1]
        anonymous_checks[kind] = {
            "tag": verify_anonymous_pull_denied(kind, "sha-" + sha),
            "digest": verify_anonymous_pull_denied(kind, digest),
        }
    rendered_compose = render_release_compose(template_text, images)
    PUBLISHED_COMPOSE.write_text(rendered_compose, encoding="utf-8")
    release = {
        "source_commit": sha,
        "compose_template": str(RELEASE_COMPOSE_TEMPLATE).replace("\\", "/"),
        "images": images,
        "anonymous_pull_verification": anonymous_checks,
        "semantic_evaluation": evaluation,
        "container_qa": container_qa,
    }
    Path("deploy/release.json").write_text(json.dumps(release, indent=2) + "\n", encoding="utf-8")
    run("git", "config", "user.name", "siyar-release[bot]")
    run("git", "config", "user.email", "siyar-release@users.noreply.github.com")
    # A two-parent commit keeps production fast-forward-only while deploying
    # exactly this tested main tree. No rebase, reset, or force-push of remote history.
    run("git", "add", "docker-compose.yml", "deploy/release.json")
    tree = run("git", "write-tree")
    run("git", "fetch", "origin")
    previous = subprocess.run(["git", "rev-parse", "--verify", "origin/production"], text=True, capture_output=True)
    previous_images = {}
    if previous.returncode == 0:
        previous_images = json.loads(run("git", "show", "origin/production:deploy/release.json"))["images"]
    command = ["git", "commit-tree", tree, "-p", sha]
    if previous.returncode == 0:
        command += ["-p", previous.stdout.strip()]
    commit = run(*command, input="Deploy verified release " + sha + "\n")
    run("git", "push", "origin", commit + ":refs/heads/production")
    try:
        release["registry_cleanup"] = prune_images(images, previous_images)
    except Exception as error:
        # Retaining extra images is preferable to failing an already-published
        # release or deleting unrelated versions with uncertain permissions.
        release["registry_cleanup_warning"] = str(error)
    Path("deploy/test-output/published-release.json").write_text(json.dumps(release, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(release))


if __name__ == "__main__":
    main()
