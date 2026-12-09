"""Write-once private storage of original responses and provenance manifests.

Layout under the validated private root (``equity_research.private_data.storage``)::

    raw_responses/intrinio/<retrieval_id>/page-0001.json   exact response bytes
    manifests/intrinio/retrievals/<retrieval_id>.started.json   written before any request
    manifests/intrinio/retrievals/<retrieval_id>.json       final provenance (no credentials)
    manifests/intrinio/runs/<run_id>.json                   probe run: label -> retrieval
    reports/intrinio/<run_id>.json                          private detailed probe report

Safety rules applied at every write and read, not only at setup:

* the private layout is re-checked (``check_layout``) before each operation;
* every name is validated against a conservative pattern (no separators, no ``..``);
* every directory from the area to the target is checked to be a real, owner-only
  directory (no symlinks), and the resolved target must stay inside the area;
* files are created with ``O_EXCL | O_NOFOLLOW`` and mode 0600 under a temporary name,
  fsynced, then published with ``link``, which fails instead of overwriting;
* pages are written as they arrive, so an interruption keeps every page already
  received; a started marker without a final manifest marks an unfinished retrieval,
  which cannot be loaded for analysis;
* loading re-validates the manifest, page sequence, hashes and continuation chain.

Only responses that passed the client's credential-echo check reach storage: exact
byte preservation applies to credential-free responses.

Manifests and reports can contain licensed values or reveal research intent: they are
private. Retrieval timestamps record when *this project* downloaded bytes; they say
nothing about when the historical facts in those bytes became known. A content hash
proves byte identity only, not economic accuracy or historical completeness.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, cast
from urllib.parse import parse_qs, urlsplit

from equity_research.private_data.runtime_secrets import redact_url
from equity_research.private_data.storage import Area, PrivateLayout, check_layout
from equity_research.vendors.intrinio.client import PageResponse, decode_json_object
from equity_research.vendors.intrinio.endpoints import (
    Endpoint,
    QueryValue,
    endpoint,
)
from equity_research.vendors.intrinio.errors import FailureCategory, IntrinioError
from equity_research.vendors.intrinio.pagination import Completion, Retrieval

VENDOR: Final = "intrinio"
MANIFEST_VERSION: Final = 1
AVAILABILITY_NOTE: Final = (
    "Retrieval timestamps record when these bytes were downloaded. They are not evidence "
    "of when the historical facts became available. Hashes prove byte identity only."
)
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,127}")


class ArtifactError(RuntimeError):
    """Unsafe destination, overwrite attempt or corrupted artifact. Nothing unsafe was written."""


def _validate_name(name: str) -> str:
    if not _NAME.fullmatch(name) or ".." in name:
        raise ArtifactError(f"unsafe artifact name: {name!r}")
    return name


def _utc_text(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ArtifactError("timestamps must be timezone-aware")
    return moment.isoformat()


def query_text(value: QueryValue) -> str:
    """The recorded text form of a query value (identical to the request encoding)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value
    return value.isoformat()


_STARTED_SUFFIX: Final = ".started.json"


