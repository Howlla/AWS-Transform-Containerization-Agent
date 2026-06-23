# Requirements Document

## Introduction

The Containerization Assessment Agent ingests a ZIP archive of ADS-style discovery data, evaluates each discovered server workload for containerization readiness, and produces per-server recommendations plus a fleet-level summary report. The assessment is driven by a Containerization Candidacy Scoring Framework that scores each server across five technical dimensions (Process Model, Storage Statefulness, Resource Utilization, Network Dependencies, and OS Compatibility), combines them via weighted aggregation into a composite readiness score, applies a critical-gate safety rule, and classifies each workload using a traffic-light scheme. For workloads deemed feasible, the agent maps each server to an AWS target platform, estimates migration effort, assigns a confidence level based on data completeness, and groups servers into migration waves.

The core scoring engine is the primary deliverable. The agent is intended to be packaged as an AWS Transform subagent deployable to Bedrock AgentCore, so requirements also cover the invocation interface and packaging boundary. The agent also supports an optional standalone orchestrator flow that registers as a job orchestrator in the AWS Transform WebApp, makes the assessment visible and selectable as its own flow, and accepts the discovery ZIP as an S3 (`s3://`) link supplied by the user in chat.

## Glossary

- **Assessment_Agent**: The complete system that ingests discovery data and produces containerization assessments.
- **Ingestion_Component**: The subsystem that extracts, validates, and parses the uploaded ZIP archive into structured discovery data.
- **Scoring_Engine**: The subsystem that computes dimension scores, composite scores, and classifications for each server.
- **Platform_Recommender**: The subsystem that maps a server to an AWS target platform.
- **Report_Generator**: The subsystem that produces per-server assessment output and the fleet-level summary report.
- **Discovery_Data**: ADS-style CSV data sources describing servers, performance, processes, network, and storage.
- **Data_Source**: One of the seven expected discovery inputs: `server_inventory`, `server_performance_metrics`, `process_metrics`, `network_data_full`, `server_storage_performance`, `storage_config`, `network_interfaces`.
- **Server**: A single discovered workload identified by `server_id`, the unit of assessment.
- **Dimension**: One of the five scored technical dimensions, each scored 0–100.
- **Composite_Score**: The weighted aggregation of the five dimension scores, ranging 0–100.
- **Gate_Rule**: The safety rule that forces a "Not Recommended" classification when any single dimension scores below the gate threshold.
- **Gate_Threshold**: The dimension score value of 20 below which the Gate_Rule triggers.
- **Classification**: The traffic-light band assigned to a server: GREEN, YELLOW, or RED.
- **Blocking_Dimension**: A Dimension whose score is below the Gate_Threshold.
- **Migration_Pathway**: The Gartner 7R-style action recommended for a server (for example Replatform, Rehost, Retain).
- **Estimated_Effort**: A T-shirt size representing expected migration effort (Small, Medium, Large, X-Large, Not Applicable).
- **Confidence**: A qualitative measure (High, Medium, Low) reflecting how many Data_Sources are available for a Server.
- **Migration_Wave**: A grouping (1, 2, or 3) ordering servers for phased migration.
- **Per_Server_Assessment**: The structured JSON output describing the assessment of one Server.
- **Fleet_Summary**: The aggregated JSON report describing all assessed servers.
- **Orchestrator_Agent**: A separately registered AWS Transform agent, distinct from the subagent, that is registered as a job orchestrator so the assessment appears as a user-selectable flow in the AWS Transform WebApp.
- **Orchestrator_Flow**: The user-selectable chat flow presented in the AWS Transform WebApp for the Orchestrator_Agent, labeled by the chat UI label from the Orchestrator_Metadata.
- **Orchestrator_Metadata**: The job-orchestrator metadata supplied at registration, comprising the chat UI label, the chat agent identifier, and the A2A-supported flag; this metadata is immutable after registration.
- **Workspace**: The AWS Transform workspace to which the Orchestrator_Agent is bound and within which the Orchestrator_Flow is offered.
- **S3_Location**: An `s3://` URI identifying a discovery ZIP archive stored in Amazon S3.

## Requirements

### Requirement 1: Ingest Discovery ZIP Archive

**User Story:** As a migration analyst, I want to upload a ZIP archive of discovery data, so that the agent can extract and read the server data sources for assessment.

