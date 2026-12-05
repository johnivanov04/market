"""Local safeguards for licensed data and credentials (Phase 1D.1A).

* ``storage``: a configurable private storage root outside the Git repository, with a
  fixed set of purpose-specific subdirectories, owner-only permissions and explicit
  validation of the resolved location.
* ``runtime_secrets``: runtime-only credential loading from the environment, with a secret
  wrapper that never prints its value and helpers that redact secrets from URLs and text.
* ``publication_guard``: a deterministic pre-commit check of *staged* content (private
  paths, credential files, data artifacts, oversized blobs and recognizable secrets),
  plus idempotent, non-destructive installation of the hook and local exclusion rules.

None of this contacts a vendor, reads a real credential or touches market data. These
are guards against ordinary mistakes, not security boundaries: see
``docs/private_data_management.md`` for limitations.
"""
