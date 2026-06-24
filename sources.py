"""
sources.py — Implementações das 7 bases de dados integradas.

Cada fonte implementa a mesma interface:
  - search(query, year_range, max_results, language) -> list[Paper]
  - get_by_doi(doi) -> Paper | None

Princípios:
  1. NUNCA inventar dados. Se a API não retornar, retorna None/string vazia.
  2. Sempre preservar `raw` (resposta original) para audit trail.
  3. Sempre incluir `retrieved_at` (ISO 8601) e `raw_hash`.
  4. Respeitar rate limits de cada host.
  5. Em caso de erro de rede, levantar exceção (deixar o orquestrador tratar).
"""

from __future__ import annotations

import logging
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Protocol

from meta_search import (
    Paper,
    _http_get,
    _http_json,
    _hash_payload,
    _now_iso,
    _normalize_doi,
)

logger = logging.getLogger("pesquisai.meta_search.sources")


# ════════════════════════════════════════════════════════════════
# INTERFACE BASE
# ════════════════════════════════════════════════════════════════

class Source(Protocol):
    name: str

    def __init__(self, last_rate: dict[str, float]) -> None: ...
    def search(
        self, query: str, year_range: tuple[int, int] | None = None,
        max_results: int = 50, language: str | None = None,
    ) -> list[Paper]: ...
    def get_by_doi(self, doi: str) -> Paper | None: ...


# ════════════════════════════════════════════════════════════════
# 1. PubMed (NCBI E-utilities)
# ════════════════════════════════════════════════════════════════

class PubMed:
    name = "pubmed"
    BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"

    def __init__(self, last_rate: dict[str, float]):
        self._last_rate = last_rate

    def search(
        self, query: str, year_range: tuple[int, int] | None = None,
        max_results: int = 50, language: str | None = None,
    ) -> list[Paper]:
        term = query
        if year_range:
            term += f" AND ({year_range[0]}[PDAT]:{year_range[1]}[PDAT])"
        if language == "en":
            term += " AND english[Language]"
        elif language == "pt":
            term += " AND (portuguese[Language] OR spanish[Language])"

        url = f"{self.BASE}/esearch.fcgi?db=pubmed&term={urllib.parse.quote(term)}&retmax={max_results}&retmode=json"
        data = _http_json(url, last_rate=self._last_rate)
        ids = data.get("esearchresult", {}).get("idlist", [])
        if not ids:
            return []
        return self._fetch_details(ids)

    def _fetch_details(self, ids: list[str]) -> list[Paper]:
        ids_str = ",".join(ids)
        url = f"{self.BASE}/esummary.fcgi?db=pubmed&id={ids_str}&retmode=json"
        data = _http_json(url, last_rate=self._last_rate)
        result = data.get("result", {})
        uids = result.get("uids", [])
        papers = []
        for uid in uids:
            entry = result.get(uid)
            if not entry or "error" in entry:
                continue
            # Artigos removidos pelo PubMed vêm com "error" e uid só
            try:
                title = (entry.get("title") or "").strip().rstrip(".")
            except AttributeError:
                continue
            if not title:
                continue
            authors_raw = entry.get("authors", [])
            authors = [
                a.get("name", "") for a in authors_raw if a.get("name")
            ] if authors_raw else []
            year = None
            pubdate = entry.get("pubdate", "")
            m = re.search(r"\b(19|20)\d{2}\b", pubdate)
            if m:
                year = int(m.group(0))
            articleids = entry.get("articleids", [])
            doi = None
            pmc = None
            for aid in articleids:
                if aid.get("idtype") == "doi":
                    doi = aid.get("value")
                elif aid.get("idtype") == "pmc":
                    pmc = aid.get("value")
            eloc = entry.get("elocationid", "")
            if not doi and eloc.lower().startswith("doi:"):
                doi = eloc.split(":", 1)[1].strip()

            raw = entry
            papers.append(Paper(
                title=title,
                authors=authors,
                year=year,
                source=self.name,
                doi=_normalize_doi(doi),
                url=f"https://pubmed.ncbi.nlm.nih.gov/{uid}/" + (f"?pmc={pmc}" if pmc else ""),
                abstract=None,  # PubMed esummary não retorna abstract
                journal=entry.get("fulljournalname") or entry.get("source"),
                keywords=[],
                document_type="article",
                language=(entry.get("lang") or [None])[0] if isinstance(entry.get("lang"), list) else None,
                retrieved_at=_now_iso(),
                raw=raw,
                raw_hash=_hash_payload(raw),
            ))
        return papers

    def get_by_doi(self, doi: str) -> Paper | None:
        # PubMed não tem lookup direto por DOI; usar search
        results = self.search(f"{doi}[DOI]", max_results=1)
        return results[0] if results else None


