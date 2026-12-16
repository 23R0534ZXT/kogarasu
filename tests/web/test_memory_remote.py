import hashlib
import os
from importlib import import_module
from io import BytesIO

import pytest

from fireblade.web.memory_sources import MemorySources

requires_host_storage = pytest.mark.skipif(
    os.name != "posix", reason="Memory acquisition uses POSIX storage"
)


@pytest.fixture
def remote_module():
    return import_module("fireblade.web.memory_remote")


@pytest.fixture
def configured_remote(remote_module, monkeypatch):
    monkeypatch.setenv(
        "FIREBLADE_MEMORY_S3_CONNECTORS",
        '{"captures":{"bucket":"memory-evidence","endpoint_url":"https://s3.example.test:9443",'
        '"prefix":"captures/","credential_prefix":"CAPTURE_S3"}}',
    )
    monkeypatch.setenv("CAPTURE_S3_ACCESS_KEY_ID", "test-access-key")
    monkeypatch.setenv("CAPTURE_S3_SECRET_ACCESS_KEY", "test-secret-key")
    return remote_module.MemoryRemote.from_environment()


def test_offline_hides_remote_connectors_and_refuses_attachment(
    configured_remote, tmp_path, monkeypatch
):
    monkeypatch.setenv("FIREBLADE_OFFLINE", "true")
    assert configured_remote.list_connectors() == []
    with pytest.raises(ValueError, match="offline"):
        configured_remote.attach(MemorySources(tmp_path), "captures", "captures/mem.raw", "linux")


@requires_host_storage
def test_attachment_uses_opaque_etag_and_version_and_copies_to_the_case(
    configured_remote, remote_module, tmp_path, monkeypatch
):
    stubber = pytest.importorskip("botocore.stub")
    response = pytest.importorskip("botocore.response")
    client = configured_remote._client(configured_remote.connectors["captures"])
    heads = {"Bucket": "memory-evidence", "Key": "captures/mem.raw"}
    body = b"test memory acquisition"
    fields = {"ETag": '"multipart-token-42"', "VersionId": "v/one+", "ContentLength": len(body)}
    monkeypatch.setattr(remote_module.MemoryRemote, "_client", lambda self, connector: client)

    with stubber.Stubber(client) as stub:
        stub.add_response("head_object", fields, heads)
        stub.add_response(
            "get_object",
            {**fields, "Body": response.StreamingBody(BytesIO(body), len(body))},
            {**heads, "VersionId": "v/one+", "IfMatch": '"multipart-token-42"'},
        )
        storage = MemorySources(tmp_path)
        source = configured_remote.attach(storage, "captures", "captures/mem.raw", "linux")
        stub.assert_no_pending_responses()

    assert source["sha256"] == hashlib.sha256(body).hexdigest()
    assert source["size"] == len(body)
    assert source["name"] == "mem.raw"
    assert storage.list_sources() == [source]
    assert all("test-secret-key" not in file.read_text() for file in tmp_path.rglob("*.json"))
    assert configured_remote.list_connectors() == [{"id": "captures"}]


@requires_host_storage
def test_remote_provenance_preserves_distinct_objects_and_versions_in_portable_case(
    configured_remote, remote_module, tmp_path, monkeypatch
):
    from fireblade.core.case_package import export_package, import_package
    from fireblade.core.investigations import InvestigationLibrary

    stubber = pytest.importorskip("botocore.stub")
    response = pytest.importorskip("botocore.response")
    client = configured_remote._client(configured_remote.connectors["captures"])
    monkeypatch.setattr(remote_module.MemoryRemote, "_client", lambda self, connector: client)
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Remote memory evidence")
    store = MemorySources(library.folder(data["id"]))
    body = b"same memory acquisition"
    objects = (
        ("captures/site-a/capture.raw", "v/one+"),
        ("captures/site-b/capture.raw", "v/one+"),
        ("captures/site-a/capture.raw", "v/two+"),
    )
    sources = []
    with stubber.Stubber(client) as stub:
        for key, version in objects:
            params = {"Bucket": "memory-evidence", "Key": key, "VersionId": version}
            fields = {
                "ETag": '"opaque-same-etag"',
                "VersionId": version,
                "ContentLength": len(body),
            }
            stub.add_response("head_object", fields, params)
            stub.add_response(
                "get_object",
                {**fields, "Body": response.StreamingBody(BytesIO(body), len(body))},
                {**params, "IfMatch": '"opaque-same-etag"'},
            )
            sources.append(
                configured_remote.attach(store, "captures", key, "windows", version_id=version)
            )
        stub.assert_no_pending_responses()

    assert len({source["id"] for source in sources}) == 3
    assert {source["sha256"] for source in sources} == {hashlib.sha256(body).hexdigest()}
    for source, (key, version) in zip(sources, objects, strict=True):
        assert source["remote"] == {
            "connector_id": "captures",
            "bucket": "memory-evidence",
            "key": key,
            "version_id": version,
            "etag": '"opaque-same-etag"',
        }

    archive = tmp_path / "portable.fireblade"
    export_package(library, data, [], -1, archive, include_case_files=True, include_sources=True)
    monkeypatch.delenv("FIREBLADE_MEMORY_S3_CONNECTORS")
    monkeypatch.setenv("FIREBLADE_OFFLINE", "1")
    target = InvestigationLibrary(tmp_path / "restored")
    restored = import_package(target, archive)["case"]
    reopened = MemorySources(target.folder(restored["id"]))
    for source in sources:
        assert reopened.get_source(source["id"]) == source
        assert reopened.source_path(source["id"]).read_bytes() == body


