# Pinned experiment contracts v1

The agent research API provides pure typed validators for three versioned contracts:

- `DataContract` pins dataset identity/version/content hash, market, instrument universe, bar interval, feature IDs and schema hash, source-rights hash, and UTC data cutoff.
- `RewardContract` pins reward ID/version, definition, primary metric, horizon, and whether costs are included.
- `ProtocolContract` pins evaluation method/version, metric, minimum observations, train/test windows, embargo, multiple-testing family, cost-model hash, and code hash.

Each contract has a stable schema ID and canonical content SHA-256. `ExperimentContractBundle` binds the three digests and requires reward/protocol metric agreement. Trial identity includes the bundle SHA-256 alongside its explicit dataset, feature, reward, cost, and code fields, so the bundle pin is immutable with the trial record.

The validators prove declarations are well-formed and content-addressed; they do not independently authenticate that declared files or rights documents match the hashes.
