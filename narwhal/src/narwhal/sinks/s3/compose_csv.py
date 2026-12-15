from narwhal.domain.schema.training_fields_base import TrainingFieldsBase

import csv
import io
from typing import Iterable


def to_csv(data: Iterable[TrainingFieldsBase]) -> bytes:
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    for e in data:
        writer.writerow(e.to_feature_set())
    return text.getvalue().encode("utf-8")
