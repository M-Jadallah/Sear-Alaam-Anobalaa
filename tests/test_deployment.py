"""Transport tests use clearly labelled synthetic data in temporary paths only."""
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
from contextlib import closing

import pytest
from backend.deployment import backup, backup_manifest_path, inventory, package, restore, sha256, unpack, verify_library


def test_inventory_hash_is_compatible_and_streams_large_unicode_strings(monkeypatch, tmp_path):
    from backend import deployment
    value = ('عَرَبِيٌّ 🧪 " \\ \r\n\t\x00' * 12000) + 'خاتمة مصطنعة للاختبار'
    row = (1, None, 2.5, value, "")
    dumps = json.dumps
    expected = hashlib.sha256(dumps(row, ensure_ascii=False, separators=(",", ":")).encode() + b"\n").hexdigest()
    sizes = []
    def bounded(value, *args, **kwargs):
        if isinstance(value, str):
            sizes.append(len(value))
            assert len(value) <= 65536
        return dumps(value, *args, **kwargs)
    monkeypatch.setattr(deployment.json, "dumps", bounded)
    digest = hashlib.sha256()
    deployment._hash_row(digest, row)
    assert digest.hexdigest() == expected
    assert len(sizes) > 1
    database = tmp_path / "synthetic-unicode.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE sources(id INTEGER PRIMARY KEY, full_text TEXT)")
        db.execute("INSERT INTO sources VALUES (?,?)", (1, value))
    expected = hashlib.sha256(dumps((1, value), ensure_ascii=False, separators=(",", ":")).encode() + b"\n").hexdigest()
    assert inventory(database)["sources"] == {"rows": 1, "sha256": expected}


def test_production_verification_rejects_synthetic_or_missing_source(book):
    with pytest.raises(ValueError, match="حقيقي"):
        verify_library(book["database"], book["source"])
    with pytest.raises(ValueError, match="مفقودة"):
        verify_library(book["database"], book["source"].with_name("missing"))


@pytest.fixture
def transport(book):
    # Simulate the production eligibility flag solely to exercise the archive
    # format. Text and fixture naming remain explicitly synthetic throughout.
    with closing(sqlite3.connect(book["database"])) as db, db:
        db.execute("UPDATE sources SET is_synthetic=0")
    return book


def test_streamed_source_comparison_preserves_bom_unicode_and_rejects_changed_text(transport):
    source = Path(transport["source"])
    raw = source.read_bytes()
    source.write_bytes(b"\xef\xbb\xbf" + raw.removeprefix(b"\xef\xbb\xbf"))
    with closing(sqlite3.connect(transport["database"])) as db, db:
        db.execute("UPDATE sources SET sha256=?", (sha256(source),))
    assert verify_library(transport["database"], source)["source_sha256"] == sha256(source)
    with closing(sqlite3.connect(transport["database"])) as db, db:
        db.execute("UPDATE sources SET full_text=full_text || ?", ("إضافة مصطنعة للاختبار",))
    with pytest.raises(ValueError, match="حرفيًا"):
        verify_library(transport["database"], source)


def test_seed_preserves_all_rows_and_never_overwrites_later_edits(transport, tmp_path):
    folder = tmp_path / "seed"
    manifest = package(transport["database"], transport["source"], folder)
    target = tmp_path / "production.sqlite3"
    assert unpack(folder, target, transport["source"])["status"] == "initialized"
    tables = inventory(target)
    assert tables == manifest["table_inventory"]
    assert {name: tables[name] for name in manifest["tables"]} == manifest["tables"]
    assert "person_aliases" in tables and "person_aliases" not in manifest["tables"]
    with closing(sqlite3.connect(target)) as db, db:
        db.execute("INSERT INTO review_log(entity_type,entity_id,change_summary,reviewer) VALUES ('test',1,'synthetic','tester')")
    before = inventory(target)
    assert unpack(folder, target, transport["source"])["status"] == "preserved"
    assert inventory(target) == before
    assert all(item["size"] <= 20 * 1024 * 1024 for item in manifest["parts"])


