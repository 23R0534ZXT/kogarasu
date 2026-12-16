"""Check the real AWS S3 attachment route against an authorized read-only object."""

import argparse
import hashlib
import json
import os
import ssl
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from boto3.session import Session
from botocore import UNSIGNED
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from fireblade.web.memory_remote import CONNECTORS_ENV, MemoryRemote
from fireblade.web.memory_sources import MemorySources
from fireblade.web.server import create_app
from scripts.recette.host_memory import require

PUBLIC = (
    "amazon-ssm-us-east-2",
    "us-east-2",
    "latest/debian_amd64/amazon-ssm-agent.deb.sig",
    "xv5iQ3sRX0neyB7BCbzSswXSEgPJi8CD",
)
PREFIX = "KOGARASU_S3_RECIPE"


def configure_credentials(public):
    if public:
        access, secret, token = "unsigned-test-placeholder", "unsigned-test-placeholder", None
    else:
        os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")
        current = Session().get_credentials()
        require(current is not None, "An authorized AWS test identity is required for signed S3")
        frozen = current.get_frozen_credentials()
        access, secret, token = frozen.access_key, frozen.secret_key, frozen.token
    os.environ[PREFIX + "_ACCESS_KEY_ID"] = access
    os.environ[PREFIX + "_SECRET_ACCESS_KEY"] = secret
    if token:
        os.environ[PREFIX + "_SESSION_TOKEN"] = token
    else:
        os.environ.pop(PREFIX + "_SESSION_TOKEN", None)


def qualify(root, bucket, region, key, version_id, public):
    configure_credentials(public)
    config = {"bucket": bucket, "region": region, "credential_prefix": PREFIX}
    if ca_bundle := ssl.get_default_verify_paths().cafile:
        config["ca_bundle"] = ca_bundle
    os.environ[CONNECTORS_ENV] = json.dumps({"aws-recipe": config})

    original = MemoryRemote._client
    requests = []

    def observe(remote, options):
        sdk = original(remote, options)
        require(
            sdk.meta.endpoint_url
            in {f"https://s3.{region}.amazonaws.com", "https://s3.amazonaws.com"},
            "The connector resolved outside the AWS S3 endpoint",
        )
        if public:
            sdk.meta.events.register_first("choose-signer.s3", lambda **_: UNSIGNED)

        def audit(request, **_):
            signed = request.headers.get("Authorization") is not None
            require(signed is not public, "The AWS request used the wrong signing mode")
            query = parse_qs(urlsplit(request.url).query)
            requests.append(
                (request.method, request.headers.get("If-Match"), query.get("versionId"))
            )

        sdk.meta.events.register_first("before-send.s3", audit)
        return sdk

    with closing(observe(MemoryRemote({"aws-recipe": config}), config)) as reference:
        params = {"Bucket": bucket, "Key": key}
        if version_id:
            params["VersionId"] = version_id
        info = reference.head_object(**params)
        etag = info["ETag"]
        version = info.get("VersionId")
        require(not version_id or version_id == version, "AWS returned a different object version")
        if version:
            params["VersionId"] = version
        try:
            rejected = reference.get_object(**params, IfMatch='"00000000000000000000000000000000"')
        except ClientError as error:
            require(
                error.response["ResponseMetadata"]["HTTPStatusCode"] == 412,
                "AWS did not reject the bad ETag",
            )
        else:
            rejected["Body"].close()
            raise ValueError("AWS accepted an incorrect ETag")
        readback = reference.get_object(**params, IfMatch=etag)
        with closing(readback["Body"]) as stream:
            checksum = hashlib.sha256()
            length = 0
            while block := stream.read(1024**2):
                checksum.update(block)
                length += len(block)
        require(length == info["ContentLength"] and length > 0, "Reference response is incomplete")
        expected = checksum.hexdigest()
    requests.clear()

    app = create_app(root)
    with patch.object(MemoryRemote, "_client", observe), TestClient(app) as client:
        created = client.post("/api/cases", json={"name": "AWS S3 object transport qualification"})
        require(created.status_code == 200, "Could not create the qualification case")
        case = created.json()["id"]
        endpoint = f"/api/cases/{case}/memory"
        payload = {"connector_id": "aws-recipe", "key": key, "os": "linux", "name": "s3-recipe.raw"}
        if version_id:
            payload["version_id"] = version_id
        response = client.post(endpoint + "/sources/remote", json=payload)
        require(
            response.status_code == 201, f"Remote attachment returned HTTP {response.status_code}"
        )
        source = response.json()
        require(
            source["size"] == length and source["sha256"] == expected, "The copy differs from AWS"
        )
        provenance = source["remote"]
        require(
            provenance["etag"] == etag
            and provenance.get("version_id") == version
            and provenance["bucket"] == bucket
            and provenance["key"] == key,
            "The source receipt differs from the AWS response",
        )
        require(client.get(endpoint).json()["sources"] == [source], "The source was not persisted")
        stored = MemorySources(root / case).source_path(source["id"])
        with stored.open("rb") as stream:
            require(
                hashlib.file_digest(stream, "sha256").hexdigest() == expected,
                "Stored bytes changed",
            )

    require(
        [method for method, _, _ in requests] == ["HEAD", "GET"], "Unexpected AWS request sequence"
    )
    require(requests[1][1] in (etag, etag.encode()), "The download did not pin the ETag")
    require(
        requests[1][2] == ([version] if version else None), "The download did not pin the version"
    )
    return {
        "aws_service": "S3",
        "region": region,
        "authentication": "public-unsigned-test-transport" if public else "SigV4",
        "bytes": length,
        "sha256": expected,
        "version_recorded": version is not None,
        "wrong_etag_http": 412,
        "verified_copy": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scratch", type=Path, required=True, help="Local scratch with room for one copy"
    )
    parser.add_argument(
        "--public", action="store_true", help="Run the independent public-object transport test"
    )
    for option in ("bucket", "region", "key"):
        parser.add_argument("--" + option)
    parser.add_argument("--version-id", help="Optional exact version of the authorized object")
    args = parser.parse_args()
    explicit = (args.bucket, args.region, args.key)
    if args.public and (any(explicit) or args.version_id) or not args.public and not all(explicit):
        parser.error("Choose --public or all of --bucket, --region and --key")
    with tempfile.TemporaryDirectory(prefix="s3-recipe-", dir=args.scratch) as root:
        obj = PUBLIC if args.public else (*explicit, args.version_id)
        print(json.dumps(qualify(Path(root), *obj, args.public)))


if __name__ == "__main__":
    main()
