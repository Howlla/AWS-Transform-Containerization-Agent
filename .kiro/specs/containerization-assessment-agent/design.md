# Design Document

## Overview

The Containerization Assessment Agent is a Python system that ingests a ZIP archive of ADS-style discovery CSVs and produces, for every discovered server, a containerization-readiness assessment plus a fleet-level summary. The assessment is driven by the Containerization Candidacy Scoring Framework documented in `research.md`: five technical dimensions are scored 0–100, combined via weighted aggregation into a composite score, gated by a critical-deficiency safety rule, classified using a traffic-light scheme, mapped to an AWS target platform, sized for effort, assigned a confidence based on data completeness, and grouped into migration waves.

The design is organized around a strict packaging boundary mandated by Requirement 18.4: the **core assessment library is pure Python with no dependency on AWS Transform, Bedrock AgentCore, or the agent SDK**. The AWS Transform subagent is a thin wrapper that adapts the library to the SDK's invocation protocol. This separation lets the scoring engine be unit-tested, embedded in other tools, or run from a CLI without any cloud dependency, while still being deployable as an AWS Transform subagent on Bedrock AgentCore.

The agent additionally supports an **optional standalone orchestrator flow** (Requirement 19): a separately registered AWS Transform job-orchestrator agent that surfaces the assessment as its own user-selectable flow in the AWS Transform WebApp. The user pastes an S3 (`s3://`) link to a discovery ZIP in chat; an LLM handles only the conversation and tool routing while the deterministic core produces every assessment value. This orchestrator is a second, independent wrapper entry point — it reuses the same `assess_discovery_zip` tool and the same pure core, and leaves the existing subagent registration and the core untouched. It is documented in *AWS Transform Orchestrator Flow (Requirement 19)* below.

### Design Goals

- **Deterministic scoring.** Given the same discovery data, the engine always produces the same scores and classifications. All scoring functions are pure.
- **Resilience to partial data.** Missing or unparseable data sources degrade confidence rather than crash the run (Requirements 1.6, 17).
- **Lossless output.** Per-server assessments and the fleet summary round-trip through JSON without loss (Requirement 16).
- **Clean packaging boundary.** The scoring engine is independently usable (Requirement 18.4).
- **Grounded agent integration.** The subagent wrapper follows verified AWS Transform SDK patterns.

### Key Design Decisions

| Decision | Rationale |
|----------|-----------|
| Pure-Python core library (`containerization_assessment`) separate from the subagent wrapper (`subagent`) | Requirement 18.4 demands the Scoring_Engine be usable independently of deployment wrappers. |
| Dataclasses (not dicts) for the domain model, with explicit `to_dict`/`from_dict` | Type safety in scoring logic + guaranteed JSON round-trip integrity (Requirement 16). |
| `Optional` dimension scores (a dimension may be unscorable) | Requirement 17.2 requires recording that a dimension could not be scored without aborting the run. |
| Sequential platform recommender with short-circuit evaluation | Mirrors the framework's ordered Lambda → Fargate → ECS-on-EC2 → EKS → ECS logic (Requirement 9.1). |
| Standard library `csv`, `zipfile`, `json` only in the core | Keeps the core dependency-free and portable; no third-party runtime deps. |
| Subagent class defined inside `agent_factory()`, `AgentRuntimeServer` with `delayed_timeout` | Verified SDK requirement — module-level subclasses hang in production containers `[sdk:AsyncBaseSubagent]`. |
| Standalone orchestrator registered as a separate `ORCHESTRATOR_AGENT` (job orchestrator), distinct from the existing `SUB_AGENT` | Requirement 19 needs the assessment to appear as its own user-selectable flow in the AWS Transform WebApp without altering the existing subagent registration. |
| LLM handles conversation + tool routing only; all scoring stays deterministic in the core/tool | Requirement 19.6 forbids the LLM from computing or altering any assessment value; the LLM relays results from `assess_discovery_zip` → `AssessmentService`, never re-derives them. |

## Architecture

The system is split into two packages with a one-directional dependency: the wrapper depends on the core; the core never imports the wrapper.

```mermaid
graph TB
    subgraph wrapper["subagent (AWS Transform wrapper - deployment only)"]
        CLI["subagent_cli.py<br/>AgentRuntimeServer entry point"]
        FACTORY["agent_factory()<br/>defines AssessmentSubagent(AsyncBaseSubagent)"]
        TOOL["assess_discovery_zip tool<br/>(S3 fetch + invoke core)"]
    end

    subgraph core["containerization_assessment (pure-Python core library)"]
        ORCH["AssessmentService<br/>orchestrates the pipeline"]
        ING["Ingestion_Component"]
        SCORE["Scoring_Engine"]
        REC["Platform_Recommender"]
        REP["Report_Generator"]
        MODEL["Domain Models<br/>(dataclasses + to_dict/from_dict)"]
    end

    CLI --> FACTORY
    FACTORY --> TOOL
    TOOL --> ORCH
    ORCH --> ING
    ORCH --> SCORE
    ORCH --> REC
    ORCH --> REP
    ING --> MODEL
    SCORE --> MODEL
    REC --> MODEL
    REP --> MODEL
```