def test_corrupt_seed_rejected_without_publishing_database(transport, tmp_path):
    folder = tmp_path / "seed"
    manifest = package(transport["database"], transport["source"], folder)
    part = folder / manifest["parts"][0]["name"]
    part.write_bytes(b"corrupt")
    target = tmp_path / "production.sqlite3"
    with pytest.raises(ValueError, match="تالف"):
        unpack(folder, target, transport["source"])
    assert not target.exists()


def test_seed_accepts_legacy_inventory_and_checks_extended_inventory(transport, tmp_path):
    folder = tmp_path / "seed"
    manifest = package(transport["database"], transport["source"], folder)
    manifest_path = folder / "manifest.json"
    manifest["table_inventory"].pop("person_aliases")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    target = tmp_path / "invalid.sqlite3"
    with pytest.raises(ValueError, match="تغيرت الطبقات"):
        unpack(folder, target, transport["source"])
    assert not target.exists()

    del manifest["table_inventory"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert unpack(folder, target, transport["source"])["status"] == "initialized"
    assert inventory(target) == inventory(transport["database"])


def test_live_wal_backup_restore_and_retention(book, tmp_path):
    folder = tmp_path / "backups"
    with closing(sqlite3.connect(book["database"])) as db:
        with db:
            db.execute("INSERT INTO review_log(entity_type,entity_id,change_summary,reviewer) VALUES ('test',1,'synthetic','tester')")
        assert book["database"].with_suffix(".sqlite3-wal").stat().st_size > 0
        for _ in range(4):
            archive = backup(book["database"], folder)
    assert len(list(folder.glob("*.gz"))) == 3
    assert set(folder.glob("*.manifest.json")) == {backup_manifest_path(path) for path in folder.glob("*.gz")}
    restored = tmp_path / "restored.sqlite3"
    assert restore(archive, restored, require_manifest=True)["verification"] == "manifest"
    assert inventory(restored) == inventory(book["database"])
    assert inventory(restored)["review_log"]["rows"] == 1
    with pytest.raises(ValueError, match="حيّة|حية"):
        restore(archive, restored)


def test_backup_preserves_review_alias_identity_and_linked_footnote_without_source_file(book, tmp_path):
    database, source = book["database"], book["source"]
    source_sha256 = sha256(source)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        backend = Path(__file__).resolve().parents[1] / "backend"
        for schema in ("curation_schema.sql", "pilot_schema.sql"):
            db.executescript((backend / schema).read_text(encoding="utf-8"))
        biography, start = db.execute("SELECT id,source_char_start FROM biographies ORDER BY id LIMIT 1").fetchone()
        first, second = (row[0] for row in db.execute("SELECT id FROM people ORDER BY id LIMIT 2"))
        db.execute("INSERT INTO person_identity_links VALUES (1,?,?,?,?,?,?,'reviewed')",
                   (first, second, biography, start, start + 1, book["text"][start:start + 1]))
        db.execute("INSERT INTO person_aliases(person_id,alias,normalized_alias,evidence_biography_id,review_status) VALUES (?,?,?,?,'reviewed')",
                   (first, "اسم مصطنع للاختبار", "اسم مصطنع للاختبار", biography))
        db.execute("INSERT INTO curation_footnote_links VALUES (?,?,?,?,?,?,?,?)",
                   (biography, source_sha256, "synthetic-revision", start, start + 1, start + 1, start + 2, "synthetic note"))
        db.execute("INSERT INTO review_log(entity_type,entity_id,change_summary,reviewer) VALUES ('identity',1,'synthetic','tester')")
        db.execute('CREATE TABLE "synthetic ""audit" (key TEXT PRIMARY KEY, payload BLOB) WITHOUT ROWID')
        db.execute('INSERT INTO "synthetic ""audit" VALUES (?,?)', ("synthetic", b"\x00\xff"))

    source.unlink()
    archive = backup(database, tmp_path / "backups")
    manifest = json.loads(backup_manifest_path(archive).read_text(encoding="utf-8"))
    assert manifest["source_sha256"] == source_sha256
    assert manifest["tables"] == inventory(database)
    for table in ("person_identity_links", "curation_footnote_links", "review_log", 'synthetic "audit'):
        assert manifest["tables"][table]["rows"] == 1
    assert {"people", "person_aliases", "mention_candidates", "pilot_topic_aliases", "pilot_coverage"} <= manifest["tables"].keys()

    target = tmp_path / "reproduced.sqlite3"
    result = restore(archive, target, require_manifest=True)
    assert result["source_sha256"] == source_sha256
    assert result["table_count"] == len(manifest["tables"])
    assert sha256(target) == manifest["database_sha256"]
    assert inventory(target) == manifest["tables"]


@pytest.mark.parametrize("alteration", ["source_sha256", "table_hash", "missing_table", "database_sha256"])
def test_restore_rejects_manifest_disagreement_before_publication(book, tmp_path, alteration):
    archive = backup(book["database"], tmp_path / "backups")
    path = backup_manifest_path(archive)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if alteration == "table_hash":
        manifest["tables"]["person_identity_links"]["sha256"] = "0" * 64
    elif alteration == "missing_table":
        del manifest["tables"]["person_aliases"]
    else:
        manifest[alteration] = "0" * 64
    path.write_text(json.dumps(manifest), encoding="utf-8")
    target = tmp_path / "rejected.sqlite3"
    with pytest.raises(ValueError, match="لا تطابق|لا يطابق"):
        restore(archive, target)
    assert not target.exists()


def test_legacy_gzip_restore_and_optional_manifest_requirement(book, tmp_path):
    database = book["database"]
    copy = tmp_path / "legacy-snapshot.sqlite3"
    with closing(sqlite3.connect(database)) as src, closing(sqlite3.connect(copy)) as dst:
        src.backup(dst)
    archive = tmp_path / "legacy.sqlite3.gz"
    with gzip.open(archive, "wb") as dst:
        dst.write(copy.read_bytes())
    target = tmp_path / "legacy.sqlite3"
    with pytest.raises(ValueError, match="مفقود"):
        restore(archive, target, require_manifest=True)
    assert not target.exists()
    assert restore(archive, target)["verification"] == "sqlite_only"
    assert inventory(target) == inventory(database)


def test_restore_never_replaces_a_database_created_during_verification(book, tmp_path, monkeypatch):
    from backend import deployment

    archive = backup(book["database"], tmp_path / "backups")
    target = tmp_path / "became-live.sqlite3"
    fingerprints = deployment._fingerprints

    def concurrent_writer(path):
        result = fingerprints(path)
        target.write_bytes(b"synthetic competing writer")
        return result

    monkeypatch.setattr(deployment, "_fingerprints", concurrent_writer)
    with pytest.raises(ValueError, match="حية"):
        restore(archive, target)
    assert target.read_bytes() == b"synthetic competing writer"


def test_restore_rejects_existing_sqlite_sidecars(book, tmp_path):
    archive = backup(book["database"], tmp_path / "backups")
    target = tmp_path / "unused.sqlite3"
    wal = target.with_suffix(".sqlite3-wal")
    wal.write_bytes(b"synthetic stale WAL")
    with pytest.raises(ValueError, match="مساندة"):
        restore(archive, target, require_manifest=True)
    assert not target.exists()
    assert wal.read_bytes() == b"synthetic stale WAL"


def test_unpack_fast_fails_on_orphan_wal_before_decompressing(transport, tmp_path, monkeypatch):
    from backend import deployment

    folder = tmp_path / "seed"
    package(transport["database"], transport["source"], folder)
    target = tmp_path / "orphan.sqlite3"
    wal = target.with_suffix(".sqlite3-wal")
    wal.write_bytes(b"synthetic orphan wal")
    monkeypatch.setattr(
        deployment,
        "_decompress",
        lambda *args, **kwargs: pytest.fail("unpack() must reject orphan WAL before decompressing"),
    )
    with pytest.raises(ValueError, match="مساندة"):
        unpack(folder, target, transport["source"])
    assert not target.exists()
    assert wal.read_bytes() == b"synthetic orphan wal"


def test_backup_sweeps_stale_staging_directories(book, tmp_path):
    folder = tmp_path / "backups"
    stale_tmp = folder / "tmp-leftover-staging"
    stale_siyar = folder / "siyar-backup-leftover"
    keep_dir = folder / "operator-notes"
    for entry in (stale_tmp, stale_siyar, keep_dir):
        entry.mkdir(parents=True)
        (entry / "marker.txt").write_text("synthetic", encoding="utf-8")
    backup(book["database"], folder)
    assert not stale_tmp.exists()
    assert not stale_siyar.exists()
    assert (keep_dir / "marker.txt").exists()


def test_verify_library_caches_source_sha256_only_when_full_is_false(transport, monkeypatch):
    from backend import deployment

    deployment._SOURCE_SHA256_CACHE.clear()
    real_sha256 = deployment.sha256
    calls = []

    def counting_sha256(path):
        calls.append(Path(path).resolve())
        return real_sha256(path)

    monkeypatch.setattr(deployment, "sha256", counting_sha256)
    first = verify_library(transport["database"], transport["source"], full=False)
    second = verify_library(transport["database"], transport["source"], full=False)
    assert first == second
    assert len(calls) == 1

    third = verify_library(transport["database"], transport["source"], full=True)
    assert third == first
    assert len(calls) == 2


def test_root_compose_coolify_managed_invariants_and_dynamic_healthcheck():
    import ast
    import re
    import urllib.parse
    import urllib.request
    import yaml

    root = Path(__file__).resolve().parents[1]
    compose_text = (root / "docker-compose.yml").read_text(encoding="utf-8")
    assert ":unreleased" not in compose_text
    assert ":?" not in compose_text
    assert "traefik.http." not in compose_text.lower()
    for line in compose_text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        assert not stripped.startswith("x-")
        assert "<<:" not in stripped
        code = stripped.split("#", 1)[0]
        if '"' not in code and "'" not in code:
            assert not re.search(r"(?:^|\s)[&*][A-Za-z0-9_-]+", code)

    data = yaml.safe_load(compose_text)
    assert "name" not in data
    services = data["services"]
    assert set(services) == {"init", "siyar-api", "web", "backup"}
    assert list(services)[0] == "web"
    assert "api" not in services
    assert services["init"]["exclude_from_hc"] is True
    for hc_service in ("web", "siyar-api", "backup"):
        assert "healthcheck" in services[hc_service]
    assert services["web"]["healthcheck"]["start_period"] == "15s"
    backup_hc = services["backup"]["healthcheck"]
    assert backup_hc["test"] == ["CMD", "sh", "-c", "test -r /state/library.sqlite3 && test -w /backups"]
    assert backup_hc["start_period"] == "15s"
    assert all("$" not in part for part in backup_hc["test"])
    for name, service in services.items():
        assert "build" in service, f"Root compose service {name} must define build:"
        assert "image" not in service, f"Root compose service {name} must omit image: to avoid Coolify pull-before-build"
        assert service["read_only"] is True
        assert "no-new-privileges:true" in service["security_opt"]
        assert "ALL" in service["cap_drop"]
        if name == "web":
            assert service["networks"] == ["private", "coolify"]
            assert service["labels"] == ["traefik.docker.network=coolify"]
        else:
            assert service["networks"] == ["private"]

    assert services["init"]["mem_limit"] == "512m"
    assert services["siyar-api"]["mem_limit"] == "1024m"
    assert services["siyar-api"]["pids_limit"] == 96
    assert services["web"]["mem_limit"] == "64m"
    assert services["web"]["expose"] == ["8080"]
    assert services["backup"]["mem_limit"] == "128m"
    assert services["backup"]["stop_grace_period"] == "30s"
    assert data["volumes"]["library"]["name"] == "siyar-library-data"
    assert data["volumes"]["backups"]["name"] == "siyar-library-backups"
    assert data["networks"] == {"private": {"internal": True}, "coolify": {"external": True, "name": "coolify"}}

    hc_cmd = services["siyar-api"]["healthcheck"]["test"]
    assert hc_cmd[:3] == ["CMD", "python", "-c"]
    snippet = hc_cmd[3]
    ast.parse(snippet)
    assert "SIYAR_PUBLIC_ORIGIN" in snippet
    captured = []

    class _FakeOpener:
        @staticmethod
        def Request(url, headers=None):
            return (url, headers or {})

        @staticmethod
        def urlopen(req, timeout=None):
            captured.append((req, timeout))
            return None

    for env_val, expected_host in [
        (None, "sear-alaam-anobalaa.jadallah.work"),
        ("https://custom.siyar.example:8443", "custom.siyar.example:8443"),
    ]:
        captured.clear()
        fake_os = type("_FakeOS", (), {"environ": {} if env_val is None else {"SIYAR_PUBLIC_ORIGIN": env_val}})()
        fake_urllib = type("_FakeUrllib", (), {"parse": urllib.parse, "request": _FakeOpener})()
        exec(compile(snippet, "<healthcheck>", "exec"), {"__builtins__": {"__import__": lambda name, *a, **k: fake_os if name == "os" else fake_urllib}})
        assert captured == [(("http://127.0.0.1:8000/api/ready", {"Host": expected_host}), 8)]


def test_dockerfiles_and_nginx_config_invariants():
    import re

    root = Path(__file__).resolve().parents[1]
    api_df = (root / "deploy" / "api.Dockerfile").read_text(encoding="utf-8")
    web_df = (root / "deploy" / "web.Dockerfile").read_text(encoding="utf-8")
    for text in (api_df, web_df):
        assert "org.opencontainers.image.source" not in text

    assert (root / "deploy" / "artifacts" / "models" / ".gitkeep").is_file()
    assert (root / "deploy" / "artifacts" / "semantic" / ".gitkeep").is_file()
    assert api_df.index("rm -f /opt/siyar/models/.gitkeep /opt/siyar/semantic/.gitkeep") < api_df.index("USER 10001:10001")

    for df_text in (api_df, web_df):
        for line in df_text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("COPY ") or "--from=" in stripped:
                continue
            tokens = stripped.split()[1:-1]
            for src in tokens:
                assert (root / src).exists(), f"Missing Dockerfile COPY source: {src}"

    assert "FROM nginxinc/nginx-unprivileged:1.28-alpine" in web_df
    assert "FROM nginx/nginx-unprivileged:" not in web_df
    assert any(
        line.strip().startswith("HEALTHCHECK ")
        and "CMD wget -q --spider http://127.0.0.1:8080/healthz || exit 1" in line
        for line in web_df.splitlines()
    )
    assert not re.search(r"^\s*HEALTHCHECK\b.*\bCMD\s*\[", web_df, re.MULTILINE)
    assert 'ENTRYPOINT ["nginx", "-g", "daemon off;"]' in web_df

    nginx_conf = (root / "deploy" / "nginx.conf").read_text(encoding="utf-8")
    proxy_params = (root / "deploy" / "proxy_params").read_text(encoding="utf-8")
    assert "set $api http://siyar-api:8000;" in nginx_conf
    assert not re.search(r"http://api:8000\b", nginx_conf)
    assert "client_max_body_size 256k;" in nginx_conf
    for cidr in ("172.16.0.0/12", "10.0.0.0/8", "192.168.0.0/16", "fc00::/7", "fe80::/10", "::1"):
        assert f"set_real_ip_from {cidr};" in nginx_conf
    assert "map $http_x_forwarded_proto $proxy_x_forwarded_proto" in nginx_conf
    assert "proxy_set_header Host $http_host;" in proxy_params
    assert "proxy_set_header X-Forwarded-Host $http_host;" in proxy_params
    assert "proxy_set_header X-Forwarded-Proto $proxy_x_forwarded_proto;" in proxy_params
    assert "proxy_buffering on;" in proxy_params
    assert "proxy_buffer_size 16k;" in proxy_params
    assert "proxy_buffers 8 32k;" in proxy_params
    assert "proxy_busy_buffers_size 64k;" in proxy_params


def test_production_create_app_never_creates_missing_db_and_live_is_async(tmp_path, monkeypatch):
    import inspect
    from fastapi.testclient import TestClient
    from backend.app import create_app

    origin = "https://sear-alaam-anobalaa.jadallah.work"
    missing_db = tmp_path / "uninitialized" / "library.sqlite3"
    missing_source = tmp_path / "source.mARkdown"
    monkeypatch.setenv("SIYAR_MODE", "production")
    monkeypatch.setenv("SIYAR_PUBLIC_ORIGIN", origin)
    monkeypatch.setenv("SIYAR_ADMIN_USERNAME", "prod-admin")
    monkeypatch.setenv("SIYAR_ADMIN_PASSWORD", "valid-synthetic-password-12345")
    monkeypatch.setenv("SIYAR_AUTH_DB", str(tmp_path / "auth.sqlite3"))

    app = create_app(db_path=missing_db, source_path=missing_source)
    assert not missing_db.exists()
    live_route = next(route for route in app.routes if getattr(route, "path", None) == "/api/live")
    assert inspect.iscoroutinefunction(live_route.endpoint)

    with TestClient(app, base_url=origin, headers={"Origin": origin}) as client:
        live = client.get("/api/live")
        assert live.status_code == 200 and live.json() == {"status": "alive"}
        ready = client.get("/api/ready")
        assert ready.status_code == 503 and "init" in ready.json()["detail"]
        stats = client.get("/api/stats")
        assert stats.status_code == 503 and "init" in stats.json()["detail"]
    assert not missing_db.exists()


@pytest.mark.parametrize(
    ("username", "password"),
    [
        ("Set the administrator username", "valid-synthetic-password-12345"),
        ("prod-admin", "Set a password of at least 14 characters"),
        ("prod-admin", "changeme-not-allowed-nope"[:8]),
        ("prod-admin", "changeme"),
        ("prod-admin", "your-password-here"),
        ("prod-admin", "admin-password-here"),
        ("prod-admin", "                "),
        ("${SIYAR_ADMIN_USERNAME}", "valid-synthetic-password-12345"),
        ("prod-admin", "${SIYAR_ADMIN_PASSWORD}"),
        ("prod-admin", "prefix-${UNEXPANDED}-suffix"),
    ],
)
def test_production_auth_rejects_placeholder_and_uninterpolated_credentials(tmp_path, monkeypatch, username, password):
    from backend.auth import Auth, AuthSettings

    monkeypatch.setenv("SIYAR_MODE", "production")
    monkeypatch.setenv("SIYAR_ADMIN_USERNAME", username)
    monkeypatch.setenv("SIYAR_ADMIN_PASSWORD", password)
    monkeypatch.setenv("SIYAR_AUTH_DB", str(tmp_path / "auth.sqlite3"))
    with pytest.raises(ValueError, match="Coolify"):
        Auth(AuthSettings.from_environment(tmp_path / "library.sqlite3"))


def test_production_auth_accepts_random_dollar_passwords_and_reports_safe_diagnostics(tmp_path, monkeypatch):
    from backend.auth import Auth, AuthSettings

    monkeypatch.setenv("SIYAR_MODE", "production")
    monkeypatch.setenv("SIYAR_AUTH_DB", str(tmp_path / "auth.sqlite3"))

    # Valid random password >= 14 chars containing literal `$` or `${123` (not a `${VAR}` expression).
    monkeypatch.setenv("SIYAR_ADMIN_USERNAME", "prod-admin")
    monkeypatch.setenv("SIYAR_ADMIN_PASSWORD", "aB9${123!#kL4mN8")
    Auth(AuthSettings.from_environment(tmp_path / "library.sqlite3"))

    # Valid random password >= 14 chars containing `@` and `#`.
    monkeypatch.setenv("SIYAR_ADMIN_PASSWORD", "a9@bc#def12345")
    Auth(AuthSettings.from_environment(tmp_path / "library.sqlite3"))

    # Empty username -> actionable diagnostic without leaking secrets.
    monkeypatch.setenv("SIYAR_ADMIN_USERNAME", "")
    monkeypatch.setenv("SIYAR_ADMIN_PASSWORD", "valid-synthetic-password-12345")
    with pytest.raises(ValueError, match="SIYAR_ADMIN_USERNAME.*Available at Runtime.*Coolify"):
        Auth(AuthSettings.from_environment(tmp_path / "library.sqlite3"))

    # Empty password -> actionable diagnostic without leaking secrets.
    monkeypatch.setenv("SIYAR_ADMIN_USERNAME", "prod-admin")
    monkeypatch.setenv("SIYAR_ADMIN_PASSWORD", "   ")
    with pytest.raises(ValueError, match="SIYAR_ADMIN_PASSWORD.*Available at Runtime.*Coolify"):
        Auth(AuthSettings.from_environment(tmp_path / "library.sqlite3"))

    # Short password -> reports received length safely without leaking password characters.
    short_secret = "s3cr3t!"
    monkeypatch.setenv("SIYAR_ADMIN_PASSWORD", short_secret)
    with pytest.raises(ValueError, match=r"الطول المستلم: 7") as exc_info:
        Auth(AuthSettings.from_environment(tmp_path / "library.sqlite3"))
    msg = str(exc_info.value)
    assert short_secret not in msg
    assert "$" in msg and "#" in msg and "Is Literal" in msg

    # Unexpanded ${VAR} -> rejected cleanly as placeholder.
    monkeypatch.setenv("SIYAR_ADMIN_PASSWORD", "prefix-${UNEXPANDED}-suffix")
    with pytest.raises(ValueError, match=r"قيمة افتراضية.*\$\{VAR\}.*Coolify"):
        Auth(AuthSettings.from_environment(tmp_path / "library.sqlite3"))


def test_production_host_pinning_guides_www_redirect_without_bypassing_security(book, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app import create_app

    origin = "https://sear-alaam-anobalaa.jadallah.work"
    password = "admin@pass#123456"
    auth_db = book["database"].parent / "auth.sqlite3"
    monkeypatch.setenv("SIYAR_MODE", "production")
    monkeypatch.setenv("SIYAR_PUBLIC_ORIGIN", origin)
    monkeypatch.setenv("SIYAR_ADMIN_USERNAME", "prod-admin")
    monkeypatch.setenv("SIYAR_ADMIN_PASSWORD", password)
    monkeypatch.setenv("SIYAR_AUTH_DB", str(auth_db))

    with TestClient(create_app(book["database"], book["source"]), base_url=origin, headers={"Origin": origin}) as client:
        ok = client.get("/api/live", headers={"Host": "sear-alaam-anobalaa.jadallah.work"})
        assert ok.status_code == 200

        www = client.get("/api/live", headers={"Host": "www.sear-alaam-anobalaa.jadallah.work"})
        assert www.status_code == 400
        www_detail = www.json()["detail"]
        assert "Domain redirect" in www_detail and "SIYAR_PUBLIC_ORIGIN" in www_detail

        other = client.get("/api/live", headers={"Host": "attacker.invalid"})
        assert other.status_code == 400
        assert other.json()["detail"] == "المضيف غير مسموح."

        login = client.post("/api/auth/login", json={"username": "prod-admin", "password": password})
        assert login.status_code == 200


def test_expired_session_logout_clears_cookie_with_valid_origin_and_rejects_bad_origin(book, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app import create_app

    origin = "https://sear-alaam-anobalaa.jadallah.work"
    password = "synthetic-logout-password-only"
    auth_db = book["database"].parent / "auth.sqlite3"
    monkeypatch.setenv("SIYAR_MODE", "production")
    monkeypatch.setenv("SIYAR_PUBLIC_ORIGIN", origin)
    monkeypatch.setenv("SIYAR_ADMIN_USERNAME", "logout-admin")
    monkeypatch.setenv("SIYAR_ADMIN_PASSWORD", password)
    monkeypatch.setenv("SIYAR_AUTH_DB", str(auth_db))

    with TestClient(create_app(book["database"], book["source"]), base_url=origin, headers={"Origin": origin}) as client:
        login = client.post("/api/auth/login", json={"username": "logout-admin", "password": password})
        assert login.status_code == 200
        # Active session still requires CSRF token for logout.
        assert client.post("/api/auth/logout").status_code == 403

        # Expire the session server-side, keeping the browser cookie attached.
        with closing(sqlite3.connect(auth_db)) as db, db:
            db.execute("UPDATE sessions SET expires=0")

        # Bad/missing Origin must still be rejected with 403.
        assert client.post("/api/auth/logout", headers={"Origin": "https://attacker.invalid"}).status_code == 403
        # Valid Origin clears the stale cookie cleanly with 200.
        cleared = client.post("/api/auth/logout")
        assert cleared.status_code == 200
        assert cleared.json() == {"authenticated": False}
        assert "__Host-siyar_session=" in cleared.headers.get("set-cookie", "")
        assert "max-age=0" in cleared.headers.get("set-cookie", "").lower()


def test_enrich_reading_views_matches_exact_boundaries_without_loading_full_source(book, db):
    from backend.reading import build_reading_view, enrich_reading_views

    queries = []
    db.set_trace_callback(queries.append)
    try:
        hit = dict(db.execute(
            "SELECT h.*,s.source_id,s.text_original,s.source_char_start context_char_start "
            "FROM topic_hits h JOIN segments s ON s.id=h.segment_id ORDER BY h.id LIMIT 1"
        ).fetchone())
        full_text = book["text"]
        # Add a second row starting mid-line (not after '\n') to verify both anchored and unanchored cases.
        mid_start = hit["source_char_start"] + 1
        mid_row = {
            "source_id": hit["source_id"],
            "evidence_text": full_text[mid_start:hit["source_char_end"]],
            "source_char_start": mid_start,
        }
        payload = {"items": [hit, mid_row]}
        enrich_reading_views(db, payload)
        expected_hit_view = build_reading_view(
            hit["evidence_text"],
            hit["source_char_start"],
            starts_at_line_start=(hit["source_char_start"] == 0 or full_text[hit["source_char_start"] - 1] == "\n"),
        )
        expected_ctx_view = build_reading_view(
            hit["text_original"],
            hit["context_char_start"],
            starts_at_line_start=(hit["context_char_start"] == 0 or full_text[hit["context_char_start"] - 1] == "\n"),
        )
        expected_mid_view = build_reading_view(
            mid_row["evidence_text"],
            mid_start,
            starts_at_line_start=(full_text[mid_start - 1] == "\n"),
        )
        assert hit["reading_view"] == expected_hit_view
        assert hit["context_reading_view"] == expected_ctx_view
        assert mid_row["reading_view"] == expected_mid_view
        assert not any("SELECT id,full_text FROM sources" in sql for sql in queries)
        assert any("SUBSTR(full_text" in sql for sql in queries)

        # Also exercise the fallback path when source_sections has no matching span.
        fallback_db = sqlite3.connect(":memory:")
        fallback_db.row_factory = sqlite3.Row
        fallback_db.execute("CREATE TABLE sources(id INTEGER PRIMARY KEY, full_text TEXT)")
        fallback_db.execute("CREATE TABLE source_sections(id INTEGER PRIMARY KEY, source_id INTEGER, source_char_start INTEGER, source_char_end INTEGER, full_text TEXT)")
        fallback_db.execute("INSERT INTO sources VALUES (1, ?)", ("سطر أول\n# سطر ثانٍ",))
        item = {"source_id": 1, "evidence_text": "# سطر ثانٍ", "source_char_start": len("سطر أول\n")}
        enrich_reading_views(fallback_db, {"items": [item]})
        assert item["reading_view"] == build_reading_view("# سطر ثانٍ", len("سطر أول\n"), starts_at_line_start=True)
        fallback_db.close()
    finally:
        db.set_trace_callback(None)


def test_semantic_status_production_lexical_only_with_gitkeep(book, tmp_path, monkeypatch):
    from backend import semantic

    models_dir = tmp_path / "models"
    semantic_dir = tmp_path / "semantic"
    models_dir.mkdir()
    semantic_dir.mkdir()
    (models_dir / ".gitkeep").write_text("", encoding="utf-8")
    (semantic_dir / ".gitkeep").write_text("", encoding="utf-8")
    monkeypatch.setenv("SIYAR_MODE", "production")
    monkeypatch.setenv("SIYAR_SEMANTIC_DIR", str(semantic_dir))
    monkeypatch.delenv("SIYAR_SEMANTIC_DISABLED", raising=False)
    monkeypatch.setattr(semantic, "MODEL_DIR", models_dir)

    assert semantic.runtime_backend() != "torch-fp32-v1"
    state = semantic.semantic_status(book["database"], semantic_dir)
    assert state["ready"] is False
    assert state["status"] == "missing"
    assert state["runtime"] == "lexical-only"
    assert "البحث اللفظي الكامل" in state["reason"]
