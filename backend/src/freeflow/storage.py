"""Object storage behind a tiny interface: in-memory (tests) and S3/MinIO.

Besides byte access (``put``/``get``/``head``/``delete``) the interface hands out
*presigned URLs*, so browsers move image bytes directly to and from the bucket and
the app only signs and verifies. Signing is an offline computation; the client that
signs is configured with the address the *browser* uses (``s3_public_endpoint``)
because SigV4 covers the Host header.
"""

from __future__ import annotations

import hmac
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

_NOT_FOUND = {"404", "NoSuchKey", "NotFound"}


@dataclass(frozen=True, slots=True)
class ObjectInfo:
    size: int
    content_type: str


@dataclass(frozen=True, slots=True)
class PresignedPut:
    url: str
    # Headers the client must send with the PUT (they are part of the signature).
    headers: dict[str, str]


class Storage(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...
    def get(self, key: str) -> bytes: ...
    def head(self, key: str) -> ObjectInfo | None:
        """Size and type of an object, or None when it does not exist."""

    def delete(self, keys: Sequence[str]) -> None:
        """Remove objects; keys that do not exist are ignored."""

    def presign_get(
        self, key: str, expires: int, content_type: str | None = None
    ) -> str:
        """URL that serves the object to anyone holding it for ``expires`` seconds."""

    def presign_put(
        self, key: str, content_type: str, size: int, expires: int
    ) -> PresignedPut:
        """URL that accepts exactly ``size`` bytes of ``content_type`` at ``key``."""

    def delete_prefix(self, prefix: str) -> int:
        """Delete every object whose key starts with ``prefix``; return how many."""


class S3Storage:
    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        public_endpoint: str | None = None,
        region: str = "us-east-1",
    ) -> None:
        self._bucket = bucket
        config = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            # boto3 defaults to 10; imports put up to import_storage_concurrency
            # (at most 32) objects at once and the export fetches many in parallel.
            max_pool_connections=32,
        )

        def client(url: str) -> S3Client:
            return boto3.client(
                "s3",
                endpoint_url=url,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
                region_name=region,
                config=config,
            )

        self._s3 = client(endpoint)
        # Signing needs no connection: this client only has to carry the host the
        # browser will use so that the signature matches.
        self._signer = client(public_endpoint or endpoint)
        try:
            self._s3.head_bucket(Bucket=bucket)
        except ClientError:
            self._s3.create_bucket(Bucket=bucket)

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self._s3.put_object(
            Bucket=self._bucket, Key=key, Body=data, ContentType=content_type
        )

    def get(self, key: str) -> bytes:
        body: bytes = self._s3.get_object(Bucket=self._bucket, Key=key)["Body"].read()
        return body

    def head(self, key: str) -> ObjectInfo | None:
        try:
            meta = self._s3.head_object(Bucket=self._bucket, Key=key)
        except ClientError as e:
            if str(e.response.get("Error", {}).get("Code")) in _NOT_FOUND:
                return None
            raise
        return ObjectInfo(meta["ContentLength"], meta.get("ContentType", ""))

    def delete(self, keys: Sequence[str]) -> None:
        for start in range(0, len(keys), 1000):  # DeleteObjects takes up to 1000
            chunk = keys[start : start + 1000]
            self._s3.delete_objects(
                Bucket=self._bucket,
                Delete={"Objects": [{"Key": k} for k in chunk], "Quiet": True},
            )

    def delete_prefix(self, prefix: str) -> int:
        deleted = 0
        pages = self._s3.get_paginator("list_objects_v2").paginate(
            Bucket=self._bucket, Prefix=prefix
        )
        for page in pages:
            keys: list[Any] = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if keys:  # at most 1000 per page, the delete_objects limit
                self._s3.delete_objects(
                    Bucket=self._bucket, Delete={"Objects": keys, "Quiet": True}
                )
                deleted += len(keys)
        return deleted

    def presign_get(
        self, key: str, expires: int, content_type: str | None = None
    ) -> str:
        params = {
            "Bucket": self._bucket,
            "Key": key,
            "ResponseCacheControl": f"private, max-age={expires}",
        }
        if content_type:
            params["ResponseContentType"] = content_type
        return self._signer.generate_presigned_url(
            "get_object", Params=params, ExpiresIn=expires
        )

    def presign_put(
        self, key: str, content_type: str, size: int, expires: int
    ) -> PresignedPut:
        # Content-Type and Content-Length are signed: S3 refuses a body of another
        # length or type, which is what enforces the size limit server-side.
        url = self._signer.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": self._bucket,
                "Key": key,
                "ContentType": content_type,
                "ContentLength": size,
            },
            ExpiresIn=expires,
        )
        return PresignedPut(url, {"Content-Type": content_type})