The `AssessmentService` is invoked from the subagent wrapper (`subagent_cli.py`, Requirement 18): the orchestrator-invoked subagent receives a ZIP reference over A2A and delegates all assessment logic to the pure core.

### Assessment Pipeline

```mermaid
flowchart LR
    ZIP[Discovery ZIP] --> EX[Extract & identify<br/>data sources]
    EX --> PARSE[Parse CSVs<br/>tolerate parse errors]
    PARSE --> JOIN[Join by server_id<br/>build ServerRecord set]
    JOIN --> SC[Score 5 dimensions<br/>per server]
    SC --> COMP[Composite + gate +<br/>classification]
    COMP --> PLAT[Platform recommendation]
    PLAT --> EFF[Effort + pathway +<br/>remediation + confidence + wave]
    EFF --> PS[Per-server assessments]
    PS --> FS[Fleet summary]
```

The `AssessmentService.assess(zip_source)` method is the single orchestration entry point used by both the CLI and the subagent wrapper. It returns a `FleetSummary` object and never raises for per-server problems — those are captured as reduced confidence or as entries in the unassessable list (Requirements 17.3, 17.4).

### Packaging Boundary (Requirement 18)

```
containerization-agent/
├── src/
│   ├── containerization_assessment/        # PURE PYTHON CORE — no AWS/SDK imports
│   │   ├── __init__.py                      # public API: AssessmentService, models
│   │   ├── models.py                        # dataclasses + to_dict/from_dict
│   │   ├── ingestion.py                     # Ingestion_Component
│   │   ├── scoring/
│   │   │   ├── process_model.py
│   │   │   ├── storage_statefulness.py
│   │   │   ├── resource_utilization.py
│   │   │   ├── network_dependencies.py
│   │   │   ├── os_compatibility.py
│   │   │   └── composite.py                  # weights, gate, classification
│   │   ├── platform.py                       # Platform_Recommender
│   │   ├── report.py                         # Report_Generator (effort, wave, confidence, remediation)
│   │   ├── service.py                        # AssessmentService orchestration
│   │   └── cli.py                            # standalone CLI (no AWS) — proves independence
│   └── subagent/                             # AWS TRANSFORM WRAPPER — imports core only
│       ├── subagent_cli.py                   # SUB_AGENT entry point (AgentRuntimeServer) (Req 18)
│       ├── orchestrator_cli.py               # ORCHESTRATOR_AGENT entry point (job orchestrator) (Req 19)
│       ├── tools/
│       │   └── assessment_tools.py           # @tool assess_discovery_zip (reused by both entry points)
│       └── prompts/
│           ├── subagent_prompt.md
│           └── orchestrator_prompt.md        # orchestrator conversation prompt (Req 19)
├── tests/
│   ├── test_scoring_properties.py            # property-based tests
│   ├── test_scoring_examples.py              # example/edge-case unit tests
│   └── test_ingestion.py
├── Dockerfile                                 # subagent image
├── Dockerfile.orchestrator                    # orchestrator image (Req 19)
├── pyproject.toml
└── requirements.txt
```

The core is installable and runnable on its own: `python -m containerization_assessment.cli discovery.zip` produces the fleet summary JSON with zero AWS dependencies. An automated import-isolation test asserts that no module under `containerization_assessment` imports `agent_builder_sdk`, `boto3`, or `strands`, enforcing the boundary in CI.

## Components and Interfaces

### Ingestion_Component (`ingestion.py`)

Responsible for Requirements 1 and 2.

```python
EXPECTED_SOURCES = (
    "server_inventory",
    "server_performance_metrics",
    "process_metrics",
    "network_data_full",
    "server_storage_performance",
    "storage_config",
    "network_interfaces",
)

class IngestionResult:
    servers: dict[str, ServerRecord]      # server_id -> joined record
    parse_errors: list[ParseError]        # per-source parse failures (Req 1.6)
    present_sources: set[str]             # which of the 7 sources were parsed

class IngestionError(Exception):
    """Raised only for whole-archive failures (invalid ZIP, no recognized data)."""

def ingest(zip_source: bytes | str | Path) -> IngestionResult:
    """Extract, identify, parse, and join discovery data.

    Raises IngestionError for Req 1.3 (invalid archive) and Req 1.4 (no recognized
    sources). Records per-source parse errors for Req 1.6 and continues."""
```

Key behaviors:
- File identification maps each archive entry to a `Data_Source` by matching its base file name (case-insensitive, ignoring directory prefixes) against `EXPECTED_SOURCES` (Req 1.2).
- Invalid ZIP → `IngestionError` describing an invalid archive (Req 1.3).
- Zero recognized sources → `IngestionError` describing no recognized discovery data (Req 1.4).
- A source that fails CSV parsing records a `ParseError`, is skipped, and ingestion continues (Req 1.6).
- The join produces one `ServerRecord` per unique `server_id` seen across all parsed sources; per source, a server with no rows is marked absent (Reqs 2.1–2.4).

### Scoring_Engine (`scoring/`)

