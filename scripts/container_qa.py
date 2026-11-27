"""Linux Docker acceptance. All volumes and networks use a disposable CI suffix."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import yaml

RELEASE_COMPOSE_PATH = Path("deploy/docker-compose.release.yml")
ROOT_COMPOSE_PATH = Path("docker-compose.yml")
DEFAULT_ORIGIN = "https://sear-alaam-anobalaa.jadallah.work"
COOLIFY_ONLY_SERVICE_KEYS = frozenset({"exclude_from_hc"})
ANCHOR_OR_ALIAS_RE = re.compile(r"(?:^|\s)[&*][A-Za-z0-9_-]+")


def run(*args, check=True, **kwargs):
    kwargs.setdefault("timeout", 600)
    return subprocess.run(args, check=check, text=True, stdout=subprocess.PIPE,
                          stderr=kwargs.pop("stderr", subprocess.PIPE), **kwargs)


def validate_root_compose(path=ROOT_COMPOSE_PATH):
    """Validate direct Coolify root docker-compose.yml structure and safety."""
    text = Path(path).read_text(encoding="utf-8")
    if ":unreleased" in text:
        raise ValueError("Root docker-compose.yml must not contain :unreleased placeholders")
    if ":?" in text:
        raise ValueError("Root docker-compose.yml must not use :? shell-error syntax (Coolify parser hazard)")
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        if stripped.startswith("x-"):
            raise ValueError(f"Root docker-compose.yml line {lineno} contains YAML extension block ({stripped})")
        if "<<" in stripped and "<<:" in stripped:
            raise ValueError(f"Root docker-compose.yml line {lineno} contains YAML merge key")
        code = stripped.split("#", 1)[0]
        if ANCHOR_OR_ALIAS_RE.search(code) and '"' not in code and "'" not in code:
            raise ValueError(f"Root docker-compose.yml line {lineno} contains YAML anchor/alias")
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError("Root docker-compose.yml did not parse as a mapping")
    if "name" in data:
        raise ValueError("Root docker-compose.yml must omit top-level 'name:' for Coolify Managed Compose mode")
    services = data.get("services") or {}
    required = {"init", "siyar-api", "web", "backup"}
    missing = required - set(services)
    if missing:
        raise ValueError(f"Root docker-compose.yml missing required services: {sorted(missing)}")
    if "api" in services:
        raise ValueError("Root docker-compose.yml must use service name 'siyar-api', not 'api'")
    if next(iter(services)) != "web":
        raise ValueError("Root docker-compose.yml must list 'web' first so Coolify defaults domains to 'web', not 'init'")
    for service in ("web", "siyar-api", "backup"):
        healthcheck = services[service].get("healthcheck")
        if not isinstance(healthcheck, dict) or not healthcheck.get("test"):
            raise ValueError(f"Root docker-compose.yml service {service!r} must define a healthcheck")
    if services["init"].get("exclude_from_hc") is not True:
        raise ValueError("Root docker-compose.yml service 'init' must set exclude_from_hc: true")
    for service in ("siyar-api", "web"):
        if "build" not in services[service]:
            raise ValueError(f"Root docker-compose.yml service {service!r} must define a build configuration")
    return data


def _merge_env(existing, additions):
    if isinstance(existing, list):
        merged = {}
        for item in existing:
            key, _, value = str(item).partition("=")
            merged[key] = value
    elif isinstance(existing, dict):
        merged = dict(existing)
    else:
        merged = {}
    merged.update(additions)
    return merged


def build_qa_compose(template_path, api_image, web_image, network, public_origin):
    """Sanitize deploy/docker-compose.release.yml into a native disposable compose spec."""
    data = yaml.safe_load(Path(template_path).read_text(encoding="utf-8"))
    services = data.get("services") or {}
    if "siyar-api" not in services or "api" in services:
        raise ValueError("Release compose template must define 'siyar-api' (not 'api')")
    for name, service in services.items():
        for key in list(service):
            if key in COOLIFY_ONLY_SERVICE_KEYS:
                del service[key]
        if name in ("init", "siyar-api", "backup"):
            service["image"] = api_image
            service["environment"] = _merge_env(
                service.get("environment"),
                {"SIYAR_PUBLIC_ORIGIN": public_origin},
            )
            if service.get("ports"):
                raise ValueError(f"Internal service {name!r} must not publish host ports")
        if name == "siyar-api":
            service["environment"] = _merge_env(
                service.get("environment"),
                {"SIYAR_DISPOSABLE_QA": "1"},
            )
        if name in ("init", "backup"):
            service["environment"] = _merge_env(
                service.get("environment"),
                {"SIYAR_DEPLOYMENT_DIAGNOSTICS": "1"},
            )
    web = services["web"]
    web["image"] = web_image
    web["ports"] = ["127.0.0.1:18080:8080"]
    web.pop("labels", None)
    # Attach web to a disposable external bridge network so 127.0.0.1:18080 is
    # reachable from the CI runner while init/siyar-api/backup remain strictly on
    # the internal 'private' network with zero Internet access.
    web_networks = web.get("networks")
    if isinstance(web_networks, dict):
        web_networks = {k: v for k, v in web_networks.items() if k != "coolify"}
        web_networks["qa_ingress"] = {}
    else:
        net_list = [n for n in (web_networks or ["private"]) if n != "coolify"]
        if "private" not in net_list:
            net_list.append("private")
        if "qa_ingress" not in net_list:
            net_list.append("qa_ingress")
        web_networks = net_list
    web["networks"] = web_networks
    data["networks"] = {
        "private": {"internal": True},
        "qa_ingress": {"external": True, "name": network},
    }
    data["volumes"] = {
        "library": {"name": network + "-data"},
        "backups": {"name": network + "-backups"},
    }
    return data


def _proxy_request(base_url, path, *, host, origin, method="GET", payload=None, raw_bytes=None, headers=None, timeout=65):
    req_headers = {
        "Host": host,
        "X-Forwarded-Proto": "https",
        **(headers or {}),
    }
    if method != "GET":
        req_headers.setdefault("Origin", origin)
    data = raw_bytes
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    elif raw_bytes is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(base_url + path, data=data, method=method, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read()
            return response.status, dict(response.headers), body
    except urllib.error.HTTPError as error:
        body = error.read()
        return error.code, dict(error.headers), body


def verify_nginx_proxy(base_url, origin, username, password, *, include_smart=True):
    """Exercise the real nginx -> siyar-api reverse proxy path end-to-end."""
    parsed = urllib.parse.urlsplit(origin)
    host = parsed.netloc or parsed.hostname
    for path in ["/", "/login", "/reader/1", "/topics", "/healthz"]:
        status, _, _ = _proxy_request(base_url, path, host=host, origin=origin, timeout=15)
        assert status == 200, f"Static/SPA route {path} failed through nginx: HTTP {status}"

    status, _, body = _proxy_request(base_url, "/api/live", host=host, origin=origin, timeout=15)
    assert status == 200 and json.loads(body).get("status") == "alive", (status, body)

    status, _, body = _proxy_request(base_url, "/api/ready", host=host, origin=origin, timeout=20)
    ready_payload = json.loads(body)
    assert status == 200 and ready_payload.get("status") == "ready", (status, ready_payload)

    # Verify nginx forwards real $http_host rather than hiding Host spoofing.
    spoof_status, _, _ = _proxy_request(base_url, "/api/live", host="attacker.invalid", origin=origin, timeout=15)
    assert spoof_status == 400, f"Expected 400 on spoofed Host through nginx, got {spoof_status}"

    # Verify public POST /api/search/lexical-preview through nginx.
    status, _, body = _proxy_request(
        base_url, "/api/search/lexical-preview",
        host=host, origin=origin, method="POST", payload={"q": "الإخلاص"}, timeout=30,
    )
    lexical = json.loads(body)
    assert status == 200 and lexical.get("mode") == "lexical_only" and lexical.get("items"), (status, lexical)

    # Verify nginx accepts valid SmartRequest payloads larger than 32 KiB (tests raised client_max_body_size).
    large_text = ("الإخلاص " * 240).strip()  # 1919 chars (< 2000 Pydantic limit)
    large_uncertainty = ("الإخلاص " * 120).strip()  # 959 chars (< 1000 Pydantic limit)
    large_payload = json.dumps({
        "q": large_text,
        "plan": {
            "meaning": large_text,
            "query_text": large_text,
            "uncertainty": large_uncertainty,
            "include_terms": [],
            "exclude_terms": [],
            "expansion_terms": [],
            "topic_ids": [],
        },
        "page": 1,
        "page_size": 5,
    }, ensure_ascii=True).encode("utf-8")
    assert len(large_payload) > 32 * 1024, f"Expected >32KiB test payload, got {len(large_payload)}"
    status, _, body = _proxy_request(
        base_url, "/api/search/lexical-preview",
        host=host, origin=origin, method="POST", raw_bytes=large_payload, timeout=30,
    )
    assert status == 200, f"Expected >32KiB valid SmartRequest to pass nginx (not 413), got {status}: {body[:200]}"

    # Verify real auth login -> /api/auth/me -> logout through nginx.
    status, headers, body = _proxy_request(
        base_url, "/api/auth/login",
        host=host, origin=origin, method="POST",
        payload={"username": username, "password": password}, timeout=30,
    )
    assert status == 200, f"Login through nginx failed: {status} {body[:200]}"
    session = json.loads(body)
    set_cookie = next(value for key, value in headers.items() if key.lower() == "set-cookie")
    assert "__Host-siyar_session=" in set_cookie and all(
        flag in set_cookie.lower() for flag in ("secure", "httponly", "samesite=strict")
    ), set_cookie
    cookie = set_cookie.split(";", 1)[0]

    status, _, body = _proxy_request(
        base_url, "/api/auth/me",
        host=host, origin=origin, headers={"Cookie": cookie}, timeout=15,
    )
    me = json.loads(body)
    assert status == 200 and me.get("authenticated") is True and me.get("username") == username, (status, me)

    status, _, body = _proxy_request(
        base_url, "/api/auth/logout",
        host=host, origin=origin, method="POST", payload={},
        headers={"Cookie": cookie, "X-CSRF-Token": session["csrf"]}, timeout=15,
    )
    assert status == 200 and json.loads(body).get("authenticated") is False, (status, body)

    if include_smart:
        status, _, body = _proxy_request(
            base_url, "/api/search/smart",
            host=host, origin=origin, method="POST", payload={"q": "العلم والإخلاص"}, timeout=70,
        )
        smart = json.loads(body)
        assert status == 200 and smart.get("mode") == "hybrid" and smart.get("items"), (status, smart)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", required=True)
    parser.add_argument("--web", required=True)
    parser.add_argument("--compose", type=Path, default=RELEASE_COMPOSE_PATH)
    parser.add_argument("--maintenance-only", action="store_true", help="Diagnose backups only; never produces a release acceptance report")
    args = parser.parse_args()

    if ROOT_COMPOSE_PATH.is_file():
        validate_root_compose(ROOT_COMPOSE_PATH)
        print('{"stage":"root_compose_validated"}', flush=True)

    public_origin = os.environ.get("SIYAR_PUBLIC_ORIGIN", DEFAULT_ORIGIN).rstrip("/")
    suffix = secrets.token_hex(5)
    folder = Path("deploy/test-output")
    folder.mkdir(parents=True, exist_ok=True)
    network = "siyar-qa-" + suffix
    qa_spec = build_qa_compose(args.compose, args.api, args.web, network, public_origin)
    config = folder / "compose-qa.json"
    config.write_text(json.dumps(qa_spec, indent=2), encoding="utf-8")
    admin_user = "ci-admin"
    admin_pass = secrets.token_urlsafe(32)
    os.environ.update(
        SIYAR_ADMIN_USERNAME=admin_user,
        SIYAR_ADMIN_PASSWORD=admin_pass,
        SIYAR_PUBLIC_ORIGIN=public_origin,
    )
    command = ["docker", "compose", "-p", network, "-f", str(config)]

    def compose(*values, **kw):
        print(json.dumps({"stage": "compose", "command": values[0], "elapsed_seconds": round(time.monotonic() - started, 1)}), flush=True)
        return run(*command, *values, **kw)

    started = time.monotonic()
    run("docker", "network", "create", network)
    peak = 0.0
    samples = []
    restore_cmd = (
        "from pathlib import Path;from backend.deployment import restore,inventory;import os;"
        "restore(sorted(Path('/backups').glob('library-daily-*.gz'))[-1],'/backups/restored.sqlite3',require_manifest=True);"
        "assert inventory('/backups/restored.sqlite3')==inventory('/state/library.sqlite3');"
        "os.unlink('/backups/restored.sqlite3')"
    )
    try:
        compose("up", "-d", "--wait", "--wait-timeout", "300")
        print('{"stage":"services_ready"}', flush=True)
        verify_nginx_proxy(
            "http://127.0.0.1:18080",
            public_origin,
            admin_user,
            admin_pass,
            include_smart=not args.maintenance_only,
        )
        print('{"stage":"nginx_proxy_checks_complete"}', flush=True)
        # siyar-api has no public host port and no external network route.
        ids = compose("ps", "-q", "--status", "running").stdout.split()
        if args.maintenance_only:
            compose("exec", "-T", "backup", "python", "-m", "backend.deployment", "backup", "--folder", "/backups", stderr=None)
            compose("exec", "-T", "backup", "python", "-c", restore_cmd, stderr=None)
            for identifier in ids:
                state = json.loads(run("docker", "inspect", identifier).stdout)[0]
                assert not state["State"]["OOMKilled"] and state["RestartCount"] == 0
                events = dict((key, int(value)) for key, value in (line.split() for line in run("docker", "exec", identifier, "cat", "/sys/fs/cgroup/memory.events").stdout.splitlines()))
                assert not any(events.get(key, 0) for key in ("oom", "oom_kill", "oom_group_kill")), events
            print('{"stage":"maintenance_only_passed","release_acceptance":false}', flush=True)
            return
        with ThreadPoolExecutor(max_workers=1) as executor:
            probe = executor.submit(compose, "exec", "-T", "siyar-api", "python", "-m", "backend.production_probe", timeout=1200, stderr=None)
            while not probe.done():
                current = 0.0
                for identifier in ids:
                    # cgroup usage including page cache is available through inspect+exec
                    # Docker stats is sampled separately to retain readable evidence.
                    output = run("docker", "stats", "--no-stream", "--format", "{{json .}}", identifier).stdout.strip()
                    if not output:
                        continue
                    row = json.loads(output)
                    amount = row["MemUsage"].split(" / ")[0]
                    multipliers = {"GiB": 1024, "MiB": 1, "KiB": 1 / 1024, "B": 1 / 1024**2}
                    for unit, multiplier in multipliers.items():
                        if amount.endswith(unit):
                            current += float(amount[:-len(unit)]) * multiplier
                            break
                peak = max(peak, current)
                samples.append(current)
                time.sleep(.5)
            result = probe.result()
        print('{"stage":"runtime_probe_complete"}', flush=True)
        report = {
            "runtime_probe": json.loads(result.stdout.strip().splitlines()[-1]),
            "proxy_checks": "passed",
            "root_compose_validated": ROOT_COMPOSE_PATH.is_file(),
            "stack_peak_mib": peak,
            "sample_count": len(samples),
        }
        assert peak <= 1229, report
        report["cgroups"] = {}
        for identifier in ids:
            state = json.loads(run("docker", "inspect", identifier).stdout)[0]
            assert not state["State"]["OOMKilled"] and state["RestartCount"] == 0
            service = state["Config"]["Labels"]["com.docker.compose.service"]
            events = dict((key, int(value)) for key, value in (line.split() for line in run("docker", "exec", identifier, "cat", "/sys/fs/cgroup/memory.events").stdout.splitlines()))
            assert {"oom", "oom_kill"}.issubset(events), events
            assert not any(events.get(key, 0) for key in ("oom", "oom_kill", "oom_group_kill")), events
            cgroup_peak = int(run("docker", "exec", identifier, "cat", "/sys/fs/cgroup/memory.peak").stdout.strip())
            report["cgroups"][service] = {"peak_bytes": cgroup_peak, "events": events}
        assert set(report["cgroups"]) == {"siyar-api", "web", "backup"}, report["cgroups"]
        report["cgroup_peak_sum_mib"] = sum(item["peak_bytes"] for item in report["cgroups"].values()) / 1024**2
        assert report["cgroup_peak_sum_mib"] <= 1229, report
        (folder / "container-partial-qa.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print('{"stage":"memory_checks_complete"}', flush=True)
        # A committed review must survive normal reconciliation and recreation.
        before = compose("exec", "-T", "siyar-api", "python", "-c", "import sqlite3;print(sqlite3.connect('/state/library.sqlite3').execute('SELECT COUNT(*) FROM review_log').fetchone()[0])").stdout.strip()
        compose("up", "-d", "--wait", "--force-recreate", "--wait-timeout", "300")
        after = compose("exec", "-T", "siyar-api", "python", "-c", "import sqlite3;print(sqlite3.connect('/state/library.sqlite3').execute('SELECT COUNT(*) FROM review_log').fetchone()[0])").stdout.strip()
        assert before == after and int(after) > 0
        print('{"stage":"recreate_complete"}', flush=True)
        compose("exec", "-T", "backup", "python", "-m", "backend.deployment", "backup", "--folder", "/backups")
        print('{"stage":"backup_complete"}', flush=True)
        compose("exec", "-T", "backup", "python", "-c", restore_cmd)
        report["recreate_and_restore"] = "passed"
        report["images"] = {"api": args.api, "web": args.web}
        report["image_ids"] = {kind: run("docker", "image", "inspect", image, "--format", "{{.Id}}").stdout.strip() for kind, image in report["images"].items()}
        report["image_sizes_bytes"] = {kind: int(run("docker", "image", "inspect", image, "--format", "{{.Size}}").stdout.strip()) for kind, image in report["images"].items()}
        report["library_bytes"] = int(compose("exec", "-T", "siyar-api", "python", "-c", "from pathlib import Path;print(sum(p.stat().st_size for p in Path('/state').glob('*') if p.is_file()))").stdout.strip())
        report["backup_bytes"] = int(compose("exec", "-T", "backup", "python", "-c", "from pathlib import Path;print(sum(p.stat().st_size for p in Path('/backups').glob('*') if p.is_file()))").stdout.strip())
        (folder / "container-qa.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report))
    except Exception as error:
        details = str(error)
        if isinstance(error, subprocess.CalledProcessError):
            details += "\n" + (error.stdout or "") + "\n" + (error.stderr or "")
        states = compose("ps", "-a", "-q", check=False).stdout.split()
        for identifier in states:
            state = json.loads(run("docker", "inspect", identifier).stdout)[0]
            details += "\n" + json.dumps({"service": state["Config"]["Labels"]["com.docker.compose.service"], "state": state["State"], "restarts": state["RestartCount"]})
        logs = details + "\n" + compose("logs", "--no-color", "--tail", "60", check=False).stdout
        print(details.replace(os.environ["SIYAR_ADMIN_PASSWORD"], "[REDACTED]"), flush=True)
        (folder / "container-failure.log").write_text(logs.replace(os.environ["SIYAR_ADMIN_PASSWORD"], "[REDACTED]"), encoding="utf-8")
        raise
    finally:
        compose("down", "-v", "--remove-orphans", check=False)
        run("docker", "network", "rm", network, check=False)


if __name__ == "__main__":
    main()