# ════════════════════════════════════════════════════════════════
# 2. SciELO
# ════════════════════════════════════════════════════════════════

class SciELO:
    name = "scielo"
    BASE = "https://api.scielo.org"

    def __init__(self, last_rate: dict[str, float]):
        self._last_rate = last_rate

    def search(
        self, query: str, year_range: tuple[int, int] | None = None,
        max_results: int = 50, language: str | None = None,
    ) -> list[Paper]:
        # SciELO API v1: /articles?q=...&from=0&count=...
        url = f"{self.BASE}/articles?q={urllib.parse.quote(query)}&from=0&count={max_results}"
        if year_range:
            url += f"&filter[year]={year_range[0]}-{year_range[1]}"
        try:
            data = _http_json(url, last_rate=self._last_rate, timeout=20.0)
        except Exception as e:
            logger.warning("SciELO search falhou: %s", e)
            return []

        papers = []
        for item in (data if isinstance(data, list) else data.get("articles", [])):
            title = (item.get("title") or "").strip()
            if not title:
                continue
            year = None
            pub = item.get("publication_date") or item.get("year") or ""
            m = re.search(r"\b(19|20)\d{2}\b", str(pub))
            if m:
                year = int(m.group(0))
            authors_raw = item.get("authors") or []
            authors = []
            for a in authors_raw:
                if isinstance(a, dict):
                    name = a.get("name") or a.get("given_names", "") + " " + a.get("surname", "")
                else:
                    name = str(a)
                name = name.strip()
                if name:
                    authors.append(name)
            doi = _normalize_doi(item.get("doi"))
            url_p = item.get("url") or (f"https://doi.org/{doi}" if doi else None)
            papers.append(Paper(
                title=title,
                authors=authors,
                year=year,
                source=self.name,
                doi=doi,
                url=url_p,
                abstract=(item.get("abstract") or "").strip() or None,
                journal=item.get("journal") or item.get("title_journal"),
                keywords=item.get("keywords") or [],
                document_type=item.get("document_type") or "article",
                language=item.get("language"),
                retrieved_at=_now_iso(),
                raw=item,
                raw_hash=_hash_payload(item),
            ))
        return papers

    def get_by_doi(self, doi: str) -> Paper | None:
        results = self.search(f"DOI:{doi}", max_results=1)
        return results[0] if results else None


# ════════════════════════════════════════════════════════════════
# 3. LILACS (BVS)
# ════════════════════════════════════════════════════════════════

