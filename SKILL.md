---
name: meta-search-br
description: Busca unificada em 7 bases acadêmicas (PubMed, SciELO, LILACS, BDTD, OpenAlex, arXiv, bioRxiv/medRxiv) com deduplicação por DOI e export BibTeX/CSV. Use SEMPRE que o usuário precisar de revisão de literatura, artigos para TCC/dissertação/tese, mapa bibliométrico, quem-citou-um-paper, teses brasileiras ou cruzamento multi-base. Nunca inventa referências — só retorna o que as APIs oficiais responderem.
---

# skill-meta-search-br

> Busca unificada em **7 bases de dados acadêmicas** com deduplicação automática por DOI e export BibTeX/CSV.
> Foco em **dados brasileiros** (SciELO, LILACS, BDTD) + cobertura global (PubMed, OpenAlex, arXiv, bioRxiv/medRxiv).

## Quando usar

Ative esta skill SEMPRE que o usuário precisar:

- Fazer uma **revisão de literatura** (sistemática, integrativa, narrativa, scoping)
- Buscar artigos para um **projeto de TCC, dissertação ou tese**
- Construir um **mapa bibliométrico** de uma área
- Verificar **quem citou** um paper específico
- Encontrar **teses e dissertações brasileiras** sobre um tema
- Cruzar resultados de **múltiplas bases** automaticamente

## Quando NÃO usar

- Para dados quantitativos do IBGE/DataSUS → use `ibge-br` ou `opendatasus`
- Para análise qualitativa de conteúdo → use `qualitativa`
- Para minerar texto de um PDF já em mãos → use `literature-review` ou `citation-management`

## Bases integradas

| Base | Conteúdo | Cobertura | API | Status |
|---|---|---|---|---|
| **PubMed** | Literatura biomédica | Global | NCBI E-utilities | ✅ Confiável |
| **SciELO** | Periódicos brasileiros/Ibero-Americanos | Brasil + região | search.scielo.org | ⚠️ Best-effort (WAF bloqueia robôs; usar portal) |
| **LILACS** | Literatura latino-americana em saúde | LATAM | BVS API | ⚠️ Best-effort |
| **BDTD** | Teses e dissertações brasileiras (via índice OpenAlex — OAI desativado) | Brasil | OpenAlex `type:dissertation` | ⚠️ Best-effort (registros com `source=openalex`) |
| **OpenAlex** | Catálogo scholarly (210M papers) | Global | api.openalex.org | ✅ Confiável |
| **arXiv** | Preprints STEM | Global | export.arxiv.org | ✅ Confiável |
| **bioRxiv/medRxiv** | Preprints bio/medicina | Global | api.biorxiv.org | ✅ Confiável |

## Princípio de Integridade Científica (INEGOCIÁVEL)

> Esta skill **NUNCA** inventa, completa ou infere dados bibliográficos. Se um campo não
> estiver presente na resposta da API, o campo fica `None` ou string vazia. Se a busca
> retornar 0 resultados, retorna lista vazia — nunca simula.
>
> Todo registro retornado contém:
> - **DOI** ou **URL** verificável
> - **Timestamp de retrieval** (ISO 8601)
> - **Hash do payload bruto** (audit trail)
> - **Source** de origem

## Instalação

A skill usa apenas bibliotecas padrão Python 3.10+ (`urllib`, `xml.etree`, `json`, `csv`).
Nenhuma instalação adicional necessária. Opcional:

```bash
pip install biopython  # alternativa ao urllib para PubMed
```

## Uso

### Interface de alto nível (recomendada)

Execute a partir do diretório da skill (ou adicione-o ao `sys.path`):

```python
import sys
sys.path.insert(0, "/home/gustavo/.agents/skills/meta-search-br")  # ajuste o caminho
from meta_search import MetaSearch

ms = MetaSearch()

# Busca simples
papers = ms.search("dengue Brasil", year_range=(2020, 2025), max_per_source=50)

# Busca em bases específicas
papers = ms.search(
    "machine learning radiologia",
    sources=["pubmed", "arxiv", "biorxiv"],
    max_per_source=100,
    language="pt",  # opcional
)

# Por DOI
paper = ms.get_by_doi("10.1590/S0102-311X2021000100001")

# Export
ms.export_bibtex(papers, "revisao.bib")
ms.export_csv(papers, "revisao.csv")
```

### Interface programática (por base)

```python
from meta_search import MetaSearch
from sources import PubMed, SciELO, OpenAlex

# PubMed
pubmed = PubMed()
ids = pubmed.search("dengue vaccine", max_results=20)
papers = pubmed.fetch_details(ids)

# SciELO
scielo = SciELO()
papers = scielo.search("saúde pública", year_from=2020)

# OpenAlex
oa = OpenAlex()
papers = oa.search("climate change brazil", max_results=100)
```

## Saída: data model

```python
@dataclass
class Paper:
    title: str                # OBRIGATÓRIO — não pode ser None
    authors: list[str]        # Pode ser [] se não informado pela API
    year: int | None
    source: str               # 'pubmed', 'scielo', etc.
    doi: str | None           # Chave de deduplicação primária
    url: str | None
    abstract: str | None      # Pode ser None
    journal: str | None
    keywords: list[str]
    document_type: str        # 'article', 'thesis', 'preprint', etc.
    language: str | None      # 'pt', 'en', 'es'
    retrieved_at: str         # ISO 8601 timestamp
    raw: dict                 # Resposta original completa (audit trail)
    raw_hash: str             # SHA-256 dos primeiros 4KB do raw
```

## Deduplicação

A skill deduplica por:

1. **DOI exato** (case-insensitive, normalizado para lowercase)
2. **Fallback**: título normalizado (lowercase + sem acentos + sem pontuação) + ano
3. **Fallback 2**: hash do título se ano ausente

Em caso de duplicata, **mantém a versão com mais campos preenchidos**.

## Compliance com a política do PesquisAI

Esta skill:

- ✅ Apenas **consulta APIs públicas oficiais** (não usa bases pagas)
- ✅ **Não inventa** referências ou dados
- ✅ Marca claramente a **fonte** de cada registro
- ✅ Retorna **timestamp** e **hash** para audit trail
- ✅ Implementa **rate limiting** respeitoso (≤3 req/s para PubMed)
- ✅ Documenta todas as transformações no `raw` payload

Em caso de violação, reporte ao mantenedor do PesquisAI.

## Licença

MIT — mesma do PesquisAI.
