import asyncio
import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from pdftrans.config.models import AppConfig, Defaults, ProviderProfile, ServerSettings
from pdftrans.config.store import KeyUpdate, ProfileManager
from pdftrans.engine.models import Artifact, JobWarning, Result
from pdftrans.server.app import create_app
from pdftrans.server.auth import Auth, Guard
from pdftrans.server.deps import Container
from tests.conftest import PLAIN

API = "/api/v1"
PAYLOAD = PLAIN.read_bytes()
PDF = ("test.pdf", PAYLOAD, "application/pdf")
ORIGIN = "http://127.0.0.1"
LOCAL = ("127.0.0.1", 12345)


def services(tmp_path, **settings):
    config = AppConfig(
        app=ServerSettings(**settings),
        defaults=Defaults(profile="a"),
        profiles={"a": ProviderProfile(preset="deepseek", api_key_env="FIXTURE_KEY")},
    )
    return Container(
        ProfileManager(tmp_path / "config.toml", config),
        workspace=tmp_path / "jobs",
        cache=tmp_path / "cache.db",
        dispatch=False,
    )


@pytest.fixture
def local(tmp_path):
    container = services(tmp_path)
    with TestClient(create_app(container), base_url=ORIGIN, client=LOCAL) as client:
        yield client, container.manager


def submit(client, **kwargs):
    return client.post(API + "/jobs", files={"file": PDF}, **kwargs)


@pytest.mark.parametrize(
    ("suffix", "mime"),
    [
        ("mjs", "text/javascript"),
        ("js", "text/javascript"),
        ("css", "text/css"),
        ("wasm", "application/wasm"),
    ],
)
def test_built_assets_ignore_host_mime_table(tmp_path, monkeypatch, suffix, mime):
    from pdftrans.server import app

    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("home")
    path = f"assets/test.{suffix}"
    (static / path).write_bytes(b"export default 1")
    monkeypatch.setattr(app, "__file__", str(tmp_path / "app.py"))
    monkeypatch.setattr("starlette.responses.guess_type", lambda _: ("text/plain", None))
    with TestClient(create_app(services(tmp_path)), base_url=ORIGIN, client=LOCAL) as client:
        response = client.get("/" + path)
        assert response.status_code == 200 and response.content == b"export default 1"
        partial = client.get("/" + path, headers={"Range": "bytes=0-5"})
        assert partial.status_code == 206 and partial.content == b"export"
        head = client.head("/" + path)
        assert head.status_code == 200 and not head.content
        for item in (response, partial, head):
            assert item.headers["content-type"].split(";")[0] == mime
        etag = response.headers["etag"]
        assert client.get("/" + path, headers={"If-None-Match": etag}).status_code == 304
        assert client.get("/assets/missing.mjs").status_code == 404


def staged(manager, job_id):
    directory = manager.workspace.paths(job_id).staging
    directory.mkdir(parents=True)
    (directory / "mono.pdf").write_bytes(PAYLOAD)
    (directory / "debug.log").write_text("never served")
    return Result(
        status="completed",
        manifest=[Artifact(kind="mono", filename="mono.pdf", size=len(PAYLOAD), pages=1)],
    )


def test_multipart_idempotency_and_rejection(local):
    client, manager = local
    headers = {"Idempotency-Key": "abc"}
    first = submit(client, headers=headers)
    assert first.status_code == 202, first.text
    job_id = first.json()["id"]
    same = submit(client, headers=headers, data={"options": '{"lang_out":"zh_CN","profile":"a"}'})
    assert same.json()["id"] == job_id
    assert submit(client, headers=headers, data={"options": '{"lang_out":"fr"}'}).status_code == 409
    assert (
        client.post(
            API + "/jobs",
            headers=headers,
            files={"file": PDF, "glossary": ("a.csv", b"source,target\na,b")},
        ).status_code
        == 409
    )
    assert (
        client.post(
            API + "/jobs", headers=headers, files={"file": ("x.pdf", PAYLOAD + b"x")}
        ).status_code
        == 409
    )
    assert client.post(API + "/jobs", files=[("file", PDF), ("file", PDF)]).status_code == 422
    assert client.post(API + "/jobs", files={"file": ("x.pdf", b"not pdf")}).status_code == 422
    for value in ("{", '{"endpoint":"example"}', '{"profile":"missing"}', "[]", '{"pages":"0"}'):
        assert submit(client, data={"options": value}).status_code == 422
    assert len(manager.db.jobs()) == 1
    assert len(list((manager.workspace.root / "inputs").iterdir())) == 1


