# skill-meta-search-br

Busca unificada em **7 bases de dados acadêmicas** com deduplicação automática por DOI e export BibTeX/CSV. Foco em **dados brasileiros** (SciELO, LILACS, BDTD) + cobertura global (PubMed, OpenAlex, arXiv, bioRxiv/medRxiv).

Ver `SKILL.md` para instruções completas do agente.

## Uso rápido

```bash
cd /caminho/para/meta-search-br
python3 -c "
import sys; sys.path.insert(0, '.')
from meta_search import MetaSearch
ms = MetaSearch(sources=['pubmed', 'openalex'])
papers = ms.search('dengue Brasil', year_range=(2020, 2025), max_per_source=20)
ms.export_bibtex(papers, 'revisao.bib')
print(len(papers), 'papers deduplicados')
"
```

## Requisitos

- Python 3.10+ (apenas stdlib: `urllib`, `xml.etree`, `json`, `csv`)
- Testes: `pip install pytest && python -m pytest tests/ -q`

## Status das fontes

| Fonte | Status |
|---|---|
| PubMed, OpenAlex, arXiv, bioRxiv | Confiáveis |
| SciELO, LILACS | Best-effort (WAF pode bloquear robôs) |
| BDTD | Teses BR via índice OpenAlex (OAI desativado; registros com `source=openalex`) |

## Licença

MIT.
