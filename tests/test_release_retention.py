from io import BytesIO
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest
import yaml

from scripts import container_qa
from scripts import publish_release as release

ROOT = Path(__file__).resolve().parents[1]


class _FakeHTTPResponse:
    def __init__(self, status=200, payload=None):
        self.status = status
        self._stream = BytesIO(json.dumps(payload).encode("utf-8") if payload is not None else b"")

    def read(self, *args, **kwargs):
        return self._stream.read(*args, **kwargs)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_release_refuses_public_registry_before_upload(monkeypatch):
    monkeypatch.setattr(release, "github", lambda path: {"visibility": "public"})
    with pytest.raises(RuntimeError, match="non-private"):
        release.require_private_packages()


def test_release_refuses_uninitialized_packages_before_any_application_upload(monkeypatch):
    def missing(path):
        raise HTTPError("https://api.github.com/" + path, 404, "Not found", {}, None)
    monkeypatch.setattr(release, "github", missing)
    with pytest.raises(RuntimeError, match="must exist before uploading"):
        release.require_private_packages()


def test_registry_authorization_errors_are_not_treated_as_missing(monkeypatch):
    def forbidden(path):
        raise HTTPError("https://api.github.com/" + path, 403, "Forbidden", {}, None)
    monkeypatch.setattr(release, "github", forbidden)
    with pytest.raises(HTTPError):
        release.require_private_packages()


def test_registry_cleanup_keeps_current_previous_and_nonrelease_tags(monkeypatch):
    deleted = []
    def github(path, method="GET"):
        if method == "DELETE":
            deleted.append(path)
            return None
        if "/versions?" in path:
            return [{"id": i, "name": digest, "metadata": {"container": {"tags": tags}}} for i, digest, tags in [
                (1, "sha256:current", ["sha-" + "1" * 40]),
                (2, "sha256:previous", ["sha-" + "2" * 40]),
                (3, "sha256:older", ["sha-" + "3" * 40]),
                (4, "sha256:operator", ["manual-retain"]),
                (5, "sha256:untagged", []),
            ]]
        return {"visibility": "private", "repository": {"full_name": "M-Jadallah/Sear-Alaam-Anobalaa"}}
    monkeypatch.setattr(release, "github", github)
    images = {kind: "ghcr.io/example/" + kind + "@sha256:current" for kind in ("api", "web")}
    previous = {kind: "ghcr.io/example/" + kind + "@sha256:previous" for kind in ("api", "web")}
    assert len(release.prune_images(images, previous)) == 2
    assert all(path.endswith("/versions/3") for path in deleted)


def test_registry_cleanup_refuses_unverified_repository_ownership(monkeypatch):
    calls = []
    def github(path, method="GET"):
        calls.append((path, method))
        return {"visibility": "private", "repository": {"full_name": "someone/another-project"}}
    monkeypatch.setattr(release, "github", github)
    assert release.prune_images({"api": "api@sha256:current", "web": "web@sha256:current"}, {}) == []
    assert all(method == "GET" for _, method in calls)


def test_unlinked_private_packages_within_allowlist_pass_privacy_and_prune_gates(monkeypatch):
    deleted = []

    def github(path, method="GET"):
        if method == "DELETE":
            deleted.append(path)
            return None
        package = path.split("/packages/container/", 1)[1].split("/", 1)[0]
        if "/versions?" in path:
            return [
                {"id": 10, "name": "sha256:current", "metadata": {"container": {"tags": ["sha-" + "a" * 40]}}},
                {"id": 11, "name": "sha256:stale", "metadata": {"container": {"tags": ["sha-" + "b" * 40]}}},
            ]
        return {
            "name": package,
            "visibility": "private",
            "owner": {"login": "M-Jadallah"},
            "repository": None,
        }

    monkeypatch.setattr(release, "github", github)
    release.require_private_packages()
    images = {kind: f"ghcr.io/m-jadallah/sear-alaam-anobalaa-{kind}@sha256:current" for kind in ("api", "web")}
    pruned = release.prune_images(images, {})
    assert len(pruned) == 2
    assert all(path.endswith("/versions/11") for path in deleted)


@pytest.mark.parametrize(
    ("details", "match"),
    [
        ({"visibility": "public", "owner": {"login": "M-Jadallah"}, "repository": None}, "non-private"),
        ({"visibility": "private", "owner": {"login": "other-user"}, "repository": None}, "unexpected account"),
        ({"visibility": "private", "name": "unrelated-pkg", "owner": {"login": "M-Jadallah"}, "repository": None}, "Unexpected package name"),
        ({"visibility": "private", "owner": {"login": "M-Jadallah"}, "repository": {"full_name": "someone/other"}}, "another repository"),
    ],
)
def test_require_private_packages_rejects_invalid_ownership_or_visibility(monkeypatch, details, match):
    monkeypatch.setattr(release, "github", lambda path: details)
    with pytest.raises(RuntimeError, match=match):
        release.require_private_packages()