#### Acceptance Criteria

1. WHEN a ZIP archive is provided, THE Ingestion_Component SHALL extract the contained discovery files.
2. WHEN the ZIP archive is extracted, THE Ingestion_Component SHALL identify each Data_Source by its expected file name.
3. IF the provided file is not a valid ZIP archive, THEN THE Ingestion_Component SHALL return an error message identifying the input as an invalid archive.
4. IF the ZIP archive contains none of the seven expected Data_Sources, THEN THE Ingestion_Component SHALL return an error message stating that no recognized discovery data was found.
5. WHERE a Data_Source file is present in the archive, THE Ingestion_Component SHALL parse the file into structured records keyed by `server_id`.
6. IF a Data_Source file is present but cannot be parsed as CSV, THEN THE Ingestion_Component SHALL record a parse error for that Data_Source, SHALL skip record creation for that Data_Source, and SHALL continue processing the remaining Data_Sources.

### Requirement 2: Build the Server Inventory for Assessment

**User Story:** As a migration analyst, I want each server in the discovery data identified and joined across data sources, so that every workload is assessed using all available evidence.

#### Acceptance Criteria

1. WHEN ingestion completes, THE Ingestion_Component SHALL produce the set of unique Servers identified by `server_id` across all parsed Data_Sources.
2. THE Ingestion_Component SHALL join records from each Data_Source to the corresponding Server using `server_id` as the join key.
3. WHERE a Server has no record in a given Data_Source, THE Ingestion_Component SHALL mark that Data_Source as absent for that Server.
4. THE Ingestion_Component SHALL record, for each Server, the count of Data_Sources for which data is present.

### Requirement 3: Score the Process Model Dimension

**User Story:** As a migration analyst, I want each server scored on its process model, so that I can understand how well it fits the one-process-per-container principle.

#### Acceptance Criteria

1. WHEN process data is available for a Server, THE Scoring_Engine SHALL classify processes into kernel threads, system daemons, discovery agents, and meaningful application processes.
2. THE Scoring_Engine SHALL assign a base Process Model score of 95 WHEN a Server has exactly one meaningful application process.
3. THE Scoring_Engine SHALL assign a base Process Model score of 75 WHEN a Server has two or three meaningful application processes.
4. THE Scoring_Engine SHALL assign a base Process Model score of 55 WHEN a Server has four or five meaningful application processes.
5. THE Scoring_Engine SHALL assign a base Process Model score of 30 WHEN a Server has six or more meaningful application processes.
6. WHERE a systemd dependency is detected, THE Scoring_Engine SHALL subtract 20 from the Process Model score.
7. WHERE init runs as PID 1, THE Scoring_Engine SHALL subtract 10 from the Process Model score.
8. WHERE all meaningful application processes run as a non-root user, THE Scoring_Engine SHALL add 5 to the Process Model score.
9. THE Scoring_Engine SHALL constrain the Process Model score to the range 0 to 100 inclusive.

### Requirement 4: Score the Storage Statefulness Dimension

**User Story:** As a migration analyst, I want each server scored on storage statefulness, so that I can judge whether its persistence needs are compatible with containers.

#### Acceptance Criteria

1. THE Scoring_Engine SHALL derive a base storage score from average IOPS, assigning 100 for 0 IOPS, 85 for fewer than 10 IOPS, 65 for fewer than 50 IOPS, 40 for fewer than 200 IOPS, and 15 for 200 or more IOPS.
2. WHERE the file system is `ext4` or `xfs`, THE Scoring_Engine SHALL add 5 to the Storage Statefulness score.
3. WHERE the file system is `NTFS`, THE Scoring_Engine SHALL subtract 15 from the Storage Statefulness score.
4. THE Scoring_Engine SHALL apply a capacity modifier based on disk used: add 5 for less than 10 GB, 0 for less than 50 GB, subtract 10 for less than 100 GB, and subtract 25 for 100 GB or more.
5. WHERE the disk device type is `NVMe SSD` or `SSD`, THE Scoring_Engine SHALL add 5 to the Storage Statefulness score.
6. WHERE the disk device type is `HDD`, THE Scoring_Engine SHALL subtract 5 from the Storage Statefulness score.
7. THE Scoring_Engine SHALL constrain the Storage Statefulness score to the range 0 to 100 inclusive.

