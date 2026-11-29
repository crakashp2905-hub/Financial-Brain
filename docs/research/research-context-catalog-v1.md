# Read-only research context catalog v1

`financial_brain.agents.research_context.ResearchContextCatalog` is a frozen snapshot
that exposes five allowlisted research domains to campaign code:

- `DATASET_CATALOG`: dataset/product reference, content digest, and point-in-time
  availability timestamp;
- `FAILED_TRIAL`: prior rejected, failed, or no-edge research evidence;
- `SOURCE_CODE`: existing source revision reference and digest;
- `ECONOMIC_RESEARCH`: documented economic mechanism or market structure evidence;
- `RESEARCH_NOTE`: other cited research notes.

Every record has a stable ID, safe relative reference, SHA-256 digest, title and
screened summary. Dataset entries require an explicit UTC availability time. Record
titles, summaries, and aggregate catalog size are bounded. Catalog records and results
are immutable; snapshot hashes are deterministic. Campaign reads
are recorded in the campaign event trace with the selected category, record summaries,
source hashes and catalog digest.

The caller builds the catalog from sources it is authorized to use. This module does
not fetch files, query market-data providers, expose protected holdouts, or establish
license rights. The text screen rejects common prompt-steering patterns but is not a
complete adversarial detector. Full production ingestion and rights enforcement remain
separate work.