Each dimension is a pure function `(inputs) -> Optional[DimensionScore]`. A function returns `None` only when all of its inputs are absent for the server (Req 17.2); otherwise it scores using whatever data is present and clamps to 0–100.

```python
def score_process_model(record: ServerRecord) -> Optional[DimensionScore]      # Req 3
def score_storage_statefulness(record: ServerRecord) -> Optional[DimensionScore] # Req 4
def score_resource_utilization(record: ServerRecord) -> Optional[DimensionScore] # Req 5
def score_network_dependencies(record: ServerRecord) -> Optional[DimensionScore] # Req 6
def score_os_compatibility(record: ServerRecord) -> Optional[DimensionScore]     # Req 7

DIMENSION_WEIGHTS = {
    "process_model": 0.25,
    "storage_statefulness": 0.25,
    "resource_utilization": 0.20,
    "network_dependencies": 0.15,
    "os_compatibility": 0.15,
}
GATE_THRESHOLD = 20

def compute_composite(scores: dict[str, Optional[DimensionScore]]) -> CompositeResult:
    """Weighted sum + gate rule + classification (Req 8)."""
```

`clamp(value, 0, 100)` is applied as the final step of every dimension scorer (Reqs 3.9, 4.7, 5.7, 6.9, 7.8). All thresholds and modifiers are transcribed directly from `research.md` and the EARS criteria.

The composite result carries the weighted score, the classification (GREEN/YELLOW/RED), the gate-triggered flag, and the list of blocking dimensions. A dimension that could not be scored (`None`) is excluded from the weighted sum and is not treated as a blocking dimension; its absence is reflected in confidence instead (Reqs 17.1, 17.2).

### Platform_Recommender (`platform.py`)

```python
def recommend_platform(record: ServerRecord,
                       scores: dict[str, Optional[DimensionScore]],
                       composite: CompositeResult) -> PlatformRecommendation:
    """Sequential Lambda -> Fargate -> ECS-on-EC2 -> EKS -> ECS (Req 9).
    Returns target + rationale string (Req 9.7). RED/unassessable servers are
    routed to a rehost/retain pathway rather than a container platform."""
```

Evaluation is strictly ordered and short-circuits at the first match (Reqs 9.1–9.6). Each branch produces a human-readable rationale (Req 9.7).

### Report_Generator (`report.py`)

Responsible for Requirements 10–15.

```python
def estimate_effort(classification: str, os_type: str,
                    remediation_actions: list[RemediationAction]) -> str   # Req 10
def build_remediation(record, scores, classification) -> list[RemediationAction]  # Req 11
def compute_confidence(present_source_count: int) -> tuple[str, str]       # Req 12
def assign_wave(classification: str) -> int                                # Req 14
def build_per_server_assessment(...) -> PerServerAssessment                # Req 13
def build_fleet_summary(assessments, unassessable) -> FleetSummary         # Req 15
```

- Effort uses the T-shirt mapping from the framework; remediation-action count drives YELLOW sizing (Reqs 10.3–10.5).
- Remediation actions are produced only for YELLOW servers and target the dimensions that lowered the score; GREEN yields an empty list (Reqs 11.1, 11.3).
- Confidence ratio is `present_source_count / 7` with thresholds 0.85 (High) and 0.60 (Medium) (Req 12).
- Waves map directly from classification: GREEN→1, YELLOW→2, RED→3 (Req 14).
- The fleet summary aggregates counts, platform distribution, top blocking dimensions, the full per-server array, and the unassessable set (Reqs 15, 17.4).

### AssessmentService (`service.py`)

```python
class AssessmentService:
    def assess(self, zip_source: bytes | str | Path) -> FleetSummary:
        """Full pipeline. Per-server failures are isolated (Req 17.3); only
        whole-archive failures (invalid ZIP / no recognized data) raise."""
```

Each server is assessed inside a try/except so a single failing server cannot abort the fleet run; failures add the server to the unassessable list captured in the fleet summary (Reqs 17.3, 17.4).

## Data Models

All domain types are `@dataclass` instances with explicit `to_dict()` and `from_dict()` methods to guarantee JSON round-trip integrity (Requirement 16). `Optional` fields serialize as JSON `null`.

