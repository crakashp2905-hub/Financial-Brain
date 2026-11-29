"""Feature engineering contracts and implementations."""

from .definition import FeatureDefinition, FeatureDefinitionError, FeatureInput, FeatureRegistry
from .event_batch import FeatureEventBatch, FeatureEventBatchError, FeatureInputEvent
from .event_availability import EventAvailabilityError, SourceEvent, build_event_availability
from .families import CausalFeatureFamily, build_causal_feature_families
from .index_context import (
    ConstituentReturn,
    ConstituentSnapshot,
    IndexContextError,
    build_index_context,
)
from .neutralization import (
    NeutralizationError,
    NeutralizationObservation,
    PastOnlyNeutralizer,
    fit_past_only_neutralizer,
)
from .proxy_leakage import (
    AdjustmentBasis,
    LeakageMechanism,
    ProxyLeakageError,
    ProxyLeakageUse,
    audit_proxy_leakage,
)
from .price_series import PriceAction, PriceSeriesError, RawClose, reconcile_price_series
from .schema_lineage import (
    CorrectionInvalidation,
    FeatureLineageIndex,
    FeatureMigrationRegistry,
    FeatureSchemaError,
    FeatureSchemaMigration,
    MigrationOperation,
    MigrationReceipt,
)
from .snapshot import FeatureSnapshot, FeatureSnapshotError, FeatureSourceHash, FeatureValue
from .stability import (
    FeatureObservation,
    FeatureStabilityError,
    FeatureStabilityPolicy,
    evaluate_feature_stability,
)
from .temporal_guards import (
    SessionPolicy,
    TemporalFeatureError,
    TemporalFeatureUse,
    validate_temporal_feature,
)

__all__ = ["CausalFeatureFamily", "FeatureDefinition", "FeatureDefinitionError", "FeatureInput",
           "FeatureRegistry", "ConstituentReturn", "ConstituentSnapshot", "IndexContextError",
           "EventAvailabilityError", "SourceEvent", "build_causal_feature_families",
           "build_event_availability", "build_index_context", "NeutralizationError",
           "NeutralizationObservation", "PastOnlyNeutralizer", "fit_past_only_neutralizer",
           "PriceAction", "PriceSeriesError", "RawClose", "reconcile_price_series"]
__all__ += ["FeatureSnapshot", "FeatureSnapshotError", "FeatureSourceHash", "FeatureValue"]
__all__ += ["SessionPolicy", "TemporalFeatureError", "TemporalFeatureUse",
            "validate_temporal_feature"]
__all__ += ["CorrectionInvalidation", "FeatureLineageIndex", "FeatureMigrationRegistry",
            "FeatureSchemaError", "FeatureSchemaMigration", "MigrationOperation",
            "MigrationReceipt"]
__all__ += ["FeatureObservation", "FeatureStabilityError", "FeatureStabilityPolicy",
            "evaluate_feature_stability"]
__all__ += ["AdjustmentBasis", "LeakageMechanism", "ProxyLeakageError",
            "ProxyLeakageUse", "audit_proxy_leakage"]
__all__ += ["FeatureEventBatch", "FeatureEventBatchError", "FeatureInputEvent"]
