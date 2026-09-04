"""meta_search_br — Skill de busca unificada em bases acadêmicas."""

try:
    from meta_search import (
        AVAILABLE_SOURCES,
        MetaSearch,
        Paper,
        deduplicate,
        to_bibtex,
        to_csv,
    )
except ImportError:  # pragma: no cover - uso como pacote
    from .meta_search import (
        AVAILABLE_SOURCES,
        MetaSearch,
        Paper,
        deduplicate,
        to_bibtex,
        to_csv,
    )

__version__ = "0.1.0"
__all__ = [
    "AVAILABLE_SOURCES",
    "MetaSearch",
    "Paper",
    "deduplicate",
    "to_bibtex",
    "to_csv",
]
