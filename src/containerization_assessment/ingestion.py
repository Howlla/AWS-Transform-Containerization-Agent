"""Ingestion_Component: extract, identify, parse, and join discovery data.

Responsible for Requirements 1 and 2. This module is part of the pure-Python
core and MUST use only the standard library (Requirement 18.4): it relies on
``zipfile``, ``csv``, ``io``, and ``pathlib`` and never imports AWS Transform,
Bedrock AgentCore, or agent SDK packages.

The component reads a discovery ZIP archive, identifies which of the seven
expected :data:`EXPECTED_SOURCES` are present (by base file name,
case-insensitive, ignoring directory prefixes), parses each present source into
records keyed by ``server_id``, and joins those records into one
:class:`~containerization_assessment.models.ServerRecord` per unique server.

Whole-archive problems (an invalid ZIP, or an archive containing none of the
seven recognized sources) raise :class:`IngestionError`. Per-source parse
failures are recorded as :class:`ParseError` entries and do not abort ingestion
(Requirement 1.6).
"""

from __future__ import annotations

import csv
import io
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .models import ServerRecord

# The seven expected discovery data sources, identified by base file name
# (without extension), case-insensitive (Requirement 1.2).
EXPECTED_SOURCES: tuple[str, ...] = (
    "server_inventory",
    "server_performance_metrics",
    "process_metrics",
    "network_data_full",
    "server_storage_performance",
    "storage_config",
    "network_interfaces",
)

# Source "kind": a SINGLE source contributes at most one record per server
# (stored as a dict on the ServerRecord); a LIST source contributes any number
# of rows per server (stored as a list on the ServerRecord).
_SINGLE = "single"
_LIST = "list"


@dataclass(frozen=True)
class _SourceSpec:
    """Static metadata describing how a data source maps onto a ServerRecord."""

    name: str
    field_name: str
    kind: str
    # Candidate ``server_id`` column names, in priority order, already
    # normalized (lower-cased, spaces -> underscores). The ``network_data_full``
    # source uses "Source Server ID" rather than "server_id" (research.md 2.4).
    id_columns: tuple[str, ...]


_SOURCE_SPECS: dict[str, _SourceSpec] = {
    "server_inventory": _SourceSpec(
        "server_inventory", "inventory", _SINGLE, ("server_id",)
    ),
    "server_performance_metrics": _SourceSpec(
        "server_performance_metrics", "performance", _SINGLE, ("server_id",)
    ),
    "process_metrics": _SourceSpec(
        "process_metrics", "processes", _LIST, ("server_id",)
    ),
    "network_data_full": _SourceSpec(
        "network_data_full",
        "network_connections",
        _LIST,
        ("source_server_id", "server_id"),
    ),
    "server_storage_performance": _SourceSpec(
        "server_storage_performance", "storage_performance", _SINGLE, ("server_id",)
    ),
    "storage_config": _SourceSpec(
        "storage_config", "storage_config", _SINGLE, ("server_id",)
    ),
    "network_interfaces": _SourceSpec(
        "network_interfaces", "network_interfaces", _LIST, ("server_id",)
    ),
}


@dataclass(frozen=True)
class ParseError:
    """A per-source CSV parse failure (Requirement 1.6).

    Recorded when a recognized data source is present in the archive but its
    contents cannot be parsed into records keyed by ``server_id``. The source
    is skipped and ingestion continues with the remaining sources.
    """

    source: str
    message: str


@dataclass
class IngestionResult:
    """The structured outcome of ingesting a discovery archive."""

    servers: dict[str, ServerRecord] = field(default_factory=dict)
    parse_errors: list[ParseError] = field(default_factory=list)
    present_sources: set[str] = field(default_factory=set)


class IngestionError(Exception):
    """Raised only for whole-archive failures.

    Specifically: the input is not a valid ZIP archive (Requirement 1.3), or the
    archive contains none of the seven expected data sources (Requirement 1.4).
    Per-source and per-server problems never raise; they degrade gracefully.
    """


def _normalize_key(key: str | None) -> str:
    """Normalize a CSV header for tolerant, case-insensitive lookup."""

    if key is None:
        return ""
    return key.strip().lower().replace(" ", "_")


def _normalize_row(row: dict) -> dict:
    """Return a copy of ``row`` with normalized header keys."""

    return {_normalize_key(k): v for k, v in row.items()}


def _source_for_entry(entry_name: str) -> str | None:
    """Map an archive entry to an expected source name, or ``None``.

    Identification matches the entry's base file name (ignoring directory
    prefixes and letter case) against :data:`EXPECTED_SOURCES` (Requirement
    1.2). The file extension is ignored so ``data/Server_Inventory.CSV`` maps to
    ``server_inventory``.
    """

    # Handle both forward and back slashes as directory separators.
    base = entry_name.replace("\\", "/").rsplit("/", 1)[-1]
    if not base:
        return None
    stem = Path(base).stem.lower()
    for source in EXPECTED_SOURCES:
        if stem == source:
            return source
    return None


def _open_archive(zip_source: bytes | bytearray | str | Path) -> zipfile.ZipFile:
    """Open ``zip_source`` as a ZipFile, raising IngestionError if invalid."""

    try:
        if isinstance(zip_source, (bytes, bytearray)):
            return zipfile.ZipFile(io.BytesIO(bytes(zip_source)))
        return zipfile.ZipFile(zip_source)
    except zipfile.BadZipFile as exc:
        raise IngestionError(f"Invalid ZIP archive: {exc}") from exc


