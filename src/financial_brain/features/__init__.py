"""Feature engineering contracts and implementations."""

from .definition import FeatureDefinition, FeatureDefinitionError, FeatureInput, FeatureRegistry
from .event_availability import EventAvailabilityError, SourceEvent, build_event_availability
from .families import CausalFeatureFamily, build_causal_feature_families
from .index_context import (
    ConstituentReturn,
    ConstituentSnapshot,
    IndexContextError,
    build_index_context,
)

__all__ = ["CausalFeatureFamily", "FeatureDefinition", "FeatureDefinitionError", "FeatureInput",
           "FeatureRegistry", "ConstituentReturn", "ConstituentSnapshot", "IndexContextError",
           "EventAvailabilityError", "SourceEvent", "build_causal_feature_families",
           "build_event_availability", "build_index_context"]
