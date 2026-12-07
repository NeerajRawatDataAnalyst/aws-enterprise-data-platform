"""lending_core - shared, dependency-light business rules for the lending lakehouse.

`rules` and `pii` are pure Python (stdlib only) so the same module can be shipped to
AWS Glue via `--extra-py-files` and imported by the PySpark jobs, while `transforms`
and `analytics` (pandas) power the local runner that reproduces the Glue logic.
"""

__version__ = "1.0.0"
