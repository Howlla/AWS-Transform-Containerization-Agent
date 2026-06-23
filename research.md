
# Containerization Candidacy Scoring Framework for Server Workloads

> **Purpose**: This document serves as the implementation guide for an AI agent that scores server workloads for containerization readiness. The agent ingests ADS-style discovery data and produces per-server recommendations with composite scores, blocking findings, and AWS target platform mappings.
>
> **Methodology Sources**: AWS Migration Hub Strategy Recommendations, Gartner's 7R Framework, CAST Highlight Cloud Readiness Scoring

---

## 1. Overview

The scoring engine evaluates server workloads across **five technical dimensions**, each scored 0–100, combined via weighted aggregation into a composite readiness score. A gate logic safety mechanism prevents misleading composite scores when any single dimension is critically deficient.

### Composite Score Formula



### Traffic-Light Classification

| Band | Score Range | Action |
|------|-------------|--------|
| **Green** | ≥ 70 | Container-ready — proceed to platform selection |
| **Yellow** | 40–69 | Feasible with modifications — requires remediation plan |
| **Red** | < 40 | Not recommended — consider VM rehosting or retention |

### Critical Gate Logic

> **RULE**: If ANY single dimension scores below 20/100, automatically classify the workload as "Not Recommended" regardless of composite score. This prevents misleading aggregations.

---

## 2. Input Data Schema

The agent consumes the following ADS-style discovery data sources:

### 2.1 Server Inventory (`server_inventory.csv`)
| Field | Usage |
|-------|-------|
| `server_id` | Primary key — joins all tables |
| `server_name` | Human-readable identifier |
| `os_type` | Linux vs Windows — primary OS compatibility signal |
| `os_name` | Specific distro (Alpine, Ubuntu, CentOS, Windows Server) |
| `os_version` | Version compatibility check |
| `cpu_count` | Resource sizing |
| `total_memory_gb` | Resource sizing + Fargate/Lambda eligibility |
| `hypervisor_type` | VMware, Hyper-V, KVM, Amazon EC2 |

### 2.2 Performance Metrics (`server_performance_metrics.csv`)
| Field | Usage |
|-------|-------|
| `cpu_utilization_avg_pct` | Right-sizing, over-provisioning detection |
| `cpu_utilization_peak_pct` | Burst ratio calculation |
| `memory_utilization_avg_pct` | Right-sizing |
| `memory_utilization_peak_pct` | Burst ratio calculation |
| `network_total_avg_mbps` | Network dependency weight |
| `network_total_peak_mbps` | Burst detection |

### 2.3 Process Metrics (`process_metrics.csv`)
| Field | Usage |
|-------|-------|
| `server_id` | Join key |
| `process_name` | Classification (kernel vs app vs system) |
| `process_id` | Parent-child relationship inference |
| `process_command_line` | Application type detection, statelessness signals |
| `process_user` | Privilege level assessment |

### 2.4 Network Connections (`network_data_full.csv`)
| Field | Usage |
|-------|-------|
| `Source Server ID` / `Target Server ID` | Dependency mapping |
| `Source Process Name` / `Target Process Name` | Inter-service communication |
| `Target Port` | Port complexity scoring |
| `State` | Connection stability (ESTABLISHED vs TIME_WAIT) |
| `Count` | Connection density |

### 2.5 Storage Performance (`server_storage_performance.csv`)
| Field | Usage |
|-------|-------|
| `file_system` | ext4/xfs = favorable; NTFS = penalized |
| `disk_total_gb` | Capacity requirements |
| `disk_used_gb` | Actual utilization |
| `disk_total_iops_avg` | Statefulness indicator |
| `disk_total_iops_peak` | Burst storage needs |
| `disk_total_throughput_avg_mbps` | I/O intensity |

### 2.6 Storage Configuration (`storage_config.csv`)
| Field | Usage |
|-------|-------|
| `disk_device_type` | HDD/SSD/NVMe SSD classification |
| `disk_provisioned_gb` | Capacity planning |
| `disk_interface_type` | Hardware dependency detection |

---

## 3. Scoring Dimensions

### 3.1 Process Model (Weight: 25%)

**What it measures**: Whether the workload follows the one-process-per-container principle.

#### Scoring Logic

