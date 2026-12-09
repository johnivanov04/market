"""Intrinio API v2 retrieval client and validation probes (Phase 1D.1B).

* ``endpoints``: the small catalogue of documented endpoints used by the probes, with
  strict path and query construction.
* ``transport``: an injectable HTTPS transport; the default refuses redirects and keeps
  certificate verification on.
* ``client``: a synchronous client with header authentication, bounded retries, a request
  budget and explicit failure categories.
* ``pagination``: ``next_page`` traversal that never reports a truncated retrieval as
  complete.
* ``artifacts``: write-once storage of original response bytes and private provenance
  manifests under the validated private root.
* ``probes``: deterministic validation probes, separated into planning, retrieval, local
  analysis and reporting.
* ``cli``: list, describe, plan (dry run), analyze saved responses, and an explicit,
  opt-in live run.

Importing this package performs no network activity and reads no credential. Tests use
synthetic responses and mocked transports only. See ``docs/data_probe_infrastructure.md``.
"""