@pytest.mark.parametrize(("length", "status"), [("bad", 400), ("-1", 400), ("999999999", 413)])
def test_invalid_upload_length_is_reported_before_submission(local, length, status):
    client, manager = local
    result = submit(client, headers={"Content-Length": length})
    assert result.status_code == status
    assert not manager.db.jobs()


def test_idempotency_uses_the_same_page_selection_after_normalization(local):
    client, manager = local
    headers = {"Idempotency-Key": "pages"}
    first = submit(client, headers=headers, data={"options": '{"pages":"3, 1-2, 3, 7-9,8"}'})
    same = submit(client, headers=headers, data={"options": '{"pages":"1-3,7-9"}'})
    assert same.json()["id"] == first.json()["id"]
    assert len(manager.db.jobs()) == 1
    assert submit(client, headers=headers, data={"options": '{"pages":"1-9"}'}).status_code == 409


def test_sse_snapshot_replay_and_retry(local):
    client, manager = local
    data = submit(client).json()
    route = API + "/jobs/" + data["id"]
    assert client.post(route + "/cancel").json()["status"] == "cancelled"
    res = client.get(route + "/events")
    assert res.headers["content-type"].startswith("text/event-stream")
    assert res.text.count("id: ") == 1 and "id: 2" in res.text and "cancelled" in res.text
    resume = client.get(route + "/events", headers={"Last-Event-ID": "0"})
    assert "id: 1" in resume.text and "id: 2" in resume.text
    resume = client.get(route + "/events", headers={"Last-Event-ID": "1"})
    assert "id: 1" not in resume.text and "id: 2" in resume.text
    assert client.get(API + "/jobs/missing/events").status_code == 404
    retry = client.post(route + "/retry").json()
    assert retry["id"] != data["id"] and retry["retry_of"] == data["id"]
    original = manager.workspace.inputs(data["id"]) / "source.pdf"
    copied = manager.workspace.inputs(retry["id"]) / "source.pdf"
    assert not original.samefile(copied) and original.read_bytes() == copied.read_bytes()
    assert client.post(API + "/jobs/" + retry["id"] + "/retry").status_code == 409


def test_retry_replays_one_committed_command_even_if_its_source_has_expired(local):
    client, manager = local
    headers = {"Idempotency-Key": "retry-1"}
    original = manager.cancel(submit(client).json()["id"])
    same_pdf = manager.cancel(submit(client).json()["id"])
    command = API + f"/jobs/{original.id}/retry"
    assert client.post(command, headers={"Idempotency-Key": " "}).status_code == 422
    first = client.post(command, headers=headers)
    assert first.status_code == 202
    assert first.json()["retry_of"] == original.id
    assert client.post(command, headers=headers).json()["id"] == first.json()["id"]
    assert submit(client, headers=headers).status_code == 409
    assert client.post(API + f"/jobs/{same_pdf.id}/retry", headers=headers).status_code == 409
    manager._change(original, expires_at=0.0)
    manager.collect()
    assert manager.db.get(original.id).expired
    assert client.post(command, headers=headers).json()["id"] == first.json()["id"]
    assert client.post(command).status_code == 410
    assert len(manager.db.jobs()) == 3


def test_retry_confirmation_is_bound_to_the_displayed_snapshot(local, monkeypatch):
    client, manager = local

    def configure(cap):
        manager.profiles.put(
            "a", ProviderProfile(preset="deepseek", options={"max_tokens": cap}), KeyUpdate()
        )

    configure(256)
    source = manager.cancel(submit(client).json()["id"])
    route = API + f"/jobs/{source.id}/retry"
    headers = {"Idempotency-Key": "reviewed"}

    def retry(**params):
        return client.post(route, headers=headers, params=params)

    configure(512)
    preview = retry()
    assert preview.status_code == 409 and preview.json()["current"]["main"]["max_tokens"] == "512"
    assert retry(confirm_change=True).status_code == 409
    revision = preview.json()["profile_revision"]
    configure(4096)
    stale = retry(confirm_change=True, expected_profile_revision=revision)
    assert stale.status_code == 409
    assert stale.json()["current"]["main"]["max_tokens"] == "4096"
    assert stale.json()["profile_revision"] != revision
    assert len(manager.db.jobs()) == 1
    confirmed = retry(
        confirm_change=True, expected_profile_revision=stale.json()["profile_revision"]
    )
    assert confirmed.status_code == 202
    assert confirmed.json()["profiles"]["main"]["max_tokens"] == "4096"
    sent = []
    monkeypatch.setattr(manager.worker, "idle", True)
    monkeypatch.setattr(
        manager.worker,
        "send",
        lambda kind, key, attempt, data: sent.append(data.main.options.max_tokens),
    )
    manager._dispatch()
    assert sent == [4096]
    configure(8192)
    assert retry().json()["id"] == confirmed.json()["id"]
    assert len(manager.db.jobs()) == 2


