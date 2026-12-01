"""Seed registers and mode-aware reproducibility evidence for research runs."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Literal

from .experiment_contracts import _hash, _text

ExecutionMode = Literal["DETERMINISTIC_SIMULATION", "PROBABILISTIC_TRAINING"]
_COMPONENT = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class ReproducibilityError(ValueError):
    """A seed register or reproducibility evidence record is invalid."""


@dataclass(frozen=True, slots=True)
class SeedAssignment:
    component: str
    seed: int

    def __post_init__(self) -> None:
        if not isinstance(self.component, str) or not _COMPONENT.fullmatch(self.component):
            raise ReproducibilityError("seed component must be a stable lowercase identifier")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int) or self.seed < 0:
            raise ReproducibilityError("seed must be a nonnegative integer")


@dataclass(frozen=True, slots=True)
class SeedRegister:
    run_id: str
    mode: ExecutionMode
    assignments: tuple[SeedAssignment, ...]
    data_contract_sha256: str
    protocol_contract_sha256: str
    code_sha256: str
    environment_sha256: str
    deterministic_kernels: bool

    def __post_init__(self) -> None:
        _text(self.run_id, "run_id")
        if self.mode not in {"DETERMINISTIC_SIMULATION", "PROBABILISTIC_TRAINING"}:
            raise ReproducibilityError("unsupported execution mode")
        if (not isinstance(self.assignments, tuple) or not self.assignments
                or any(not isinstance(row, SeedAssignment) for row in self.assignments)):
            raise ReproducibilityError("a nonempty typed seed register is required")
        names = [row.component for row in self.assignments]
        if len(names) != len(set(names)):
            raise ReproducibilityError("seed components must be unique")
        for name in ("data_contract_sha256", "protocol_contract_sha256", "code_sha256", "environment_sha256"):
            _hash(getattr(self, name), name)
        if not isinstance(self.deterministic_kernels, bool):
            raise ReproducibilityError("deterministic_kernels must be an explicit boolean")
        if not self.deterministic_kernels:
            raise ReproducibilityError("kernel determinism must be enabled for repeatable registered seeds")
        if self.mode == "DETERMINISTIC_SIMULATION" and not any(
                row.component == "simulation" for row in self.assignments):
            raise ReproducibilityError("deterministic simulation requires a simulation seed")
        if self.mode == "PROBABILISTIC_TRAINING":
            replicas = [row for row in self.assignments if row.component.startswith("training_replica_")]
            if len(replicas) < 2 or len({row.seed for row in replicas}) < 2:
                raise ReproducibilityError("probabilistic training requires at least two distinct registered seeds")

    def body(self) -> dict[str, object]:
        return {"schema_id": "fb.seed-register.v1", "run_id": self.run_id,
                "mode": self.mode, "assignments": [asdict(row) for row in self.assignments],
                "data_contract_sha256": self.data_contract_sha256,
                "protocol_contract_sha256": self.protocol_contract_sha256,
                "code_sha256": self.code_sha256, "environment_sha256": self.environment_sha256,
                "deterministic_kernels": self.deterministic_kernels}

    @property
    def sha256(self) -> str:
        payload = json.dumps(self.body(), sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class SeedRunEvidence:
    component: str
    seed: int
    output_sha256: str
    metrics_sha256: str
    replay_index: int

    def __post_init__(self) -> None:
        SeedAssignment(self.component, self.seed)
        _hash(self.output_sha256, "output_sha256")
        _hash(self.metrics_sha256, "metrics_sha256")
        if isinstance(self.replay_index, bool) or not isinstance(self.replay_index, int) or self.replay_index < 0:
            raise ReproducibilityError("replay_index must be a nonnegative integer")


@dataclass(frozen=True, slots=True)
class ReproducibilityReport:
    seed_register: SeedRegister
    run_evidence: tuple[SeedRunEvidence, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.seed_register, SeedRegister):
            raise ReproducibilityError("a typed seed register is required")
        if (not isinstance(self.run_evidence, tuple) or not self.run_evidence
                or any(not isinstance(row, SeedRunEvidence) for row in self.run_evidence)):
            raise ReproducibilityError("typed seed-run evidence is required")
        registered = {(row.component, row.seed) for row in self.seed_register.assignments}
        observed = {(row.component, row.seed) for row in self.run_evidence}
        if not observed.issubset(registered):
            raise ReproducibilityError("run evidence contains an unregistered seed")
        if self.seed_register.mode == "PROBABILISTIC_TRAINING":
            expected = {(row.component, row.seed) for row in self.seed_register.assignments
                        if row.component.startswith("training_replica_")}
            if observed != expected:
                raise ReproducibilityError("probabilistic training report must cover every registered replicate")

    @property
    def reproducible(self) -> bool:
        if self.seed_register.mode == "PROBABILISTIC_TRAINING":
            return True  # Every replicate is seed-pinned; the report preserves its distinct outcomes.
        rows = [row for row in self.run_evidence if row.component == "simulation"]
        return len(rows) >= 2 and len({row.seed for row in rows}) == 1 and \
            len({row.output_sha256 for row in rows}) == 1 and len({row.metrics_sha256 for row in rows}) == 1

    def machine_record(self) -> dict[str, object]:
        return {"schema_id": "fb.reproducibility-report.v1",
                "seed_register": self.seed_register.body(),
                "seed_register_sha256": self.seed_register.sha256,
                "run_evidence": [asdict(row) for row in self.run_evidence],
                "reproducible": self.reproducible,
                "mode": self.seed_register.mode}
