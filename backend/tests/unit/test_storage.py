import boto3
import pytest
from moto import mock_aws

from freeflow.storage import MemoryStorage, S3Storage


def test_memory_storage_roundtrip() -> None:
    s = MemoryStorage()
    s.put("k", b"data", "image/png")
    assert s.get("k") == b"data"
    with pytest.raises(KeyError):
        s.get("missing")


@mock_aws
def test_s3_storage_creates_bucket_and_roundtrips() -> None:
    s = S3Storage("https://s3.amazonaws.com", "k", "s", "my-bucket")
    s.put("a/b", b"hello", "image/png")
    assert s.get("a/b") == b"hello"
    obj = boto3.client("s3", region_name="us-east-1").head_object(
        Bucket="my-bucket", Key="a/b"
    )
    assert obj["ContentType"] == "image/png"


@mock_aws
def test_s3_storage_reuses_existing_bucket() -> None:
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="existing")
    s = S3Storage("https://s3.amazonaws.com", "k", "s", "existing")
    s.put("x", b"1", "text/plain")
    assert s.get("x") == b"1"


def test_memory_storage_delete_prefix() -> None:
    s = MemoryStorage()
    for key in ("versions/1/a", "versions/1/b", "versions/12/a", "other"):
        s.put(key, b"x", "image/png")
    assert s.delete_prefix("versions/1/") == 2  # the slash spares versions/12/
    assert s.get("versions/12/a") == b"x" and s.get("other") == b"x"
    assert s.delete_prefix("versions/1/") == 0  # idempotent


@mock_aws
def test_s3_storage_delete_prefix_pages_past_one_thousand_keys() -> None:
    s = S3Storage("https://s3.amazonaws.com", "k", "s", "pfx-bucket")
    for i in range(1_105):
        s.put(f"versions/7/{i}.png", b"x", "image/png")
    s.put("versions/70/keep.png", b"x", "image/png")
    assert s.delete_prefix("versions/7/") == 1_105
    assert s.get("versions/70/keep.png") == b"x"
    assert s.delete_prefix("versions/7/") == 0
