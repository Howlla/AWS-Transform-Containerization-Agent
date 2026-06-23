# Implementation Plan: Containerization Assessment Agent

## Overview

This plan implements the Containerization Assessment Agent in **Python**, following the strict packaging boundary from the design: a pure-Python core library (`src/containerization_assessment/`) with no AWS/SDK imports, and a thin AWS Transform subagent wrapper (`src/subagent/`) that depends only on the core.

The core is built first and end-to-end (models → ingestion → five dimension scorers → composite/gate/classification → platform recommender → report generator → `AssessmentService` orchestration → standalone CLI), then the subagent wrapper is added last. Each of the design's 18 correctness properties is implemented by a single Hypothesis property-based test (minimum 100 examples, tagged `# Feature: containerization-assessment-agent, Property N: ...`). Example/edge-case unit tests pin the exact framework constants from `research.md` and the EARS criteria. An import-isolation test enforces the packaging boundary (Req 18.4).

All scoring thresholds and modifiers referenced below are transcribed from `research.md` and the requirements EARS criteria.

## Tasks

- [x] 1. Set up project structure, packaging, and tooling
  - Create `src/containerization_assessment/` (with `__init__.py`, `scoring/__init__.py`) and `src/subagent/` package skeletons per the design's directory layout
  - Create `tests/` directory with `__init__.py` and a `conftest.py` placeholder for shared Hypothesis strategies
  - Author `pyproject.toml` configuring the `src/` layout, the `containerization_assessment` and `subagent` packages, and `pytest`; add `hypothesis` as a dev dependency (alongside the existing `agent-builder-sdk-aws-transform` for the wrapper)
  - Add `requirements.txt` for runtime (core has zero third-party runtime deps) and note dev deps
  - _Requirements: 18.4_

- [x] 2. Implement domain models with JSON round-trip serialization
  - [x] 2.1 Implement core dataclasses in `models.py`
    - Implement `DimensionScore`, `ServerRecord`, `CompositeResult`, `PlatformRecommendation`, `RemediationAction`, `PerServerAssessment`, and `FleetSummary` dataclasses exactly as specified in the design Data Models section
    - Implement explicit `to_dict()` and `from_dict()` on `PerServerAssessment` and `FleetSummary` (and the nested types they contain), serializing `Optional` fields as JSON `null` and unscorable dimension scores as `null`
    - Expose the public API (`AssessmentService`, models) from `containerization_assessment/__init__.py`
    - _Requirements: 13.2, 13.3, 13.4, 13.5, 15.6, 15.7, 16.1, 16.2_

  - [ ]* 2.2 Write property test for per-server assessment round-trip
    - **Property 10: Per-server assessment round-trips through JSON losslessly**
    - **Validates: Requirements 13.2, 13.3, 13.4, 13.5, 16.1**
    - Build a Hypothesis strategy generating arbitrary `PerServerAssessment` instances (including non-ASCII names, empty evidence/remediation lists, and null dimension scores); assert `from_dict(json.loads(json.dumps(to_dict(x))))` equals the original and all mandated fields are present; min 100 examples

  - [ ]* 2.3 Write property test for fleet summary round-trip
    - **Property 11: Fleet summary round-trips through JSON losslessly**
    - **Validates: Requirements 15.7, 16.2**
    - Generate arbitrary `FleetSummary` instances (with nested per-server arrays) and assert lossless JSON round-trip; min 100 examples

