"""Deterministic in-house linear quantile critic for offline risk research."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Sequence

from financial_brain.learning.risk_distribution import quantile_huber_loss


class QuantileCriticError(ValueError):
    """Invalid quantile-critic data, optimization settings, or prediction input."""


@dataclass(frozen=True, slots=True)
class QuantileTrainingRow:
    features: tuple[float, ...]
    target_return: float
    session_date: date | None = None
    feature_available_at_utc: str | None = None
    target_available_at_utc: str | None = None
    source_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class LinearQuantileCritic:
    quantile_levels: tuple[float, ...]
    coefficients: tuple[tuple[float, ...], ...]
    bounds: tuple[float, float]
    feature_count: int
    dataset_sha256: str
    final_loss: float
    model_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False

    def predict(self, features: Sequence[float]) -> tuple[float, ...]:
        if len(features) != self.feature_count or any(
                isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                for value in features):
            raise QuantileCriticError("prediction features must be finite and match trained width")
        low, high = self.bounds
        predictions = []
        for coefficients in self.coefficients:
            value = coefficients[0] + math.fsum(weight * feature
                                                 for weight, feature in zip(coefficients[1:], features, strict=True))
            if not math.isfinite(value):
                raise QuantileCriticError("critic prediction became non-finite")
            predictions.append(min(high, max(low, value)))
        # Independent quantile regressions can cross; return a valid ordered
        # distribution while retaining raw fit values for the training loss.
        return tuple(sorted(predictions))

    def checkpoint(self) -> bytes:
        """Serialize the frozen critic with a deterministic integrity envelope."""
        body = {
            "schema": "fb.learning.linear_quantile_critic_checkpoint.v1",
            "quantile_levels": self.quantile_levels,
            "coefficients": self.coefficients,
            "bounds": self.bounds,
            "feature_count": self.feature_count,
            "dataset_sha256": self.dataset_sha256,
            "final_loss": self.final_loss,
            "model_sha256": self.model_sha256,
            "research_only": self.research_only,
            "promotion_authorized": self.promotion_authorized,
        }
        envelope = {"payload": body, "sha256": hashlib.sha256(json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()).hexdigest()}
        return json.dumps(envelope, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()

    @classmethod
    def load_checkpoint(cls, payload: bytes) -> "LinearQuantileCritic":
        """Restore a critic only when its checkpoint and numeric model contract are intact."""
        try:
            envelope = json.loads(payload)
            body = envelope["payload"]
            expected_fields = {
                "schema", "quantile_levels", "coefficients", "bounds", "feature_count",
                "dataset_sha256", "final_loss", "model_sha256", "research_only",
                "promotion_authorized",
            }
            if not isinstance(body, dict) or set(body) != expected_fields:
                raise QuantileCriticError("critic checkpoint payload fields are invalid")
            digest = hashlib.sha256(json.dumps(
                body, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()).hexdigest()
            if envelope.get("sha256") != digest:
                raise QuantileCriticError("critic checkpoint hash mismatch")
            if body["schema"] != "fb.learning.linear_quantile_critic_checkpoint.v1":
                raise QuantileCriticError("critic checkpoint schema is unsupported")
            levels = tuple(body["quantile_levels"])
            coefficients = tuple(tuple(row) for row in body["coefficients"])
            bounds = tuple(body["bounds"])
            feature_count = body["feature_count"]
            if (type(feature_count) is not int or feature_count < 1 or len(bounds) != 2
                    or len(coefficients) != len(levels)
                    or any(len(row) != feature_count + 1 for row in coefficients)
                    or any(isinstance(value, bool) or not isinstance(value, (int, float))
                           or not math.isfinite(value) for value in
                           (*bounds, body["final_loss"], *levels,
                            *(v for row in coefficients for v in row)))
                    or not bounds[0] < bounds[1] or body["final_loss"] < 0
                    or any(not 0 < level < 1 for level in levels)
                    or tuple(sorted(set(levels))) != levels
                    or body["research_only"] is not True or body["promotion_authorized"] is not False):
                raise QuantileCriticError("critic checkpoint numerical or governance contract is invalid")
            for name in ("dataset_sha256", "model_sha256"):
                value = body[name]
                if not isinstance(value, str) or len(value) != 64 or any(
                        character not in "0123456789abcdef" for character in value):
                    raise QuantileCriticError(f"critic checkpoint {name} is invalid")
            return cls(levels, coefficients, bounds, feature_count, body["dataset_sha256"],
                       body["final_loss"], body["model_sha256"], True, False)
        except QuantileCriticError:
            raise
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise QuantileCriticError("critic checkpoint payload is malformed") from exc


def _huber_loss_and_gradient(prediction: float, target: float, *, tau: float,
                             kappa: float) -> tuple[float, float]:
    error = target - prediction
    absolute = abs(error)
    if absolute <= kappa:
        huber, derivative_error = 0.5 * error * error, error
    else:
        huber, derivative_error = kappa * (absolute - 0.5 * kappa), kappa * math.copysign(1.0, error)
    weight = abs(tau - (1.0 if error < 0 else 0.0))
    return weight * huber / kappa, -weight * derivative_error / kappa


def fit_linear_quantile_critic(rows: tuple[QuantileTrainingRow, ...], *,
                               quantile_levels: tuple[float, ...] = (0.05, 0.5, 0.95),
                               learning_rate: float = 0.01, steps: int = 500,
                               huber_kappa: float = 0.01,
                               bounds: tuple[float, float] = (-1.0, 1.0),
                               l2: float = 0.0) -> LinearQuantileCritic:
    """Fit linear quantiles with deterministic full-batch quantile-Huber updates."""
    if not isinstance(rows, tuple) or len(rows) < 2 or any(not isinstance(row, QuantileTrainingRow) for row in rows):
        raise QuantileCriticError("at least two typed training rows are required")
    feature_count = len(rows[0].features)
    if feature_count < 1 or any(len(row.features) != feature_count for row in rows):
        raise QuantileCriticError("training feature vectors must have fixed positive width")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
           for row in rows for v in (*row.features, row.target_return)):
        raise QuantileCriticError("features and targets must be finite numbers")
    for row in rows:
        metadata = (row.session_date, row.feature_available_at_utc,
                    row.target_available_at_utc, row.source_sha256)
        if any(value is not None for value in metadata):
            if (type(row.session_date) is not date
                    or not isinstance(row.feature_available_at_utc, str)
                    or not isinstance(row.target_available_at_utc, str)
                    or not isinstance(row.source_sha256, str)
                    or len(row.source_sha256) != 64
                    or any(character not in "0123456789abcdef" for character in row.source_sha256)):
                raise QuantileCriticError("critic row provenance must be complete and hash-bound")
            try:
                feature_clock = datetime.fromisoformat(
                    row.feature_available_at_utc.replace("Z", "+00:00"))
                target_clock = datetime.fromisoformat(
                    row.target_available_at_utc.replace("Z", "+00:00"))
            except ValueError as exc:
                raise QuantileCriticError("critic row provenance clocks are malformed") from exc
            if (feature_clock.tzinfo is None or feature_clock.utcoffset() is None
                    or target_clock.tzinfo is None or target_clock.utcoffset() is None
                    or feature_clock >= target_clock):
                raise QuantileCriticError("critic row feature availability must precede its label")
    if not isinstance(quantile_levels, tuple) or not quantile_levels or any(
            isinstance(q, bool) or not isinstance(q, (int, float)) or not math.isfinite(q) or not 0 < q < 1
            for q in quantile_levels) or tuple(sorted(set(quantile_levels))) != quantile_levels:
        raise QuantileCriticError("quantile levels must be unique, sorted values in (0, 1)")
    if type(steps) is not int or steps < 1:
        raise QuantileCriticError("steps must be a positive integer")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
           for v in (learning_rate, huber_kappa, l2)) or learning_rate <= 0 or huber_kappa <= 0 or l2 < 0:
        raise QuantileCriticError("learning rate and Huber kappa must be positive; L2 must be nonnegative")
    if (not isinstance(bounds, tuple) or len(bounds) != 2 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in bounds)
            or bounds[0] >= bounds[1]):
        raise QuantileCriticError("prediction bounds must be a finite ordered pair")
    low, high = bounds
    if any(not low <= row.target_return <= high for row in rows):
        raise QuantileCriticError("training target is outside the frozen return bounds")

    coefficients = [[0.0] * (feature_count + 1) for _ in quantile_levels]
    for _ in range(steps):
        next_coefficients = []
        for level, current in zip(quantile_levels, coefficients, strict=True):
            gradient = [0.0] * len(current)
            for row in rows:
                prediction = current[0] + math.fsum(w * x for w, x in zip(current[1:], row.features, strict=True))
                _, derivative = _huber_loss_and_gradient(prediction, row.target_return,
                                                         tau=level, kappa=huber_kappa)
                gradient[0] += derivative
                for index, feature in enumerate(row.features, start=1):
                    gradient[index] += derivative * feature
            updated = [current[0] - learning_rate * gradient[0] / len(rows)]
            updated.extend(current[index] - learning_rate * (
                gradient[index] / len(rows) + l2 * current[index]
            ) for index in range(1, len(current)))
            if any(not math.isfinite(value) for value in updated):
                raise QuantileCriticError("optimizer produced a non-finite coefficient")
            next_coefficients.append(updated)
        coefficients = next_coefficients

    dataset_hash = hashlib.sha256(json.dumps([
        {
            "features": list(row.features),
            "target_return": row.target_return,
            "session_date": row.session_date.isoformat() if row.session_date else None,
            "feature_available_at_utc": row.feature_available_at_utc,
            "target_available_at_utc": row.target_available_at_utc,
            "source_sha256": row.source_sha256,
        } for row in rows
    ], sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    loss = math.fsum(_huber_loss_and_gradient(
        coefficients[index][0] + math.fsum(w * x for w, x in zip(coefficients[index][1:], row.features, strict=True)),
        row.target_return,
        tau=level, kappa=huber_kappa,
    )[0] for row in rows for index, level in enumerate(quantile_levels)) / (len(rows) * len(quantile_levels))
    body = {"schema": "fb.learning.linear_quantile_critic.v1", "quantile_levels": quantile_levels,
            "coefficients": coefficients, "bounds": bounds, "feature_count": feature_count,
            "dataset_sha256": dataset_hash, "final_loss": loss, "steps": steps,
            "learning_rate": learning_rate, "huber_kappa": huber_kappa, "l2": l2,
            "research_only": True, "promotion_authorized": False}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return LinearQuantileCritic(quantile_levels, tuple(tuple(c) for c in coefficients),
                                (float(low), float(high)), feature_count, dataset_hash,
                                loss, digest)


def quantile_training_rows_from_risk_report(
    report: dict[str, object], *, lookback_sessions: int = 5,
) -> tuple[QuantileTrainingRow, ...]:
    """Build a lagged-return research dataset with no same-session feature leakage.

    Features are prior-session net return, benchmark return, cash weight, and cash
    return for each lookback row. Current-session net return is the label. Source
    availability clocks and hashes are folded into each row's provenance digest.
    """
    from financial_brain.learning.risk_distribution import portfolio_episodes_from_risk_report

    if type(lookback_sessions) is not int or lookback_sessions < 1:
        raise QuantileCriticError("lookback sessions must be a positive integer")
    try:
        portfolio_episodes_from_risk_report(report)
    except ValueError as exc:
        raise QuantileCriticError(f"risk report cannot supply critic episodes: {exc}") from exc
    evidence = report.get("input_evidence")
    if not isinstance(evidence, list) or len(evidence) <= lookback_sessions:
        raise QuantileCriticError("risk report needs more sessions than the configured feature lookback")
    required_sources = {"paper_session_report", "benchmark_return", "cash_return"}
    result: list[QuantileTrainingRow] = []
    for index in range(lookback_sessions, len(evidence)):
        target = evidence[index]
        prior = evidence[index - lookback_sessions:index]
        if any(not isinstance(row, dict) for row in (*prior, target)):
            raise QuantileCriticError("risk report input evidence rows must be objects")
        features: list[float] = []
        feature_availability: list[datetime] = []
        source_evidence: list[dict[str, object]] = []
        for row in prior:
            if not isinstance(row, dict):
                raise QuantileCriticError("risk report input evidence row must be an object")
            ids, hashes, available = (row.get("source_ids"), row.get("source_sha256"),
                                      row.get("source_available_at_utc"))
            if (not isinstance(ids, dict) or not isinstance(hashes, dict) or not isinstance(available, dict)
                    or not required_sources.issubset(ids) or not required_sources.issubset(hashes)
                    or not required_sources.issubset(available)):
                raise QuantileCriticError("lagged portfolio features lack paper, benchmark or cash provenance")
            for field in ("net_return", "benchmark_return", "cash_weight", "cash_return"):
                value = row.get(field)
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise QuantileCriticError(f"lagged portfolio feature {field} is not finite")
                features.append(float(value))
            for source in required_sources:
                try:
                    instant = datetime.fromisoformat(str(available[source]).replace("Z", "+00:00"))
                except ValueError as exc:
                    raise QuantileCriticError("lagged source availability timestamp is malformed") from exc
                if instant.tzinfo is None or instant.utcoffset() is None:
                    raise QuantileCriticError("lagged source availability timestamp lacks timezone")
                feature_availability.append(instant)
            source_evidence.append({"session": row.get("session"),
                                    "source_sha256": {key: hashes[key] for key in sorted(required_sources)}})
        if not isinstance(target, dict):
            raise QuantileCriticError("critic label evidence row must be an object")
        target_sources = target.get("source_sha256")
        target_available = target.get("source_available_at_utc")
        if (not isinstance(target_sources, dict) or not isinstance(target_available, dict)
                or "paper_session_report" not in target_sources
                or "paper_session_report" not in target_available):
            raise QuantileCriticError("critic target lacks a paper-close source and availability time")
        try:
            target_at = datetime.fromisoformat(
                str(target_available["paper_session_report"]).replace("Z", "+00:00"))
            target_date = date.fromisoformat(str(target["session"]))
            target_return = float(target["net_return"])
        except (KeyError, TypeError, ValueError) as exc:
            raise QuantileCriticError("critic target date, return or availability is malformed") from exc
        if (target_at.tzinfo is None or target_at.utcoffset() is None
                or any(instant >= target_at for instant in feature_availability)
                or isinstance(target.get("net_return"), bool) or not math.isfinite(target_return)):
            raise QuantileCriticError("critic features must be available before their finite target label")
        source_evidence.append({"target_session": target_date.isoformat(),
                                "target_source_sha256": target_sources["paper_session_report"]})
        row_digest = hashlib.sha256(json.dumps(
            source_evidence, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()).hexdigest()
        result.append(QuantileTrainingRow(
            tuple(features), target_return, target_date,
            max(feature_availability).astimezone(timezone.utc).isoformat(),
            target_at.astimezone(timezone.utc).isoformat(), row_digest,
        ))
    return tuple(result)


def fit_chronological_quantile_critic(
    rows: tuple[QuantileTrainingRow, ...], *, validation_start: date,
    minimum_validation_rows: int = 20, coverage_tolerance: float = 0.15,
    quantile_levels: tuple[float, ...] = (0.05, 0.5, 0.95),
    learning_rate: float = 0.01, steps: int = 500, huber_kappa: float = 0.01,
    bounds: tuple[float, float] = (-1.0, 1.0), l2: float = 0.0,
) -> tuple[LinearQuantileCritic, dict[str, object]]:
    """Fit only pre-cutoff rows and report calibration on a later frozen segment."""
    if type(validation_start) is not date:
        raise QuantileCriticError("validation start must be an exchange date")
    if type(minimum_validation_rows) is not int or minimum_validation_rows < 1:
        raise QuantileCriticError("minimum validation rows must be a positive integer")
    if (isinstance(coverage_tolerance, bool) or not isinstance(coverage_tolerance, (int, float))
            or not math.isfinite(coverage_tolerance) or not 0 < coverage_tolerance < 1):
        raise QuantileCriticError("coverage tolerance must be a finite fraction in (0, 1)")
    if not isinstance(rows, tuple) or not rows or any(not isinstance(row, QuantileTrainingRow) for row in rows):
        raise QuantileCriticError("chronological typed critic rows are required")
    dated_rows: list[tuple[date, QuantileTrainingRow]] = []
    for row in rows:
        if type(row.session_date) is not date:
            raise QuantileCriticError("critic rows need unique, chronological session dates")
        dated_rows.append((row.session_date, row))
    dates = tuple(day for day, _ in dated_rows)
    if dates != tuple(sorted(set(dates))):
        raise QuantileCriticError("critic rows need unique, chronological session dates")
    for row in rows:
        if (not isinstance(row.source_sha256, str) or len(row.source_sha256) != 64
                or any(char not in "0123456789abcdef" for char in row.source_sha256)):
            raise QuantileCriticError("chronological critic row source hash is required")
        clocks = []
        for value in (row.feature_available_at_utc, row.target_available_at_utc):
            if not isinstance(value, str):
                raise QuantileCriticError("chronological critic source clocks are required")
            try:
                instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise QuantileCriticError("chronological critic source clock is malformed") from exc
            if instant.tzinfo is None or instant.utcoffset() is None:
                raise QuantileCriticError("chronological critic source clock lacks timezone")
            clocks.append(instant)
        if clocks[0] >= clocks[1]:
            raise QuantileCriticError("critic features were not available before their target label")
    training = tuple(row for day, row in dated_rows if day < validation_start)
    validation_pairs = tuple((day, row) for day, row in dated_rows if day >= validation_start)
    validation = tuple(row for _, row in validation_pairs)
    if len(training) < 2 or not validation:
        raise QuantileCriticError("chronological split requires at least two training rows and validation data")
    critic = fit_linear_quantile_critic(
        training, quantile_levels=quantile_levels, learning_rate=learning_rate, steps=steps,
        huber_kappa=huber_kappa, bounds=bounds, l2=l2,
    )
    coverage: list[dict[str, float]] = []
    validation_losses: list[float] = []
    for index, level in enumerate(critic.quantile_levels):
        covered = sum(row.target_return <= critic.predict(row.features)[index] for row in validation)
        observed = covered / len(validation)
        coverage.append({"quantile": level, "observed_coverage": observed,
                         "absolute_coverage_error": abs(observed - level)})
    for row in validation:
        validation_losses.append(quantile_huber_loss(
            critic.predict(row.features), (row.target_return,),
            quantile_levels=critic.quantile_levels, huber_kappa=huber_kappa,
        ))
    max_coverage_error = max(item["absolute_coverage_error"] for item in coverage)
    evidence_status = "SUFFICIENT" if len(validation) >= minimum_validation_rows else "INSUFFICIENT"
    calibration = ("INSUFFICIENT" if evidence_status == "INSUFFICIENT" else
                   "PASS" if max_coverage_error <= coverage_tolerance else "FAIL")
    report: dict[str, object] = {
        "schema": "fb.learning.quantile_critic_validation.v1",
        "validation_start": validation_start.isoformat(),
        "training_rows": len(training), "validation_rows": len(validation),
        "training_dataset_sha256": critic.dataset_sha256,
        "validation_dataset_sha256": hashlib.sha256(json.dumps([
            [day.isoformat(), row.source_sha256] for day, row in validation_pairs
        ], sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest(),
        "critic_model_sha256": critic.model_sha256,
        "mean_validation_quantile_huber_loss": math.fsum(validation_losses) / len(validation_losses),
        "quantile_coverage": coverage,
        "maximum_absolute_coverage_error": max_coverage_error,
        "coverage_tolerance": coverage_tolerance,
        "evidence_status": evidence_status,
        "calibration_status": calibration,
        "promotion_authorized": False,
        "validation_limitations": "One chronological holdout; no regime stratification or multiplicity adjustment.",
    }
    report["report_sha256"] = hashlib.sha256(json.dumps(
        report, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()
    return critic, report


__all__ = ["LinearQuantileCritic", "QuantileCriticError", "QuantileTrainingRow",
           "fit_chronological_quantile_critic", "fit_linear_quantile_critic",
           "quantile_training_rows_from_risk_report"]