def test_conditional_job_reads_skip_unchanged_snapshots(local):
    client, manager = local
    one = submit(client, data={"batch_id": "a"}).json()["id"]
    two = submit(client, data={"batch_id": "b"}).json()["id"]
    latest = API + "/jobs?limit=2&compact=true"
    details = API + "/jobs/" + one
    listing, detail = client.get(latest), client.get(details)
    assert detail.headers["etag"] != listing.headers["etag"]

    def request(route, previous):
        return client.get(route, headers={"If-None-Match": previous.headers["etag"]})

    reads = []
    manager.db.db.set_trace_callback(lambda sql: reads.append(sql.lower()))
    for route, prev in [(latest, listing), (details, detail)]:
        hit = request(route, prev)
        assert hit.status_code == 304 and hit.content == b""
        assert hit.headers["etag"] == prev.headers["etag"]
        assert "no-store" in hit.headers["cache-control"]
        assert "cookie" in hit.headers["vary"].lower()
    assert not any("snapshot" in sql for sql in reads)
    assert request(latest.replace("true", "false"), listing).status_code == 200
    assert request(latest + "&batch_id=a", listing).status_code == 200
    assert request(latest + "&before_id=" + two, listing).status_code == 200
    assert request(details, listing).status_code == 200
    assert (
        client.get(
            details, headers={"If-None-Match": '"other", ' + detail.headers["etag"]}
        ).status_code
        == 304
    )
    assert client.get(details, headers={"If-None-Match": "*"}).status_code == 304
    manager.cancel(two)
    next_list = request(latest, listing)
    assert next_list.status_code == 200
    assert request(details, detail).status_code == 304
    cancelled = manager.cancel(one)
    update = request(details, detail)
    assert update.status_code == 200 and update.json()["status"] == "cancelled"
    manager._change(cancelled, expired=True)
    expired = request(details, update)
    assert expired.status_code == 200 and expired.json()["expired"]
    manager.db.delete(manager.db.get(one))
    assert request(details, expired).status_code == 404
    after = request(latest, next_list)
    assert after.status_code == 200 and [j["id"] for j in after.json()] == [two]
    submit(client)
    assert request(latest, after).status_code == 200


@pytest.mark.parametrize("detail", [False, True])
def test_conditional_miss_tags_the_served_snapshot_during_update(local, monkeypatch, detail):
    client, manager = local
    job_id = submit(client).json()["id"]
    path = API + "/jobs" + (f"/{job_id}" if detail else "?compact=true")
    original = client.get(path)
    method = "job_version" if detail else "job_versions"
    read = getattr(manager.db, method)

    def racing_query(*args):
        versions = read(*args)
        manager.cancel(job_id)
        return versions

    with monkeypatch.context() as patch:
        patch.setattr(manager.db, method, racing_query)
        fresh = client.get(path, headers={"If-None-Match": '"stale"'})
    assert fresh.status_code == 200 and fresh.headers["etag"] != original.headers["etag"]
    assert (fresh.json() if detail else fresh.json()[0])["status"] == "cancelled"
    assert client.get(path, headers={"If-None-Match": fresh.headers["etag"]}).status_code == 304
    assert client.get(path).content == fresh.content


def test_list_tags_cannot_be_reused_in_another_workspace(tmp_path):
    with TestClient(create_app(services(tmp_path / "one")), base_url=ORIGIN, client=LOCAL) as first:
        tag = first.get(API + "/jobs").headers["etag"]
    with TestClient(
        create_app(services(tmp_path / "two")), base_url=ORIGIN, client=LOCAL
    ) as second:
        assert second.get(API + "/jobs", headers={"If-None-Match": tag}).status_code == 200