```python
@dataclass(frozen=True)
class DimensionScore:
    score: int                      # 0-100
    finding: str
    evidence: list[str]

@dataclass
class ServerRecord:
    server_id: str
    server_name: str | None
    inventory: dict | None
    performance: dict | None
    processes: list[dict]
    network_connections: list[dict]
    network_interfaces: list[dict]
    storage_performance: dict | None
    storage_config: dict | None
    present_sources: set[str]       # which of the 7 sources had data (Req 2.4)

@dataclass
class CompositeResult:
    composite_score: float
    classification: str             # GREEN | YELLOW | RED
    gate_triggered: bool
    blocking_dimensions: list[str]

@dataclass
class PlatformRecommendation:
    target: str                     # AWS_LAMBDA | AWS_FARGATE | ECS_ON_EC2 | AWS_EKS | AWS_ECS | REHOST_EC2 | RETAIN
    rationale: str

@dataclass
class RemediationAction:
    dimension: str
    current_finding: str
    target_state: str
    estimated_effort: str
    specific_steps: list[str]

@dataclass
class PerServerAssessment:
    server_id: str
    server_name: str
    os_summary: str
    composite_score: float
    classification: str
    gate_triggered: bool
    blocking_dimensions: list[str]
    dimension_scores: dict[str, DimensionScore | None]   # None = unscorable (Req 17.2)
    recommended_platform: PlatformRecommendation
    migration_pathway: str
    estimated_effort: str
    confidence: str
    confidence_rationale: str
    remediation_actions: list[RemediationAction]
    migration_wave: int

    def to_dict(self) -> dict: ...
    @classmethod
    def from_dict(cls, data: dict) -> "PerServerAssessment": ...

@dataclass
class FleetSummary:
    assessment_date: str
    total_servers_assessed: int
    classification_summary: dict[str, int]      # GREEN/YELLOW/RED counts
    migration_waves: dict[str, dict]
    platform_distribution: dict[str, int]
    top_blocking_dimensions: list[dict]
    unassessable_servers: list[str]             # Req 17.4
    servers: list[PerServerAssessment]

    def to_dict(self) -> dict: ...
    @classmethod
    def from_dict(cls, data: dict) -> "FleetSummary": ...
```

The output JSON shapes match the per-server assessment, remediation, and fleet-summary samples in `research.md` so downstream tools have a stable contract.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

The scoring engine is a collection of pure functions over structured discovery data, with large input spaces (process lists, port sets, IOPS values, OS strings, dimension-score combinations) and clear invariants (clamping, weighted aggregation, gate rules, serialization round-trips). This is an ideal target for property-based testing. The properties below were derived from the prework analysis, with redundant per-criterion checks consolidated into comprehensive properties.

The 18 properties below are unchanged by the Requirement 19 orchestrator flow: the orchestrator adds only conversation and tool routing over the same deterministic core, so it is covered by integration tests (see *Testing Strategy*) rather than being a property-based-testing target.

### Property 1: Dimension scores are always clamped to 0–100

*For any* discovery input and *for any* of the five dimension scorers (process model, storage statefulness, resource utilization, network dependencies, OS compatibility), when the scorer returns a score (i.e., the dimension is scorable), that score is an integer in the inclusive range 0 to 100.

**Validates: Requirements 3.9, 4.7, 5.7, 6.9, 7.8**

### Property 2: Burst ratio is well-defined at zero average CPU

*For any* average and peak CPU utilization values, the computed burst ratio equals 1.0 when average CPU utilization is 0, and equals peak divided by average otherwise.

**Validates: Requirements 5.3**

### Property 3: Inactive workloads are excluded from modernization

*For any* server whose average CPU utilization is 0 percent together with negligible memory and network activity, the assessment flags the server as powered-off/inactive and excludes it from modernization recommendations rather than assigning it a high readiness classification.

**Validates: Requirements 5.2**

### Property 4: Composite score equals the weighted sum and stays in range

*For any* set of scorable dimension scores, the composite score equals the sum over dimensions of (dimension weight × dimension score) using weights 0.25, 0.25, 0.20, 0.15, 0.15, and the resulting composite lies within 0 to 100.

**Validates: Requirements 8.1**

### Property 5: Gate, classification, and blocking set are jointly correct

*For any* set of dimension scores, the classification result satisfies all of the following simultaneously: the blocking-dimension list equals exactly the dimensions scoring below the gate threshold of 20; if that list is non-empty the classification is RED with the gate-triggered flag true; and if it is empty the gate-triggered flag is false and the classification is GREEN when the composite is 70 or greater, YELLOW when the composite is at least 40 and below 70, and RED when the composite is below 40.

**Validates: Requirements 8.2, 8.3, 8.4, 8.5, 8.6, 8.7**

### Property 6: Platform recommendation is the first eligible platform in order

*For any* feasible server, the recommended platform equals the first platform in the ordered sequence [AWS Lambda, AWS Fargate, ECS on EC2, AWS EKS, AWS ECS] whose eligibility predicate holds for that server, and the recommendation always carries a non-empty rationale string.

**Validates: Requirements 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7**

### Property 7: Remediation actions match classification and are well-formed

*For any* assessed server, a GREEN classification yields an empty remediation list, a YELLOW classification yields a non-empty list whose every action targets a dimension that lowered the score, and every produced remediation action populates all of its required fields (target dimension, current finding, target state, estimated effort, and a non-empty list of specific steps).

**Validates: Requirements 11.1, 11.2, 11.3**

### Property 8: Confidence is determined by data completeness

*For any* count of present data sources between 0 and 7, the completeness ratio equals that count divided by 7, the assigned confidence is High when the ratio is 0.85 or greater, Medium when the ratio is at least 0.60 and below 0.85, and Low when the ratio is below 0.60, and the confidence rationale references the present count out of seven.

**Validates: Requirements 12.1, 12.2, 12.3, 12.4, 12.5**

### Property 9: Migration wave is determined by classification

*For any* assessed server, the assigned migration wave is 1 when the classification is GREEN, 2 when YELLOW, and 3 when RED.

