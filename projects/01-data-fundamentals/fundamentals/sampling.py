"""Random, stratified and systematic sampling."""

import pandas as pd


def random_sample(df: pd.DataFrame, fraction: float, seed: int) -> pd.DataFrame:
    """Every row has the same chance of being picked."""
    return df.sample(frac=fraction, random_state=seed)


def stratified_sample(df: pd.DataFrame, by: str, fraction: float, seed: int) -> pd.DataFrame:
    """Sample each group separately, so small groups keep their share."""
    return df.groupby(by).sample(frac=fraction, random_state=seed)


def systematic_sample(df: pd.DataFrame, step: int, start: int = 0) -> pd.DataFrame:
    """Take every step-th row. Misleading if the data has a pattern of the same length."""
    return df.iloc[start::step]


def share_error(population: pd.DataFrame, sample: pd.DataFrame, by: str) -> float:
    """Largest gap, in percentage points, between a group's true and sampled share."""
    truth = population[by].value_counts(normalize=True)
    seen = sample[by].value_counts(normalize=True).reindex(truth.index, fill_value=0)
    return float((truth - seen).abs().max() * 100)


def compare(customers: pd.DataFrame, fraction: float = 0.1, trials: int = 500) -> pd.DataFrame:
    """Average the error over many samples, because a single one can be lucky."""
    step = round(1 / fraction)
    errors = {
        "random": [
            share_error(customers, random_sample(customers, fraction, s), "country")
            for s in range(trials)
        ],
        "stratified": [
            share_error(customers, stratified_sample(customers, "country", fraction, s), "country")
            for s in range(trials)
        ],
        "systematic": [
            share_error(customers, systematic_sample(customers, step, s), "country")
            for s in range(step)
        ],
    }
    return pd.DataFrame(
        [
            {"method": name, "avg_error_pct_points": round(sum(e) / len(e), 2)}
            for name, e in errors.items()
        ]
    )
