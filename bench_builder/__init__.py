"""Local benchmark construction, curation, and evaluation toolkit."""

import os

# NumPy's bundled OpenBLAS commits a per-core buffer (~30 MB each) at import even
# though this package only uses elementwise array code. One thread keeps every
# server, worker and evaluation process ~0.5 GB smaller on many-core hosts.
# Child processes inherit the setting; an explicit environment value wins.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