### Requirement 5: Score the Resource Utilization Dimension

**User Story:** As a migration analyst, I want each server scored on resource utilization, so that I can identify right-sizing opportunities and serverless fit.

#### Acceptance Criteria

1. THE Scoring_Engine SHALL derive a base CPU score from average CPU utilization, assigning 85 for less than 30 percent (and greater than 0), 75 for less than 70 percent, 55 for less than 90 percent, and 35 for 90 percent or more.
2. WHEN a Server has 0 percent average CPU utilization together with negligible memory and network activity, THE Scoring_Engine SHALL classify the Server as a powered-off or inactive workload and SHALL exclude the Server from modernization recommendations rather than assigning it a high readiness score.
3. THE Scoring_Engine SHALL compute a burst ratio as peak CPU utilization divided by average CPU utilization, and SHALL use a burst ratio of 1.0 WHEN average CPU utilization is 0 percent, regardless of the peak CPU value.
4. THE Scoring_Engine SHALL apply a burst modifier of add 5 for a burst ratio of 2 or less, 0 for 5 or less, subtract 10 for 10 or less, and subtract 20 for greater than 10.
5. THE Scoring_Engine SHALL apply a memory sizing modifier of add 5 for 4 GB or less, 0 for 30 GB or less, and subtract 10 for greater than 30 GB.
6. THE Scoring_Engine SHALL apply a memory utilization modifier of add 5 for average memory utilization below 50 percent, 0 for below 80 percent, and subtract 5 for 80 percent or more.
7. THE Scoring_Engine SHALL constrain the Resource Utilization score to the range 0 to 100 inclusive.

### Requirement 6: Score the Network Dependencies Dimension

**User Story:** As a migration analyst, I want each server scored on network dependencies, so that I can assess connectivity complexity that affects containerization.

#### Acceptance Criteria

1. THE Scoring_Engine SHALL count the unique ports a Server exposes and consumes from its network connection records.
2. THE Scoring_Engine SHALL derive a base port score, assigning 95 for 0 unique ports, 85 for 5 or fewer, 65 for 10 or fewer, 45 for 20 or fewer, and 20 for more than 20.
3. THE Scoring_Engine SHALL apply a connection modifier of add 5 for 3 or fewer connections, 0 for 10 or fewer, and subtract 10 for more than 10 connections.
4. WHERE multicast or broadcast traffic is detected for a Server, THE Scoring_Engine SHALL subtract 30 from the Network Dependencies score.
5. WHERE hardcoded IP addresses are detected in a Server's processes, THE Scoring_Engine SHALL subtract 15 from the Network Dependencies score.
6. WHERE raw socket usage is detected for a Server, THE Scoring_Engine SHALL subtract 25 from the Network Dependencies score.
7. WHERE a Server has more than two network interfaces, THE Scoring_Engine SHALL subtract 10 from the Network Dependencies score.
8. WHERE a Server has one or more connections and all of those connections use the TCP protocol, THE Scoring_Engine SHALL add 5 to the Network Dependencies score; WHERE a Server has one or more connections and not all use TCP, THE Scoring_Engine SHALL subtract 5; and WHERE a Server has zero connections, THE Scoring_Engine SHALL skip the protocol evaluation.
9. THE Scoring_Engine SHALL constrain the Network Dependencies score to the range 0 to 100 inclusive.

### Requirement 7: Score the OS Compatibility Dimension

**User Story:** As a migration analyst, I want each server scored on OS compatibility, so that I can identify operating systems that are favorable or unfavorable for containers.

#### Acceptance Criteria