def test_lease_range_and_batch_archive(local):
    client, manager = local
    job_id = submit(client, data={"batch_id": "papers"}).json()["id"]
    running = manager._change(manager.db.get(job_id), status="running")
    result = staged(manager, job_id)
    route = API + "/jobs/" + job_id + "/artifacts/"
    assert client.get(route + "mono").status_code == 404
    assert client.get(route + "source").status_code == 404
    manager._finish(running, result)
    assert client.get(route + "debug.log").status_code == 404
    assert not (manager.workspace.artifacts(job_id) / "debug.log").exists()
    for kind in ("source", "mono"):
        res = client.get(route + kind, headers={"Range": "bytes=0-15"})
        assert res.status_code == 206 and res.content == PAYLOAD[:16]
        assert res.headers["content-range"] == f"bytes 0-15/{len(PAYLOAD)}"
        assert client.head(route + kind).headers["accept-ranges"] == "bytes"
        assert client.get(route + kind, headers={"Range": "bytes=99999999-"}).status_code == 416
    with zipfile.ZipFile(
        io.BytesIO(client.get(API + "/batches/papers/archive").content)
    ) as archive:
        assert len(archive.namelist()) == 1 and archive.read(archive.namelist()[0]) == PAYLOAD
    manager._change(manager.db.get(job_id), expires_at=1.0)
    manager.collect()
    assert not manager.db.get(job_id).expired
    assert client.get(API + "/batches/papers").json()["available"] == 1
    manager.workspace._expiry.clear()
    assert client.get(API + "/batches/papers").json()["available"] == 0
    assert client.get(API + "/batches/papers/archive").status_code == 404
    manager.collect()
    assert manager.db.get(job_id).expired
    assert client.get(route + "mono").status_code == 410
    assert not manager.workspace.inputs(job_id).exists()


@pytest.mark.parametrize("after", [0, 1, 2])
def test_archive_disconnect_releases_all_files(local, after):
    from pdftrans.server.routes import jobs

    client, manager = local
    job_id = submit(client, data={"batch_id": "papers"}).json()["id"]
    running = manager._change(manager.db.get(job_id), status="running")
    manager._finish(running, staged(manager, job_id))
    response = jobs.archive("papers", client.app.state.container)
    assert manager.workspace._leases[job_id]
    sent = []

    async def disconnected(event):
        if len(sent) == after:
            raise RuntimeError("disconnected")
        sent.append(event)

    scope = {"type": "http", "asgi": {"spec_version": "2.4"}}
    with pytest.raises(RuntimeError, match="disconnected"):
        asyncio.run(response(scope, None, disconnected))
    assert not manager.workspace._leases[job_id]
    if after == 2:
        assert sent[1]["body"].startswith(b"PK") and len(sent[1]["body"]) < len(PAYLOAD)


def test_full_batch_summary_across_pages_includes_failed_and_retried_usage(local):
    client, manager = local
    base = API + "/batches/papers"
    assert client.get(base).status_code == 404
    assert client.get(base + "/archive").status_code == 404
    original = submit(client, data={"batch_id": "papers"}).json()["id"]
    result = staged(manager, original)
    result.usage.main.total_tokens = 12
    result.usage.term.calls = 1
    result.usage.cache_hits = 4
    result.warnings.append(JobWarning(code="term_extraction_failed"))
    manager._finish(manager._change(manager.db.get(original), status="running"), result)
    failed = submit(client, data={"batch_id": "papers"}).json()["id"]
    result = Result(status="failed", error="401")
    result.usage.retry.total_tokens = 6
    result.usage.unknown_usage = 1
    manager._finish(manager._change(manager.db.get(failed), status="running"), result)
    manager.retry(failed)
    config = manager.profiles.config.job_options()
    for i in range(99):
        manager.submit(io.BytesIO(b"%PDF-1.7"), f"{i}.pdf", config, batch_id="papers")
    submit(client, data={"batch_id": "separate"})
    assert len(client.get(API + "/jobs?batch_id=papers").json()) == 100
    batch = client.get(base).json()
    assert batch["total"] == 102
    assert batch["statuses"] == {"queued": 100, "completed": 1, "failed": 1}
    assert batch["available"] == batch["with_warnings"] == 1
    assert batch["usage"]["main"]["total_tokens"] == 12
    assert batch["usage"]["term"]["calls"] == 1
    assert batch["usage"]["retry"]["total_tokens"] == 6
    assert batch["usage"]["cache_hits"] == 4
    assert batch["usage"]["unknown_usage"] == 1
    assert len(manager.db.jobs(status="failed", batch_id="papers")) == 1
    assert client.get(base + "/archive").status_code == 200


