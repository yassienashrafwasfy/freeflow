"""Storage protocol additions: head/delete and presigned URLs (S3 via moto, fake S3)."""

from __future__ import annotations

from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from freeflow.storage import MemoryStorage, ObjectInfo, S3Storage

# --- head / delete -----------------------------------------------------------


def test_memory_storage_head_and_delete() -> None:
    s = MemoryStorage()
    s.put("k", b"abc", "image/png")
    assert s.head("k") == ObjectInfo(3, "image/png")
    assert s.head("missing") is None
    s.delete(["k", "never-existed"])
    assert s.head("k") is None
    assert s.keys() == []


@mock_aws
def test_s3_head_and_delete() -> None:
    s = S3Storage("https://s3.amazonaws.com", "k", "s", "bkt")
    s.put("a/1", b"12345", "image/webp")
    s.put("a/2", b"x", "image/png")
    assert s.head("a/1") == ObjectInfo(5, "image/webp")
    assert s.head("a/missing") is None
    s.delete(["a/1", "a/2", "a/never-existed"])
    assert s.head("a/1") is None
    assert s.head("a/2") is None


@mock_aws
def test_s3_delete_works_in_chunks_of_1000() -> None:
    s = S3Storage("https://s3.amazonaws.com", "k", "s", "bkt")
    keys = [f"k/{i}" for i in range(1002)]
    for key in ("k/0", "k/1001"):
        s.put(key, b"x", "image/png")
    s.delete(keys)
    assert s.head("k/0") is None
    assert s.head("k/1001") is None


def test_s3_head_reraises_errors_that_are_not_not_found() -> None:
    with mock_aws():
        s = S3Storage("https://s3.amazonaws.com", "k", "s", "bkt")
    s._s3 = MagicMock()
    s._s3.head_object.side_effect = ClientError(
        {"Error": {"Code": "403", "Message": "denied"}}, "HeadObject"
    )
    with pytest.raises(ClientError):
        s.head("k")


# --- presigned URLs (S3) ------------------------------------------------------


def _query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


@mock_aws
def test_s3_presigned_get_is_signed_for_the_public_endpoint() -> None:
    s = S3Storage(
        "https://s3.amazonaws.com",
        "AKEY",
        "SKEY",
        "bkt",
        public_endpoint="https://files.example.com:9443",
    )
    url = s.presign_get("projects/1/images/abc", 600, "image/png")
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc) == ("https", "files.example.com:9443")
    assert parts.path == "/bkt/projects/1/images/abc"  # path style, bucket in path
    q = _query(url)
    assert q["X-Amz-Algorithm"] == "AWS4-HMAC-SHA256"
    assert q["X-Amz-Expires"] == "600"
    assert q["X-Amz-Credential"].startswith("AKEY/")
    assert q["X-Amz-Credential"].endswith("/us-east-1/s3/aws4_request")
    assert q["X-Amz-SignedHeaders"] == "host"
    assert q["response-content-type"] == "image/png"
    assert q["response-cache-control"] == "private, max-age=600"
    assert "SKEY" not in url  # the secret never leaves


@mock_aws
def test_s3_presigned_get_without_a_content_type_override() -> None:
    s = S3Storage("https://s3.amazonaws.com", "k", "s", "bkt")
    assert "response-content-type" not in _query(s.presign_get("x", 60))


@mock_aws
def test_s3_presigned_put_signs_type_and_length() -> None:
    s = S3Storage(
        "https://s3.amazonaws.com",
        "k",
        "s",
        "bkt",
        public_endpoint="http://127.0.0.1:9000",
    )
    put = s.presign_put("projects/1/images/abc", "image/jpeg", 1234, 900)
    assert urlsplit(put.url).netloc == "127.0.0.1:9000"
    q = _query(put.url)
    assert q["X-Amz-Expires"] == "900"
    assert q["X-Amz-SignedHeaders"] == "content-length;content-type;host"
    assert put.headers == {"Content-Type": "image/jpeg"}


@mock_aws
def test_s3_public_endpoint_defaults_to_the_internal_one() -> None:
    s = S3Storage("https://s3.amazonaws.com", "k", "s", "bkt")
    assert urlsplit(s.presign_get("x", 60)).netloc == "s3.amazonaws.com"


# --- fake S3 behind MemoryStorage -------------------------------------------------


def test_fake_s3_get_roundtrip_and_response_type_override() -> None:
    s = MemoryStorage()
    s.put("projects/1/a b.png", b"png-bytes", "application/octet-stream")
    url = s.presign_get("projects/1/a b.png", 60, "image/png")
    r = s.serve("GET", url, {})
    assert (r.status, r.body) == (200, b"png-bytes")
    assert r.headers["Content-Type"] == "image/png"
    plain = s.serve("GET", s.presign_get("projects/1/a b.png", 60), {})
    assert plain.headers["Content-Type"] == "application/octet-stream"


def test_fake_s3_get_of_a_missing_object_is_404() -> None:
    s = MemoryStorage()
    assert s.serve("GET", s.presign_get("nope", 60), {}).status == 404


def test_fake_s3_put_stores_the_object() -> None:
    s = MemoryStorage()
    put = s.presign_put("k", "image/png", 3, 60)
    assert s.serve("PUT", put.url, put.headers, b"abc").status == 200
    assert s.head("k") == ObjectInfo(3, "image/png")


@pytest.mark.parametrize(
    ("headers", "body"),
    [
        ({"Content-Type": "image/png"}, b"abcd"),  # longer than signed
        ({"Content-Type": "image/png"}, b"ab"),  # shorter
        ({"Content-Type": "text/html"}, b"abc"),  # other type
        ({}, b"abc"),  # no type
    ],
)
def test_fake_s3_put_refuses_what_was_not_signed(
    headers: dict[str, str], body: bytes
) -> None:
    s = MemoryStorage()
    put = s.presign_put("k", "image/png", 3, 60)
    assert s.serve("PUT", put.url, headers, body).status == 403
    assert s.head("k") is None


def test_fake_s3_urls_expire() -> None:
    now = [1000.0]
    s = MemoryStorage(clock=lambda: now[0])
    s.put("k", b"x", "image/png")
    url = s.presign_get("k", 60)
    assert s.serve("GET", url, {}).status == 200
    now[0] = 1060.0
    assert s.serve("GET", url, {}).status == 200  # the last valid second
    now[0] = 1061.0
    expired = s.serve("GET", url, {})
    assert (expired.status, expired.body) == (403, b"Request has expired")


def test_fake_s3_rejects_tampered_urls() -> None:
    s = MemoryStorage()
    s.put("k", b"x", "image/png")
    s.put("other", b"y", "image/png")
    url = s.presign_get("k", 60)
    assert s.serve("GET", url.replace("/k?", "/other?"), {}).status == 403
    assert s.serve("GET", url.replace("expires=", "expires=9"), {}).status == 403
    assert s.serve("GET", url + "&response-content-type=text/html", {}).status == 403
    assert s.serve("PUT", url, {}, b"z").status == 403  # a GET URL cannot PUT
