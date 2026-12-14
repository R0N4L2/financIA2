import pytest

from financia2.quant.validation import chronological_split, walk_forward_splits


def test_chronological_split_has_no_shuffle():
    split = chronological_split(100, 0.2)
    assert split.train_end == 80
    assert split.test_start == 80
    assert split.test_end == 100


def test_walk_forward_respects_embargo():
    folds = walk_forward_splits(100, train_bars=40, test_bars=10, embargo_bars=2)
    assert folds[0].test_start == 42
    assert folds[0].test_end == 52


def test_invalid_temporal_fraction():
    with pytest.raises(ValueError):
        chronological_split(100, 0.01)
