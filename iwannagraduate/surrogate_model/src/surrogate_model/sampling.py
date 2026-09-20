from __future__ import annotations

import hashlib
import json

import numpy as np
import pandas as pd
from scipy.spatial.distance import cdist
from scipy.stats import qmc


_COLUMNS = ["transplant_offset", "n0", "n1", "n2", "w0", "w1", "w2"]
_LOWER = np.array([-10.0, 30.0, 20.0, 40.0, 1.0, 0.0, 1.0])
_UPPER = np.array([10.0, 90.0, 70.0, 120.0, 5.0, 6.0, 5.0])


def _plan_id(values: np.ndarray) -> str:
    payload = {
        name: int(value) if name == "transplant_offset" else round(float(value), 8)
        for name, value in zip(_COLUMNS, values)
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _select_space_filling(points: np.ndarray, count: int) -> np.ndarray:
    normalized = (points - _LOWER) / (_UPPER - _LOWER)
    selected = [int(np.argmax(np.linalg.norm(normalized - 0.5, axis=1)))]
    min_distances = cdist(normalized, normalized[selected]).ravel()
    min_distances[selected] = -1.0
    while len(selected) < count:
        index = int(np.argmax(min_distances))
        selected.append(index)
        distances = cdist(normalized, normalized[[index]]).ravel()
        min_distances = np.minimum(min_distances, distances)
        min_distances[selected] = -1.0
    return points[selected]


def _stable_seed(seed: int | str) -> int:
    if isinstance(seed, bool):
        raise ValueError("seed must be an integer or string")
    if isinstance(seed, int):
        return seed
    if isinstance(seed, str) and seed:
        digest = hashlib.sha256(seed.encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big") % (2**31 - 1)
    raise ValueError("seed must be an integer or non-empty string")


def sample_management_plans(
    count: int,
    *,
    seed: int | str,
    exclude: pd.DataFrame | None = None,
) -> pd.DataFrame:
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        raise ValueError("count must be a positive integer")

    candidate_count = max(512, count * 8)
    sampler = qmc.LatinHypercube(
        d=len(_COLUMNS), seed=_stable_seed(seed), optimization="random-cd"
    )
    candidates = qmc.scale(sampler.random(candidate_count), _LOWER, _UPPER)
    candidates[:, 0] = np.rint(candidates[:, 0])
    candidates = np.unique(candidates, axis=0)
    total_n = candidates[:, 1:4].sum(axis=1)
    candidates = candidates[(total_n >= 120.0) & (total_n <= 260.0)]
    excluded_ids = set() if exclude is None else set(exclude["plan_id"])
    if excluded_ids:
        candidates = np.asarray(
            [row for row in candidates if _plan_id(row) not in excluded_ids]
        )
    if len(candidates) < count:
        raise RuntimeError(f"generated only {len(candidates)} feasible unique plans")

    selected = _select_space_filling(candidates, count)
    frame = pd.DataFrame(selected, columns=_COLUMNS)
    frame["transplant_offset"] = frame["transplant_offset"].astype(int)
    frame.insert(0, "plan_id", [_plan_id(row) for row in selected])
    return frame
