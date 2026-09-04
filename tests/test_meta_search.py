"""
Testes da skill meta-search-br.

Foco: INTEGRIDADE (anti-fabricação) e deduplicação.
Conexão com APIs reais é mockada para garantir reprodutibilidade.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Adiciona o diretório da skill ao path para imports relativos
SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_DIR))

from meta_search import (  # noqa: E402
    Paper,
    _hash_payload,
    _normalize_doi,
    _normalize_title,
    deduplicate,
    to_bibtex,
    to_csv,
)
from sources import PubMed, SciELO, OpenAlex, ArXiv  # noqa: E402


# ── Fixtures ────────────────────────────────────────────────

def make_paper(**kwargs) -> Paper:
    """Helper para criar Paper com defaults válidos."""
    defaults = {
        "title": "Default Title",
        "authors": ["Silva J"],
        "year": 2024,
        "source": "openalex",
        "doi": None,
        "url": None,
        "abstract": "Default abstract",
        "journal": "J Test",
        "keywords": ["kw1"],
        "document_type": "article",
        "language": "en",
        "retrieved_at": "2026-06-16T00:00:00+00:00",
        "raw": {"x": 1},
        "raw_hash": "abc123",
    }
    defaults.update(kwargs)
    return Paper(**defaults)


# ════════════════════════════════════════════════════════════
# TESTES DE INTEGRIDADE (ANTI-FABRICAÇÃO)
# ════════════════════════════════════════════════════════════

class TestNoFabrication:
    """Garante que nenhum dado é inventado em qualquer ponto."""

    def test_paper_com_abstract_none_nao_e_preenchido(self):
        """Se abstract=None na entrada, deve permanecer None na saída."""
        p = make_paper(abstract=None)
        d = p.__dict__.copy()
        assert d["abstract"] is None

    def test_doi_none_nao_e_inventado(self):
        """DOI ausente deve permanecer None."""
        p = make_paper(doi=None, url="https://exemplo.com/sem-doi")
        assert p.doi is None

    def test_year_none_nao_e_substituido_por_ano_atual(self):
        p = make_paper(year=None)
        assert p.year is None

    def test_authors_vazio_nao_e_preenchido(self):
        p = make_paper(authors=[])
        assert p.authors == []


# ════════════════════════════════════════════════════════════
# TESTES DE NORMALIZAÇÃO
# ════════════════════════════════════════════════════════════

class TestNormalization:
    def test_normalize_doi_remove_prefixos(self):
        assert _normalize_doi("https://doi.org/10.1234/abc") == "10.1234/abc"
        assert _normalize_doi("doi:10.1234/abc") == "10.1234/abc"
        assert _normalize_doi("DOI.ORG/10.1234/abc") == "10.1234/abc"
        assert _normalize_doi("  10.1234/abc  ") == "10.1234/abc"

    def test_normalize_doi_none_e_string_vazia(self):
        assert _normalize_doi(None) is None
        assert _normalize_doi("") is None
        assert _normalize_doi("   ") is None

    def test_normalize_title_remove_acentos_e_pontuacao(self):
        assert _normalize_title("Saúde Pública: Análise Comparada!") == "saude publica analise comparada"
        assert _normalize_title("DENGUE — uma revisão") == "dengue uma revisao"
        assert _normalize_title("Café & Covid-19") == "cafe covid 19"

    def test_normalize_title_vazio(self):
        assert _normalize_title("") == ""
        assert _normalize_title(None) == ""


# ════════════════════════════════════════════════════════════
# TESTES DE DEDUPLICAÇÃO
# ════════════════════════════════════════════════════════════

class TestDeduplication:
    def test_deduplica_por_doi_exato(self):
        p1 = make_paper(
            title="Mesma", doi="10.1234/AAA", journal="A",
            url=None, keywords=[],  # explícito: menos campos
        )
        p2 = make_paper(
            title="Outra versão do mesmo", doi="10.1234/aaa",
            journal="B mais completo", abstract="resumo completo",
            url="https://doi.org/10.1234/aaa",  # +1 campo
        )
        resultado = deduplicate([p1, p2])
        assert len(resultado) == 1
        # Deve manter o mais completo (p2)
        assert resultado[0].journal == "B mais completo"
        assert resultado[0].abstract == "resumo completo"
        assert resultado[0].url == "https://doi.org/10.1234/aaa"

    def test_deduplica_por_doi_case_insensitive(self):
        p1 = make_paper(doi="10.1234/AbC")
        p2 = make_paper(doi="10.1234/aBc")
        assert len(deduplicate([p1, p2])) == 1

    def test_deduplica_por_titulo_ano_quando_sem_doi(self):
        p1 = make_paper(
            title="Saúde Pública no Brasil", year=2023, doi=None, journal="A",
            url=None, abstract=None, keywords=[],
        )
        p2 = make_paper(
            title="Saúde Pública no Brasil", year=2023, doi=None,
            journal="B completo", abstract="abs", url="https://exemplo.com",
        )
        assert len(deduplicate([p1, p2])) == 1
        assert deduplicate([p1, p2])[0].journal == "B completo"

    def test_deduplica_por_titulo_normalizado(self):
        p1 = make_paper(title="Saúde Pública", year=2023, doi=None)
        p2 = make_paper(title="saude publica", year=2023, doi=None)
        assert len(deduplicate([p1, p2])) == 1

    def test_mantem_papers_com_dois_diferentes(self):
        p1 = make_paper(doi="10.1234/AAA")
        p2 = make_paper(doi="10.1234/BBB")
        assert len(deduplicate([p1, p2])) == 2

    def test_ordenacao_por_ano_desc(self):
        p1 = make_paper(title="Z", year=2020)
        p2 = make_paper(title="A", year=2024)
        p3 = make_paper(title="M", year=2022)
        resultado = deduplicate([p1, p2, p3])
        assert [p.year for p in resultado] == [2024, 2022, 2020]

    def test_papers_sem_ano_vem_por_ultimo(self):
        p1 = make_paper(title="B", year=2020)
        p2 = make_paper(title="A", year=None)
        resultado = deduplicate([p1, p2])
        assert resultado[0].title == "B"
        assert resultado[1].title == "A"


# ════════════════════════════════════════════════════════════
# TESTES DE EXPORTAÇÃO
# ════════════════════════════════════════════════════════════

class TestExport:
    def test_to_bibtex_campos_basicos(self):
        p = make_paper(
            title="Teste de Paper",
            authors=["Silva J", "Costa M"],
            year=2024,
            doi="10.1234/test",
            journal="Revista X",
        )
        bib = to_bibtex([p])
        assert "@article{" in bib
        # Aceita tanto "title = {X}" quanto "title  = {X}" (alinhamento visual)
        assert re.search(r"title\s+=\s+\{Teste de Paper\}", bib)
        assert re.search(r"author\s+=\s+\{Silva J and Costa M\}", bib)
        assert "year" in bib and "2024" in bib
        assert "doi" in bib and "10.1234/test" in bib
        assert "journal" in bib and "Revista X" in bib

    def test_to_bibtex_thesis_usa_phdthesis(self):
        p = make_paper(document_type="thesis")
        bib = to_bibtex([p])
        assert "@phdthesis{" in bib

    def test_to_bibtex_preprint_usa_misc(self):
        p = make_paper(source="arxiv")
        bib = to_bibtex([p])
        assert "@misc{" in bib

    def test_to_bibtex_chaves_duplicadas_ganham_sufixo(self):
        p1 = make_paper(title="Same Title", authors=["Silva"], year=2024)
        p2 = make_paper(title="Same Title", authors=["Silva"], year=2024)
        bib = to_bibtex([p1, p2])
        assert bib.count("@article{") == 2
        # As chaves devem ser diferentes
        import re
        chaves = re.findall(r"@\w+\{(\w+),", bib)
        assert len(set(chaves)) == 2

    def test_to_bibtex_trunca_abstract_longo(self):
        p = make_paper(abstract="x" * 5000)
        bib = to_bibtex([p])
        # Abstract deve estar truncado a ~2000 chars
        assert "x" * 2000 in bib
        assert "x" * 5000 not in bib

    def test_to_csv_escreve_arquivo_valido(self, tmp_path):
        p1 = make_paper(title="Paper 1", year=2024, doi="10.1/aaa")
        p2 = make_paper(title="Paper 2", year=2023)
        out = tmp_path / "papers.csv"
        to_csv([p1, p2], out)
        assert out.exists()
        with out.open() as f:
            content = f.read()
        assert "Paper 1" in content
        assert "Paper 2" in content
        assert "10.1/aaa" in content
        assert "title" in content.split("\n")[0]  # header


# ════════════════════════════════════════════════════════════
# TESTES DE COMPORTAMENTO DAS FONTES (COM MOCKS)
# ════════════════════════════════════════════════════════════

class TestPubMed:
    """Testa comportamento do PubMed sem fazer requisição real."""

    def setup_method(self):
        self.pubmed = PubMed({})

    def test_search_retorna_lista_vazia_quando_api_retorna_zero(self):
        fake_response = {"esearchresult": {"idlist": []}}
        with patch("sources._http_json", return_value=fake_response):
            result = self.pubmed.search("xyz não existe")
        assert result == []

    def test_search_ignora_entrada_com_erro_no_esummary(self):
        # esearch retorna IDs
        with patch("sources._http_json") as mock_http:
            mock_http.side_effect = [
                {"esearchresult": {"idlist": ["12345"]}},
                {"result": {"uids": ["12345"], "12345": {"error": "not found"}}},
            ]
            result = self.pubmed.search("qualquer coisa")
        assert result == []

    def test_search_constroi_query_com_ano_e_idioma(self):
        with patch("sources._http_json") as mock_http:
            mock_http.return_value = {"esearchresult": {"idlist": []}}
            self.pubmed.search(
                "cancer", year_range=(2020, 2024), language="en", max_results=10
            )
            called_url = mock_http.call_args[0][0]
            # urllib.parse.quote codifica [ ] — verificar via URL-decoded
            from urllib.parse import unquote
            decoded = unquote(called_url)
            assert "2020[PDAT]" in decoded
            assert "2024[PDAT]" in decoded
            assert "english[Language]" in decoded
            assert "retmax=10" in decoded

    def test_search_marca_url_com_pmc(self):
        with patch("sources._http_json") as mock_http:
            mock_http.side_effect = [
                {"esearchresult": {"idlist": ["99999"]}},
                {
                    "result": {
                        "uids": ["99999"],
                        "99999": {
                            "title": "X",
                            "authors": [{"name": "Silva J"}],
                            "pubdate": "2024",
                            "articleids": [
                                {"idtype": "doi", "value": "10.1/abc"},
                                {"idtype": "pmc", "value": "PMC12345"},
                            ],
                            "fulljournalname": "J Test",
                            "lang": ["eng"],
                        },
                    }
                },
            ]
            result = self.pubmed.search("test", max_results=1)
        assert len(result) == 1
        assert "pmc=PMC12345" in result[0].url

    def test_get_by_doi_usa_query_com_prefixo_doi(self):
        with patch("sources._http_json") as mock_http:
            mock_http.return_value = {"esearchresult": {"idlist": []}}
            self.pubmed.get_by_doi("10.1234/abc")
            called_url = mock_http.call_args[0][0]
            from urllib.parse import unquote
            assert "10.1234/abc[DOI]" in unquote(called_url)


class TestOpenAlex:
    def setup_method(self):
        self.oa = OpenAlex({})

    def test_search_trata_resposta_vazia(self):
        with patch("sources._http_json", return_value={"results": []}):
            result = self.oa.search("qualquer")
        assert result == []

    def test_search_constroi_filtro_de_ano_e_idioma(self):
        with patch("sources._http_json") as mock_http:
            mock_http.return_value = {"results": []}
            self.oa.search("x", year_range=(2020, 2024), language="pt")
            url = mock_http.call_args[0][0]
            assert "publication_year:2020-2024" in url
            assert "language:pt" in url

    def test_search_respeita_max_results(self):
        with patch("sources._http_json") as mock_http:
            mock_http.return_value = {"results": []}
            self.oa.search("x", max_results=42)
            url = mock_http.call_args[0][0]
            assert "per-page=42" in url

    def test_get_by_doi_retorna_none_se_404(self):
        with patch("sources._http_json", side_effect=Exception("404")):
            assert self.oa.get_by_doi("10.1234/nao-existe") is None

    def test_get_by_doi_constroi_url_correta(self):
        with patch("sources._http_json") as mock_http:
            mock_http.return_value = {
                "id": "W123",
                "title": "Test",
                "doi": "10.1234/abc",
                "publication_year": 2024,
                "authorships": [],
            }
            result = self.oa.get_by_doi("10.1234/abc")
        assert result is not None
        assert result.url == "https://doi.org/10.1234/abc"
        called_url = mock_http.call_args[0][0]
        assert "works/doi:10.1234/abc" in called_url


class TestArXiv:
    def setup_method(self):
        self.arxiv = ArXiv({})

    def test_search_trata_xml_invalido(self):
        with patch("sources._http_get", return_value=b"<invalid"):
            result = self.arxiv.search("x")
        assert result == []

    def test_search_trata_xml_vazio(self):
        with patch("sources._http_get", return_value=b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>'):
            result = self.arxiv.search("x")
        assert result == []

    def test_search_constroi_doi_a_partir_do_arxiv_id(self):
        fake_xml = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2401.12345v1</id>
    <title>Test Paper</title>
    <summary>An abstract.</summary>
    <published>2024-01-15T00:00:00Z</published>
    <author><name>Silva J</name></author>
    <arxiv:primary_category term="cs.LG"/>
  </entry>
</feed>"""
        with patch("sources._http_get", return_value=fake_xml.encode()):
            result = self.arxiv.search("test")
        assert len(result) == 1
        # DOI é normalizado para lowercase pelo _normalize_doi
        assert result[0].doi == "10.48550/arxiv.2401.12345v1"
        assert result[0].year == 2024
        assert result[0].document_type == "preprint"


