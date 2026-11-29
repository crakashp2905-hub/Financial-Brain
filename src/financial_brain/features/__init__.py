"""Feature engineering contracts and implementations."""

from .definition import FeatureDefinition, FeatureDefinitionError, FeatureInput, FeatureRegistry
from .families import CausalFeatureFamily, build_causal_feature_families
from .index_context import (
    ConstituentReturn,
    ConstituentSnapshot,
    IndexContextError,
    build_index_context,
)

__all__ = ["CausalFeatureFamily", "FeatureDefinition", "FeatureDefinitionError", "FeatureInput",
           "FeatureRegistry", "ConstituentReturn", "ConstituentSnapshot", "IndexContextError",
           "build_causal_feature_families", "build_index_context"]
