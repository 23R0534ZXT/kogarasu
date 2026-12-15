"""Copy evidence from administrator-approved S3 and MinIO connectors."""

import json
import os
import re
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from fireblade.web import offline
from fireblade.web.memory_sources import (
    BLOCK_BYTES,
    MAX_SOURCE_BYTES,
    _validate_name,
    _validate_size,
)

CONNECTORS_ENV = "FIREBLADE_MEMORY_S3_CONNECTORS"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
_CREDENTIAL_PREFIX = re.compile(r"[A-Z_][A-Z_0-9]{0,62}")
_REGION = re.compile(r"[a-z][a-z0-9-]{0,62}")
_ETAG = re.compile(r'"[!#-~]+"')
_OPTIONS = {"bucket", "endpoint_url", "region", "prefix", "credential_prefix", "ca_bundle"}


class RemoteMemoryUnavailable(ValueError):
    """The configured object store cannot be used at present."""


class RemoteMemoryChanged(ValueError):
    """The remote object no longer matches the inspected version."""


def _origin(url):
    try:
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
        ):
            raise ValueError
        return (parts.scheme, parts.hostname, parts.port or 443)
    except (ValueError, TypeError, AttributeError):
        raise ValueError("An approved HTTPS object-store origin is required.") from None


def _object_key(key):
    if (
        not isinstance(key, str)
        or not 1 <= len(key.encode("utf-8", errors="surrogatepass")) <= 1024
        or any(part in ("", ".", "..") for part in key.split("/"))
        or any(ord(char) < 32 or ord(char) == 127 or char == "\\" for char in key)
    ):
        raise ValueError("An object key without relative path segments is required.")
    return key


