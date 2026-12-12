import os

# narwhal.sources.influx.client reads these on import
os.environ.setdefault("INFLUXDB_ORG", "test")
os.environ.setdefault("INFLUXDB_URL", "http://localhost:8086")