@pytest.mark.parametrize("stage_status", [("token", 401), ("token", 403), ("manifest", 401), ("manifest", 403)])
def test_verify_anonymous_pull_denied_accepts_401_and_403(monkeypatch, stage_status):
    stage, code = stage_status

    def urlopen(req, timeout=30):
        if "ghcr.io/token" in req.full_url:
            if stage == "token":
                raise HTTPError(req.full_url, code, "Denied", {}, None)
            return _FakeHTTPResponse(200, {"token": "anon-token"})
        if stage == "manifest":
            raise HTTPError(req.full_url, code, "Denied", {}, None)
        return _FakeHTTPResponse(200)

    monkeypatch.setattr(release.urllib.request, "urlopen", urlopen)
    result = release.verify_anonymous_pull_denied("api", "sha-" + "1" * 40)
    assert result["anonymous_status"] == code
    assert result["stage"] == stage
    assert result["package"] == "sear-alaam-anobalaa-api"


def test_verify_anonymous_pull_denied_rejects_public_200_and_empty_token(monkeypatch):
    def public_urlopen(req, timeout=30):
        if "ghcr.io/token" in req.full_url:
            return _FakeHTTPResponse(200, {"token": "anon-token"})
        return _FakeHTTPResponse(200)

    monkeypatch.setattr(release.urllib.request, "urlopen", public_urlopen)
    with pytest.raises(RuntimeError, match="anonymous GHCR pull succeeded"):
        release.verify_anonymous_pull_denied("web", "sha256:" + "0" * 64)

    monkeypatch.setattr(release.urllib.request, "urlopen", lambda req, timeout=30: _FakeHTTPResponse(200, {}))
    with pytest.raises(RuntimeError, match="empty anonymous GHCR token"):
        release.verify_anonymous_pull_denied("api", "sha256:" + "0" * 64)


def test_release_compose_template_invariants_and_render_stamps_all_digests():
    template_path = ROOT / "deploy" / "docker-compose.release.yml"
    template_text = template_path.read_text(encoding="utf-8")
    assert ":?" not in template_text
    assert "traefik.http." not in template_text.lower()
    for line in template_text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        assert not stripped.startswith("x-")
        assert "<<:" not in stripped

    parsed = yaml.safe_load(template_text)
    assert "name" not in parsed
    services = parsed["services"]
    assert set(services) == {"init", "siyar-api", "web", "backup"}
    assert list(services)[0] == "web"
    assert "api" not in services
    assert services["init"]["exclude_from_hc"] is True
    for hc_service in ("web", "siyar-api", "backup"):
        assert "healthcheck" in services[hc_service]
    assert services["web"]["healthcheck"]["start_period"] == "15s"
    assert services["backup"]["healthcheck"]["test"] == ["CMD", "sh", "-c", "test -r /state/library.sqlite3 && test -w /backups"]
    for name, service in services.items():
        assert "build" not in service, f"Release template service {name} must not define build:"
        assert "image" in service
        if name == "web":
            assert service["networks"] == ["private", "coolify"]
            assert service["labels"] == ["traefik.docker.network=coolify"]
        else:
            assert service["networks"] == ["private"]
    assert parsed["networks"] == {"private": {"internal": True}, "coolify": {"external": True, "name": "coolify"}}
    assert template_text.count("ghcr.io/m-jadallah/sear-alaam-anobalaa-api:unreleased") == 3
    assert template_text.count("ghcr.io/m-jadallah/sear-alaam-anobalaa-web:unreleased") == 1

    images = {
        "api": "ghcr.io/m-jadallah/sear-alaam-anobalaa-api@sha256:" + "a" * 64,
        "web": "ghcr.io/m-jadallah/sear-alaam-anobalaa-web@sha256:" + "b" * 64,
    }
    rendered = release.render_release_compose(template_text, images)
    assert ":unreleased" not in rendered
    rendered_data = yaml.safe_load(rendered)
    for name in ("init", "siyar-api", "backup"):
        assert rendered_data["services"][name]["image"] == images["api"]
    assert rendered_data["services"]["web"]["image"] == images["web"]

    with pytest.raises(ValueError, match="placeholder count"):
        release.render_release_compose(
            template_text.replace("ghcr.io/m-jadallah/sear-alaam-anobalaa-api:unreleased", "other:tag", 1),
            images,
        )
    with pytest.raises(ValueError, match=":unreleased"):
        release.render_release_compose(template_text + "\n# stray:unreleased\n", images)