class TestSciELO:
    def setup_method(self):
        self.scielo = SciELO({})

    def test_search_retorna_vazio_em_erro_de_rede(self):
        with patch("sources._http_json", side_effect=Exception("timeout")):
            result = self.scielo.search("x")
        assert result == []

    def test_search_aceita_formato_lista_direta(self):
        # SciELO pode retornar lista ou dict
        with patch("sources._http_json", return_value=[
            {
                "title": "Artigo SciELO",
                "authors": [{"name": "Costa M"}],
                "publication_date": "2023-05-10",
                "doi": "10.1590/S0102-311X2023000100001",
                "url": "https://www.scielo.br/scielo.php?script=sci_arttext&pid=S0102-311X2023000100001",
                "abstract": "Resumo do artigo.",
                "journal": "Cadernos de Saúde Pública",
            }
        ]):
            result = self.scielo.search("dengue", max_results=10)
        assert len(result) == 1
        assert result[0].doi == "10.1590/s0102-311x2023000100001"
        assert result[0].year == 2023
        assert "Cadernos" in result[0].journal


# ════════════════════════════════════════════════════════════
# TESTES DE AUDIT TRAIL
# ════════════════════════════════════════════════════════════

class TestAuditTrail:
    def test_raw_hash_e_deterministico(self):
        raw = {"a": 1, "b": 2}
        h1 = _hash_payload(raw)
        h2 = _hash_payload(raw)
        assert h1 == h2
        assert len(h1) == 16

    def test_raw_hash_muda_quando_dado_muda(self):
        h1 = _hash_payload({"a": 1})
        h2 = _hash_payload({"a": 2})
        assert h1 != h2

    def test_paper_contem_retrieved_at_iso8601(self):
        p = make_paper()
        assert "T" in p.retrieved_at
        assert p.retrieved_at.endswith("+00:00") or p.retrieved_at.endswith("Z")

    def test_paper_contem_raw_e_hash(self):
        p = make_paper(raw={"data": "original"})
        assert p.raw == {"data": "original"}
        assert p.raw_hash