def _read_rows(content: bytes) -> tuple[list[dict], list[str] | None]:
    """Parse CSV ``content`` into a list of row dicts.

    Raises :class:`ValueError` on any decode or CSV parse failure so the caller
    can record a :class:`ParseError` for the source.
    """

    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"content is not valid UTF-8 text: {exc}") from exc

    reader = csv.DictReader(io.StringIO(text))
    try:
        rows = list(reader)
    except csv.Error as exc:
        raise ValueError(f"malformed CSV content: {exc}") from exc
    return rows, reader.fieldnames


def _extract_server_id(norm_row: dict, spec: _SourceSpec) -> str | None:
    """Return the join ``server_id`` for a normalized row, or ``None``."""

    for candidate in spec.id_columns:
        value = norm_row.get(candidate)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return None


class _ServerBuilder:
    """Accumulates joined data for a single server during ingestion."""

    __slots__ = (
        "server_id",
        "server_name",
        "inventory",
        "performance",
        "processes",
        "network_connections",
        "network_interfaces",
        "storage_performance",
        "storage_config",
        "present_sources",
    )

    def __init__(self, server_id: str) -> None:
        self.server_id = server_id
        self.server_name: str | None = None
        self.inventory: dict | None = None
        self.performance: dict | None = None
        self.processes: list[dict] = []
        self.network_connections: list[dict] = []
        self.network_interfaces: list[dict] = []
        self.storage_performance: dict | None = None
        self.storage_config: dict | None = None
        self.present_sources: set[str] = set()

    def to_record(self) -> ServerRecord:
        return ServerRecord(
            server_id=self.server_id,
            server_name=self.server_name,
            inventory=self.inventory,
            performance=self.performance,
            processes=self.processes,
            network_connections=self.network_connections,
            network_interfaces=self.network_interfaces,
            storage_performance=self.storage_performance,
            storage_config=self.storage_config,
            present_sources=self.present_sources,
        )


def ingest(zip_source: bytes | bytearray | str | Path) -> IngestionResult:
    """Extract, identify, parse, and join discovery data.

    Args:
        zip_source: A ZIP archive of discovery CSVs, provided either as raw
            bytes or as a path to a ZIP file on disk.

    Returns:
        An :class:`IngestionResult` containing one
        :class:`~containerization_assessment.models.ServerRecord` per unique
        ``server_id``, the per-source parse errors, and the set of sources that
        were present and parsed.

    Raises:
        IngestionError: If the input is not a valid ZIP archive (Requirement
            1.3) or contains none of the seven expected sources (Requirement
            1.4).
    """

    result = IngestionResult()
    builders: dict[str, _ServerBuilder] = {}

    with _open_archive(zip_source) as archive:
        try:
            entries = archive.namelist()
        except zipfile.BadZipFile as exc:  # pragma: no cover - defensive
            raise IngestionError(f"Invalid ZIP archive: {exc}") from exc

        # Step 1: identify which expected sources are present in the archive
        # (Requirements 1.1, 1.2). First match per source wins; later duplicate
        # entries for the same source are ignored.
        recognized: dict[str, str] = {}  # source name -> archive entry name
        for entry in entries:
            if entry.endswith("/"):
                continue  # directory entry
            source = _source_for_entry(entry)
            if source is not None and source not in recognized:
                recognized[source] = entry

        # Requirement 1.4: none of the seven sources recognized -> error.
        if not recognized:
            raise IngestionError(
                "No recognized discovery data found: the archive contains none "
                "of the seven expected data sources."
            )

        # Step 2: parse each recognized source and join rows by server_id.
        for source, entry in recognized.items():
            spec = _SOURCE_SPECS[source]
            try:
                content = archive.read(entry)
            except (zipfile.BadZipFile, OSError) as exc:
                # A corrupt member within an otherwise-valid archive: record a
                # parse error and continue (Requirement 1.6).
                result.parse_errors.append(
                    ParseError(source=source, message=f"could not read entry: {exc}")
                )
                continue

            try:
                rows, fieldnames = _read_rows(content)
            except ValueError as exc:
                result.parse_errors.append(
                    ParseError(source=source, message=str(exc))
                )
                continue

            # A present-but-non-empty source whose header lacks any usable
            # server_id column cannot be keyed by server_id (Requirement 1.5);
            # record a parse error and skip it.
            if rows:
                normalized_fields = {_normalize_key(f) for f in (fieldnames or [])}
                if not any(c in normalized_fields for c in spec.id_columns):
                    result.parse_errors.append(
                        ParseError(
                            source=source,
                            message=(
                                "no server_id column found "
                                f"(looked for {', '.join(spec.id_columns)})"
                            ),
                        )
                    )
                    continue

            # The source parsed successfully (Requirement 1.5).
            result.present_sources.add(source)

            for raw_row in rows:
                norm_row = _normalize_row(raw_row)
                server_id = _extract_server_id(norm_row, spec)
                if server_id is None:
                    continue  # row without a join key is skipped

                builder = builders.get(server_id)
                if builder is None:
                    builder = _ServerBuilder(server_id)
                    builders[server_id] = builder

                _apply_row(builder, spec, raw_row, norm_row)
                builder.present_sources.add(source)

    # Step 3: materialize ServerRecords (Requirements 2.1-2.4).
    result.servers = {sid: b.to_record() for sid, b in builders.items()}
    return result


def _apply_row(
    builder: _ServerBuilder, spec: _SourceSpec, raw_row: dict, norm_row: dict
) -> None:
    """Attach a parsed row to the appropriate ServerRecord field."""

    field_name = spec.field_name

    if spec.kind == _LIST:
        getattr(builder, field_name).append(raw_row)
    else:  # _SINGLE: first row per server wins
        if getattr(builder, field_name) is None:
            setattr(builder, field_name, raw_row)

    # Capture the human-readable server name from the inventory source.
    if spec.name == "server_inventory" and builder.server_name is None:
        name = norm_row.get("server_name")
        if name is not None and str(name).strip() != "":
            builder.server_name = str(name).strip()
