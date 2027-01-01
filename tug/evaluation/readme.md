# Evaluation

Asks this checkout of Tug questions with known answers, and grades its answers. DuckDB works the known answers out from the Parquet that Glue serves now, so they follow the data. It asks the real models, so it costs money.

## Run

Set up as in [Run locally](../readme.md#run-locally). Then, in `tug/`:

```bash
python -m evaluation --models nova ergo --repeat 3
```

It runs Tug on your computer, with the models in [settings.json](../../protocol/conversations/settings.json). If Tug is deployed, it also uses its limits and its Python sandbox. If not, set `TUG_ATHENA_WORKGROUP=athenaWorkGroup`, and Python is off.

- `--models`: the models to ask. Without it, the default one.
- `--questions`: only these questions, by their ids in `questions.py`.
- `--repeat`: asks each question this many times, because the answers vary. It is for comparing models or settings.
- `--answers-only`: prints the known answers, without asking a model.
- `--guidance`: `guided` or `exploratory`, whatever the live settings say, for comparing the two modes. The other live settings stay as they are.

Should the model be throttling due to its reasons, evaluation has a retry with backoff and jitter. Bedrock has throttled Ergo for about an hour after some 110 calls, so keep an Ergo run to about 60 answers.

### Running incurs expenses

For routine checks
- either run the set only once
- or run only a subset of questions a change affects.

## Results

Each answer prints as `ok`, as `FAIL` with what is missing, or as `ERR`. Then each model gets its score and its tokens. An answer is right when it has every number of the known answer, to two decimals, and the names in the expected order. If the data has no answer, Tug must say so.

All of it, with the SQL that Tug ran, is saved in `output/<time>.json`. Git ignores `output/`, and `interpretation.md` for notes on the results.

## Add a question

Add it to `questions.py` with the DuckDB query that gives its answer, or `None` when the data has none. See the answer with `python -m evaluation --answers-only --questions <id>`.