def test_history_cursor_stays_stable_while_jobs_arrive(local):
    client, manager = local
    older = [submit(client, data={"batch_id": "history"}).json()["id"] for _ in range(6)]
    first = client.get(API + "/jobs?limit=3").json()
    assert [job["id"] for job in first] == older[::-1][:3]
    submit(client)
    second = client.get(
        API + "/jobs", params={"limit": 3, "before_id": first[-1]["id"], "batch_id": "history"}
    ).json()
    assert [job["id"] for job in second] == older[::-1][3:]
    assert manager.db.jobs(before_id=second[-1]["id"]) == []
    cursor = first[-1]
    manager.cancel(cursor["id"])
    assert manager.delete(cursor["id"])
    params = {"before_created_at": cursor["created_at"], "batch_id": "history"}
    assert client.get(API + "/jobs", params=params).status_code == 422
    params["before_id"] = cursor["id"]
    assert client.get(API + "/jobs", params=params).json() == second


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.8", "server.local"])
def test_non_loopback_requires_shared_and_token(host, monkeypatch):
    monkeypatch.setenv("TEAM_TOKEN", "member")
    with pytest.raises(ValueError):
        Auth(ServerSettings(host=host, member_token_env="TEAM_TOKEN"))
    with pytest.raises(ValueError):
        Auth(ServerSettings(host=host, shared=True))
    Auth(ServerSettings(host=host, shared=True, member_token_env="TEAM_TOKEN"))


def test_shared_auth_roles_and_redaction(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "admin-test")
    monkeypatch.setenv("MEMBER_TOKEN", "member-test")
    monkeypatch.setenv("FIXTURE_KEY", "sensitive")
    container = services(
        tmp_path,
        host="0.0.0.0",
        shared=True,
        member_token_env="MEMBER_TOKEN",
        admin_token_env="ADMIN_TOKEN",
    )
    app = create_app(container)
    member = {"Authorization": "Bearer member-test"}
    admin = {"Authorization": "Bearer admin-test"}
    with TestClient(app, base_url="http://team.local", client=("192.168.1.2", 1000)) as client:
        for suffix in ("/jobs", "/profiles", "/jobs/x/artifacts/mono", "/jobs/x/events", "/cache"):
            assert client.get(API + suffix).status_code == 401
        assert client.get(API + "/jobs", headers=admin).status_code == 401
        created = submit(client, headers=member)
        assert created.status_code == 202
        job_url = API + "/jobs/" + created.json()["id"]
        detail = client.get(job_url, headers=member)
        assert detail.status_code == 200
        conditional = {"If-None-Match": detail.headers["etag"]}
        assert client.get(job_url, headers=conditional).status_code == 401
        assert client.get(job_url, headers=member | conditional).status_code == 304
        for verb in ("cancel", "retry"):
            assert client.post(job_url + "/" + verb, headers=member).status_code == 403
        assert client.get(job_url, headers=member).json()["status"] == "queued"
        listed = client.get(API + "/profiles", headers=member)
        assert listed.json()["a"]["has_api_key"]
        assert not any(s in listed.text for s in ["FIXTURE_KEY", "sensitive", "api_key_env"])
        assert client.post(API + "/cache/clear", headers=member).status_code == 403
        assert (
            client.put(
                API + "/profiles/b", headers=member, json={"profile": {"preset": "openai"}}
            ).status_code
            == 403
        )
        assert client.delete(API + "/profiles/a", headers=member).status_code == 403
        assert client.post(API + "/profiles/a/test", headers=member).status_code == 403
        assert (
            submit(
                client, headers=member, data={"options": '{"api_key_env":"FIXTURE_KEY"}'}
            ).status_code
            == 422
        )
        assert "sensitive" not in client.get(API + "/jobs", headers=member).text
    with TestClient(create_app(container), base_url=ORIGIN, client=LOCAL, headers=admin) as client:
        assert client.get(job_url, headers=conditional).status_code == 200
        assert client.post(job_url + "/cancel").json()["status"] == "cancelled"
        assert client.post(job_url + "/retry").status_code == 202
        path = API + "/profiles/a"
        change = {
            "profile": {"endpoint": "https://example.org", "model": "updated"},
            "key": {"action": "keep"},
        }
        updated = client.put(path, json=change)
        assert updated.status_code == 200 and updated.json()["has_api_key"]
        assert (
            "FIXTURE_KEY" not in updated.text
            and "sensitive" not in container.profiles.path.read_text()
        )
        change["key"] = {"action": "replace", "api_key_env": "********"}
        assert client.put(path, json=change).status_code == 422
        change["key"] = {"action": "clear"}
        assert not client.put(path, json=change).json()["has_api_key"]
        change["profile"]["api_key"] = "sensitive"
        response = client.put(path, json=change)
        assert response.status_code == 422 and "sensitive" not in response.text


