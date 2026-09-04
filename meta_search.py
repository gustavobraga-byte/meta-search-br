"""
meta-search-br — Busca unificada em bases de dados acadêmicas.

Esta skill agrega 7 bases (PubMed, SciELO, LILACS, BDTD, OpenAlex, arXiv, bioRxiv/medRxiv)
com deduplicação automática por DOI e export para BibTeX/CSV.

Princípio inegociável: NENHUM dado é inventado, completado ou inferido.
Se a API não retornar o dado, o campo fica None/string vazia.
"""

from __future__ import annotations

__version__ = "0.1.0"
__author__ = "PesquisAI contributors"
__license__ = "MIT"

import csv
import hashlib
import json
import logging
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

logger = logging.getLogger("pesquisai.meta_search")

# ── Constantes de módulos disponíveis ───────────────────────────
AVAILABLE_SOURCES = ("pubmed", "scielo", "lilacs", "bdtd", "openalex", "arxiv", "biorxiv")

# ── Rate limit (segundos entre requisições por host) ────────────
# Chaveado por HOST (não por URL): URLs diferentes do mesmo host
# compartilham o throttle. Valores por fonte original abaixo.
RATE_LIMITS = {
    "pubmed": 0.4,        # 3 req/s sem API key (limite NCBI)
    "scielo": 1.0,
    "lilacs": 1.5,
    "bdtd": 2.0,
    "openalex": 0.1,      # openalex é permissivo, mas User-Agent é exigido
    "arxiv": 3.0,         # arXiv recomenda ≥3s
    "biorxiv": 1.0,
}

HOST_LIMITS = {
    "eutils.ncbi.nlm.nih.gov": 0.4,
    "search.scielo.org": 1.0,
    "articlemeta.scielo.org": 1.0,
    "pesquisa.bvsalud.org": 1.5,
    "api.openalex.org": 0.1,
    "export.arxiv.org": 3.0,
    "api.biorxiv.org": 1.0,
}
_DEFAULT_LIMIT = 0.5

# ── User-Agent identificável (OpenAlex exige) ──────────────────
USER_AGENT = "PesquisAI-meta-search-br/0.1 (https://github.com/gustavobraga-byte/PesquisAI; mailto:gustavo.braga@ufv.br)"


# ════════════════════════════════════════════════════════════════
# DATA MODEL
# ════════════════════════════════════════════════════════════════

@dataclass
class Paper:
    """Representação canônica de um paper acadêmico."""

    title: str
    authors: list[str]
    year: int | None
    source: str
    doi: str | None
    url: str | None
    abstract: str | None
    journal: str | None
    keywords: list[str]
    document_type: str
    language: str | None
    retrieved_at: str
    raw: dict
    raw_hash: str

    def to_bibtex_key(self) -> str:
        """Gera chave BibTeX determinística (autor_ano_primeiraPalavraTitulo)."""
        first_author = (self.authors[0].split()[-1] if self.authors else "anon").lower()
        year = self.year or "nd"
        first_word = re.sub(r"[^a-z0-9]+", "", (self.title.split()[0] if self.title else "x").lower())
        return f"{first_author}{year}{first_word}"[:40]

    def completeness(self) -> int:
        """Conta campos preenchidos (usado para deduplicação: vence o mais completo)."""
        return sum([
            1 if self.title else 0,
            1 if self.authors else 0,
            1 if self.year else 0,
            1 if self.doi else 0,
            1 if self.url else 0,
            1 if self.abstract else 0,
            1 if self.journal else 0,
            1 if self.keywords else 0,
            1 if self.language else 0,
        ])


# ════════════════════════════════════════════════════════════════
# UTILITÁRIOS
# ════════════════════════════════════════════════════════════════

def _http_get(url: str, timeout: float = 15.0, last_rate: dict | None = None) -> bytes:
    """GET HTTP com User-Agent e rate limiting por host."""
    host = urllib.parse.urlparse(url).hostname or ""
    limit = HOST_LIMITS.get(host, _DEFAULT_LIMIT)
    if last_rate is not None and host in last_rate:
        elapsed = time.time() - last_rate[host]
        if elapsed < limit:
            time.sleep(limit - elapsed)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if last_rate is not None:
                last_rate[host] = time.time()
            return resp.read()
    except urllib.error.HTTPError as e:
        logger.warning("HTTP %s em %s", e.code, url)
        raise
    except urllib.error.URLError as e:
        logger.warning("URL error em %s: %s", url, e.reason)
        raise


