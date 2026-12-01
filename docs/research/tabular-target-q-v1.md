# Tabular target-Q reference learner v1

`financial_brain.learning.target_q.TabularTargetQ` implements a small
reference update loop over an explicitly supplied contiguous replay sequence.
Each nonterminal row must name the next state and its exact eligible actions;
the learner bootstraps only across target values for those actions and fails
closed if any are missing. Terminal rows use reward alone. Episodes cannot be
mixed, sequences cannot be shuffled or gapped, and adjacent next/current state
identities must link.

The online and target tables use a lagged Polyak update. The online update uses
the Huber loss with a clipped derivative to keep large finite TD errors from
creating unbounded one-step gradients. Reward and Q values have configurable
finite bounds. Checkpoints use canonical JSON, bind a frozen config hash, and
verify their payload SHA-256; no pickle or arbitrary object loading is used.

This is a deterministic tabular reference, not a neural target network, a
production optimizer, or a market policy. It does not sample from the existing
rights-eligible market replay pipeline itself; callers must provide the
chronologically ordered typed rows and correct next-action support. It does
not establish profitable out-of-sample behavior and cannot authorize trading.