- [x] 3. Implement the ingestion component
  - [x] 3.1 Implement ZIP extraction, source identification, parsing, and join in `ingestion.py`
    - Define `EXPECTED_SOURCES`, `IngestionResult`, `ParseError`, and `IngestionError` per the design
    - Identify each archive entry against the seven expected file names by base name, case-insensitive, ignoring directory prefixes (Req 1.2)
    - Raise `IngestionError` for an invalid ZIP (Req 1.3) and when none of the seven sources are recognized (Req 1.4)
    - Parse present sources into records keyed by `server_id`; on CSV parse failure record a `ParseError`, skip that source, and continue (Reqs 1.5, 1.6)
    - Join rows by `server_id` into one `ServerRecord` per unique id, marking absent sources and recording the present-source count per server (Reqs 2.1, 2.2, 2.3, 2.4)
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 2.1, 2.2, 2.3, 2.4_

  - [ ]* 3.2 Write property test for data-source identification
    - **Property 14: Ingestion identifies exactly the recognized data sources**
    - **Validates: Requirements 1.2**
    - Generate ZIPs with an arbitrary subset of the seven source names at arbitrary paths/letter cases mixed with unrecognized files; assert the identified present-source set equals the intended subset; min 100 examples

  - [ ]* 3.3 Write property test for parse-failure resilience
    - **Property 15: Ingestion is resilient to per-source parse failures**
    - **Validates: Requirements 1.6**
    - Generate archives where an arbitrary subset of recognized sources holds unparseable content; assert a parse error is recorded for exactly those sources, their records are skipped, the rest parse, and no exception is raised; min 100 examples

  - [ ]* 3.4 Write property test for server set and join correctness
    - **Property 16: Server set and join are correct**
    - **Validates: Requirements 2.1, 2.2, 2.3, 2.4**
    - Generate source rows with arbitrary `server_id` values; assert the server set equals the distinct union of ids, each record contains exactly its matching rows, and the present-source set/count reflects exactly the sources with a matching row; min 100 examples

  - [ ]* 3.5 Write unit tests for whole-archive ingestion errors
    - Test the invalid-ZIP error (Req 1.3) and the no-recognized-data error (Req 1.4) with concrete fixtures, asserting `IngestionError` and the error messages
    - _Requirements: 1.3, 1.4_

- [ ] 4. Checkpoint - models and ingestion
  - Ensure all tests pass, ask the user if questions arise.

- [x] 5. Implement the Process Model dimension scorer
  - [x] 5.1 Implement `score_process_model` in `scoring/process_model.py`
    - Classify processes (kernel threads, system daemons, discovery agents, meaningful app processes) using the daemon/agent lists from `research.md`
    - Assign base scores: 95 for one app process, 75 for two–three, 55 for four–five, 30 for six or more
    - Apply modifiers: −20 systemd dependency, −10 init as PID 1, +5 all app processes non-root; return `None` only when process input is entirely absent (Req 17.2); clamp to 0–100
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8, 3.9_

  - [ ]* 5.2 Write unit tests for Process Model base buckets and modifiers
    - Test each base-score bucket (Reqs 3.2–3.5) and each modifier delta (Reqs 3.6, 3.7, 3.8) with concrete process lists
    - _Requirements: 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8_

- [x] 6. Implement the Storage Statefulness dimension scorer
  - [x] 6.1 Implement `score_storage_statefulness` in `scoring/storage_statefulness.py`
    - Derive base IOPS score: 100 for 0, 85 for <10, 65 for <50, 40 for <200, 15 for ≥200
    - Apply filesystem modifier (+5 ext4/xfs, −15 NTFS), capacity modifier (+5 <10GB, 0 <50GB, −10 <100GB, −25 ≥100GB), and disk-type modifier (+5 NVMe SSD/SSD, −5 HDD); return `None` only when all storage inputs are absent; clamp to 0–100
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7_

  - [ ]* 6.2 Write unit tests for Storage Statefulness buckets and modifiers
    - Test each IOPS bucket (Req 4.1), filesystem (Reqs 4.2, 4.3), capacity (Req 4.4), and disk-type (Reqs 4.5, 4.6) modifiers, including boundary values (exactly 10/50/100 GB, 200 IOPS)
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6_