# ════════════════════════════════════════════════════════════
# TESTES DAS CORREÇÕES (hosts reais, paginação, rate-limit)
# ════════════════════════════════════════════════════════════

class TestSourcesReais:
    def test_scielo_base_nao_e_nxdomain(self):
        from sources import SciELO
        assert SciELO.BASE == "https://search.scielo.org"
        assert "api.scielo.org" not in SciELO.BASE

    def test_bdtd_nao_usa_oai_morto(self):
        import sources as S
        import inspect
        src = inspect.getsource(S.BDTD.search)
        assert "bdtd.ibict.br/oai" not in src
        assert "type:dissertation" in src

    def test_bdtd_retorna_proveniencia_honesta(self):
        from sources import BDTD
        fake = {"results": [{
            "title": "Tese X", "publication_year": 2022,
            "authorships": [{"author": {"display_name": "Silva A"}}],
            "doi": "https://doi.org/10.0000/tese",
            "id": "https://openalex.org/W1", "type": "dissertation",
            "language": "pt",
            "primary_location": {"source": {"display_name": "Repositório Y"}},
            "keywords": [],
        }]}
        with patch("sources._http_json", return_value=fake):
            ps = BDTD({}).search("dengue", max_results=5)
        assert len(ps) == 1
        assert ps[0].source == "openalex"  # proveniência verdadeira
        assert ps[0].document_type == "thesis"

    def test_biorxiv_pagina_ate_preencher(self):
        from sources import BioRxiv
        page1 = {"collection": [
            {"title": "Outros tema", "date": "2024-01-01", "authors": "A; B",
             "doi": "10.1101/1", "version": "1", "abstract": "x"},
        ], "count": 100}
        page2 = {"collection": [
            {"title": "Dengue spike", "date": "2024-02-01", "authors": "C",
             "doi": "10.1101/2", "version": "1", "abstract": "y"},
        ], "count": 100}
        with patch("sources._http_json", side_effect=[page1, page2]):
            ps = BioRxiv({}).search("dengue", max_results=1)
        assert len(ps) == 1
        assert "Dengue" in ps[0].title


class TestRateLimitPorHost:
    def test_throttle_por_host_nao_por_url(self):
        import meta_search as MS

        chamadas = []

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"{}"

        def fake_urlopen(req, timeout=None):
            chamadas.append(req.full_url)
            return Resp()

        sleeps = []
        lr: dict = {}
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            with patch("meta_search.time.sleep", side_effect=lambda s: sleeps.append(s)):
                MS._http_get("https://api.openalex.org/works?x=1", last_rate=lr)
                MS._http_get("https://api.openalex.org/works?x=2", last_rate=lr)
        assert len(chamadas) == 2
        assert len(sleeps) == 1  # 2a chamada ao mesmo host sofreu throttle
        assert "api.openalex.org" in lr  # chave = host, não URL
