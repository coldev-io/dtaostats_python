Provides a dependency-free Python backend with block-pinned runtime-497/498 acquisition, weighted-pool metrics and an explicitly approximate aggregate forecast. The legacy JSON shape is preserved with provenance and assumptions.

Validation: 19 numerical, runtime-dispatch, full-fixture and submission tests; live runtime-498 acquisition of 134 subnets in 3.96 seconds; exact Python/native initial aggregate parity; 28-day offline model replay in 5.41 seconds. See `validation/runtime-498.json` and README. Model replay timing does not establish agreement with the full runtime. Custom legacy dissolution excess remains unavailable.

Submission identity and exact committed revision: see `coldev.json` and the on-chain commitment. Please evaluate the originally committed revision.
