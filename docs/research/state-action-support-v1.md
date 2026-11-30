# State-action support and OOD diagnostics v1

`fit_state_action_support()` builds an action-conditioned occupancy map from
mature, rights/quote-eligible logged transitions. It requires one common numeric
feature schema and refuses fixture or synthetic stress rows. Features are
standardized using the frozen training set. For each sufficiently observed
action, the model calibrates a nearest-neighbor distance limit from leave-one-out
k-neighbor distances at a preselected quantile.

At a decision, `assess()` first verifies that the queried action is in the
current feasible action set. It then reports the action count and occupancy
fraction, mean distance to the k nearest logged state/action examples, frozen
per-action distance limit, and an explicit support/OOD reason. Never-observed or
under-sampled actions fail closed as unsupported; they do not borrow support
from a different action.

This is a data-support diagnostic, not a calibrated probability of loss, alpha,
or safety. Feature scaling, action frequency, and selected distance quantile
depend on the supplied training corpus. Contract tests use synthetic rows and
do not establish real-market OOD performance. The model must be fitted on a
rights-cleared dataset and evaluated prospectively before policy use.