**Validates: Requirements 14.1, 14.2, 14.3**

### Property 10: Per-server assessment round-trips through JSON losslessly

*For any* per-server assessment, serializing it to JSON and then deserializing produces a structure equivalent to the original assessment, and the assessment contains all mandated fields (identity, composite score, classification, gate indicator, blocking dimensions, per-dimension score/finding/evidence, recommended platform with rationale, pathway, effort, confidence, confidence rationale, remediation actions, and wave).

**Validates: Requirements 13.2, 13.3, 13.4, 13.5, 16.1**

### Property 11: Fleet summary round-trips through JSON losslessly

*For any* fleet summary, serializing it to JSON and then deserializing produces a structure equivalent to the original summary, including its nested array of per-server assessments.

**Validates: Requirements 15.7, 16.2**

### Property 12: Fleet aggregation counts are consistent

*For any* assessed fleet, the classification summary counts (GREEN/YELLOW/RED) and the migration-wave counts each partition the assessed servers and sum to the total number of servers assessed, and the length of the per-server assessment array equals that total.

**Validates: Requirements 15.1, 15.2, 15.3, 15.6**

### Property 13: Platform distribution is consistent

*For any* assessed fleet, the platform distribution counts equal the per-platform tallies of the recommended platforms and sum to the total number of servers assessed.

**Validates: Requirements 15.4**

### Property 14: Ingestion identifies exactly the recognized data sources

*For any* ZIP archive whose entries are an arbitrary subset of the seven expected data-source file names placed at arbitrary directory paths and letter cases (mixed with unrecognized files), ingestion identifies exactly that subset as present data sources.

**Validates: Requirements 1.2**

### Property 15: Ingestion is resilient to per-source parse failures

*For any* archive in which an arbitrary subset of recognized data sources contains unparseable CSV content while the rest is valid, ingestion records a parse error for exactly the unparseable sources, skips their records, parses the remaining sources, and does not raise.

**Validates: Requirements 1.6**

### Property 16: Server set and join are correct

*For any* collection of source rows with arbitrary `server_id` values, the produced set of servers equals the distinct union of all `server_id`s, each server's joined record contains exactly the rows whose `server_id` matches it, and each server's present-source set (and its count) reflects exactly the sources that contained a matching row.

**Validates: Requirements 2.1, 2.2, 2.3, 2.4**

### Property 17: Partial data still scores; fully-absent dimension input is unscorable

*For any* server, a dimension whose input source is only partially present still produces a clamped score while the server's present-source count reflects the absence; and a dimension whose every input source is absent is recorded as unscorable (a null dimension score) with the gap reflected in the server's confidence.

**Validates: Requirements 17.1, 17.2**

### Property 18: Fleet assessment is resilient and reports unassessable servers

*For any* fleet containing an arbitrary subset of servers that cannot be assessed (including servers with all required data sources absent), the assessment completes without raising, produces assessments for all remaining servers, and reports exactly the unassessable servers in the fleet summary's unassessable list.

**Validates: Requirements 17.3, 17.4**

## Error Handling

The system distinguishes **whole-archive failures** (which abort the run with a clear error) from **per-source and per-server failures** (which degrade gracefully).

### Whole-Archive Failures (raise / error response)

| Condition | Behavior | Requirement |
|-----------|----------|-------------|
| Input is not a valid ZIP archive | `IngestionError` identifying the input as an invalid archive | 1.3 |
| Archive contains none of the 7 expected sources | `IngestionError` stating no recognized discovery data was found | 1.4 |
| Invocation input does not reference a retrievable ZIP | Subagent returns a structured error response identifying the missing/unreadable input | 18.3 |

### Graceful Degradation (no raise)

| Condition | Behavior | Requirement |
|-----------|----------|-------------|
| A recognized source fails CSV parsing | Record a `ParseError`, skip that source, continue | 1.6 |
| A server is missing some inputs for a dimension | Score the dimension from available data; lower completeness | 17.1 |
| A server is missing all inputs for a dimension | Record the dimension as unscorable (`None`); reflect in confidence | 17.2 |
| A single server cannot be fully assessed | Isolate the failure; continue with remaining servers; add to unassessable list | 17.3, 17.4 |

### Error-Handling Principles

- The core library raises typed exceptions (`IngestionError`) only for whole-archive problems; all per-item problems are data, not exceptions.
- `AssessmentService.assess` wraps each server's assessment in a try/except so one malformed server cannot abort the fleet run.
- The subagent wrapper translates `IngestionError` and S3/retrieval failures into structured error payloads returned to the orchestrator (set FAILED status with a `statusReason`), per verified SDK status-management patterns `[sdk:AsyncBaseSubagent]`.

## Testing Strategy

### Dual Approach

