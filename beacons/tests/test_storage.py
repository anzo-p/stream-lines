import json

from beacons.storage import S3JsonWriter


class FakeS3Client:
    def __init__(self) -> None:
        self.puts: list[dict[str, object]] = []

    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: bytes,
        ContentType: str,
    ) -> object:
        put: dict[str, object] = {
            "Bucket": Bucket,
            "Key": Key,
            "Body": Body,
            "ContentType": ContentType,
        }
        self.puts.append(put)
        return {}


def test_s3_json_writer_writes_compact_json_under_prefix() -> None:
    client = FakeS3Client()
    writer = S3JsonWriter(
        "market-data",
        "/alphavantage/",
        region="eu-north-1",
        client=client,
    )

    key = writer.write_json(("INCOME_STATEMENT", "IBM.json"), {"symbol": "IBM", "reports": []})

    assert key == "alphavantage/INCOME_STATEMENT/IBM.json"
    assert client.puts == [
        {
            "Bucket": "market-data",
            "Key": "alphavantage/INCOME_STATEMENT/IBM.json",
            "Body": json.dumps(
                {"reports": [], "symbol": "IBM"},
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8"),
            "ContentType": "application/json",
        }
    ]