def _require_object(value: object, what: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ArtifactError(f"{what} is not a JSON object")
    return cast(dict[str, object], value)


def _require_str(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("expected a string")
    return value


def _check_continuation_chain(
    retrieval_id: str,
    entries: Sequence[Mapping[str, object]],
    payloads: Sequence[Mapping[str, object]],
    completion: Completion,
) -> None:
    for position, payload in enumerate(payloads):
        token = payload.get("next_page")
        if position + 1 < len(payloads):
            following = parse_qs(urlsplit(_require_str(entries[position + 1]["request"])).query)
            if not isinstance(token, str) or following.get("next_page") != [token]:
                raise ArtifactError(f"continuation chain of {retrieval_id} is broken")
        elif completion is Completion.COMPLETE and token is not None:
            raise ArtifactError(f"{retrieval_id} is marked complete but its last page continues")


@dataclass(frozen=True, slots=True)
class SavedRetrieval:
    """A retrieval reloaded from private storage, with every page hash verified."""

    retrieval_id: str
    endpoint: Endpoint
    identifier: str | None
    query: Mapping[str, str]
    completion: Completion
    failure: FailureCategory | None
    detail: str
    payloads: tuple[Mapping[str, object], ...]
    started_at: str
    completed_at: str

    @property
    def is_complete(self) -> bool:
        return self.completion is Completion.COMPLETE

    def records(self, *, require_complete: bool = True) -> list[object]:
        if require_complete and not self.is_complete:
            raise IntrinioError(
                self.failure or FailureCategory.INCOMPLETE_PAGINATION,
                f"retrieval {self.retrieval_id} is {self.completion}",
            )
        if self.endpoint.collection is None:
            return list(self.payloads)
        records: list[object] = []
        for payload in self.payloads:
            value = payload.get(self.endpoint.collection)
            if not isinstance(value, list):
                raise IntrinioError(
                    FailureCategory.UNSUPPORTED_STRUCTURE,
                    f"stored page of {self.retrieval_id} lacks the "
                    f"{self.endpoint.collection!r} list",
                )
            records.extend(cast(list[object], value))
        return records


class ArtifactStore:
    """Private, write-once artifact storage for one validated layout."""

    def __init__(self, layout: PrivateLayout) -> None:
        self.layout = layout

    # --- directory safety -------------------------------------------------------

    def _require_layout(self) -> None:
        problems = check_layout(self.layout)
        if problems:
            raise ArtifactError("private storage is not safe to use:\n  " + "\n  ".join(problems))

    def _directory(self, area: Area, *parts: str, create: bool) -> Path:
        """``<area>/intrinio/<parts...>``: validated, owner-only, symlink-free."""
        self._require_layout()
        base = self.layout.path(area)
        current = base
        for part in (VENDOR, *parts):
            current = current / _validate_name(part)
            try:
                info = os.lstat(current)
            except FileNotFoundError:
                if not create:
                    raise ArtifactError(f"missing private directory: {current}") from None
                os.mkdir(current, 0o700)
                os.chmod(current, 0o700)
                info = os.lstat(current)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise ArtifactError(f"not a real directory (symlink or file): {current}")
            if os.name == "posix" and stat.S_IMODE(info.st_mode) & 0o077:
                raise ArtifactError(f"directory is group/other-accessible: {current}")
        resolved = current.resolve()
        if not resolved.is_relative_to(base.resolve()):
            raise ArtifactError(f"destination escapes the private area: {current}")
        return current

    def _write_new(self, directory: Path, name: str, data: bytes) -> Path:
        """Atomically publish a new file; never overwrite an existing one."""
        final = directory / _validate_name(name)
        temporary = directory / f".tmp-{uuid.uuid4().hex}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(temporary, flags, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temporary, final, follow_symlinks=False)
            except FileExistsError:
                raise ArtifactError(f"refusing to overwrite existing artifact: {final}") from None
        finally:
            temporary.unlink(missing_ok=True)
        return final

    def _read(self, path: Path) -> bytes:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
        except FileNotFoundError:
            raise ArtifactError(f"missing artifact: {path}") from None
        except OSError:
            raise ArtifactError(f"unreadable artifact (symlink or permissions): {path}") from None
        with os.fdopen(descriptor, "rb") as handle:
            return handle.read()

    # --- retrievals ---------------------------------------------------------------

    @staticmethod
    def new_id(prefix: str, moment: datetime) -> str:
        return _validate_name(f"{moment:%Y%m%dT%H%M%SZ}-{prefix}-{uuid.uuid4().hex[:12]}")

    def begin_retrieval(
        self,
        retrieval_id: str,
        target: Endpoint,
        identifier: str | None,
        query: Mapping[str, QueryValue],
        *,
        started_at: datetime,
        client_version: str,
    ) -> RetrievalWriter:
        """Reserve a retrieval id and record that it started, before any request.

        Pages are then written as they arrive (``RetrievalWriter.write_page``), so an
        interruption cannot lose pages already received. A started marker without a
        final manifest identifies an unfinished retrieval (``unfinished_retrievals``).
        """
        _validate_name(retrieval_id)
        raw_parent = self._directory(Area.RAW_RESPONSES, create=True)
        manifests = self._directory(Area.MANIFESTS, "retrievals", create=True)
        if (manifests / f"{retrieval_id}.json").exists():
            raise ArtifactError(f"retrieval id already used: {retrieval_id}")
        raw_dir = raw_parent / retrieval_id
        try:
            os.mkdir(raw_dir, 0o700)
        except FileExistsError:
            raise ArtifactError(f"retrieval id already used: {retrieval_id}") from None
        os.chmod(raw_dir, 0o700)
        raw_dir = self._directory(Area.RAW_RESPONSES, retrieval_id, create=False)
        marker: dict[str, object] = {
            "retrieval_id": retrieval_id,
            "vendor": VENDOR,
            "endpoint": target.key,
            "identifier": identifier,
            "query": {k: query_text(v) for k, v in sorted(query.items())},
            "started_at": _utc_text(started_at),
            "client_version": client_version,
            "note": "started; a retrieval without a final manifest is unfinished",
        }
        data = (json.dumps(marker, indent=2, sort_keys=True) + "\n").encode()
        self._write_new(manifests, f"{retrieval_id}{_STARTED_SUFFIX}", data)
        return RetrievalWriter(self, retrieval_id, raw_dir, manifests, client_version)

    def save_retrieval(
        self, retrieval: Retrieval, *, retrieval_id: str, client_version: str
    ) -> Path:
        """Store a finished retrieval in one call. Returns the manifest path."""
        writer = self.begin_retrieval(
            retrieval_id,
            retrieval.endpoint,
            retrieval.identifier,
            retrieval.query,
            started_at=retrieval.started_at,
            client_version=client_version,
        )
        for index, page in enumerate(retrieval.pages, start=1):
            writer.write_page(index, page)
        return writer.finish(retrieval)

    def unfinished_retrievals(self) -> list[str]:
        """Retrieval ids that started but never wrote a final manifest."""
        manifests = self._directory(Area.MANIFESTS, "retrievals", create=True)
        started = {
            p.name[: -len(_STARTED_SUFFIX)]
            for p in manifests.iterdir()
            if p.name.endswith(_STARTED_SUFFIX)
        }
        return sorted(i for i in started if not (manifests / f"{i}.json").exists())

    def load_retrieval(self, retrieval_id: str) -> SavedRetrieval:
        """Reload a retrieval for offline analysis. Any inconsistency raises ``ArtifactError``.

        Verified: manifest structure and identity, contiguous page indexes, page sizes and
        hashes, JSON decoding, and the continuation chain (each page but the last carries
        a token that the next page's request used; a complete paginated retrieval ends with
        a null token). Hashes detect accidental corruption; they cannot detect deliberate
        modification of both a page and its manifest, and prove nothing about accuracy.
        """
        _validate_name(retrieval_id)
        manifests = self._directory(Area.MANIFESTS, "retrievals", create=False)
        manifest_path = manifests / f"{retrieval_id}.json"
        if not manifest_path.exists() and (manifests / f"{retrieval_id}{_STARTED_SUFFIX}").exists():
            raise ArtifactError(f"retrieval {retrieval_id} is unfinished (no final manifest)")
        try:
            return self._load_retrieval(retrieval_id, self._read(manifest_path))
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise ArtifactError(
                f"malformed manifest for {retrieval_id} ({type(error).__name__})"
            ) from None

    def _load_retrieval(self, retrieval_id: str, raw_manifest: bytes) -> SavedRetrieval:
        record = _require_object(json.loads(raw_manifest), "retrieval manifest")
        if (
            record.get("manifest_version") != MANIFEST_VERSION
            or record.get("vendor") != VENDOR
            or record.get("retrieval_id") != retrieval_id
        ):
            raise ArtifactError("manifest does not describe this retrieval")
        target = endpoint(_require_str(record["endpoint"]))
        completion = Completion(_require_str(record["completion"]))
        failure_value = record.get("failure")
        failure = FailureCategory(_require_str(failure_value)) if failure_value else None
        entries = record["pages"]
        if not isinstance(entries, list):
            raise ArtifactError("manifest pages is not a list")
        pages = [_require_object(e, "page entry") for e in cast(list[object], entries)]
        indexes = [p["index"] for p in pages]
        if indexes != list(range(1, len(pages) + 1)) or record["page_count"] != len(pages):
            raise ArtifactError(f"pages of {retrieval_id} are missing, duplicated or out of order")
        if completion is Completion.COMPLETE and (not pages or failure is not None):
            raise ArtifactError(
                f"{retrieval_id} is marked complete without pages or with a failure"
            )
        raw_dir = self._directory(Area.RAW_RESPONSES, retrieval_id, create=False)
        payloads: list[Mapping[str, object]] = []
        for entry in pages:
            index = entry["index"]
            body = self._read(raw_dir / f"page-{index:04d}.json")
            if len(body) != entry["bytes"] or hashlib.sha256(body).hexdigest() != entry["sha256"]:
                raise ArtifactError(f"page {index} of {retrieval_id} does not match its hash")
            try:
                payloads.append(decode_json_object(body))
            except IntrinioError:
                raise ArtifactError(f"stored page {index} of {retrieval_id} is not JSON") from None
        if target.paginated:
            _check_continuation_chain(retrieval_id, pages, payloads, completion)
        query = _require_object(record["query"], "query")
        identifier = record["identifier"]
        return SavedRetrieval(
            retrieval_id=retrieval_id,
            endpoint=target,
            identifier=None if identifier is None else _require_str(identifier),
            query={k: _require_str(v) for k, v in query.items()},
            completion=completion,
            failure=failure,
            detail=_require_str(record.get("detail", "")),
            payloads=tuple(payloads),
            started_at=_require_str(record["started_at"]),
            completed_at=_require_str(record["completed_at"]),
        )

    # --- probe runs and reports ---------------------------------------------------

    def save_run(self, run_id: str, run: Mapping[str, object]) -> Path:
        directory = self._directory(Area.MANIFESTS, "runs", create=True)
        data = (json.dumps(run, indent=2, sort_keys=True, default=str) + "\n").encode()
        return self._write_new(directory, f"{run_id}.json", data)

    def load_run(self, run_id: str) -> Mapping[str, object]:
        directory = self._directory(Area.MANIFESTS, "runs", create=False)
        try:
            loaded = json.loads(self._read(directory / f"{_validate_name(run_id)}.json"))
        except ValueError:
            raise ArtifactError(f"run manifest {run_id} is not valid JSON") from None
        record = _require_object(loaded, "run manifest")
        if record.get("run_id") != run_id:
            raise ArtifactError(f"run manifest does not describe run {run_id}")
        return record

    def save_report(self, name: str, report: Mapping[str, object]) -> Path:
        directory = self._directory(Area.REPORTS, create=True)
        data = (json.dumps(report, indent=2, sort_keys=True, default=str) + "\n").encode()
        return self._write_new(directory, f"{name}.json", data)


class RetrievalWriter:
    """Writes one retrieval's pages as they arrive, then its final manifest."""

    def __init__(
        self,
        store: ArtifactStore,
        retrieval_id: str,
        raw_dir: Path,
        manifests: Path,
        client_version: str,
    ) -> None:
        self._store = store
        self.retrieval_id = retrieval_id
        self._raw_dir = raw_dir
        self._manifests = manifests
        self._client_version = client_version
        self._pages: list[dict[str, object]] = []
        self._finished = False

    def write_page(self, index: int, page: PageResponse) -> None:
        """Persist one received page immediately (write-once, in order)."""
        if self._finished or index != len(self._pages) + 1:
            raise ArtifactError("pages must be written once, in order, before finishing")
        name = f"page-{index:04d}.json"
        self._store._write_new(self._raw_dir, name, page.body)  # pyright: ignore[reportPrivateUsage]
        self._pages.append(
            {
                "index": index,
                "file": f"{Area.RAW_RESPONSES.value}/{VENDOR}/{self.retrieval_id}/{name}",
                "request": redact_url(page.url),
                "status": page.status,
                "bytes": len(page.body),
                "sha256": hashlib.sha256(page.body).hexdigest(),
                "attempts": page.attempts,
                "requested_at": _utc_text(page.requested_at),
                "received_at": _utc_text(page.received_at),
            }
        )

    def finish(self, retrieval: Retrieval) -> Path:
        """Write the final manifest. The retrieval must match the pages already written."""
        if self._finished:
            raise ArtifactError("retrieval already finished")
        written = [p["sha256"] for p in self._pages]
        received = [hashlib.sha256(p.body).hexdigest() for p in retrieval.pages]
        if written != received:
            raise ArtifactError("retrieval pages differ from the pages written")
        write_new = self._store._write_new  # pyright: ignore[reportPrivateUsage]
        failure_response: dict[str, object] | None = None
        if retrieval.failure_body is not None:
            write_new(self._raw_dir, "failure-response.bin", retrieval.failure_body)
            failure_response = {
                "file": (
                    f"{Area.RAW_RESPONSES.value}/{VENDOR}/{self.retrieval_id}/failure-response.bin"
                ),
                "status": retrieval.failure_status,
                "bytes": len(retrieval.failure_body),
                "sha256": hashlib.sha256(retrieval.failure_body).hexdigest(),
            }
        manifest: dict[str, object] = {
            "manifest_version": MANIFEST_VERSION,
            "retrieval_id": self.retrieval_id,
            "vendor": VENDOR,
            "endpoint": retrieval.endpoint.key,
            "path_template": retrieval.endpoint.path,
            "identifier": retrieval.identifier,
            "query": {k: query_text(v) for k, v in sorted(retrieval.query.items())},
            "max_pages": retrieval.max_pages,
            "started_at": _utc_text(retrieval.started_at),
            "completed_at": _utc_text(retrieval.completed_at),
            "completion": retrieval.completion.value,
            "failure": retrieval.failure.value if retrieval.failure else None,
            "detail": retrieval.detail,
            "page_count": len(self._pages),
            "total_bytes": sum(cast(int, p["bytes"]) for p in self._pages),
            "pages": self._pages,
            "failure_response": failure_response,
            "client_version": self._client_version,
            "authentication": "Authorization header (never recorded)",
            "note": AVAILABILITY_NOTE,
        }
        data = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
        self._finished = True
        return write_new(self._manifests, f"{self.retrieval_id}.json", data)
