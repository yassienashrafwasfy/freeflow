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