- [x] 7. Implement the Resource Utilization dimension scorer
  - [x] 7.1 Implement `score_resource_utilization` in `scoring/resource_utilization.py`
    - Derive base CPU score: 85 for >0 and <30, 75 for <70, 55 for <90, 35 for ≥90
    - Compute burst ratio as peak/avg, using 1.0 when avg CPU is 0 (Req 5.3); apply burst modifier (+5 ≤2, 0 ≤5, −10 ≤10, −20 >10)
    - Apply memory sizing modifier (+5 ≤4GB, 0 ≤30GB, −10 >30GB) and memory utilization modifier (+5 <50%, 0 <80%, −5 ≥80%)
    - Detect powered-off/inactive workloads (0% CPU with negligible memory and network) and flag them as excluded from modernization rather than scoring high (Req 5.2); clamp to 0–100
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7_

  - [ ]* 7.2 Write property test for burst-ratio definition
    - **Property 2: Burst ratio is well-defined at zero average CPU**
    - **Validates: Requirements 5.3**
    - Generate arbitrary avg/peak CPU values; assert burst ratio is 1.0 when avg is 0 and peak/avg otherwise; min 100 examples

  - [ ]* 7.3 Write property test for inactive-workload exclusion
    - **Property 3: Inactive workloads are excluded from modernization**
    - **Validates: Requirements 5.2**
    - Generate servers with 0% CPU and negligible memory/network; assert they are flagged inactive and excluded from modernization rather than classified high-readiness; min 100 examples

  - [ ]* 7.4 Write unit tests for Resource Utilization buckets and modifiers
    - Test CPU base buckets (Req 5.1), burst modifiers (Req 5.4), memory sizing (Req 5.5) and memory utilization (Req 5.6) modifiers at boundaries (exactly 30GB, burst ratio 2/5/10)
    - _Requirements: 5.1, 5.4, 5.5, 5.6_

- [x] 8. Implement the Network Dependencies dimension scorer
  - [x] 8.1 Implement `score_network_dependencies` in `scoring/network_dependencies.py`
    - Count unique exposed/consumed ports; base port score: 95 for 0, 85 for ≤5, 65 for ≤10, 45 for ≤20, 20 for >20
    - Apply connection modifier (+5 ≤3, 0 ≤10, −10 >10), problematic patterns (−30 multicast/broadcast, −15 hardcoded IPs, −25 raw sockets), multi-NIC modifier (−10 for >2 interfaces)
    - Apply protocol modifier: +5 when ≥1 connection and all TCP, −5 when ≥1 connection and not all TCP, skip when zero connections (Req 6.8); clamp to 0–100
    - _Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.7, 6.8, 6.9_

  - [ ]* 8.2 Write unit tests for Network Dependencies buckets, modifiers, and protocol edge case
    - Test port buckets (Req 6.2), connection modifier (Req 6.3), multicast/hardcoded-IP/raw-socket penalties (Reqs 6.4, 6.5, 6.6), multi-NIC (Req 6.7), and all three protocol branches including the zero-connection skip (Req 6.8)
    - _Requirements: 6.2, 6.3, 6.4, 6.5, 6.6, 6.7, 6.8_

- [x] 9. Implement the OS Compatibility dimension scorer
  - [x] 9.1 Implement `score_os_compatibility` in `scoring/os_compatibility.py`
    - Assign Linux base scores (98 Alpine; 90 Ubuntu/Amazon Linux/Debian; 85 CentOS Stream/Rocky/AlmaLinux/RHEL Server; 75 CentOS Linux/SLES; 70 other Linux), Windows base scores (45/40/30 for Server 2022/2019/2016, 20 other), and 10 for other OS
    - Apply kernel-dependency modifier (0 none, −15 one–two, −30 three+), Windows MSSQL (−10) and IIS (−5) penalties, and hypervisor-tools modifier (−5); clamp to 0–100
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7, 7.8_

  - [ ]* 9.2 Write unit tests for OS Compatibility base scores and modifiers
    - Test each Linux/Windows base bucket (Reqs 7.1, 7.2), unknown-OS base of 10 (Req 7.3), kernel-dependency tiers (Req 7.4), MSSQL/IIS penalties (Reqs 7.5, 7.6), and hypervisor-tools penalty (Req 7.7)
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 7.7_

  - [ ]* 9.3 Write property test for dimension-score clamping across all five scorers
    - **Property 1: Dimension scores are always clamped to 0–100**
    - **Validates: Requirements 3.9, 4.7, 5.7, 6.9, 7.8**
    - Generate arbitrary `ServerRecord` inputs and assert every non-`None` score from each of the five scorers is an integer in [0, 100]; min 100 examples