def test_container_qa_validate_root_compose_accepts_current_and_rejects_coolify_hazards(tmp_path):
    validated = container_qa.validate_root_compose(ROOT / "docker-compose.yml")
    assert set(validated["services"]) == {"init", "siyar-api", "web", "backup"}

    valid_base = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    parsed_base = yaml.safe_load(valid_base)

    reordered_data = dict(parsed_base)
    reordered_data["services"] = {
        "init": parsed_base["services"]["init"],
        "web": parsed_base["services"]["web"],
        "siyar-api": parsed_base["services"]["siyar-api"],
        "backup": parsed_base["services"]["backup"],
    }

    no_backup_hc = yaml.safe_load(valid_base)
    no_backup_hc["services"]["backup"].pop("healthcheck", None)

    no_init_exclude = yaml.safe_load(valid_base)
    no_init_exclude["services"]["init"].pop("exclude_from_hc", None)

    cases = [
        (valid_base + "\n# ghcr.io/x/y:unreleased\n", ":unreleased"),
        (valid_base.replace("${SIYAR_ADMIN_PASSWORD}", "${SIYAR_ADMIN_PASSWORD:?missing}"), ":\\?"),
        ("x-shared:\n  mem_limit: 64m\n" + valid_base, "extension block"),
        ("name: hardcoded\n" + valid_base, "top-level 'name:'"),
        (valid_base.replace("  siyar-api:\n", "  api:\n"), "missing required services"),
        (valid_base.replace("    build:\n      context: .\n      dockerfile: deploy/web.Dockerfile\n", ""), "build configuration"),
        (valid_base + "\nservices:\n  init:\n    <<: *common\n", "merge key"),
        (valid_base.replace("  init:\n", "  init: &init_anchor\n"), "anchor/alias"),
        (yaml.safe_dump(reordered_data, sort_keys=False), "must list 'web' first"),
        (yaml.safe_dump(no_backup_hc, sort_keys=False), "must define a healthcheck"),
        (yaml.safe_dump(no_init_exclude, sort_keys=False), "exclude_from_hc"),
    ]
    for index, (content, pattern) in enumerate(cases):
        bad_file = tmp_path / f"bad-{index}.yml"
        bad_file.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError, match=pattern):
            container_qa.validate_root_compose(bad_file)


def test_container_qa_build_qa_compose_strips_coolify_keys_and_isolates_siyar_api(tmp_path):
    origin = "https://custom.example.test:8443"
    spec = container_qa.build_qa_compose(
        ROOT / "deploy" / "docker-compose.release.yml",
        "siyar-qa-api:local",
        "siyar-qa-web:local",
        "siyar-qa-abc123",
        origin,
    )
    services = spec["services"]
    assert set(services) == {"init", "siyar-api", "web", "backup"}
    for name, service in services.items():
        assert "exclude_from_hc" not in service, f"Coolify-only key leaked into QA compose for {name}"
    for name in ("init", "siyar-api", "backup"):
        assert services[name]["image"] == "siyar-qa-api:local"
        assert services[name]["networks"] == ["private"]
        assert not services[name].get("ports")
        assert services[name]["environment"]["SIYAR_PUBLIC_ORIGIN"] == origin
    assert services["siyar-api"]["environment"]["SIYAR_DISPOSABLE_QA"] == "1"
    assert services["siyar-api"]["environment"]["SIYAR_ADMIN_USERNAME"] == "${SIYAR_ADMIN_USERNAME}"
    assert services["siyar-api"]["environment"]["SIYAR_ADMIN_PASSWORD"] == "${SIYAR_ADMIN_PASSWORD}"
    assert services["init"]["environment"]["SIYAR_DEPLOYMENT_DIAGNOSTICS"] == "1"
    assert services["backup"]["environment"]["SIYAR_DEPLOYMENT_DIAGNOSTICS"] == "1"

    web = services["web"]
    assert web["image"] == "siyar-qa-web:local"
    assert web["ports"] == ["127.0.0.1:18080:8080"]
    assert "labels" not in web
    assert "coolify" not in web["networks"]
    assert set(web["networks"]) == {"private", "qa_ingress"}
    assert "coolify" not in spec["networks"]
    assert spec["networks"]["private"] == {"internal": True}
    assert spec["networks"]["qa_ingress"] == {"external": True, "name": "siyar-qa-abc123"}
    assert spec["volumes"] == {
        "library": {"name": "siyar-qa-abc123-data"},
        "backups": {"name": "siyar-qa-abc123-backups"},
    }

    bad_ports = yaml.safe_load((ROOT / "deploy" / "docker-compose.release.yml").read_text(encoding="utf-8"))
    bad_ports["services"]["siyar-api"]["ports"] = ["8000:8000"]
    bad_path = tmp_path / "bad-release.yml"
    bad_path.write_text(yaml.safe_dump(bad_ports), encoding="utf-8")
    with pytest.raises(ValueError, match="must not publish host ports"):
        container_qa.build_qa_compose(bad_path, "a", "w", "net", origin)