- **Property-based tests** validate the universal properties in the Correctness Properties section across many generated inputs (the scoring math, gate/classification logic, serialization round-trips, ingestion/join behavior, and resilience).
- **Example and edge-case unit tests** validate the concrete per-criterion mappings that are not universal: each base-score bucket and each modifier delta for the five dimensions (Reqs 3.2–3.8, 4.1–4.6, 5.1/5.4–5.6, 6.1–6.8, 7.1–7.7), the effort-sizing table (Req 10), invalid-archive and no-recognized-data errors (Reqs 1.3, 1.4), the zero-connection protocol-skip edge case (Req 6.8), unknown-OS base score (Req 7.3), and confidence band boundaries.

Property tests verify the engine is correct in general; example tests pin down the exact framework constants so a transcription error in any threshold is caught.

### Property-Based Testing Library

- **Library**: [Hypothesis](https://hypothesis.readthedocs.io/) for Python. The system MUST NOT implement property-based testing from scratch.
- **Iterations**: each property test runs a minimum of 100 generated examples (`@settings(max_examples=100)` or higher).
- **Generators**: custom Hypothesis strategies build `ServerRecord`s, process lists, network-connection sets, performance/storage rows, dimension-score dictionaries, `PerServerAssessment`s, and `FleetSummary`s. Generators deliberately cover edge inputs called out in the prework: empty content, non-ASCII/special characters in names, zero-connection servers, all-absent sources, and boundary numeric values (0 IOPS, exactly 30 GB, burst-ratio boundaries, composite values at 40 and 70).
- **Tag format**: each property test is tagged with a comment referencing its design property, e.g.
  `# Feature: containerization-assessment-agent, Property 5: Gate, classification, and blocking set are jointly correct`
- Each correctness property is implemented by a **single** property-based test.

### Integration and Smoke Tests

- **End-to-end (Reqs 18.1, 18.2)**: run `AssessmentService.assess` over a representative sample discovery ZIP and assert a well-formed `FleetSummary` is produced and all pipeline phases ran. 1–3 representative examples (not property-based — exercises real-ish data, and component correctness is covered by properties).
- **Invocation error (Req 18.3)**: provide an unreadable/missing ZIP reference to the subagent tool and assert a structured error response.
- **Packaging-boundary smoke test (Req 18.4)**: a single import-isolation test asserts that importing any module under `containerization_assessment` does not import `agent_builder_sdk`, `boto3`, or `strands`, and that the standalone CLI runs without AWS dependencies. This enforces the independence boundary in CI.

## AWS Transform Subagent Integration

> The SDK patterns below were verified against the installed `agent_builder_sdk` package (v1.0+) in `.venv` and the AWS Transform `subagent-patterns` steering guide. Citations use the toolkit's grounding tags.

The agent is deployed as an AWS Transform **subagent** (RESTRICTED visibility, orchestrator-invoked, stateless), which matches this workload: it performs one focused task (assess a discovery ZIP) and reports a result `[sdk:AsyncBaseSubagent]`.

### Entry Point

The wrapper uses `AgentRuntimeServer` (NOT `StatelessAgentRuntimeServer`, which has a hard 28-second timeout that would kill a long assessment) with `delayed_timeout` set high enough for fleet-sized runs `[sdk:AgentRuntimeServer]`. Verified constructor: `AgentRuntimeServer(agent_factory=..., host=..., port=..., binary_location=..., delayed_timeout=...)` from `agent_builder_sdk/server/agent_runtime_server.py`.

```python
# src/subagent/subagent_cli.py
from agent_builder_sdk.server.agent_runtime_server import AgentRuntimeServer

def agent_factory(mcp_client, storage_dir=None):
    # Subagent class MUST be defined INSIDE agent_factory — module-level
    # subclasses hang in production containers [sdk:AsyncBaseSubagent].
    from agent_builder_sdk.base_subagent.base_subagent import AsyncBaseSubagent

    class AssessmentSubagent(AsyncBaseSubagent):
        async def process_message_async(self, request):
            # 1. Extract A2A message text (handle ProcessMessageRequest + dict)
            # 2. Resolve the discovery ZIP reference (S3 connector first, direct fallback)
            # 3. Call the PURE CORE: AssessmentService().assess(zip_bytes)
            # 4. Set COMPLETED with agentOutput.serializedPayload = json.dumps(summary.to_dict())
            #    or FAILED with statusReason on error.
            ...

    return AssessmentSubagent(
        system_prompt=ASSESSMENT_PROMPT,
        mcp_clients=[mcp_client] if mcp_client is not None else None,  # plural list or None
        region_name="us-east-1",
        model_id="us.anthropic.claude-sonnet-4-5-20250929-v1:0",       # cross-region inference profile
    )

def main():
    server = AgentRuntimeServer(
        agent_factory=agent_factory,
        host="0.0.0.0",
        port=8080,
        binary_location="/home/amazon/AgentBuilderAgenticMCP/bin/agent-builder-agentic-mcp",
        delayed_timeout=3600,
    )
    server.start()
```

### Invocation Contract (Requirement 18)

- **Input**: an A2A message referencing a discovery ZIP archive (e.g., an S3 location).
- **Processing**: the wrapper retrieves the ZIP and calls the pure-core `AssessmentService.assess`, which runs ingestion → scoring → platform recommendation → report generation (Req 18.2).
- **Output**: the `FleetSummary` JSON, returned via `update_status("COMPLETED", agentOutput={"serializedPayload": json.dumps(...)})`, the verified subagent result-reporting pattern `[sdk:AsyncBaseSubagent]`.
- **Failure**: missing/unreadable ZIP reference → `update_status("FAILED", statusReason=...)` with an error identifying the input (Req 18.3).

### Why the boundary holds (Requirement 18.4)

`AssessmentSubagent.process_message_async` is the only place the SDK and the core meet: it does I/O (S3 fetch, status updates) and delegates all assessment logic to `AssessmentService`. The core never imports the SDK, so the scoring engine remains fully usable from the standalone CLI and from other Python programs without AWS Transform or Bedrock AgentCore — enforced by the packaging-boundary smoke test.

### Deployment Outline

Packaging for Bedrock AgentCore uses the canonical subagent Dockerfile from the toolkit (ARM64, MCP binary, correct entrypoint) rather than a hand-rolled one, and deployment goes through the toolkit's build → push → deploy → register pipeline. Detailed Dockerfile and pipeline specifics are deferred to implementation, using the toolkit's `dockerfile-subagent` and `deployment-pipeline-guide` references.

## AWS Transform Orchestrator Flow (Requirement 19)

> This section documents the **as-built** standalone orchestrator. It is a second, independent AWS Transform wrapper entry point that sits beside the subagent of Requirement 18. It reuses the same pure core and the same `assess_discovery_zip` tool, adds no scoring logic, and leaves both the existing subagent runtime/registration and the core (`containerization_assessment`) unchanged (Reqs 19.3, 19.7, 18.4).

### Purpose

Requirement 18 exposes the assessment as a RESTRICTED, orchestrator-invoked subagent. Requirement 19 additionally makes the assessment a **first-class, user-selectable flow** in the AWS Transform WebApp. To do that, a **separate** AWS Transform agent is registered as a **job orchestrator** (`ORCHESTRATOR_AGENT`, `jobOrchestrator=true`) with `jobOrchestratorMetadata`:

| `jobOrchestratorMetadata` field | Value |
|---------------------------------|-------|
| `chatUILabel` | `Containerization Assessment` |
| `chatAgentIdentifier` | `containerization-assessment-orchestrator` |
| `a2aSupported` | `true` |

With this metadata the orchestrator appears as its own chat flow, labeled "Containerization Assessment", that a user can select in the WebApp (Reqs 19.1, 19.2). The orchestrator is registered under a **new** agent name (`containerization-assessment-orchestrator`), separate from and leaving unchanged the existing `SUB_AGENT` registration (Req 19.3). `jobOrchestratorMetadata` is **immutable after `RegisterAgent`** — changing the label, identifier, or A2A flag requires registering a new agent, so these values are fixed at registration time.

### Entry Point (`src/subagent/orchestrator_cli.py`)

The orchestrator entry point follows the canonical toolkit orchestrator pattern and is verified against the installed `agent_builder_sdk` in `.venv`.

```python
# src/subagent/orchestrator_cli.py
from agent_builder_sdk.orchestrator_strands.base_orchestrator import AsyncBaseOrchestrator
from agent_builder_sdk.server.agent_runtime_server import AgentRuntimeServer
from subagent.tools.assessment_tools import assess_discovery_zip   # reused unchanged

def agent_factory(mcp_client, storage_dir=None):
    return AsyncBaseOrchestrator(
        system_prompt=_load_system_prompt(),                       # prompts/orchestrator_prompt.md
        custom_tools=[assess_discovery_zip],                       # the only path to the core
        mcp_clients=[mcp_client] if mcp_client is not None else None,
        region_name="us-east-1",
        model_id="us.anthropic.claude-sonnet-4-5-20250929-v1:0",   # cross-region inference profile
    )

def main():
    server = AgentRuntimeServer(
        agent_factory=agent_factory,
        host="0.0.0.0",
        port=8080,
        storage_dir="/tmp/orchestrator_agent",
        binary_location="/home/amazon/AgentBuilderAgenticMCP/bin/agent-builder-agentic-mcp",
        delayed_timeout=3600,
    )
    server.start()
```

Verified SDK details `[sdk:AsyncBaseOrchestrator]` `[sdk:AgentRuntimeServer]`:

- `agent_factory(mcp_client, storage_dir=None)` returns an `AsyncBaseOrchestrator` (from `agent_builder_sdk.orchestrator_strands.base_orchestrator`) built with `system_prompt` loaded from `prompts/orchestrator_prompt.md`, `custom_tools=[assess_discovery_zip]`, `mcp_clients=[mcp_client] if mcp_client is not None else None`, `region_name="us-east-1"`, and `model_id="us.anthropic.claude-sonnet-4-5-20250929-v1:0"`.
- `storage_dir` is **intentionally NOT passed** to `AsyncBaseOrchestrator`: the SDK constructor does not declare it, and extra kwargs are forwarded to the underlying Strands `Agent`, which would reject `storage_dir`. The factory still accepts `storage_dir` because the server invokes it as `agent_factory(mcp_client, storage_dir)`; storage is managed by `AgentRuntimeServer` itself.
- `main()` starts an `AgentRuntimeServer(agent_factory, host, port, storage_dir, binary_location, delayed_timeout=3600)` — **not** `StatelessAgentRuntimeServer` (whose hard 28-second timeout would kill a fleet-sized run). `queue=True` is **not** passed.

### Conversational Flow (no HITL, no file upload)

The LLM is responsible for conversation and tool routing **only**; it never computes or alters any assessment value (Req 19.6). The flow has three phases, defined in `prompts/orchestrator_prompt.md`:

```mermaid
flowchart LR
    INTAKE["Intake<br/>greet + ask for s3://bucket/key"] --> ASSESS["Assess<br/>call assess_discovery_zip(s3 uri)"]
    ASSESS --> CORE["assess_discovery_zip<br/>resolve s3:// + AssessmentService.assess<br/>(DETERMINISTIC)"]
    CORE --> RESULTS["Results<br/>relay fleet summary faithfully"]
```

1. **Intake** — the orchestrator greets the user, explains the flow, and asks for the **S3 URI** of the discovery ZIP (`s3://bucket/key`). It does not offer file upload; this flow works only from an S3 reference.
2. **Assess** — when the user supplies an `s3://` link, the LLM makes a single tool call to the existing `assess_discovery_zip` tool, passing the URI exactly as given. The tool resolves the S3 object and delegates the full pipeline to the pure-core `AssessmentService` (ingestion → scoring → platform recommendation → report generation), returning the fleet summary (Req 19.4).
3. **Results** — the orchestrator presents the returned fleet summary (total servers, GREEN/YELLOW/RED counts, wave distribution, platform distribution, top blocking dimensions, unassessable servers) and offers per-server drill-down.

**Scoring is fully deterministic in the core/tool.** The LLM never computes, estimates, or alters any dimension score, composite score, classification, platform recommendation, effort, wave, or count — it relays exactly what `assess_discovery_zip` returns (Req 19.6). There is no human-in-the-loop, submit/cancel, approval, or file-upload step.

### Reuse (no core changes)

- The orchestrator reuses `src/subagent/tools/assessment_tools.py` (`assess_discovery_zip`) **unchanged** — the same tool used by the subagent. It is the single deterministic seam to the core.
- The conversation prompt is `src/subagent/prompts/orchestrator_prompt.md`.
- The pure core (`containerization_assessment`) is **untouched**: the orchestrator is implemented entirely within the AWS Transform wrapper layer, preserving the Requirement 18.4 packaging boundary (Reqs 19.7, 18.4).
- The existing subagent runtime (`subagent_cli.py`) and its registration remain unchanged (Req 19.3).

### Error Mapping (Requirement 19.5)

When the user does not supply an S3 link, or the referenced archive is unreadable or is not a valid discovery ZIP, the orchestrator asks the user to provide a valid discovery ZIP S3 URI — consistent with the invalid-archive handling in Requirement 1:

| Condition | `assess_discovery_zip` result | Orchestrator behavior |
|-----------|-------------------------------|-----------------------|
| No S3 link provided | (tool not called) | Ask the user for a valid `s3://bucket/key` discovery ZIP URI |
| S3 object missing / unreadable / access denied | `{"status": "error", "error": …, "input": …}` | Relay which reference failed; ask for a valid discovery ZIP S3 URI |
| Not a valid ZIP / no recognized discovery data | `{"status": "error", "error": "invalid or unrecognized discovery archive: …"}` | Relay the reason; ask for a valid discovery ZIP S3 URI |

The structured error payload (`status`, `error`, `input`) produced by the tool (Req 18.3) is surfaced to the user so they know exactly which reference failed; the orchestrator never fabricates a fleet summary when no valid result is available.

### Deployment (`Dockerfile.orchestrator`)

The orchestrator ships its own image built from the canonical toolkit orchestrator template:

- `--platform=linux/arm64` base (ARM64), Python 3.11-slim.
- Installs the AWS Transform SDK packages and registers the botocore service models required by the Agentic and Agent Registry APIs.
- Creates the MCP shim binary at `/home/amazon/AgentBuilderAgenticMCP/bin/agent-builder-agentic-mcp`.
- `COPY src/ /app/src/` and `ENV PYTHONPATH=/app/src` — both packages are copied preserving the `src/` layout because the wrapper imports the pure core (`containerization_assessment`) and its own package (`subagent.*`).
- `ENTRYPOINT ["python", "-m", "subagent.orchestrator_cli"]`.

Deployment goes through `deploy_agent_full_pipeline` with `job_orchestrator=True`, `chat_ui_label="Containerization Assessment"`, `chat_agent_identifier="containerization-assessment-orchestrator"`, and `a2a_supported=True`. This registers the new orchestrator agent; the existing subagent runtime and registration are not modified.

### Testing

The orchestrator adds only conversation and tool routing over the unchanged deterministic core, so it is validated by **integration tests** (tool-routing happy path, the three Req 19.5 error mappings surfacing the structured error, and an end-to-end S3-link assess returning a well-formed fleet summary) rather than property-based tests. The 18 correctness properties remain unchanged.