@requires_host_storage
def test_attachment_rejects_replaced_object_and_hides_provider_error(
    configured_remote, remote_module, tmp_path, monkeypatch
):
    stubber = pytest.importorskip("botocore.stub")
    client = configured_remote._client(configured_remote.connectors["captures"])
    heads = {"Bucket": "memory-evidence", "Key": "captures/mem.raw"}
    monkeypatch.setattr(remote_module.MemoryRemote, "_client", lambda self, connector: client)
    storage = MemorySources(tmp_path)
    with stubber.Stubber(client) as stub:
        stub.add_response("head_object", {"ETag": '"good-token"', "ContentLength": 24}, heads)
        stub.add_client_error(
            "get_object",
            service_error_code="PreconditionFailed",
            service_message="transport-error-with-test-secret-key",
            http_status_code=412,
            expected_params={**heads, "IfMatch": '"good-token"'},
        )
        with pytest.raises(ValueError, match="changed") as failure:
            configured_remote.attach(storage, "captures", "captures/mem.raw", "linux")
    assert "test-secret-key" not in str(failure.value)
    assert storage.list_sources() == []


@requires_host_storage
def test_attachment_discards_partial_streams(
    configured_remote, remote_module, tmp_path, monkeypatch
):
    stubber = pytest.importorskip("botocore.stub")
    response = pytest.importorskip("botocore.response")
    client = configured_remote._client(configured_remote.connectors["captures"])
    headers = {"ETag": '"token"', "ContentLength": 24}
    params = {"Bucket": "memory-evidence", "Key": "captures/mem.raw"}
    monkeypatch.setattr(remote_module.MemoryRemote, "_client", lambda self, connector: client)
    storage = MemorySources(tmp_path)
    with stubber.Stubber(client) as stub:
        stub.add_response("head_object", headers, params)
        stub.add_response(
            "get_object",
            {**headers, "Body": response.StreamingBody(BytesIO(b"partial"), 24)},
            {**params, "IfMatch": '"token"'},
        )
        with pytest.raises(remote_module.RemoteMemoryUnavailable, match="complete"):
            configured_remote.attach(storage, "captures", "captures/mem.raw", "linux")
    assert storage.list_sources() == []
    assert list(tmp_path.rglob("*.partial")) == []


def test_s3_connector_does_not_discover_credentials_from_external_providers(
    remote_module, monkeypatch
):
    session = pytest.importorskip("boto3.session")

    def reject_credential_discovery():
        pytest.fail("The SDK must not start ambient S3 credential discovery")

    monkeypatch.setattr(session, "Session", reject_credential_discovery)
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
    with pytest.raises(remote_module.RemoteMemoryUnavailable, match="credentials"):
        remote_module.MemoryRemote({})._client({"bucket": "memory-evidence"})


def test_remote_configuration_rejects_insecure_endpoints(remote_module, monkeypatch):
    monkeypatch.setenv(
        "FIREBLADE_MEMORY_S3_CONNECTORS",
        '{"captures":{"bucket":"memory-evidence","endpoint_url":"http://s3.example.test"}}',
    )
    with pytest.raises(ValueError, match="HTTPS"):
        remote_module.MemoryRemote.from_environment()


def test_remote_attachment_does_not_allow_key_prefix_escape(configured_remote, tmp_path):
    storage = MemorySources(tmp_path)
    with pytest.raises(ValueError, match="key"):
        configured_remote.attach(storage, "captures", "captures/../private.raw", "linux")
    with pytest.raises(ValueError, match="prefix"):
        configured_remote.attach(storage, "captures", "outside/mem.raw", "linux")


def test_signed_requests_are_restricted_to_the_configured_https_origin(configured_remote):
    awsrequest = pytest.importorskip("botocore.awsrequest")
    client = configured_remote._client(configured_remote.connectors["captures"])
    for bad in ("http://s3.example.test:9443/mem.raw", "https://different.example.test/mem.raw"):
        with pytest.raises(ValueError, match="origin"):
            events = client.meta.events
            events.emit("before-send.s3.GetObject", request=awsrequest.AWSRequest(url=bad))
