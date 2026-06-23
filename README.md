# Containerization Assessment Agent

Ingests a ZIP archive of ADS-style discovery data, evaluates each discovered
server workload for containerization readiness across five technical
dimensions, and produces per-server recommendations plus a fleet-level
summary report.

## Packaging boundary

The project is split into two packages with a one-directional dependency:

- `src/containerization_assessment/` — the **pure-Python core library**. It
  has zero third-party runtime dependencies (standard library only) and never
  imports AWS Transform, Bedrock AgentCore, or the agent SDK. This keeps the
  scoring engine independently usable (Requirement 18.4).
- `src/subagent/` — the **AWS Transform subagent wrapper**. A thin deployment
  layer that depends only on the core library and the agent SDK.

## Layout

```
src/
  containerization_assessment/   # pure-Python core (no AWS/SDK imports)
    scoring/                     # five dimension scorers + composite
  subagent/                      # AWS Transform wrapper (imports core only)
    tools/
    prompts/
tests/                           # unit + property-based (Hypothesis) tests
```

## Development

```bash
source .venv/bin/activate
pip install -r requirements-dev.txt   # pytest + hypothesis
pip install -e .                      # editable install of the core + wrapper
pytest
```

## Standalone CLI

The core runs with no AWS dependencies:

```bash
python -m containerization_assessment.cli discovery.zip
```