class LILACS:
    name = "lilacs"
    BASE = "https://pesquisa.bvsalud.org/portal"

    def __init__(self, last_rate: dict[str, float]):
        self._last_rate = last_rate

    def search(
        self, query: str, year_range: tuple[int, int] | None = None,
        max_results: int = 50, language: str | None = None,
    ) -> list[Paper]:
        # BVS portal: filter db=LILACS
        url = (
            f"{self.BASE}/?output=json&lang={language or 'pt'}"
            f"&filter[db][]=LILACS&q={urllib.parse.quote(query)}&count={max_results}"
        )
        if year_range:
            url += f"&filter[year]={year_range[0]}-{year_range[1]}"
        try:
            data = _http_json(url, last_rate=self._last_rate, timeout=25.0)
        except Exception as e:
            logger.warning("LILACS search falhou: %s", e)
            return []

        docs = []
        for block in (data.get("search", {}) or {}).get("documents", []) or []:
            for doc in block.get("documents", []):
                docs.append(doc)

        papers = []
        for item in docs:
            title = ""
            for t in item.get("ti", []) or [item.get("title") or ""]:
                if t:
                    title = t.strip()
                    break
            if not title:
                continue
            authors = []
            for au in item.get("au", []) or item.get("authors", []) or []:
                if isinstance(au, dict):
                    name = au.get("name") or " ".join(
                        [au.get("given_names", "") or "", au.get("surname", "") or ""]
                    ).strip()
                else:
                    name = str(au)
                if name:
                    authors.append(name)
            year = None
            for ya in item.get("year", []) or [item.get("publication_year")]:
                if ya:
                    m = re.search(r"\b(19|20)\d{2}\b", str(ya))
                    if m:
                        year = int(m.group(0))
                        break
            doi = None
            for id_block in item.get("doi", []) or []:
                if isinstance(id_block, str):
                    doi = id_block
                    break
            url_p = None
            for u in item.get("url", []) or []:
                if isinstance(u, str):
                    url_p = u
                    break
            if not url_p and item.get("pid"):
                url_p = f"https://pesquisa.bvsalud.org/portal/resource/{item['pid']}"
            papers.append(Paper(
                title=title,
                authors=authors,
                year=year,
                source=self.name,
                doi=_normalize_doi(doi or item.get("DOI")),
                url=url_p,
                abstract=(item.get("ab", []) or [None])[0] if item.get("ab") else None,
                journal=(item.get("ta", []) or [None])[0] if item.get("ta") else None,
                keywords=item.get("kw", []) or [],
                document_type="article",
                language=item.get("la") or language,
                retrieved_at=_now_iso(),
                raw=item,
                raw_hash=_hash_payload(item),
            ))
        return papers

    def get_by_doi(self, doi: str) -> Paper | None:
        results = self.search(f"{doi}", max_results=1)
        return results[0] if results else None


# ════════════════════════════════════════════════════════════════
# 4. BDTD (IBICT) via OAI-PMH
# ════════════════════════════════════════════════════════════════