@dataclass(frozen=True, slots=True)
class FakeResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""


class MemoryStorage:
    """In-process storage for tests, with a fake S3 URL scheme.

    Presigned URLs look like ``http://fake-s3.test/<key>?...&signature=...`` and are
    served by :meth:`serve`, which checks the signature, the expiry (against
    ``clock``) and, for uploads, the signed type and length, like real S3 would.
    Tests plug it into an ``httpx.MockTransport``.
    """

    PUBLIC = "http://fake-s3.test"

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._blobs: dict[str, bytes] = {}
        self._types: dict[str, str] = {}
        self._secret = b"memory-storage-secret"

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self._blobs[key] = data
        self._types[key] = content_type

    def get(self, key: str) -> bytes:
        return self._blobs[key]

    def head(self, key: str) -> ObjectInfo | None:
        if key not in self._blobs:
            return None
        return ObjectInfo(len(self._blobs[key]), self._types[key])

    def delete(self, keys: Sequence[str]) -> None:
        for key in keys:
            self._blobs.pop(key, None)
            self._types.pop(key, None)

    def delete_prefix(self, prefix: str) -> int:
        doomed = [k for k in self._blobs if k.startswith(prefix)]
        self.delete(doomed)
        return len(doomed)

    def keys(self) -> list[str]:
        return sorted(self._blobs)

    # -- fake S3 --------------------------------------------------------------
    def _url(self, method: str, key: str, expires: int, **extra: str | int) -> str:
        query = {"expires": int(self.clock()) + expires, **extra}
        signed = "\n".join([method, key, *(f"{k}={query[k]}" for k in sorted(query))])
        query["signature"] = hmac.new(self._secret, signed.encode(), sha256).hexdigest()
        return f"{self.PUBLIC}/{quote(key)}?{urlencode(query)}"

    def presign_get(
        self, key: str, expires: int, content_type: str | None = None
    ) -> str:
        extra = {"response-content-type": content_type} if content_type else {}
        return self._url("GET", key, expires, **extra)

    def presign_put(
        self, key: str, content_type: str, size: int, expires: int
    ) -> PresignedPut:
        url = self._url("PUT", key, expires, content_type=content_type, size=size)
        return PresignedPut(url, {"Content-Type": content_type})

    def serve(
        self, method: str, url: str, headers: dict[str, str], body: bytes = b""
    ) -> FakeResponse:
        """What S3 would answer for a request on a URL this storage presigned."""
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        key = unquote(parts.path.removeprefix("/"))
        signature = query.pop("signature", "")
        signed = "\n".join([method, key, *(f"{k}={query[k]}" for k in sorted(query))])
        expected = hmac.new(self._secret, signed.encode(), sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return FakeResponse(403, body=b"SignatureDoesNotMatch")
        if self.clock() > int(query["expires"]):
            return FakeResponse(403, body=b"Request has expired")
        if method == "PUT":
            lowered = {k.lower(): v for k, v in headers.items()}
            if lowered.get("content-type") != query["content_type"] or len(body) != int(
                query["size"]
            ):
                return FakeResponse(403, body=b"SignatureDoesNotMatch")
            self.put(key, body, query["content_type"])
            return FakeResponse(200)
        if key not in self._blobs:
            return FakeResponse(404, body=b"NoSuchKey")
        return FakeResponse(
            200,
            {
                "Content-Type": query.get("response-content-type", self._types[key]),
                "Cache-Control": "private",
            },
            self._blobs[key],
        )
