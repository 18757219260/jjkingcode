from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

import joblib
import pandas as pd
import yaml
from pcse import settings

from surrogate_model.dataset import (
    TEST_YEARS,
    TRAIN_YEARS,
    VALIDATION_YEARS,
    build_dataset,
)
from surrogate_model.models import benchmark_models, evaluate_model
from surrogate_model.optimize import optimize_pareto
from surrogate_model.pcse_adapter import PCSEAdapter
from surrogate_model.sampling import sample_management_plans
from surrogate_model.scenarios import (
    NASAHistoricalWeatherSource,
    build_weather_scenarios,
)
from surrogate_model.validation import validate_pareto_candidates
from surrogate_model.weather import WeatherPerturber


PACKAGE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PACKAGE_ROOT / "configs" / "pilot.yaml"


def _load_config(path: str | Path) -> tuple[dict[str, Any], Path]:
    config_path = Path(path).resolve()
    with config_path.open("r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    return config, config_path.parent


def _resolved(base: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (base / path).resolve()


def _sample_plans(output: Path, *, main_count=128, main_seed=2026, holdout_count=32, holdout_seed="2026_holdout"):
    output.mkdir(parents=True, exist_ok=True)
    main_plans = sample_management_plans(main_count, seed=main_seed)
    holdout = sample_management_plans(
        holdout_count, seed=holdout_seed, exclude=main_plans
    )
    main_plans.to_csv(output / "management_plans.csv", index=False)
    holdout.to_csv(output / "management_holdout_plans.csv", index=False)
    return main_plans, holdout


def _weather_scenarios(config: dict[str, Any], base: Path, output: Path):
    weather_config = config["weather"]
    source = NASAHistoricalWeatherSource(
        latitude=float(weather_config["latitude"]),
        longitude=float(weather_config["longitude"]),
        force_update=bool(weather_config.get("force_update", False)),
    )
    perturber = WeatherPerturber(
        latitude=source.latitude,
        elevation=source.elevation,
        angst_a=source.angst_a,
        angst_b=source.angst_b,
    )
    return build_weather_scenarios(
        source,
        years=range(
            int(weather_config["start_year"]),
            int(weather_config["end_year"]) + 1,
        ),
        training_years=TRAIN_YEARS,
        perturber=perturber,
        cache_dir=output,
        all_variants=bool(weather_config.get("all_variants", True)),
    )


def _adapter(config: dict[str, Any], base: Path) -> PCSEAdapter:
    paths = config["paths"]
    return PCSEAdapter.from_files(
        _resolved(base, paths["pcse_config"]),
        _resolved(base, paths["crop_params"]),
    )


def _update_digest(digest, path: Path, label: str) -> None:
    if not path.exists():
        raise FileNotFoundError(f"Simulation input not found: {path}")
    digest.update(label.encode("utf-8"))
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)


def _simulator_fingerprint(config: dict[str, Any], base: Path) -> str:
    digest = hashlib.sha256()
    paths = config["paths"]
    pcse_config = _resolved(base, paths["pcse_config"])
    crop_params = _resolved(base, paths["crop_params"])
    _update_digest(digest, pcse_config, "pcse_config")
    for path in sorted(crop_params.glob("*.yaml")):
        _update_digest(digest, path, f"crop_params/{path.name}")
    _update_digest(
        digest,
        Path(settings.PCSE_USER_HOME) / "pcse.db",
        "pcse_database",
    )
    source_dir = Path(__file__).resolve().parent
    for name in ("dataset.py", "features.py", "pcse_adapter.py"):
        _update_digest(digest, source_dir / name, f"implementation/{name}")
    return digest.hexdigest()


def _partition_signature(
    config: dict[str, Any],
    plans: pd.DataFrame,
    weather_metadata: dict[str, Any],
    simulator_sha256: str,
    split_group_override: str | None,
) -> str:
    payload = {
        "config": config,
        "plans_csv": plans.to_csv(index=False, float_format="%.17g"),
        "weather_sha256": weather_metadata["weather_sha256"],
        "simulator_sha256": simulator_sha256,
        "split_group_override": split_group_override,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _cached_partition(
    *,
    config: dict[str, Any],
    plans: pd.DataFrame,
    scenario,
    adapter: PCSEAdapter,
    weather_dir: Path,
    simulation_dir: Path,
    partition_name: str,
    simulator_sha256: str,
    split_group_override: str | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    stem = f"{partition_name}_{scenario.scenario_id}"
    samples_path = simulation_dir / f"{stem}_samples.csv"
    failures_path = simulation_dir / f"{stem}_failures.csv"
    metadata_path = simulation_dir / f"{stem}.json"
    weather_metadata = json.loads(
        (weather_dir / f"{scenario.scenario_id}.json").read_text(encoding="utf-8")
    )
    signature = _partition_signature(
        config,
        plans,
        weather_metadata,
        simulator_sha256,
        split_group_override,
    )
    if samples_path.exists() and failures_path.exists() and metadata_path.exists():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if metadata.get("signature") == signature:
            return pd.read_csv(samples_path), pd.read_csv(failures_path)

    samples, failures = build_dataset(
        plans,
        [scenario],
        adapter,
        split_group_override=split_group_override,
    )
    samples_tmp = samples_path.with_suffix(".csv.tmp")
    failures_tmp = failures_path.with_suffix(".csv.tmp")
    samples.to_csv(samples_tmp, index=False)
    failures.to_csv(failures_tmp, index=False)
    samples_tmp.replace(samples_path)
    failures_tmp.replace(failures_path)
    metadata_path.write_text(
        json.dumps(
            {
                "signature": signature,
                "sample_count": len(samples),
                "failure_count": len(failures),
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return samples, failures


def _generate_dataset(config: dict[str, Any], base: Path, output: Path):
    output.mkdir(parents=True, exist_ok=True)
    sampling = config["sampling"]
    _sample_plans(
        output,
        main_count=int(sampling["main_plans"]),
        main_seed=sampling["seed"],
        holdout_count=int(sampling["holdout_plans"]),
        holdout_seed=str(sampling["holdout_seed"]),
    )
    plans = pd.read_csv(output / "management_plans.csv", dtype={"plan_id": str})
    holdout = pd.read_csv(
        output / "management_holdout_plans.csv", dtype={"plan_id": str}
    )
    weather_dir = output / "weather"
    scenarios = _weather_scenarios(config, base, weather_dir)
    simulator_sha256 = _simulator_fingerprint(config, base)
    adapter = _adapter(config, base)
    simulation_dir = output / "simulations"
    simulation_dir.mkdir(parents=True, exist_ok=True)

    sample_parts = []
    failure_parts = []
    for index, scenario in enumerate(scenarios, start=1):
        samples, failures = _cached_partition(
            config=config,
            plans=plans,
            scenario=scenario,
            adapter=adapter,
            weather_dir=weather_dir,
            simulation_dir=simulation_dir,
            partition_name="main",
            simulator_sha256=simulator_sha256,
        )
        sample_parts.append(samples)
        failure_parts.append(failures)
        print(
            f"[{index}/{len(scenarios)}] {scenario.scenario_id}: "
            f"{len(samples)} samples, {len(failures)} failures",
            flush=True,
        )

    test_scenarios = [
        scenario
        for scenario in scenarios
        if scenario.source_year in TEST_YEARS and scenario.variant == "orig"
    ]
    for index, scenario in enumerate(test_scenarios, start=1):
        samples, failures = _cached_partition(
            config=config,
            plans=holdout,
            scenario=scenario,
            adapter=adapter,
            weather_dir=weather_dir,
            simulation_dir=simulation_dir,
            partition_name="management_holdout",
            simulator_sha256=simulator_sha256,
            split_group_override="management_holdout",
        )
        sample_parts.append(samples)
        failure_parts.append(failures)
        print(
            f"[holdout {index}/{len(test_scenarios)}] {scenario.scenario_id}: "
            f"{len(samples)} samples, {len(failures)} failures",
            flush=True,
        )

    samples = pd.concat(sample_parts, ignore_index=True)
    failures = pd.concat(failure_parts, ignore_index=True)
    samples.to_csv(output / "samples.csv", index=False)
    failures.to_csv(output / "failures.csv", index=False)

    config_bytes = yaml.safe_dump(config, sort_keys=True).encode("utf-8")
    (output / "frozen_config.yaml").write_bytes(config_bytes)
    manifest = {
        "schema_version": 1,
        "config_sha256": hashlib.sha256(config_bytes).hexdigest(),
        "simulator_sha256": simulator_sha256,
        "sample_count": len(samples),
        "failure_count": len(failures),
        "split_counts": samples["split_group"].value_counts().sort_index().to_dict(),
        "weather_scenario_count": len(scenarios),
        "main_plan_count": len(plans),
        "holdout_plan_count": len(holdout),
        "train_years": sorted(TRAIN_YEARS),
        "validation_years": sorted(VALIDATION_YEARS),
        "test_years": sorted(TEST_YEARS),
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
    )
    return samples, failures


def _benchmark(dataset_path: Path, output: Path, *, seed: int):
    dataset = pd.read_csv(dataset_path)
    train = dataset[dataset["split_group"] == "train"]
    validation = dataset[dataset["split_group"] == "val"]
    result = benchmark_models(train, validation, output, seed=seed)
    model = joblib.load(output / f"{result.best_model_name}.joblib")
    evaluation = {
        "selected_model": result.best_model_name,
        "validation": result.metrics[result.best_model_name],
    }
    for split in ("test", "management_holdout"):
        subset = dataset[dataset["split_group"] == split]
        if not subset.empty:
            evaluation[split] = evaluate_model(model, subset)
    (output / "evaluation.json").write_text(
        json.dumps(evaluation, indent=2, sort_keys=True), encoding="utf-8"
    )
    return result


def _load_weather(cache_dir: Path, year: int, variant: str) -> pd.DataFrame:
    path = cache_dir / f"{year}_{variant}.pkl"
    if not path.exists():
        raise FileNotFoundError(f"weather scenario not found: {path}")
    return pd.read_pickle(path)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="surrogate-model")
    subparsers = parser.add_subparsers(dest="command", required=True)

    sample = subparsers.add_parser("sample")
    sample.add_argument("--output", type=Path, required=True)

    for command in ("weather", "generate", "pilot"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
        subparser.add_argument("--output", type=Path)

    benchmark = subparsers.add_parser("benchmark")
    benchmark.add_argument("--dataset", type=Path, required=True)
    benchmark.add_argument("--output", type=Path, required=True)
    benchmark.add_argument("--seed", type=int, default=2026)

    optimize = subparsers.add_parser("optimize")
    optimize.add_argument("--model", type=Path, required=True)
    optimize.add_argument("--weather-dir", type=Path, required=True)
    optimize.add_argument("--year", type=int, required=True)
    optimize.add_argument("--variant", default="orig")
    optimize.add_argument("--output", type=Path, required=True)
    optimize.add_argument("--population-size", type=int, default=128)
    optimize.add_argument("--generations", type=int, default=100)
    optimize.add_argument("--seed", type=int, default=2026)

    validate = subparsers.add_parser("validate-pareto")
    validate.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    validate.add_argument("--candidates", type=Path, required=True)
    validate.add_argument("--weather-dir", type=Path, required=True)
    validate.add_argument("--year", type=int, required=True)
    validate.add_argument("--variant", default="orig")
    validate.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "sample":
        _sample_plans(args.output)
        return 0
    if args.command == "benchmark":
        _benchmark(args.dataset, args.output, seed=args.seed)
        return 0
    if args.command == "optimize":
        model = joblib.load(args.model)
        weather = _load_weather(args.weather_dir, args.year, args.variant)
        candidates = optimize_pareto(
            model,
            weather,
            year=args.year,
            population_size=args.population_size,
            generations=args.generations,
            seed=args.seed,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        candidates.to_csv(args.output, index=False)
        return 0

    config, base = _load_config(args.config)
    default_output = _resolved(base, config["paths"]["artifacts"])
    if args.command in {"weather", "generate", "pilot"}:
        output = args.output.resolve() if args.output else default_output
    if args.command == "weather":
        _weather_scenarios(config, base, output / "weather")
        return 0
    if args.command == "generate":
        _generate_dataset(config, base, output)
        return 0
    if args.command == "validate-pareto":
        weather = _load_weather(args.weather_dir, args.year, args.variant)
        candidates = pd.read_csv(args.candidates)
        validated = validate_pareto_candidates(
            candidates,
            _adapter(config, base),
            weather,
            year=args.year,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        validated.to_csv(args.output, index=False)
        return 0
    if args.command == "pilot":
        samples, _ = _generate_dataset(config, base, output)
        models_dir = output / "models"
        result = _benchmark(
            output / "samples.csv",
            models_dir,
            seed=int(config["models"]["seed"]),
        )
        year = 2000
        weather = _load_weather(output / "weather", year, "orig")
        model = joblib.load(models_dir / f"{result.best_model_name}.joblib")
        optimization = config["optimization"]
        candidates = optimize_pareto(
            model,
            weather,
            year=year,
            population_size=int(optimization["population_size"]),
            generations=int(optimization["generations"]),
            seed=int(optimization["seed"]),
        )
        candidates.to_csv(output / "pareto_2000_orig.csv", index=False)
        validated = validate_pareto_candidates(
            candidates,
            _adapter(config, base),
            weather,
            year=year,
        )
        validated.to_csv(output / "pareto_2000_orig_validated.csv", index=False)
        return 0
    raise AssertionError(f"unhandled command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