- [x] 10. Checkpoint - all five dimension scorers
  - Ensure all tests pass, ask the user if questions arise.

- [x] 11. Implement composite scoring, gate rule, and classification
  - [x] 11.1 Implement `compute_composite` and constants in `scoring/composite.py`
    - Define `DIMENSION_WEIGHTS` (0.25/0.25/0.20/0.15/0.15) and `GATE_THRESHOLD` (20)
    - Compute the weighted sum over scorable dimensions; identify blocking dimensions (<20); set RED + gate-triggered when blocking dimensions exist; otherwise classify GREEN (≥70), YELLOW (≥40 and <70), RED (<40) and report an empty blocking list with gate-triggered false
    - Exclude unscorable (`None`) dimensions from the weighted sum and from the blocking set (Reqs 17.1, 17.2)
    - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 8.6, 8.7, 17.1, 17.2_

  - [ ]* 11.2 Write property test for composite weighted sum
    - **Property 4: Composite score equals the weighted sum and stays in range**
    - **Validates: Requirements 8.1**
    - Generate scorable dimension-score dicts; assert the composite equals the weighted sum with the specified weights and lies in [0, 100]; min 100 examples

  - [ ]* 11.3 Write property test for gate, classification, and blocking set
    - **Property 5: Gate, classification, and blocking set are jointly correct**
    - **Validates: Requirements 8.2, 8.3, 8.4, 8.5, 8.6, 8.7**
    - Generate dimension-score dicts (including values straddling 20, 40, and 70); assert the blocking list equals exactly the dimensions below 20, gate behavior sets RED, and the empty-blocking classification bands hold; min 100 examples

  - [ ]* 11.4 Write property test for partial/absent dimension scoring
    - **Property 17: Partial data still scores; fully-absent dimension input is unscorable**
    - **Validates: Requirements 17.1, 17.2**
    - Generate servers with partially present and fully absent dimension inputs; assert partial inputs still yield clamped scores while present-source count reflects absence, and fully-absent inputs yield a null dimension score reflected in confidence; min 100 examples

- [x] 12. Implement the platform recommender
  - [x] 12.1 Implement `recommend_platform` in `platform.py`
    - Evaluate eligibility in strict order with short-circuit: Lambda → Fargate → ECS on EC2 → EKS → default ECS, using the predicates from Reqs 9.2–9.6
    - Route RED/unassessable servers to a rehost/retain pathway rather than a container platform
    - Produce a non-empty rationale string for every recommendation (Req 9.7)
    - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7_

  - [ ]* 12.2 Write property test for ordered platform recommendation
    - **Property 6: Platform recommendation is the first eligible platform in order**
    - **Validates: Requirements 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7**
    - Generate feasible servers; assert the recommended platform equals the first eligible platform in the ordered sequence and the rationale is non-empty; min 100 examples

