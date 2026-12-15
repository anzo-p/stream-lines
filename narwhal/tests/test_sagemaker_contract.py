"""Checks that narwhal loads models with the XGBoost that SageMaker trains them with."""

import re
from pathlib import Path

import xgboost

SAGEMAKER_STACK = (
    Path(__file__).resolve().parents[2]
    / "infra"
    / "lib"
    / "services"
    / "drawdown-sagemaker-stack.ts"
)

# A SageMaker XGBoost image tag is the XGBoost version and a build number: 3.2-0 is XGBoost 3.2.
_IMAGE_TAG = re.compile(r"sagemaker-xgboost:(\d+)\.(\d+)-\d+")


def test_narwhal_loads_models_with_the_xgboost_sagemaker_trains_them_with() -> None:
    tags = _IMAGE_TAG.findall(SAGEMAKER_STACK.read_text())
    assert len(tags) == 1, f"expected one SageMaker XGBoost image in {SAGEMAKER_STACK}"
    sagemaker_version = ".".join(tags[0])
    narwhal_version = ".".join(xgboost.__version__.split(".")[:2])
    assert narwhal_version == sagemaker_version, (
        f"SageMaker trains with XGBoost {sagemaker_version}, but narwhal has {xgboost.__version__}. "
        "Models from another version can fail to load, or load and predict wrong."
    )
