"""Supply tool limits and patchable math operations to Kit at call time."""

from parapro_aeo.bounded import clusters
from parapro_aeo.bounded.clusters import (
    _MAX_PAGE_HTML_LEN,
    _MAX_PAGES,
    _SIM_MATRIX_BUDGET_SECONDS,
    _build_bm25_tfidf_vectors as _build_bm25_tfidf_vectors,
    _build_passages_and_anaphora as _build_passages_and_anaphora,
    _clean_ws as _clean_ws,
    _sections_from_plain_text as _sections_from_plain_text,
    _SemanticHtmlParser as _SemanticHtmlParser,
    _sparse_dot as _sparse_dot,
    _tokenize as _tokenize,
)
from parapro_aeo.semantic_audit import _dot_seq


def _build_sparse_sim_matrix(sparse_vecs):
    return clusters._build_sparse_sim_matrix(
        sparse_vecs, dot_seq=_dot_seq, budget_seconds=_SIM_MATRIX_BUDGET_SECONDS
    )


def audit_semantic_clusters(
    pages,
    vectors=None,
    cannibal_threshold=0.85,
    link_gap_threshold=0.65,
    fanout_threshold=0.25,
    include_pca=True,
):
    return clusters.audit_semantic_clusters(
        pages,
        vectors,
        cannibal_threshold,
        link_gap_threshold,
        fanout_threshold,
        include_pca,
        dot_seq=_dot_seq,
        budget_seconds=_SIM_MATRIX_BUDGET_SECONDS,
        max_pages=_MAX_PAGES,
        max_html_chars=_MAX_PAGE_HTML_LEN,
    )