- [x] 13. Implement the report generator
  - [x] 13.1 Implement effort, wave, and confidence helpers in `report.py`
    - Implement `estimate_effort` (Small GREEN+Linux, Medium GREEN+Windows, Medium YELLOW ≤2 actions, Large YELLOW 3–4, X-Large YELLOW ≥5, Not Applicable RED) and `assign_wave` (GREEN→1, YELLOW→2, RED→3)
    - Implement `compute_confidence` from `present_source_count / 7` with thresholds 0.85 (High) and 0.60 (Medium), including the rationale referencing present-out-of-seven
    - Assign a migration pathway consistent with classification and recommended platform (Req 10.7)
    - _Requirements: 10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 10.7, 12.1, 12.2, 12.3, 12.4, 12.5, 14.1, 14.2, 14.3_

  - [x] 13.2 Implement remediation generation in `report.py`
    - Produce remediation actions only for YELLOW servers, targeting the dimensions that lowered the score; populate dimension, current finding, target state, estimated effort, and a non-empty specific-steps list for each action; GREEN yields an empty list
    - _Requirements: 11.1, 11.2, 11.3_

  - [x] 13.3 Implement per-server assessment and fleet summary builders in `report.py`
    - Implement `build_per_server_assessment` populating identity, OS summary, composite score, classification, gate indicator, blocking dimensions, per-dimension score/finding/evidence, recommended platform, pathway, effort, confidence + rationale, remediation, and wave (Req 13)
    - Implement `build_fleet_summary` aggregating total assessed, classification summary, wave counts, platform distribution, top blocking dimensions with counts and a representative finding, the unassessable list, and the full per-server array (Req 15, 17.4)
    - _Requirements: 13.1, 13.2, 13.3, 13.4, 15.1, 15.2, 15.3, 15.4, 15.5, 15.6, 17.4_

  - [ ]* 13.4 Write property test for remediation actions
    - **Property 7: Remediation actions match classification and are well-formed**
    - **Validates: Requirements 11.1, 11.2, 11.3**
    - Generate assessed servers; assert GREEN yields empty remediation, YELLOW yields a non-empty list whose actions target score-lowering dimensions, and every action populates all required fields with non-empty steps; min 100 examples

  - [ ]* 13.5 Write property test for confidence from completeness
    - **Property 8: Confidence is determined by data completeness**
    - **Validates: Requirements 12.1, 12.2, 12.3, 12.4, 12.5**
    - Generate present-source counts 0–7; assert ratio = count/7, the High/Medium/Low bands at 0.85 and 0.60 boundaries, and the rationale references present-out-of-seven; min 100 examples

  - [ ]* 13.6 Write property test for migration-wave assignment
    - **Property 9: Migration wave is determined by classification**
    - **Validates: Requirements 14.1, 14.2, 14.3**
    - Generate assessed servers; assert wave is 1/2/3 for GREEN/YELLOW/RED; min 100 examples

  - [ ]* 13.7 Write property test for fleet aggregation counts
    - **Property 12: Fleet aggregation counts are consistent**
    - **Validates: Requirements 15.1, 15.2, 15.3, 15.6**
    - Generate fleets; assert classification-summary and wave counts each partition the servers and sum to the total, and the per-server array length equals the total; min 100 examples

  - [ ]* 13.8 Write property test for platform distribution consistency
    - **Property 13: Platform distribution is consistent**
    - **Validates: Requirements 15.4**
    - Generate fleets; assert platform-distribution counts equal the per-platform tallies and sum to the total assessed; min 100 examples

  - [ ]* 13.9 Write unit tests for the effort-sizing table
    - Test every branch of `estimate_effort` (Reqs 10.1–10.6) with concrete classification/OS/remediation-count combinations, including the YELLOW boundary at 2 and 4 actions
    - _Requirements: 10.1, 10.2, 10.3, 10.4, 10.5, 10.6_

  - [ ]* 13.10 Write unit tests for confidence band boundaries
    - Test confidence bands at exactly 6/7 (High), the 0.60 boundary (Medium), and below 0.60 (Low)
    - _Requirements: 12.2, 12.3, 12.4_

- [x] 14. Checkpoint - scoring engine and report generator complete
  - Ensure all tests pass, ask the user if questions arise.

- [x] 15. Implement the AssessmentService orchestration and standalone CLI
  - [x] 15.1 Implement `AssessmentService.assess` in `service.py`
    - Wire ingestion → per-server dimension scoring → composite/gate/classification → platform recommendation → report generation → fleet summary into a single `assess(zip_source)` entry point returning a `FleetSummary`
    - Wrap each server's assessment in try/except so a single failing server cannot abort the run; add failed and fully-unassessable servers to the unassessable list; only whole-archive failures raise (Reqs 17.3, 17.4)
    - _Requirements: 18.1, 18.2, 17.3, 17.4_

  - [x] 15.2 Implement the standalone CLI in `cli.py`
    - Implement `python -m containerization_assessment.cli <discovery.zip>` that runs `AssessmentService.assess` and prints the fleet summary JSON, using only the standard library (no AWS deps) to prove core independence (Req 18.4)
    - _Requirements: 18.1, 18.2, 18.4_

  - [ ]* 15.3 Write property test for fleet resilience and unassessable reporting
    - **Property 18: Fleet assessment is resilient and reports unassessable servers**
    - **Validates: Requirements 17.3, 17.4**
    - Generate fleets containing an arbitrary subset of unassessable servers (including all-absent-source servers); assert the run completes without raising, produces assessments for the rest, and reports exactly the unassessable servers; min 100 examples

  - [ ]* 15.4 Write end-to-end integration test over a sample discovery ZIP
    - Build a small representative discovery ZIP fixture; run `AssessmentService.assess` and assert a well-formed `FleetSummary` with all pipeline phases reflected
    - _Requirements: 18.1, 18.2_