1. WHERE the OS type is Linux, THE Scoring_Engine SHALL assign a base OS score according to the distribution: 98 for Alpine Linux; 90 for Ubuntu, Amazon Linux, or Debian; 85 for CentOS Stream, Rocky Linux, AlmaLinux, or Red Hat Enterprise Linux Server; 75 for CentOS Linux or SLES; and 70 for any other Linux distribution.
2. WHERE the OS type is Windows, THE Scoring_Engine SHALL assign a base OS score according to the version: 45 for Server 2022; 40 for Server 2019; 30 for Server 2016; and 20 for any other Windows version.
3. WHERE the OS type is neither Linux nor Windows, THE Scoring_Engine SHALL assign a base OS score of 10.
4. THE Scoring_Engine SHALL apply a kernel dependency modifier of 0 for no detected kernel dependencies, subtract 15 for one or two, and subtract 30 for three or more.
5. WHERE the OS type is Windows and a Microsoft SQL Server service is detected, THE Scoring_Engine SHALL subtract 10 from the OS Compatibility score.
6. WHERE the OS type is Windows and an IIS service is detected, THE Scoring_Engine SHALL subtract 5 from the OS Compatibility score.
7. WHERE hypervisor tools dependencies are detected, THE Scoring_Engine SHALL subtract 5 from the OS Compatibility score.
8. THE Scoring_Engine SHALL constrain the OS Compatibility score to the range 0 to 100 inclusive.

### Requirement 8: Compute Composite Score and Apply Gate Rule

**User Story:** As a migration analyst, I want a composite readiness score with a safety gate, so that I get a single trustworthy verdict per server that is not misled by a critically deficient dimension.

#### Acceptance Criteria

1. THE Scoring_Engine SHALL compute the Composite_Score as the weighted sum of dimension scores using weights of 0.25 for Process Model, 0.25 for Storage Statefulness, 0.20 for Resource Utilization, 0.15 for Network Dependencies, and 0.15 for OS Compatibility.
2. THE Scoring_Engine SHALL identify every Dimension whose score is below the Gate_Threshold of 20 as a Blocking_Dimension.
3. IF one or more Blocking_Dimensions exist for a Server, THEN THE Scoring_Engine SHALL classify the Server as RED and set the gate-triggered indicator to true.
4. WHEN no Blocking_Dimension exists and the Composite_Score is 70 or greater, THE Scoring_Engine SHALL classify the Server as GREEN.
5. WHEN no Blocking_Dimension exists and the Composite_Score is at least 40 and less than 70, THE Scoring_Engine SHALL classify the Server as YELLOW.
6. WHEN no Blocking_Dimension exists and the Composite_Score is less than 40, THE Scoring_Engine SHALL classify the Server as RED.
7. WHEN no Blocking_Dimension exists, THE Scoring_Engine SHALL set the gate-triggered indicator to false and report an empty list of Blocking_Dimensions.

### Requirement 9: Recommend an AWS Target Platform

**User Story:** As a migration analyst, I want each feasible server mapped to an AWS target platform, so that I know where to migrate the workload.

#### Acceptance Criteria

1. THE Platform_Recommender SHALL evaluate platform eligibility in the sequential order: AWS Lambda, AWS Fargate, ECS on EC2, AWS EKS, and then default ECS.
2. WHEN a Server has a Storage Statefulness score of 90 or greater, total memory of 10 GB or less, a Process Model score of 85 or greater, and an event-driven process pattern, THE Platform_Recommender SHALL recommend AWS Lambda.
3. WHEN a Server is not Lambda-eligible and has 4 or fewer vCPUs, 30 GB or less memory, a Storage Statefulness score of 60 or greater, no privileged access requirement, and no GPU requirement, THE Platform_Recommender SHALL recommend AWS Fargate.
4. WHEN a Server is not Fargate-eligible and requires GPU, more than 30 GB memory, persistent host storage, or a specific instance type, THE Platform_Recommender SHALL recommend ECS on EC2.
5. WHEN a Server is not ECS-on-EC2-eligible, has a Composite_Score of 70 or greater, and either runs many microservices or requires Kubernetes-native tooling, THE Platform_Recommender SHALL recommend AWS EKS.
6. WHERE no other platform applies to a feasible Server, THE Platform_Recommender SHALL recommend AWS ECS as the general-purpose default.
7. THE Platform_Recommender SHALL provide a rationale string describing the basis for each platform recommendation.

### Requirement 10: Estimate Migration Effort and Pathway

**User Story:** As a migration analyst, I want an effort estimate and migration pathway per server, so that I can plan timelines and remediation work.

#### Acceptance Criteria