def test_cookie_origin_and_csrf(local):
    client, _ = local
    path = API + "/session"
    assert client.post(path, json={"token": ""}).status_code == 403
    assert client.post(path, headers={"Origin": "https://other"}, json={}).status_code == 403
    result = client.post(path, headers={"Origin": ORIGIN}, json={})
    assert result.status_code == 200
    assert (
        "httponly" in result.headers["set-cookie"].lower()
        and "samesite=strict" in result.headers["set-cookie"].lower()
    )
    csrf = {"X-CSRF-Token": result.json()["csrf"]}
    assert submit(client).status_code == 403
    assert submit(client, headers={"Origin": ORIGIN}).status_code == 403
    assert submit(client, headers={"Origin": "https://other", **csrf}).status_code == 403
    assert submit(client, headers={"Origin": ORIGIN, **csrf}).status_code == 202
    assert client.delete(path, headers={"Origin": ORIGIN, **csrf}).status_code == 204


def test_sse_write_timeout():
    async def app(scope, receive, send):
        await send({"type": "http.response.body", "body": b"data: ok\n\n"})

    async def never(_):
        await asyncio.Event().wait()

    guard = Guard(app, Auth(ServerSettings()), 1024, write_timeout=0.02)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/jobs/x/events",
        "scheme": "http",
        "client": LOCAL,
        "headers": [(b"host", b"127.0.0.1")],
        "query_string": b"",
    }
    with pytest.raises(OSError, match="SSE write timeout"):
        asyncio.run(guard(scope, None, never))


@pytest.mark.parametrize(
    ("payload", "status"),
    [({"cache_epoch": 7}, 200), ({"error": "operation_failed"}, 503), ({}, 503), (None, 503)],
)
def test_clear_requires_worker_acknowledgement(local, monkeypatch, payload, status):
    import threading

    from pdftrans.runtime.worker_pool import Message

    client, manager = local
    manager.worker.ready = True

    def send(name, request_id, **options):
        assert name == "clear"
        if payload is None:
            raise BrokenPipeError

        def respond():
            with manager._lock:
                manager._message(
                    Message(manager.worker.generation, "reply", request_id, data=payload)
                )

        threading.Thread(target=respond).start()

    monkeypatch.setattr(manager.worker, "send", send)
    res = client.post(API + "/cache/clear")
    assert res.status_code == status
    assert not manager._calls
    if status == 200:
        assert res.json() == payload
    else:
        assert res.json()["detail"] in {"operation_failed", "worker_lost"}