- [ ] 16. Implement the packaging-boundary import-isolation test
  - [ ]* 16.1 Write the import-isolation test enforcing the packaging boundary
    - Assert that importing every module under `containerization_assessment` does not import `agent_builder_sdk`, `boto3`, or `strands`, and that the standalone CLI runs without AWS dependencies
    - _Requirements: 18.4_

- [ ] 17. Implement the AWS Transform subagent wrapper
  - [x] 17.1 Implement the assessment tool in `subagent/tools/assessment_tools.py`
    - Implement the `assess_discovery_zip` tool that resolves a discovery ZIP reference (S3 connector first, direct fallback), invokes the pure-core `AssessmentService().assess`, and returns the serialized fleet summary; on a missing/unreadable reference return a structured error identifying the input (Req 18.3)
    - Add `subagent/prompts/subagent_prompt.md` with the assessment system prompt
    - _Requirements: 18.1, 18.2, 18.3_

  - [x] 17.2 Implement the subagent entry point in `subagent/subagent_cli.py`
    - Define `agent_factory(mcp_client, storage_dir=None)` with `AssessmentSubagent(AsyncBaseSubagent)` declared INSIDE the factory; implement `process_message_async` to extract the A2A message, resolve the ZIP, call the core, and report COMPLETED with `agentOutput.serializedPayload` or FAILED with `statusReason` on error
    - Implement `main()` using `AgentRuntimeServer` with `delayed_timeout` set high enough for fleet-sized runs (not `StatelessAgentRuntimeServer`)
    - _Requirements: 18.1, 18.2, 18.3_

  - [ ]* 17.3 Write integration test for the subagent invocation-error path
    - Provide an unreadable/missing ZIP reference to the `assess_discovery_zip` tool and assert a structured error response is returned
    - _Requirements: 18.3_

- [ ] 18. Final checkpoint - full pipeline and wrapper
  - Ensure all tests pass, ask the user if questions arise.

- [ ]* 19. Package and deploy the subagent to Bedrock AgentCore
  - Add the canonical toolkit subagent `Dockerfile` (ARM64, MCP binary, correct entrypoint) and run the toolkit's build → push → deploy → register pipeline using the `dockerfile-subagent` and `deployment-pipeline-guide` references
  - _Requirements: 18.1, 18.2_