1. THE Report_Generator SHALL assign an Estimated_Effort of Small WHEN a Server is classified GREEN and runs Linux.
2. THE Report_Generator SHALL assign an Estimated_Effort of Medium WHEN a Server is classified GREEN and runs Windows.
3. THE Report_Generator SHALL assign an Estimated_Effort of Medium WHEN a Server is classified YELLOW and has two or fewer remediation actions.
4. THE Report_Generator SHALL assign an Estimated_Effort of Large WHEN a Server is classified YELLOW and has three or four remediation actions.
5. THE Report_Generator SHALL assign an Estimated_Effort of X-Large WHEN a Server is classified YELLOW and has five or more remediation actions.
6. THE Report_Generator SHALL assign an Estimated_Effort of Not Applicable WHEN a Server is classified RED.
7. THE Report_Generator SHALL assign a Migration_Pathway to each Server consistent with the Classification and recommended platform.

### Requirement 11: Generate Remediation Actions for Feasible Workloads

**User Story:** As a migration analyst, I want remediation actions for workloads that need modification, so that I know what work is required before migration.

#### Acceptance Criteria

1. WHERE a Server is classified YELLOW, THE Report_Generator SHALL produce one or more remediation actions targeting the dimensions that lowered the score.
2. THE Report_Generator SHALL include, for each remediation action, the target dimension, the current finding, the target state, an estimated effort, and a list of specific steps.
3. WHERE a Server is classified GREEN, THE Report_Generator SHALL produce an empty list of remediation actions.

### Requirement 12: Compute Assessment Confidence from Data Completeness

**User Story:** As a migration analyst, I want a confidence level per server, so that I know how complete the underlying data was.

#### Acceptance Criteria

1. THE Report_Generator SHALL compute a completeness ratio as the number of present Data_Sources divided by seven for each Server.
2. WHEN the completeness ratio is greater than or equal to 0.85, THE Report_Generator SHALL assign a Confidence of High.
3. WHEN the completeness ratio is greater than or equal to 0.60 and strictly less than 0.85, THE Report_Generator SHALL assign a Confidence of Medium.
4. WHEN the completeness ratio is strictly less than 0.60, THE Report_Generator SHALL assign a Confidence of Low.
5. THE Report_Generator SHALL include a confidence rationale stating how many of the seven Data_Sources were present for the Server.

### Requirement 13: Produce Per-Server Assessment Output

**User Story:** As a migration analyst, I want a structured assessment for each server, so that I can review findings, evidence, and recommendations programmatically.

#### Acceptance Criteria

1. THE Report_Generator SHALL produce a Per_Server_Assessment for each assessed Server.
2. THE Report_Generator SHALL include in each Per_Server_Assessment the `server_id`, `server_name`, OS summary, Composite_Score, Classification, gate-triggered indicator, and list of Blocking_Dimensions.
3. THE Report_Generator SHALL include, for each Dimension in a Per_Server_Assessment, the dimension score, a finding statement, and a list of supporting evidence items.
4. THE Report_Generator SHALL include in each Per_Server_Assessment the recommended platform with rationale, Migration_Pathway, Estimated_Effort, Confidence, confidence rationale, remediation actions, and Migration_Wave.
5. THE Report_Generator SHALL emit each Per_Server_Assessment as valid JSON.

### Requirement 14: Assign Migration Waves

**User Story:** As a migration analyst, I want servers grouped into migration waves, so that I can sequence the migration program.

#### Acceptance Criteria

1. THE Report_Generator SHALL assign Migration_Wave 1 to each Server classified GREEN.
2. THE Report_Generator SHALL assign Migration_Wave 2 to each Server classified YELLOW.
3. THE Report_Generator SHALL assign Migration_Wave 3 to each Server classified RED.

### Requirement 15: Produce Fleet-Level Summary Report

**User Story:** As a migration analyst, I want a fleet-level summary, so that I can understand the readiness of the whole estate at a glance.

#### Acceptance Criteria

1. THE Report_Generator SHALL produce a Fleet_Summary that includes the total number of Servers assessed.
2. THE Report_Generator SHALL include in the Fleet_Summary a classification summary counting Servers in each of GREEN, YELLOW, and RED.
3. THE Report_Generator SHALL include in the Fleet_Summary the count of Servers in each Migration_Wave.
4. THE Report_Generator SHALL include in the Fleet_Summary a platform distribution counting Servers per recommended platform.
5. THE Report_Generator SHALL include in the Fleet_Summary the most frequent Blocking_Dimensions with their occurrence counts and a representative finding.
6. THE Report_Generator SHALL include in the Fleet_Summary the array of all Per_Server_Assessments.
7. THE Report_Generator SHALL emit the Fleet_Summary as valid JSON.

