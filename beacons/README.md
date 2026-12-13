# Beacons

<div align="center">
  <img src="docs/beacon.png" alt="Brook image" />
</div>

Beacons are something that trust to look out for, particularly when the weather is foggy and or stormy. A fitting name for a service that obtains companies' fundamentals to be used as *grounding* insights for share price valuation.

Python 3.11 application skeleton.

## Local development

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

## Checks

```bash
ruff check .
ruff format --check .
mypy src
pytest
```

## Run

```bash
python -m beacons
```

Validate ingestion configuration and AWS secret access:

```bash
python -m beacons --config config.example.yaml
```