def _http_json(url: str, **kw) -> dict | list:
    """GET HTTP retornando JSON."""
    return json.loads(_http_get(url, **kw).decode("utf-8"))


def _hash_payload(raw: dict) -> str:
    """SHA-256 do payload bruto serializado (audit trail)."""
    return hashlib.sha256(
        json.dumps(raw, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()[:16]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalize_doi(doi: str | None) -> str | None:
    """Normaliza DOI para lowercase, remove prefixos `doi:` ou `https://doi.org/`."""
    if not doi:
        return None
    d = doi.strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:", "doi.org/"):
        if d.startswith(prefix):
            d = d[len(prefix):]
    return d.strip() or None


def _normalize_title(title: str) -> str:
    """Normaliza título para fingerprint: lowercase, sem acentos, sem pontuação, sem múltiplos espaços."""
    if not title:
        return ""
    nfkd = unicodedata.normalize("NFKD", title.lower())
    ascii_form = "".join(c for c in nfkd if not unicodedata.combining(c))
    no_punct = re.sub(r"[^a-z0-9\s]", " ", ascii_form)
    return re.sub(r"\s+", " ", no_punct).strip()


# ════════════════════════════════════════════════════════════════
# DEDUPLICAÇÃO
# ════════════════════════════════════════════════════════════════

def deduplicate(papers: list[Paper]) -> list[Paper]:
    """
    Remove duplicatas por DOI. Em conflito, mantém o registro mais completo.
    Fallback: título normalizado + ano.
    """
    by_doi: dict[str, Paper] = {}
    by_title_year: dict[tuple[str, int | None], Paper] = {}
    result: list[Paper] = []

    for p in papers:
        doi = _normalize_doi(p.doi)
        if doi:
            existing = by_doi.get(doi)
            if existing is None or p.completeness() > existing.completeness():
                by_doi[doi] = p
        else:
            key = (_normalize_title(p.title), p.year)
            existing = by_title_year.get(key)
            if existing is None or p.completeness() > existing.completeness():
                by_title_year[key] = p

    result.extend(by_doi.values())
    result.extend(by_title_year.values())

    # Ordena por ano desc, depois título
    result.sort(key=lambda p: (-(p.year or 0), (p.title or "").lower()))
    return result


# ════════════════════════════════════════════════════════════════
# EXPORTADORES
# ════════════════════════════════════════════════════════════════

def to_bibtex(papers: Iterable[Paper]) -> str:
    """Converte papers para BibTeX."""
    lines = []
    used_keys: set[str] = set()
    for p in papers:
        base_key = p.to_bibtex_key()
        key = base_key
        suffix = 1
        while key in used_keys:
            suffix += 1
            key = f"{base_key}{suffix}"
        used_keys.add(key)

        authors = " and ".join(p.authors) if p.authors else ""
        fields = [
            f"  title  = {{{p.title}}}",
            f"  author = {{{authors}}}",
        ]
        if p.year:
            fields.append(f"  year   = {{{p.year}}}")
        if p.journal:
            fields.append(f"  journal = {{{p.journal}}}")
        if p.doi:
            fields.append(f"  doi    = {{{p.doi}}}")
        if p.url:
            fields.append(f"  url    = {{{p.url}}}")
        if p.abstract and isinstance(p.abstract, str):
            fields.append(f"  abstract = {{{p.abstract[:2000]}}}")
        if p.keywords:
            fields.append(f"  keywords = {{{', '.join(p.keywords)}}}")
        if p.language:
            fields.append(f"  language = {{{p.language}}}")

        bib_type = "phdthesis" if p.document_type == "thesis" else "article"
        if p.source == "arxiv" or p.source == "biorxiv":
            bib_type = "misc"

        lines.append(f"@{bib_type}{{{key},")
        lines.append(",\n".join(fields))
        lines.append("}\n")

    return "\n".join(lines)


def to_csv(papers: Iterable[Paper], path: str | Path) -> None:
    """Salva papers em CSV (uma linha por paper, sem o campo `raw`)."""
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "title", "authors", "year", "source", "doi", "url",
            "journal", "keywords", "language", "document_type",
            "abstract", "retrieved_at", "raw_hash",
        ])
        for p in papers:
            writer.writerow([
                p.title,
                "; ".join(p.authors),
                p.year or "",
                p.source,
                p.doi or "",
                p.url or "",
                p.journal or "",
                "; ".join(p.keywords),
                p.language or "",
                p.document_type,
                (p.abstract or "")[:1000],
                p.retrieved_at,
                p.raw_hash,
            ])