### Requirement 16: Round-Trip Integrity of Assessment Output

**User Story:** As a developer integrating the agent, I want the assessment output to be losslessly serializable, so that downstream tools can reliably consume and reconstruct it.

#### Acceptance Criteria

1. WHEN a Per_Server_Assessment is serialized to JSON and then deserialized, THE Report_Generator SHALL produce a structure equivalent to the original assessment.
2. WHEN a Fleet_Summary is serialized to JSON and then deserialized, THE Report_Generator SHALL produce a structure equivalent to the original summary.

### Requirement 17: Handle Missing or Partial Data Without Failure

**User Story:** As a migration analyst, I want the agent to assess servers even when some data sources are missing, so that incomplete discovery data still yields useful results.

#### Acceptance Criteria

1. WHERE a Dimension's input Data_Source is absent for a Server, THE Scoring_Engine SHALL compute that Dimension using available data and SHALL record reduced data completeness for the Server.
2. IF all inputs for a Dimension are absent for a Server, THEN THE Scoring_Engine SHALL record that the Dimension could not be scored and SHALL reflect the gap in the Server's Confidence.
3. WHEN a single Server cannot be fully assessed, including when a Server is completely unassessable due to all required Data_Sources being absent, THE Assessment_Agent SHALL continue assessing the remaining Servers.
4. THE Assessment_Agent SHALL report the set of Servers that could not be fully assessed within the Fleet_Summary.

### Requirement 18: Expose the Assessment as an Invocable Agent

**User Story:** As a platform operator, I want the assessment engine exposed as an AWS Transform subagent deployable to Bedrock AgentCore, so that it can be invoked within the AWS Transform environment.

#### Acceptance Criteria

1. THE Assessment_Agent SHALL expose an invocation entry point that accepts a reference to a discovery ZIP archive, including an S3 (`s3://`) location, and returns the Fleet_Summary.
2. WHEN invoked with a valid discovery ZIP archive, THE Assessment_Agent SHALL run ingestion, scoring, platform recommendation, and report generation, and SHALL return the Fleet_Summary.
3. IF invocation input does not reference a retrievable ZIP archive, THEN THE Assessment_Agent SHALL return an error response identifying the missing or unreadable input.
4. THE Assessment_Agent SHALL be packaged so that the core Scoring_Engine is usable independently of the AWS Transform and Bedrock AgentCore deployment wrappers.

### Requirement 19: Expose a Standalone Orchestrator Flow in the AWS Transform WebApp

**User Story:** As a migration analyst, I want the containerization assessment to appear as its own selectable flow in the AWS Transform WebApp where I can paste an S3 link to my discovery ZIP, so that I can run an assessment from the chat experience without uploading files.

#### Acceptance Criteria

1. THE Orchestrator_Agent SHALL be registerable as a job orchestrator that is bound to a Workspace and presented in the AWS Transform WebApp as a distinct user-selectable Orchestrator_Flow labeled by the chat UI label from the Orchestrator_Metadata.
2. THE Orchestrator_Agent SHALL supply Orchestrator_Metadata comprising a chat UI label, a chat agent identifier, and an A2A-supported flag at registration.
3. THE Orchestrator_Agent SHALL be registered under a new agent name separate from the existing subagent registration, and the existing subagent registration SHALL remain unchanged.
4. WHEN the user supplies a discovery ZIP archive as an S3_Location in the chat, THE Orchestrator_Agent SHALL run ingestion, scoring, platform recommendation, and report generation on that archive and SHALL return the Fleet_Summary.
5. IF the user does not supply an S3_Location, or the referenced archive is unreadable or is not a valid discovery ZIP archive, THEN THE Orchestrator_Agent SHALL return an error message asking the user to provide a valid discovery ZIP S3 location, consistent with the invalid-archive handling in Requirement 1.
6. THE Orchestrator_Agent SHALL obtain all assessment values from the deterministic core Scoring_Engine and SHALL NOT compute or alter any dimension score, Composite_Score, Classification, or other assessment value.
7. THE Orchestrator_Agent SHALL be implemented entirely within the AWS Transform wrapper layer, leaving the core Scoring_Engine and the packaging boundary defined in Requirement 18.4 unchanged.