- [x] 20. Implement the standalone orchestrator flow (S3-link, no HITL) — AWS Transform wrapper layer
  - [x] 20.1 Add the orchestrator system prompt `src/subagent/prompts/orchestrator_prompt.md` (3-phase: intake asks for the discovery ZIP s3:// URI; assess calls assess_discovery_zip; results present the fleet summary; no HITL/upload).
    - _Requirements: 19.1, 19.4_
  - [x] 20.2 Implement the orchestrator entry point `src/subagent/orchestrator_cli.py`: agent_factory(mcp_client, storage_dir=None) returns AsyncBaseOrchestrator (agent_builder_sdk.orchestrator_strands.base_orchestrator) with system_prompt from the prompt file, custom_tools=[assess_discovery_zip], mcp_clients=[mcp_client] if not None else None, region_name="us-east-1", model_id cross-region; storage_dir NOT passed to the orchestrator (server manages it). main() starts AgentRuntimeServer(..., delayed_timeout=3600) (NOT Stateless; no queue=True). Reuses the unchanged assess_discovery_zip tool; core untouched.
    - _Requirements: 19.1, 19.2, 19.4, 19.5, 19.6, 19.7_
  - [x] 20.3 Add `Dockerfile.orchestrator` (canonical toolkit orchestrator template; COPY src/ + PYTHONPATH=/app/src; ENTRYPOINT python -m subagent.orchestrator_cli). Leave the subagent Dockerfile unchanged.
    - _Requirements: 19.1_

- [ ] 21. Deploy the orchestrator as a separate ORCHESTRATOR_AGENT
  - Run deploy_agent_full_pipeline with agent_name=containerization-assessment-orchestrator, agent_version=1.0.0, job_orchestrator=True, chat_ui_label="Containerization Assessment", chat_agent_identifier="containerization-assessment-orchestrator", a2a_supported=True, region us-east-1, using Dockerfile.orchestrator — build → push → deploy AgentCore runtime → register the orchestrator agent. Leave the existing subagent registration unchanged. Then publish version 1.0.0 and enable same-account access if not done by the pipeline.
  - _Requirements: 19.1, 19.2, 19.3_

- [ ]* 22. Integration test for the orchestrator (mocked)
  - Assert `agent_factory` builds an AsyncBaseOrchestrator with `assess_discovery_zip` registered, and that the orchestrator-flow registration metadata is ORCHESTRATOR_AGENT + jobOrchestrator true with jobOrchestratorMetadata distinct from the subagent.
  - _Requirements: 19.1, 19.2, 19.3_

## Notes

- Tasks marked with `*` are optional and can be skipped for a faster MVP; they include all property-based tests, example/edge-case unit tests, the import-isolation test, the integration tests, and the deployment task.
- Each property test is implemented with Hypothesis at a minimum of 100 examples and tagged `# Feature: containerization-assessment-agent, Property N: ...` per the design's testing strategy.
- Each of the 18 correctness properties is implemented by exactly one property-based test, placed close to the implementation it validates.
- Example/edge-case unit tests pin the exact framework constants (base-score buckets and modifiers per dimension, effort table, confidence boundaries, ingestion errors) from `research.md` and the EARS criteria.
- The import-isolation test (16.1) enforces the Req 18.4 packaging boundary in CI.
- All scoring thresholds and modifiers are transcribed directly from `research.md` and the requirements EARS criteria.
- Tasks 20–22 implement the standalone AWS Transform orchestrator flow (Req 19): an S3-link, no-HITL entry point built entirely in the wrapper layer (orchestrator prompt, `orchestrator_cli.py`, `Dockerfile.orchestrator`) that reuses the existing `assess_discovery_zip` tool and leaves the pure-Python core and the existing subagent registration unchanged. Tasks 20.1–20.3 are already implemented; task 21 (deploy as a separate ORCHESTRATOR_AGENT) runs separately and remains not-started.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["2.1", "3.1"] },
    { "id": 2, "tasks": ["2.2", "2.3", "3.2", "3.3", "3.4", "3.5", "5.1", "6.1", "7.1", "8.1", "9.1"] },
    { "id": 3, "tasks": ["5.2", "6.2", "7.2", "7.3", "7.4", "8.2", "9.2", "9.3", "11.1", "12.1"] },
    { "id": 4, "tasks": ["11.2", "11.3", "11.4", "12.2", "13.1", "13.2"] },
    { "id": 5, "tasks": ["13.3", "13.9", "13.10"] },
    { "id": 6, "tasks": ["13.4", "13.5", "13.6", "13.7", "13.8", "15.1", "15.2"] },
    { "id": 7, "tasks": ["15.3", "15.4", "16.1", "17.1"] },
    { "id": 8, "tasks": ["17.2", "17.3"] },
    { "id": 9, "tasks": ["19"] },
    { "id": 10, "tasks": ["20.1", "20.2", "20.3"] },
    { "id": 11, "tasks": ["21"] },
    { "id": 12, "tasks": ["22"] }
  ]
}
```