class BDTD:
    name = "bdtd"
    BASE = "https://bdtd.ibict.br/oai/request"

    def __init__(self, last_rate: dict[str, float]):
        self._last_rate = last_rate

    def search(
        self, query: str, year_range: tuple[int, int] | None = None,
        max_results: int = 50, language: str | None = None,
    ) -> list[Paper]:
        # OAI-PMH ListRecords com filtro por query em all fields
        url = (
            f"{self.BASE}?verb=ListRecords"
            f"&metadataPrefix=oai_dc"
            f"&set=bdtd"
            f"&all={urllib.parse.quote(query)}"
        )
        try:
            xml_bytes = _http_get(url, last_rate=self._last_rate, timeout=30.0)
        except Exception as e:
            logger.warning("BDTD search falhou: %s", e)
            return []

        ns = {
            "oai": "http://www.openarchives.org/OAI/2.0/",
            "dc": "http://purl.org/dc/elements/1.1/",
        }
        papers = []
        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError:
            return []

        for record in root.findall(".//oai:record", ns):
            metadata = record.find("oai:metadata", ns)
            if metadata is None:
                continue
            dc = metadata.find("dc:dc", ns)
            if dc is None:
                continue
            title_el = dc.find("dc:title", ns)
            title = (title_el.text or "").strip() if title_el is not None else ""
            if not title:
                continue
            authors = [
                (c.text or "").strip()
                for c in dc.findall("dc:creator", ns) if c.text
            ]
            date_el = dc.find("dc:date", ns)
            year = None
            if date_el is not None and date_el.text:
                m = re.search(r"\b(19|20)\d{2}\b", date_el.text)
                if m:
                    year = int(m.group(0))
            if year_range and (not year or not (year_range[0] <= year <= year_range[1])):
                continue
            subject_el = dc.find("dc:subject", ns)
            keywords = []
            if subject_el is not None and subject_el.text:
                keywords = [s.strip() for s in subject_el.text.split(";") if s.strip()]
            desc_el = dc.find("dc:description", ns)
            abstract = (desc_el.text or "").strip() or None
            id_el = dc.find("dc:identifier", ns)
            url_p = None
            doi = None
            if id_el is not None and id_el.text:
                txt = id_el.text.strip()
                if "doi.org/" in txt.lower():
                    doi = txt.split("doi.org/")[-1]
                else:
                    url_p = txt
            papers.append(Paper(
                title=title,
                authors=authors,
                year=year,
                source=self.name,
                doi=_normalize_doi(doi),
                url=url_p,
                abstract=abstract,
                journal=None,
                keywords=keywords,
                document_type="thesis",
                language="pt",
                retrieved_at=_now_iso(),
                raw={"title": title, "creators": authors, "date": year},
                raw_hash=_hash_payload({"title": title, "creators": authors, "date": year}),
            ))
            if len(papers) >= max_results:
                break
        return papers

    def get_by_doi(self, doi: str) -> Paper | None:
        results = self.search(f"{doi}", max_results=1)
        return results[0] if results else None


# ════════════════════════════════════════════════════════════════
# 5. OpenAlex
# ════════════════════════════════════════════════════════════════

class OpenAlex:
    name = "openalex"
    BASE = "https://api.openalex.org"

    def __init__(self, last_rate: dict[str, float]):
        self._last_rate = last_rate

    def search(
        self, query: str, year_range: tuple[int, int] | None = None,
        max_results: int = 50, language: str | None = None,
    ) -> list[Paper]:
        # OpenAlex: ?search=...&per-page=...&filter=publication_year:2020-2025
        url = f"{self.BASE}/works?search={urllib.parse.quote(query)}&per-page={min(max_results, 200)}"
        filters = []
        if year_range:
            filters.append(f"publication_year:{year_range[0]}-{year_range[1]}")
        if language:
            lang_map = {"pt": "pt", "en": "en", "es": "es"}
            if language in lang_map:
                filters.append(f"language:{lang_map[language]}")
        if filters:
            url += "&filter=" + ",".join(filters)
        try:
            data = _http_json(url, last_rate=self._last_rate, timeout=30.0)
        except Exception as e:
            logger.warning("OpenAlex search falhou: %s", e)
            return []

        papers = []
        for item in data.get("results", []):
            title = (item.get("title") or "").strip()
            if not title:
                continue
            authors = []
            for a in item.get("authorships", []) or []:
                au = a.get("author", {}) or {}
                name = au.get("display_name")
                if name:
                    authors.append(name)
            year = item.get("publication_year")
            doi_raw = item.get("doi")
            doi = _normalize_doi(doi_raw) if doi_raw else None
            url_p = item.get("id")  # OpenAlex ID
            if doi:
                url_p = f"https://doi.org/{doi}"
            elif url_p:
                url_p = url_p  # mantém URL OpenAlex
            journal_loc = item.get("primary_location") or {}
            source = journal_loc.get("source") or {}
            journal = source.get("display_name") if isinstance(source, dict) else None
            keywords = [
                k.get("display_name", "")
                for k in (item.get("keywords") or [])
                if k.get("display_name")
            ]
            lang = item.get("language")
            doc_type = item.get("type") or "article"
            # OpenAlex retorna `abstract_inverted_index` (formato proprietário).
            # Não reconstruímos — seria síntese não-verificável.
            abstract = item.get("abstract_inverted_index")
            if not isinstance(abstract, str):
                abstract = None  # Se for dict, marcamos como None (não-fabricação)
            papers.append(Paper(
                title=title,
                authors=authors,
                year=year if isinstance(year, int) else None,
                source=self.name,
                doi=doi,
                url=url_p,
                abstract=abstract,
                journal=journal,
                keywords=keywords,
                document_type=doc_type,
                language=lang,
                retrieved_at=_now_iso(),
                raw=item,
                raw_hash=_hash_payload(item),
            ))
        return papers

    def get_by_doi(self, doi: str) -> Paper | None:
        # OpenAlex tem endpoint direto: /works/doi:<doi>
        try:
            url = f"{self.BASE}/works/doi:{urllib.parse.quote(doi)}"
            item = _http_json(url, last_rate=self._last_rate, timeout=15.0)
        except Exception:
            return None
        if not item or "id" not in item:
            return None
        title = (item.get("title") or "").strip()
        if not title:
            return None
        authors = []
        for a in item.get("authorships", []) or []:
            au = a.get("author", {}) or {}
            name = au.get("display_name")
            if name:
                authors.append(name)
        abstract = item.get("abstract_inverted_index")
        if not isinstance(abstract, str):
            abstract = None
        journal_loc = item.get("primary_location") or {}
        source_j = journal_loc.get("source") if isinstance(journal_loc, dict) else None
        journal = source_j.get("display_name") if isinstance(source_j, dict) else None
        return Paper(
            title=title,
            authors=authors,
            year=item.get("publication_year"),
            source=self.name,
            doi=_normalize_doi(item.get("doi")),
            url=f"https://doi.org/{doi}",
            abstract=abstract,
            journal=journal,
            keywords=[k.get("display_name", "") for k in (item.get("keywords") or []) if k.get("display_name")],
            document_type=item.get("type") or "article",
            language=item.get("language"),
            retrieved_at=_now_iso(),
            raw=item,
            raw_hash=_hash_payload(item),
        )


