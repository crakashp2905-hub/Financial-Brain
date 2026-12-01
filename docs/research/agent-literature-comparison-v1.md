# Agent literature comparison v1

`financial_brain.agents.literature_comparison` builds a bounded comparison packet from curated citation metadata (at most 10 sources and 100 citations). It binds sources and claim locators to a hypothesis identity, records HTTPS publisher/license links, publication and capture dates, rights status, attribution/storage declarations, and SHA-256 digests for source content and cited excerpts. It stores citation metadata and hashes, not full text.

The module does not retrieve or authenticate sources, validate the truth of an author-supplied license declaration, or establish the quality or applicability of cited findings. Unknown/link-only rights do not authorize storage. Its output is always `LITERATURE_CONTEXT_ONLY`; popularity and text similarity are explicitly excluded, and alpha evidence, causal proof, and trading authorization remain false. This is an integration contract, not a completed literature-review service.