def _version_id(value):
    if value is not None and (
        not isinstance(value, str)
        or not 1 <= len(value) <= 1024
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError("The object version identifier is invalid.")
    return value


class MemoryRemote:
    """Resolve analyst-selected keys using only admin-provisioned connection settings."""

    def __init__(self, connectors):
        if not isinstance(connectors, dict) or len(connectors) > 32:
            raise ValueError("Invalid object-store connector configuration.")
        self.connectors = {}
        for identifier, options in connectors.items():
            if not isinstance(identifier, str) or not _NAME.fullmatch(identifier):
                raise ValueError("Invalid object-store connector identifier.")
            if (
                not isinstance(options, dict)
                or options.keys() - _OPTIONS
                or any(not isinstance(value, str) for value in options.values())
            ):
                raise ValueError("Invalid object-store connector options.")
            bucket = options.get("bucket", "")
            if not _BUCKET.fullmatch(bucket):
                raise ValueError("The object-store connector requires a valid bucket name.")
            endpoint = options.get("endpoint_url")
            if endpoint is not None:
                _origin(endpoint)
                parts = urlsplit(endpoint)
                if (
                    parts.path not in ("", "/")
                    or parts.query
                    or parts.fragment
                    or any(char.isspace() for char in endpoint)
                ):
                    raise ValueError(
                        "Configure the HTTPS object-store origin without a path or query."
                    )
            if not _REGION.fullmatch(options.get("region", "us-east-1")):
                raise ValueError("Invalid object-store region.")
            prefix = options.get("prefix", "")
            if prefix:
                if not prefix.endswith("/"):
                    raise ValueError("Configure the object-store prefix with a trailing slash.")
                _object_key(prefix[:-1])
            if "credential_prefix" in options and not _CREDENTIAL_PREFIX.fullmatch(
                options["credential_prefix"]
            ):
                raise ValueError("Invalid object-store credential variable prefix.")
            if "ca_bundle" in options and not Path(options["ca_bundle"]).is_absolute():
                raise ValueError("Configure a CA bundle using an absolute path.")
            self.connectors[identifier] = dict(options)

    @classmethod
    def from_environment(cls):
        """Read non-secret connector configuration supplied by the Host administrator."""
        if offline.enabled():
            return cls({})
        data = os.environ.get(CONNECTORS_ENV, "{}")
        if len(data) > 32768:
            raise ValueError("The object-store connector configuration is too large.")
        try:
            connectors = json.loads(data)
        except ValueError:
            raise ValueError("The object-store connector configuration is invalid JSON.") from None
        return cls(connectors)

    def list_connectors(self):
        return (
            []
            if offline.enabled()
            else [{"id": identifier} for identifier in sorted(self.connectors)]
        )

    def _client(self, connector):
        try:
            from boto3.session import Session
            from botocore.config import Config
        except ImportError:
            raise RemoteMemoryUnavailable(
                "S3 and MinIO support is unavailable in this Host."
            ) from None

        prefix = connector.get("credential_prefix", "AWS")
        access_key = os.environ.get(prefix + "_ACCESS_KEY_ID")
        secret_key = os.environ.get(prefix + "_SECRET_ACCESS_KEY")
        if not (access_key and secret_key):
            raise RemoteMemoryUnavailable("The object-store connector credentials are unavailable.")
        client = Session().client(
            "s3",
            endpoint_url=connector.get("endpoint_url"),
            region_name=connector.get("region", "us-east-1"),
            verify=connector.get("ca_bundle") or True,
            config=Config(
                signature_version="s3v4",
                s3={
                    "addressing_style": "path",
                    "us_east_1_regional_endpoint": "regional",
                    "use_accelerate_endpoint": False,
                    "use_arn_region": False,
                },
                use_fips_endpoint=False,
                use_dualstack_endpoint=False,
                ignore_configured_endpoint_urls=True,
                connect_timeout=8,
                read_timeout=30,
                retries={"mode": "standard", "total_max_attempts": 3},
            ),
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            aws_session_token=os.environ.get(prefix + "_SESSION_TOKEN"),
        )
        approved = _origin(client.meta.endpoint_url)

        def verify_origin(request, **_):
            if _origin(request.url) != approved:
                raise RemoteMemoryUnavailable(
                    "The object store attempted to change its approved HTTPS origin."
                )

        client.meta.events.register("before-send.s3", verify_origin)
        return client

    def attach(
        self, storage, connector_id, key, os_family, *, name=None, version_id=None, destination=""
    ):
        """Pin the inspected object, then publish a size-checked, hashed copy in the case."""
        if offline.enabled():
            raise RemoteMemoryUnavailable("Object-store attachment is unavailable in offline mode.")
        connector = self.connectors[connector_id]
        key = _object_key(key)
        if not key.startswith(connector.get("prefix", "")):
            raise ValueError("The object key is outside the configured prefix.")
        name = key.rsplit("/", 1)[-1] if name is None else name
        _validate_name(name, os_family)
        params = {"Bucket": connector["bucket"], "Key": key}
        if _version_id(version_id) is not None:
            params["VersionId"] = version_id
        try:
            from botocore.exceptions import BotoCoreError, ClientError
        except ImportError:
            raise RemoteMemoryUnavailable(
                "S3 and MinIO support is unavailable in this Host."
            ) from None

        try:
            with closing(self._client(connector)) as client:
                info = client.head_object(**params)
                size = info.get("ContentLength")
                if size is None:
                    raise RemoteMemoryUnavailable(
                        "The object store did not declare the object size."
                    )
                _validate_size(size, MAX_SOURCE_BYTES)
                etag = info.get("ETag")
                if not isinstance(etag, str) or len(etag) > 1024 or not _ETAG.fullmatch(etag):
                    raise RemoteMemoryUnavailable("The object store did not provide a usable ETag.")
                current_version = _version_id(info.get("VersionId"))
                if version_id is not None and current_version != version_id:
                    raise RemoteMemoryChanged(
                        "The requested object version has changed or is unavailable."
                    )
                if current_version is not None:
                    params["VersionId"] = current_version
                data = client.get_object(**params, IfMatch=etag)
                with closing(data["Body"]) as body:
                    if (
                        data.get("ETag") != etag
                        or data.get("ContentLength") != size
                        or data.get("VersionId") != current_version
                    ):
                        raise RemoteMemoryChanged("The remote object changed during attachment.")
                    return storage.add_source(
                        name,
                        os_family,
                        body.iter_chunks(chunk_size=BLOCK_BYTES),
                        expected_size=size,
                        destination=destination,
                    )
        except ClientError as error:
            status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if status == 412:
                raise RemoteMemoryChanged("The remote object changed during attachment.") from None
            if status == 404:
                raise FileNotFoundError(
                    "The requested remote object or version was not found."
                ) from None
            raise RemoteMemoryUnavailable(
                "The object store refused the attachment request."
            ) from None
        except BotoCoreError:
            raise RemoteMemoryUnavailable(
                "The object store could not complete the attachment."
            ) from None