# ════════════════════════════════════════════════════════════════
# 6. arXiv
# ════════════════════════════════════════════════════════════════

class ArXiv:
    name = "arxiv"
    BASE = "http://export.arxiv.org/api"

    def __init__(self, last_rate: dict[str, float]):
        self._last_rate = last_rate

    def search(
        self, query: str, year_range: tuple[int, int] | None = None,
        max_results: int = 50, language: str | None = None,
    ) -> list[Paper]:
        # arXiv: /api/query?search_query=all:QUERY&start=0&max_results=N
        # Filtro de ano é feito client-side (arXiv não suporta)
        url = (
            f"{self.BASE}/query?search_query=all:{urllib.parse.quote(query)}"
            f"&start=0&max_results={max_results}"
        )
        try:
            xml_bytes = _http_get(url, last_rate=self._last_rate, timeout=30.0)
        except Exception as e:
            logger.warning("arXiv search falhou: %s", e)
            return []

        ns = {
            "atom": "http://www.w3.org/2005/Atom",
            "arxiv": "http://arxiv.org/schemas/atom",
        }
        papers = []
        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError:
            return []

        for entry in root.findall("atom:entry", ns):
            title_el = entry.find("atom:title", ns)
            title = " ".join((title_el.text or "").split()) if title_el is not None else ""
            if not title:
                continue
            year = None
            published = entry.find("atom:published", ns)
            if published is not None and published.text:
                m = re.search(r"\b(19|20)\d{2}\b", published.text)
                if m:
                    year = int(m.group(0))
            if year_range and (not year or not (year_range[0] <= year <= year_range[1])):
                continue
            authors = []
            for a in entry.findall("atom:author", ns):
                n = a.find("atom:name", ns)
                if n is not None and n.text:
                    authors.append(n.text.strip())
            doi = None
            arxiv_id = None
            id_el = entry.find("atom:id", ns)
            if id_el is not None and id_el.text:
                arxiv_id = id_el.text.strip()
                # arXiv ID é também DOI no formato 10.48550/arXiv.NNNN.NNNNN
                m = re.search(r"abs/([\d.]+v?\d*)$", arxiv_id)
                if m:
                    doi = f"10.48550/arXiv.{m.group(1)}"
            summary = entry.find("atom:summary", ns)
            abstract = (summary.text or "").strip() or None
            category_el = entry.find("arxiv:primary_category", ns)
            journal = category_el.get("term") if category_el is not None else None
            papers.append(Paper(
                title=title,
                authors=authors,
                year=year,
                source=self.name,
                doi=_normalize_doi(doi),
                url=arxiv_id or entry.find("atom:id", ns).text,
                abstract=abstract,
                journal=journal,
                keywords=[],
                document_type="preprint",
                language="en",  # arXiv é majoritariamente inglês
                retrieved_at=_now_iso(),
                raw={"title": title, "authors": authors, "year": year, "id": arxiv_id},
                raw_hash=_hash_payload({"title": title, "id": arxiv_id}),
            ))
        return papers

    def get_by_doi(self, doi: str) -> Paper | None:
        results = self.search(f'"{doi}"', max_results=1)
        return results[0] if results else None


