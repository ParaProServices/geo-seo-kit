"""Share the Kit contracts with the stdio catalogue."""

from parapro_aeo.cohort_retention import (
    COHORT_RETENTION_SCHEMA,
    MCP_ANALYZE_COHORT_RETENTION_INPUT_SCHEMA,
)
from parapro_aeo.cro_audit import (
    CRO_AUDIT_SCHEMA,
    MCP_AUDIT_CONVERSION_READINESS_INPUT_SCHEMA,
)
from parapro_aeo.ctr_audit import CTR_AUDIT_SCHEMA, MCP_AUDIT_SERP_CTR_INPUT_SCHEMA

__all__ = [
    "COHORT_RETENTION_SCHEMA",
    "CRO_AUDIT_SCHEMA",
    "CTR_AUDIT_SCHEMA",
    "MCP_ANALYZE_COHORT_RETENTION_INPUT_SCHEMA",
    "MCP_AUDIT_CONVERSION_READINESS_INPUT_SCHEMA",
    "MCP_AUDIT_SERP_CTR_INPUT_SCHEMA",
]