# ════════════════════════════════════════════════════════════════
# ORQUESTRADOR DE BUSCA
# ════════════════════════════════════════════════════════════════

class MetaSearch:
    """
    Interface unificada para busca em múltiplas bases acadêmicas.
    """

    def __init__(self, sources: list[str] | None = None):
        """
        Args:
            sources: Lista de fontes a usar. Default: todas disponíveis.
        """
        if sources is None:
            sources = list(AVAILABLE_SOURCES)
        unknown = set(sources) - set(AVAILABLE_SOURCES)
        if unknown:
            raise ValueError(f"Fontes desconhecidas: {unknown}. Disponíveis: {AVAILABLE_SOURCES}")
        self.sources = sources
        self._last_rate: dict[str, float] = {}
        # Import tolerante: funciona com skill dir no sys.path
        # (`from meta_search import ...`) ou como pacote.
        try:
            from sources import (
                PubMed, SciELO, LILACS, BDTD, OpenAlex, ArXiv, BioRxiv
            )
        except ImportError:  # pragma: no cover
            from .sources import (  # type: ignore[no-redef]
                PubMed, SciELO, LILACS, BDTD, OpenAlex, ArXiv, BioRxiv
            )
        self._handlers = {
            "pubmed": PubMed(self._last_rate),
            "scielo": SciELO(self._last_rate),
            "lilacs": LILACS(self._last_rate),
            "bdtd": BDTD(self._last_rate),
            "openalex": OpenAlex(self._last_rate),
            "arxiv": ArXiv(self._last_rate),
            "biorxiv": BioRxiv(self._last_rate),
        }

    def search(
        self,
        query: str,
        sources: list[str] | None = None,
        year_range: tuple[int, int] | None = None,
        max_per_source: int = 50,
        language: str | None = None,
    ) -> list[Paper]:
        """
        Busca em paralelo nas fontes solicitadas e deduplica.

        Args:
            query: String de busca livre.
            sources: Subconjunto de fontes (default: todas configuradas).
            year_range: Tupla (ano_inicio, ano_fim) opcional.
            max_per_source: Limite por fonte.
            language: Filtro de idioma ('pt', 'en', 'es') — onde aplicável.

        Returns:
            Lista de Paper deduplicada, ordenada por ano desc.
        """
        sources = sources or self.sources
        logger.info("Busca: %r em %s (ano=%s)", query, sources, year_range)

        results: list[Paper] = []
        with ThreadPoolExecutor(max_workers=len(sources)) as pool:
            futures = {
                pool.submit(
                    self._handlers[s].search,
                    query=query,
                    year_range=year_range,
                    max_results=max_per_source,
                    language=language,
                ): s
                for s in sources
            }
            for f in as_completed(futures):
                source_name = futures[f]
                try:
                    papers = f.result()
                    logger.info("  %s: %d resultados", source_name, len(papers))
                    results.extend(papers)
                except Exception as e:
                    logger.error("  %s falhou: %s", source_name, e)

        return deduplicate(results)

    def get_by_doi(self, doi: str) -> Paper | None:
        """Busca um paper específico por DOI em todas as fontes."""
        doi = _normalize_doi(doi)
        if not doi:
            return None
        for name, handler in self._handlers.items():
            try:
                p = handler.get_by_doi(doi)
                if p:
                    return p
            except Exception as e:
                logger.warning("%s.get_by_doi falhou: %s", name, e)
        return None

    def export_bibtex(self, papers: list[Paper], path: str | Path) -> None:
        Path(path).write_text(to_bibtex(papers), encoding="utf-8")

    def export_csv(self, papers: list[Paper], path: str | Path) -> None:
        to_csv(papers, path)