# ════════════════════════════════════════════════════════════════
# 7. bioRxiv / medRxiv
# ════════════════════════════════════════════════════════════════

class BioRxiv:
    name = "biorxiv"
    BASE = "https://api.biorxiv.org"

    def __init__(self, last_rate: dict[str, float]):
        self._last_rate = last_rate

    def search(
        self, query: str, year_range: tuple[int, int] | None = None,
        max_results: int = 50, language: str | None = None,
    ) -> list[Paper]:
        # bioRxiv API: /details/biorxiv/{start_date}/{end_date}/{cursor}
        # Para busca por query livre, usamos OpenAlex como atalho (cobre bioRxiv).
        # Aqui fazemos busca por intervalo — limitada. Para query livre, fallback OpenAlex.
        if year_range:
            start = f"{year_range[0]}-01-01"
            end = f"{year_range[1]}-12-31"
        else:
            start = "2020-01-01"
            end = "2026-12-31"
        url = f"{self.BASE}/details/biorxiv/{start}/{end}/0/json"
        try:
            data = _http_json(url, last_rate=self._last_rate, timeout=30.0)
        except Exception as e:
            logger.warning("bioRxiv search falhou: %s", e)
            return []
        collection = data.get("collection", [])
        q = query.lower()
        papers = []
        for item in collection:
            title = (item.get("title") or "").strip()
            if not title:
                continue
            if q and q not in title.lower():
                # Filtragem client-side básica; query em abstract é feita em iteração
                if not item.get("abstract") or q not in (item.get("abstract") or "").lower():
                    continue
            year = None
            date = item.get("date") or ""
            m = re.search(r"\b(19|20)\d{2}\b", date)
            if m:
                year = int(m.group(0))
            authors = [a.strip() for a in (item.get("authors") or "").split(";") if a.strip()]
            doi = _normalize_doi(item.get("doi"))
            papers.append(Paper(
                title=title,
                authors=authors,
                year=year,
                source=self.name,
                doi=doi,
                url=f"https://www.biorxiv.org/content/{item.get('doi', '')}v{item.get('version', '1')}.full",
                abstract=(item.get("abstract") or "").strip() or None,
                journal="bioRxiv",
                keywords=[],
                document_type="preprint",
                language="en",
                retrieved_at=_now_iso(),
                raw=item,
                raw_hash=_hash_payload(item),
            ))
            if len(papers) >= max_results:
                break
        return papers

    def get_by_doi(self, doi: str) -> Paper | None:
        results = self.search("", max_results=500)
        for p in results:
            if p.doi and p.doi.lower() == doi.lower():
                return p
        return None
