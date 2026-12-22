import numpy as np


def walk_forward_splits(pos, train_min, test_size, horizon, embargo=0,
                        step=None, train_max=None):
    """pos: ascending original candle positions of the dataset rows.
    train_max=None gives an expanding window; a number gives a rolling window."""
    pos = np.asarray(pos)
    n, step = len(pos), step or test_size
    folds, a = [], train_min
    while a + test_size <= n:
        lo = 0 if train_max is None else max(0, a - train_max)
        cand = np.arange(lo, a)
        train = cand[pos[cand] + horizon + embargo < pos[a]]
        if len(train):
            folds.append({"train": train, "test": np.arange(a, a + test_size)})
        a += step
    return folds


def assert_no_overlap(pos, folds, horizon, embargo=0):
    pos = np.asarray(pos)
    for i, f in enumerate(folds):
        tr, te = f["train"], f["test"]
        if len(tr) == 0 or len(te) == 0:
            raise ValueError(f"fold {i} is empty")
        if pos[tr].max() + horizon + embargo >= pos[te].min():
            raise ValueError(f"fold {i}: a training label reaches into the test period")
        if tr.max() >= te.min():
            raise ValueError(f"fold {i}: training rows come after test rows")
    return True