```python
def score_process_model(server_processes):
    """
    Inputs: List of processes for a server from process_metrics.csv
    Returns: Score 0-100
    """
    # Step 1: Classify processes
    kernel_threads = [p for p in processes if p.name.startswith('[')]
    system_daemons = [p for p in processes if p.name in SYSTEM_DAEMON_LIST]
    app_processes = [p for p in processes if p not in kernel_threads + system_daemons]
    discovery_agents = [p for p in processes if is_discovery_agent(p)]
    
    # Step 2: Count meaningful application processes (exclude kernel, discovery)
    meaningful_apps = [p for p in app_processes if p not in discovery_agents]
    
    # Step 3: Score based on process complexity
    if len(meaningful_apps) == 1:
        base_score = 95  # Perfect single-process workload
    elif len(meaningful_apps) <= 3:
        base_score = 75  # Can adopt supervisord pattern
    elif len(meaningful_apps) <= 5:
        base_score = 55  # Needs decomposition planning
    else:
        base_score = 30  # Complex multi-process, hard to containerize
    
    # Step 4: Apply modifiers
    if has_systemd_dependency(processes):
        base_score -= 20
    if has_init_as_pid1(processes):
        base_score -= 10  # Needs tini/dumb-init
    if all_run_as_nonroot(meaningful_apps):
        base_score += 5   # Security best practice
    
    return clamp(base_score, 0, 100)

init, systemd, sshd, getty, agetty, cron, crond, rsyslogd, systemd-journald,
systemd-logind, systemd-udevd, dbus-daemon, polkitd, chronyd, ntpd,
irqbalance, auditd, (sd-pam), login

timeout (with discovery commands), ps, discovery-related sshd sessions,
amazon-ssm-agent, ssm-agent-worker, chronicled, vmtoolsd, VGAuthService,
hv_kvp_daemon, hv_vss_daemon, hv_fcopy_daemon

svchost, csrss, wininit, winlogon, fontdrvhost, conhost, WmiPrvSE,
winrshost, System, smss, lsass, services, dwm

def score_storage_statefulness(storage_perf, storage_config):
    """
    Inputs: Storage performance + config data for a server
    Returns: Score 0-100
    """
    # Step 1: Assess IOPS activity
    avg_iops = storage_perf.disk_total_iops_avg
    peak_iops = storage_perf.disk_total_iops_peak
    
    if avg_iops == 0:
        iops_score = 100  # Completely stateless
    elif avg_iops < 10:
        iops_score = 85   # Minimal writes (logs only)
    elif avg_iops < 50:
        iops_score = 65   # Moderate — can externalize
    elif avg_iops < 200:
        iops_score = 40   # Significant — needs EBS/EFS
    else:
        iops_score = 15   # Heavy I/O — likely database
    
    # Step 2: Assess filesystem type
    fs_modifier = 0
    if storage_perf.file_system in ('ext4', 'xfs'):
        fs_modifier = +5   # Linux-native, container-friendly
    elif storage_perf.file_system == 'NTFS':
        fs_modifier = -15  # Windows-dependent
    
    # Step 3: Assess disk capacity
    used_gb = storage_perf.disk_used_gb
    if used_gb < 10:
        capacity_modifier = +5   # Ephemeral-friendly
    elif used_gb < 50:
        capacity_modifier = 0    # Manageable with PV
    elif used_gb < 100:
        capacity_modifier = -10  # Needs persistent volume strategy
    else:
        capacity_modifier = -25  # Major stateful concern
    
    # Step 4: Assess disk type from config
    disk_type = storage_config.disk_device_type
    if disk_type in ('NVMe SSD', 'SSD'):
        type_modifier = +5   # Modern, likely ephemeral
    elif disk_type == 'HDD':
        type_modifier = -5   # Legacy, possibly persistent
    else:
        type_modifier = 0
    
    return clamp(iops_score + fs_modifier + capacity_modifier + type_modifier, 0, 100)

def score_resource_utilization(perf_metrics):
    """
    Inputs: CPU/memory/network performance metrics
    Returns: Score 0-100
    """
    cpu_avg = perf_metrics.cpu_utilization_avg_pct
    cpu_peak = perf_metrics.cpu_utilization_peak_pct
    mem_avg = perf_metrics.memory_utilization_avg_pct
    mem_peak = perf_metrics.memory_utilization_peak_pct
    memory_gb = perf_metrics.memory_total_gb
    
    # Step 1: CPU scoring — containers favor predictable, moderate utilization
    if cpu_avg == 0:
        cpu_score = 90   # Idle — perfect for serverless/Fargate
    elif cpu_avg < 30:
        cpu_score = 85   # Low utilization — over-provisioned, container saves cost
    elif cpu_avg < 70:
        cpu_score = 75   # Moderate — good container fit
    elif cpu_avg < 90:
        cpu_score = 55   # High — needs careful limits
    else:
        cpu_score = 35   # Saturated — investigate before containerizing
    
    # Step 2: Burst ratio assessment
    if cpu_avg > 0:
        burst_ratio = cpu_peak / cpu_avg
    else:
        burst_ratio = 1.0
    
    if burst_ratio <= 2:
        burst_modifier = +5   # Predictable
    elif burst_ratio <= 5:
        burst_modifier = 0    # Moderate variability
    elif burst_ratio <= 10:
        burst_modifier = -10  # High variability
    else:
        burst_modifier = -20  # Extreme — may need real-time scheduling
    
    # Step 3: Memory sizing check
    if memory_gb <= 4:
        mem_modifier = +5   # Fits Fargate easily
    elif memory_gb <= 30:
        mem_modifier = 0    # Fits Fargate max
    else:
        mem_modifier = -10  # Exceeds Fargate, needs EC2-backed
    
    # Step 4: Memory utilization efficiency
    if mem_avg < 50:
        mem_util_modifier = +5  # Over-provisioned, container saves cost
    elif mem_avg < 80:
        mem_util_modifier = 0
    else:
        mem_util_modifier = -5  # Tight — careful limits needed
    
    return clamp(cpu_score + burst_modifier + mem_modifier + mem_util_modifier, 0, 100)

def score_network_dependencies(network_connections, network_interfaces, server_id):
    """
    Inputs: Network connection data + interface config for a server
    Returns: Score 0-100
    """
    # Step 1: Count unique ports this server exposes/consumes
    server_connections = get_connections_for_server(network_connections, server_id)
    unique_target_ports = set(c.target_port for c in server_connections)
    unique_source_ports = set(c.source_port for c in server_connections if c.source_port)
    total_unique_ports = len(unique_target_ports | unique_source_ports)
    
    if total_unique_ports == 0:
        port_score = 95   # No network dependencies — isolated workload
    elif total_unique_ports <= 5:
        port_score = 85   # Simple — microservice-like
    elif total_unique_ports <= 10:
        port_score = 65   # Moderate complexity
    elif total_unique_ports <= 20:
        port_score = 45   # Complex — needs service mesh
    else:
        port_score = 20   # Very complex — hard to containerize
    
    # Step 2: Assess connection patterns
    connection_count = len(server_connections)
    if connection_count <= 3:
        conn_modifier = +5   # Simple topology
    elif connection_count <= 10:
        conn_modifier = 0
    else:
        conn_modifier = -10  # Dense dependencies
    
    # Step 3: Check for problematic patterns
    problematic_modifier = 0
    if has_multicast_or_broadcast(server_connections):
        problematic_modifier -= 30  # Hard blocker
    if has_hardcoded_ips_in_processes(processes):
        problematic_modifier -= 15  # Needs DNS-based discovery
    if uses_raw_sockets(server_connections):
        problematic_modifier -= 25  # Kernel bypass
    
    # Step 4: Multi-NIC assessment
    interfaces = get_interfaces_for_server(network_interfaces, server_id)
    if len(interfaces) > 2:
        nic_modifier = -10  # Multi-NIC complexity
    else:
        nic_modifier = 0
    
    # Step 5: Protocol assessment (all TCP = good)
    if all(c.protocol == 'TCP' for c in server_connections):
        protocol_modifier = +5
    else:
        protocol_modifier = -5
    
    return clamp(port_score + conn_modifier + problematic_modifier + nic_modifier + protocol_modifier, 0, 100)

def score_os_compatibility(inventory, processes):
    """
    Inputs: Server inventory data + process list
    Returns: Score 0-100
    """
    os_type = inventory.os_type
    os_name = inventory.os_name
    
    # Step 1: Base OS score
    if os_type == 'Linux':
        if os_name in ('Alpine Linux',):
            base_score = 98  # Purpose-built for containers
        elif os_name in ('Ubuntu', 'Amazon Linux', 'Debian GNU/Linux'):
            base_score = 90  # Excellent container base image availability
        elif os_name in ('CentOS Stream', 'Rocky Linux', 'AlmaLinux', 'Red Hat Enterprise Linux Server'):
            base_score = 85  # Good — UBI images available
        elif os_name in ('CentOS Linux', 'SLES'):
            base_score = 75  # Older — may need base image work
        else:
            base_score = 70  # Unknown Linux — likely compatible
    elif os_type == 'Windows':
        if 'Server 2022' in os_name:
            base_score = 45  # Windows containers supported but limited
        elif 'Server 2019' in os_name:
            base_score = 40  # Older Windows container support
        elif 'Server 2016' in os_name:
            base_score = 30  # Minimal container support
        else:
            base_score = 20  # Legacy Windows — not recommended
    else:
        base_score = 10  # Unknown OS
    
    # Step 2: Kernel dependency check
    kernel_deps = detect_kernel_dependencies(processes)
    if kernel_deps == 0:
        kernel_modifier = 0
    elif kernel_deps <= 2:
        kernel_modifier = -15  # Privileged container may work
    else:
        kernel_modifier = -30  # Hard blocker
    
    # Step 3: Check for Windows-specific services
    if os_type == 'Windows':
        windows_services = detect_windows_services(processes)
        if 'MSSQL' in windows_services:
            base_score -= 10  # SQL Server — consider RDS instead
        if 'IIS' in windows_services:
            base_score -= 5   # IIS — can containerize but complex
    
    # Step 4: Hypervisor dependency check
    if has_hypervisor_tools_dependency(processes):
        hyp_modifier = -5  # Minor — just remove tools
    else:
        hyp_modifier = 0
    
    return clamp(base_score + kernel_modifier + hyp_modifier, 0, 100)

DIMENSION_WEIGHTS = {
    'process_model': 0.25,
    'storage_statefulness': 0.25,
    'resource_utilization': 0.20,
    'network_dependencies': 0.15,
    'os_compatibility': 0.15
}

GATE_THRESHOLD = 20  # Any dimension below this = automatic "Not Recommended"

def compute_composite_score(dimension_scores):
    """
    Inputs: Dict of dimension_name -> score (0-100)
    Returns: (composite_score, classification, gate_triggered, blocking_dimensions)
    """
    # Gate logic check
    blocking_dimensions = [
        dim for dim, score in dimension_scores.items() 
        if score < GATE_THRESHOLD
    ]
    
    if blocking_dimensions:
        composite = sum(
            DIMENSION_WEIGHTS[dim] * score 
            for dim, score in dimension_scores.items()
        )
        return composite, 'RED', True, blocking_dimensions
    
    # Weighted sum
    composite = sum(
        DIMENSION_WEIGHTS[dim] * score 
        for dim, score in dimension_scores.items()
    )
    
    # Classification
    if composite >= 70:
        classification = 'GREEN'
    elif composite >= 40:
        classification = 'YELLOW'
    else:
        classification = 'RED'
    
    return composite, classification, False, []

def recommend_platform(inventory, perf_metrics, dimension_scores, composite_score):
    """
    Sequential evaluation: Lambda → Fargate → ECS on EC2 → EKS
    """
    memory_gb = inventory.total_memory_gb
    cpu_count = inventory.cpu_count
    
    # Check 1: Lambda eligibility
    if (dimension_scores['storage_statefulness'] >= 90 and  # Truly stateless
        memory_gb <= 10 and
        dimension_scores['process_model'] >= 85 and  # Single process
        is_event_driven(processes)):  # Short-duration, event-triggered
        return 'AWS_LAMBDA', 'Stateless, event-driven, <10GB memory'
    
    # Check 2: Fargate eligibility
    if (cpu_count <= 4 and
        memory_gb <= 30 and
        dimension_scores['storage_statefulness'] >= 60 and  # Low state needs
        not requires_privileged_access(processes) and
        not requires_gpu(processes)):
        return 'AWS_FARGATE', 'Serverless containers, ≤4 vCPU, ≤30GB memory'
    
    # Check 3: ECS on EC2
    if (requires_gpu(processes) or
        memory_gb > 30 or
        requires_persistent_host_storage(storage_perf) or
        requires_specific_instance_type(perf_metrics)):
        return 'ECS_ON_EC2', 'GPU/large memory/persistent storage needs'
    
    # Check 4: EKS (complex orchestration)
    if (composite_score >= 70 and
        has_many_microservices(network_connections) or
        requires_kubernetes_native_tooling()):
        return 'AWS_EKS', 'Complex orchestration, >50 microservices, K8s-native'
    
    # Default: ECS (general purpose)
    return 'AWS_ECS', 'General-purpose container platform'

{
  "server_id": "string",
  "server_name": "string",
  "os_summary": "Alpine Linux 3.20.3 on Hyper-V",
  "composite_score": 92,
  "classification": "GREEN",
  "gate_triggered": false,
  "blocking_dimensions": [],
  "dimension_scores": {
    "process_model": {
      "score": 95,
      "finding": "Single-purpose workload (python3 http.server), minimal daemons",
      "evidence": ["1 meaningful app process", "no systemd dependency"]
    },
    "storage_statefulness": {
      "score": 98,
      "finding": "Zero IOPS, NVMe SSD, ephemeral storage only",
      "evidence": ["0.0 avg IOPS", "ext4 filesystem", "3.74 GB used"]
    },
    "resource_utilization": {
      "score": 90,
      "finding": "Idle workload, 0% CPU, 0.87GB RAM — over-provisioned",
      "evidence": ["0% CPU avg", "33.63% memory avg", "0.028 Mbps network"]
    },
    "network_dependencies": {
      "score": 85,
      "finding": "≤5 ports, standard TCP, microservice-like pattern",
      "evidence": ["2 established connections", "ports 8080, 9000"]
    },
    "os_compatibility": {
      "score": 98,
      "finding": "Alpine Linux — purpose-built for containers",
      "evidence": ["Linux OS", "Alpine 3.20.3", "no kernel dependencies"]
    }
  },
  "recommended_platform": {
    "target": "AWS_FARGATE",
    "rationale": "Stateless, lightweight Linux workload with ≤1GB memory, no GPU needs"
  },
  "migration_pathway": "Replatform",
  "estimated_effort": "Small",
  "confidence": "High",
  "confidence_rationale": "All 7 data sources available for this server",
  "remediation_actions": [],
  "migration_wave": 1
}

{
  "dimension": "storage_statefulness",
  "current_finding": "459 avg IOPS on NTFS filesystem with 126GB used",
  "target_state": "Externalize persistent storage to Amazon EFS or RDS",
  "estimated_effort": "Large",
  "specific_steps": [
    "Identify data written to local NTFS volumes",
    "Classify as database (→ RDS), file share (→ EFS), or object (→ S3)",
    "Refactor application to use network-attached storage",
    "Validate with load testing before migration"
  ]
}

{
  "assessment_date": "2026-06-12",
  "total_servers_assessed": 26,
  "classification_summary": {
    "GREEN": 12,
    "YELLOW": 8,
    "RED": 6
  },
  "migration_waves": {
    "wave_1": {"count": 12, "description": "Container-ready, immediate migration"},
    "wave_2": {"count": 8, "description": "Requires remediation, 2-4 week prep"},
    "wave_3": {"count": 6, "description": "Deferred or excluded from containerization"}
  },
  "platform_distribution": {
    "AWS_FARGATE": 8,
    "AWS_LAMBDA": 2,
    "ECS_ON_EC2": 4,
    "AWS_EKS": 2,
    "REHOST_EC2": 4,
    "RETAIN": 2
  },
  "top_blocking_dimensions": [
    {"dimension": "os_compatibility", "count": 5, "common_finding": "Windows Server dependencies"},
    {"dimension": "storage_statefulness", "count": 4, "common_finding": "High IOPS with NTFS"}
  ],
  "servers": [ /* array of per-server assessments */ ]
}

def estimate_effort(classification, remediation_actions, os_type):
    """T-shirt sizing for migration effort"""
    if classification == 'GREEN' and os_type == 'Linux':
        return 'Small'  # Direct containerization, 1-2 days
    elif classification == 'GREEN' and os_type == 'Windows':
        return 'Medium'  # Windows container setup, 3-5 days
    elif classification == 'YELLOW' and len(remediation_actions) <= 2:
        return 'Medium'  # Minor refactoring, 1-2 weeks
    elif classification == 'YELLOW' and len(remediation_actions) <= 4:
        return 'Large'   # Significant refactoring, 2-4 weeks
    elif classification == 'YELLOW':
        return 'X-Large' # Major refactoring, 4-8 weeks
    else:
        return 'Not Applicable'  # Red — not containerizing

def compute_confidence(server_id, available_sources):
    """
    Confidence based on data completeness
    """
    required_sources = [
        'server_inventory',
        'server_performance_metrics', 
        'process_metrics',
        'network_data_full',
        'server_storage_performance',
        'storage_config',
        'network_interfaces'
    ]
    
    present = sum(1 for s in required_sources if server_has_data(server_id, s))
    ratio = present / len(required_sources)
    
    if ratio >= 0.85:
        return 'High', f"{present}/{len(required_sources)} sources available"
    elif ratio >= 0.60:
        return 'Medium', f"{present}/{len(required_sources)} sources available"
    else:
        return 'Low', f"{present}/{len(required_sources)} sources — assessment may be incomplete"