def test_personal_admin_login_can_end_the_session(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_TOKEN", "local-credential")
    container = services(tmp_path, admin_token_env="LOCAL_TOKEN")
    with TestClient(create_app(container), base_url=ORIGIN, client=LOCAL) as client:
        session = API + "/session"
        assert client.get(session).status_code == 401
        assert (
            client.post(session, headers={"Origin": ORIGIN}, json={"token": "wrong"}).status_code
            == 401
        )
        who = client.post(
            session, headers={"Origin": ORIGIN}, json={"token": "local-credential"}
        ).json()
        assert who["role"] == "admin" and who["requires_login"] and not who["shared"]
        assert client.get(API + "/jobs").status_code == 200
        assert (
            client.delete(
                session, headers={"Origin": ORIGIN, "X-CSRF-Token": who["csrf"]}
            ).status_code
            == 204
        )
        assert client.get(API + "/jobs").status_code == 401


def test_lease_released_even_if_response_construction_fails(local, monkeypatch):
    from pdftrans.server.routes import jobs

    client, manager = local
    job_id = submit(client).json()["id"]
    running = manager._change(manager.db.get(job_id), status="running")
    manager._finish(running, staged(manager, job_id))

    def fail(*args, **kwargs):
        raise RuntimeError("construction failed")

    monkeypatch.setattr(jobs, "FileResponse", fail)
    with pytest.raises(RuntimeError, match="construction failed"):
        client.get(f"{API}/jobs/{job_id}/artifacts/mono")
    manager.workspace._expiry.clear()
    assert not manager.workspace.busy(job_id)


def test_archive_skips_jobs_expiring_during_selection(local, monkeypatch):
    from pdftrans.runtime.job_manager import Expired

    client, manager = local
    ids = []
    for _ in range(2):
        job_id = submit(client, data={"batch_id": "papers"}).json()["id"]
        running = manager._change(manager.db.get(job_id), status="running")
        manager._finish(running, staged(manager, job_id))
        ids.append(job_id)
    download = manager.download
    expired = {ids[0]}

    def lease(job_id, kind):
        if job_id in expired:
            raise Expired(job_id)
        return download(job_id, kind)

    monkeypatch.setattr(manager, "download", lease)
    route = API + "/batches/papers/archive"
    with zipfile.ZipFile(io.BytesIO(client.get(route).content)) as archive:
        assert len(archive.namelist()) == 1 and archive.namelist()[0].startswith(ids[1] + "/")
    expired.add(ids[1])
    assert client.get(route).status_code == 404


def test_compact_lists_leave_details_and_public_defaults_intact(local):
    from pdftrans.engine.models import PageMapping

    client, manager = local
    job_id = submit(client).json()["id"]
    running = manager._change(manager.db.get(job_id), status="running")
    result = staged(manager, job_id)
    result.page_map = [
        PageMapping(source_page=1, artifact_kind="mono", artifact_page=1, side="full")
    ]
    result.warnings = [JobWarning(code="style_lost", paragraphs=["p1"], pages=[1])]
    result.summary.style_issues = ["p1"]
    result.summary.number_issues = ["p2"]
    result.summary.number_reviews = ["p3"]
    manager._finish(running, result)
    entry = client.get(API + "/jobs?compact=true").json()[0]
    assert not entry["page_map"] and not entry["summary"]["style_issues"]
    assert not entry["summary"]["number_issues"] and not entry["summary"]["number_reviews"]
    assert not entry["warnings"][0]["paragraphs"]
    assert not entry["warnings"][0]["pages"]
    assert entry["warnings"][0]["page_ranges"] == [[1, 1]]
    assert entry["warnings"][0]["page_count"] == 1
    full = client.get(API + "/jobs").json()[0]
    assert full == client.get(API + "/jobs/" + job_id).json()
    assert full["page_map"] and full["summary"]["style_issues"] == ["p1"]
    assert full["summary"]["number_issues"] == ["p2"]
    assert full["summary"]["number_reviews"] == ["p3"]
    assert full["warnings"][0]["paragraphs"] == ["p1"]
    assert full["warnings"][0]["pages"] == [1]
    assert "schema" in client.get(API + "/providers").json()
    assert "schema" not in client.get(API + "/providers?include_schema=false").json()
    assert client.get(API + "/profiles").json()["a"]["llm"]


def test_validation_identifies_fields_without_echoing_input(local):
    client, _ = local
    response = client.put(
        API + "/profiles/b",
        json={"profile": {"preset": "deepseek", "qps": "sensitive", "sensitive-field": "private"}},
    )
    assert response.status_code == 422
    assert "sensitive" not in response.text and "private" not in response.text
    assert "profile.qps" in {issue["field"] for issue in response.json()["errors"]}


def test_tls_proxy_is_member_only_and_protects_api_docs(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM", "member-test")
    monkeypatch.setenv("ADMIN", "admin-test")
    container = services(
        tmp_path,
        shared=True,
        member_token_env="TEAM",
        admin_token_env="ADMIN",
        public_origin="https://TEAM.example:443/",
    )
    with TestClient(create_app(container), base_url="http://team.example", client=LOCAL) as client:
        for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
            assert client.get(path).status_code == 401
            assert (
                client.get(path, headers={"Authorization": "Bearer member-test"}).status_code == 200
            )
        assert (
            client.get(API + "/jobs", headers={"Authorization": "Bearer admin-test"}).status_code
            == 401
        )
        path = API + "/session"
        payload = {"token": "member-test"}
        assert (
            client.post(path, headers={"Origin": "http://team.example"}, json=payload).status_code
            == 403
        )
        login = client.post(path, headers={"Origin": "https://team.example"}, json=payload)
        assert login.json()["role"] == "member" and "secure" in login.headers["set-cookie"].lower()


def test_login_limits_and_session_eviction(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM", "member-test")
    container = services(tmp_path, shared=True, member_token_env="TEAM")
    container.auth.MAX_LOGIN_FAILURES = container.auth.MAX_SESSIONS = 2
    with TestClient(create_app(container), base_url=ORIGIN, client=LOCAL) as client:

        def login(token):
            client.cookies.clear()
            return client.post(API + "/session", headers={"Origin": ORIGIN}, json={"token": token})

        for i in range(3):
            assert login("member-test").status_code == 200
            if i == 0:
                first = next(iter(container.auth.sessions))
        assert len(container.auth.sessions) == 2 and first not in container.auth.sessions
        assert login("bad").status_code == login("bad").status_code == 401
        limited = login("bad")
        assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0


@pytest.mark.parametrize(
    "value", ["http://team.example", "https://team.example/tools", "https://user@team.example"]
)
def test_public_origin_requires_https_without_credentials_or_path(value):
    with pytest.raises(ValueError):
        ServerSettings(shared=True, public_origin=value)


def test_public_origin_requires_shared_mode():
    with pytest.raises(ValueError, match="shared mode"):
        Auth(ServerSettings(public_origin="https://team.example"))


def test_login_budget_is_shared_across_methods_and_separates_proxy_from_local(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("TEAM", "member-test")
    monkeypatch.setenv("ADMIN", "admin-test")
    container = services(
        tmp_path,
        shared=True,
        member_token_env="TEAM",
        admin_token_env="ADMIN",
        public_origin="https://team.example",
    )
    container.auth.MAX_LOGIN_FAILURES = 2
    with TestClient(create_app(container), base_url=ORIGIN, client=LOCAL) as client:
        headers = {"Host": "team.example", "Origin": "https://team.example"}
        auth = {**headers, "Authorization": "Bearer invalid"}
        assert client.get(API + "/jobs", headers=auth).status_code == 401
        member = {**headers, "Authorization": "Bearer member-test"}
        assert client.get(API + "/jobs", headers=member).status_code == 200
        assert (
            client.post(API + "/session", headers=headers, json={"token": "bad"}).status_code == 401
        )
        limited = client.get(API + "/jobs", headers=auth)
        assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0
        local = client.post(
            API + "/session", headers={"Origin": ORIGIN}, json={"token": "admin-test"}
        )
        assert local.json()["role"] == "admin"


def test_delete_requires_terminal_released_job_and_cascades(local):
    client, manager = local
    headers = {"Idempotency-Key": "can-reuse-after-delete"}
    job_id = submit(client, headers=headers).json()["id"]
    route = API + "/jobs/" + job_id
    assert client.delete(route).json()["detail"] == "job_active"
    running = manager._change(manager.db.get(job_id), status="running")
    manager._finish(running, staged(manager, job_id))
    manager._active = job_id
    assert client.delete(route).json()["detail"] == "job_busy"
    manager._active = None
    path = manager.download(job_id, "mono")
    assert client.delete(route).status_code == 409 and path.exists()
    manager.workspace.release(job_id, 0)
    assert client.delete(route).status_code == 204
    assert client.get(route).status_code == client.delete(route).status_code == 404
    assert not path.exists() and not manager.workspace.inputs(job_id).exists()
    assert not manager.db.db.execute("SELECT 1 FROM events WHERE job_id=?", (job_id,)).fetchone()
    assert submit(client, headers=headers).json()["id"] != job_id


def test_delete_defers_locked_files_and_blocks_members(local, monkeypatch):
    client, manager = local
    job_id = submit(client).json()["id"]
    manager.cancel(job_id)
    route = API + "/jobs/" + job_id
    auth = client.app.state.container.auth
    with monkeypatch.context() as patch:
        patch.setattr(auth, "shared", True)
        patch.setattr(auth, "member", "test")
        assert client.delete(route, headers={"Authorization": "Bearer test"}).status_code == 403

    def locked(_):
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(manager.workspace, "delete", locked)
        assert client.delete(route).status_code == 202
    assert client.get(route).status_code == 404 and manager.workspace.inputs(job_id).exists()
    manager.collect()
    assert not manager.workspace.inputs(job_id).exists()


def test_streaming_zip_bounds_chunks_and_supports_zip64(tmp_path, monkeypatch):
    from contextlib import ExitStack

    from pdftrans.server.routes.jobs import _zip_chunks

    original = b"x" * (2 * 1024 * 1024 + 123)
    path = tmp_path / "large.pdf"
    path.write_bytes(original)
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 1024)
    chunks = list(_zip_chunks([(ExitStack(), [(path, "large.pdf")])]))
    assert chunks[0].startswith(b"PK") and max(map(len, chunks)) <= 1 << 20
    with zipfile.ZipFile(io.BytesIO(b"".join(chunks))) as archive:
        assert archive.read("large.pdf") == original
        assert archive.getinfo("large.pdf").compress_type == zipfile.ZIP_STORED
