# Starters

The conversation starters Bridge shows, kept in [protocol/conversations/starters.json](../../protocol/conversations/starters.json). Each section, `market`, `financials` and `joined`, has a `simple` and a `deep` list, and each list has the number of starters `wanted`. The newest are last.

## Set up

Once, in `tug/`, with Python 3.10 or later. macOS's own `python3` is 3.9, too old:

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

Later, `source .venv/bin/activate` is enough. Log in to AWS, and:

```bash
export AWS_REGION=eu-north-1 AWS_DEFAULT_REGION=eu-north-1
```

## Change them

Change a `wanted` number, or delete starters. Then, in `tug/`, fill the lists up. It costs a few cents.

```bash
python -m starters fill
```

To replace the oldest 15% of each list:

```bash
python -m starters renew --percent 15
```

To keep only starters that Tug answers with the work of their level. Each costs an answer:

```bash
python -m starters fill --check
```

Check the changes with `git diff ../protocol/conversations/starters.json`, commit them, and deploy Bridge.
