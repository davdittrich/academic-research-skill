# Academic research skill for AI agents: literature search, review and citation checking

An agent skill that finds, reads, checks and cites scholarly papers, and carries out a literature review step by step. It works in Claude Code, OpenAI Codex, Google Antigravity (`agy`), Qwen Code and pi. It needs Python 3.9 or later, no other packages and no API key.

Language models write convincing references to papers that do not exist. In short literature reviews written by ChatGPT, 55% of the works that GPT-3.5 cited were made up, and 18% of those that GPT-4 cited (Walters & Wilder, 2023). Real papers cause trouble too. In medical journals, about one reference in four does not fully support the statement it is cited for, and 12% are seriously wrong (Jergas & Baethge, 2015). This skill has the agent take every reference from a registry or an index, copy a quote for each claim, and let a program compare both with the source.

```text
$ papers check refs.txt
Piwowar et al. (2018). The state of OA ...              ok
Walters & Wilder (2021). Fabrication and errors ...     differs: year (registry: 2023)
Wakefield et al. (1998). Ileal-lymphoid-nodular ...     ok, retraction 2010-02-06
Harlow (2019). Reciprocal nudges and the erosion ...    not found
```

This is real output, shortened from a CSV table. The last reference was invented for the example.

**Contents:** [Install](#install) · [Use](#use) · [What it can do](#what-it-can-do) · [Sources](#sources) · [How a review runs](#how-a-review-runs) · [How it works](#how-it-works) · [How well it works](#how-well-it-works) · [Settings](#settings) · [Privacy](#privacy) · [Limits](#limits) · [Development](#development) · [References](#references)

## Install

The skill is one folder, and the repository holds the manifests that each agent needs to install it as a plugin.

**Claude Code**

```bash
claude plugin marketplace add davdittrich/academic-research-skill
claude plugin install academic-research@academic-research-skill
```

**OpenAI Codex**

```bash
codex plugin marketplace add davdittrich/academic-research-skill
codex plugin add academic-research@academic-research-skill
```

**Google Antigravity CLI**

```bash
agy plugin install https://github.com/davdittrich/academic-research-skill
```

**Qwen Code**

```bash
qwen extensions install davdittrich/academic-research-skill:academic-research
```

**pi**

```bash
pi install git:github.com/davdittrich/academic-research-skill
```

**By hand, or for another agent that reads `SKILL.md` files:** copy the folder `skills/academic-research` to the skill folder of your agent. That is `~/.claude/skills/` for Claude Code, `~/.gemini/config/skills/` for Antigravity, and `~/.agents/skills/` for Codex, Qwen Code and pi.

`pdftotext`, a part of [Poppler](https://poppler.freedesktop.org), is optional. With it the skill can also read papers that exist only as PDF files.

## Use

Ask in your own words. The agent loads the skill when a request is about scholarly literature:

- "What is known about the effect of default options on organ donation? Give me the main reviews."
- "Do a literature review on trust games across cultures. Here is my Scopus export."
- "Check the bibliography in `paper.bib`. Is anything retracted or wrong?"
- "Do the papers I cite in `draft.md` really say what my sentences claim?"
- "What speaks for and against the claim that paying donors reduces blood donation?"
- "Tidy `paper.bib`: remove the repeated entries and sort it by author."
- "Which references will reviewers expect in my paper on the minimum wage? My draft is `paper.bib`."
- "Which papers that cite this DOI came out since 2024?"
- "Get me the methods section of arXiv:1706.03762."
- "How many papers on kelp appeared each year since 2015, and how many are open access?"

You can also call it by name: `/academic-research:academic-research` in Claude Code, `$academic-research:academic-research` in Codex, `/academic-research` in Antigravity, `/skill:academic-research` in pi.

The two scripts also work without an agent. Run these commands in `skills/academic-research`:

```bash
python3 scripts/papers.py search '("trust game" OR reciprocity) AND culture' --since 2010 --out found.csv --log search-log.md
python3 scripts/papers.py search '(payment OR reward) AND "blood donation"' --own meaning="does paying donors reduce blood donation?"
python3 scripts/papers.py read arXiv:1706.03762 --folder papers
python3 scripts/papers.py check references.bib
python3 scripts/papers.py tidy references.bib --dedupe --sort author --out tidied.bib
python3 scripts/papers.py cite 10.7717/peerj.4375 --style apa
python3 scripts/openalex.py list authors --search "Jennifer Doudna" --limit 5
```

## What it can do

| Task | Command | What you get |
|---|---|---|
| Search | `papers search` | One query, sent to several indexes in the language of each, and on request a search by meaning. The rows are merged without duplicates, and a log keeps every query as sent, with date and hits |
| Add your own exports | `papers search --add` | Records from Scopus, PsycINFO, Zotero and others (RIS, BibTeX), merged with the rest |
| Screen | `papers rank` | The next papers to judge, best first. The order improves with each paper you include or exclude |
| Find more like these | `oa snowball`, `papers similar` | Papers that are cited together with papers you know |
| Know what reviewers expect | `oa expected` | The works that recent papers on your topic cite and your draft lacks, with the number of papers that cite each. A close paper that shares your references can be listed with 0 |
| Look around | `papers network` | Later work, the papers a field rests on, reviews, and the leading authors, journals and institutions |
| Connect | `papers path`, `papers map` | How two papers are linked, or a picture of many as one web page. The map also names works that several of your papers cite and you do not have, retracted works they cite, and papers that share authors |
| Find reviewers | `papers network --show authors`, `oa get`, `oa list` | Who works on the topic of a manuscript, where, and with whom they write |
| Read | `papers read` | The open full text or a web page as plain text, with the line number of each section and the addresses of data and code |
| Check references | `papers check` | Wrong, missing, repeated and retracted references, and also known replications, published versions of working papers, and public data. For a rough note such as "Kahneman Tversky prospect theory 1979" it names the nearest paper. It reads BibTeX, RIS and CSV files, for example from Zotero, and plain lists with one reference in each line |
| Check claims | `papers quotes` | Whether each quote, and each number in its claim, is in the paper, and on which PDF page or in which section. With it the agent compares a whole draft with the papers it cites, sentence by sentence |
| Weigh a claim | the agent, with the commands above | The studies for and against one claim, with their methods and sizes, and the likely reason why they differ |
| Cite | `papers cite` | BibTeX, RIS, CSL-JSON, APA 7, or another style by its name, such as `ieee` |
| Tidy a BibTeX file | `papers tidy` | Corrected page ranges, DOIs and lists of names. On request it removes repeated entries, sorts, gives uniform keys such as `piwowar2018state`, and puts braces around `{DNA}` and names in titles. The rest of the file stays as it is, and missing fields are named |
| Count | `oa list`, `oa oql` | Publications, citations and open access by author, institution, field or year |

`papers` stands for `scripts/papers.py` and `oa` for `scripts/openalex.py`. Both know a paper by its DOI, its number in PubMed, PubMed Central, arXiv or OpenAlex, or a web address that holds one of these.

## Sources

| Source | Good for |
|---|---|
| [OpenAlex](https://openalex.org) (Priem et al., 2022) | All fields, citations, counts |
| [OpenAIRE](https://graph.openaire.eu) | All fields, repositories, data sets |
| [Semantic Scholar](https://www.semanticscholar.org) (Ammar et al., 2018) | All fields, citations |
| [Crossref](https://www.crossref.org) (Hendricks et al., 2020) | DOI records, chapters, retraction notices, including those of [Retraction Watch](https://www.crossref.org/documentation/retrieve-metadata/retraction-watch/) |
| [DataCite](https://datacite.org) | DOI records of arXiv papers and data sets |
| [PubMed](https://pubmed.ncbi.nlm.nih.gov), [Europe PMC](https://europepmc.org) | Medicine, biology, health, psychology; preprints from bioRxiv and medRxiv |
| [arXiv](https://arxiv.org) | Computer science, machine learning, physics, statistics |
| [EconBiz](https://www.econbiz.de), [RePEc NEP](https://nep.repec.org) | Economics, with the newest working papers |
| [ClinicalTrials.gov](https://clinicaltrials.gov) | Registered trials, also those without a paper |
| [INSPIRE](https://inspirehep.net) | High-energy physics and astronomy |
| [ERIC](https://eric.ed.gov) | Education |
| [CORE](https://core.ac.uk) (Knoth et al., 2023) | Full texts in repositories; needs a free key |
| [Inciteful](https://incitefulmed.com/academic/) | The citation network around known papers |
| [FLoRA](https://forrt.org) | Replications and reproductions |
| [Open Library](https://openlibrary.org) | Books in a reference list that the indexes of papers lack |
| [Unpaywall](https://unpaywall.org) (Piwowar et al., 2018) | Open copies; used only when you give an email address |

The skill uses only lawful open copies. When it finds none, it gives you a link through your library and asks you for the PDF.

Google Scholar is missing because it has no interface for programs. No single index is enough for a review in any case (Gusenbauer & Haddaway, 2020). [references/sources.md](skills/academic-research/references/sources.md) says which sources to choose for each field, and which ones were left out and why.

## How a review runs

For a full review the agent follows ten steps. Each one ends with a condition that it can check.

1. **Fix the question**, the criteria for inclusion, and a few papers that a good search must find.
2. **Search** with two to four queries, and test whether they find those papers.
3. **Screen in order.** The agent judges title and abstract. The ranking learns from the marks, an idea known from ASReview (van de Schoot et al., 2021), but uses a simple formula instead of a trained classifier.
4. **Follow citations** in rounds until a round adds nothing, a method known as snowballing (Wohlin, 2014; Hirt et al., 2023).
5. **Read** the methods and results, and the key papers in full.
6. **Write an evidence table** with one row for each result of a paper and a quote copied word by word.
7. **Look for the opposite**: null results and failed replications.
8. **Write** from the evidence table only.
9. **Check** the bibliography and each statement against its quote.
10. **Report the search**: sources, exact queries, dates, hits, exclusions with reasons, and that an AI did the screening.

The log and the counts give you the material for a PRISMA flow diagram (Page et al., 2021) and a search report after PRISMA-S (Rethlefsen et al., 2021). They do not turn the result into a systematic review. That takes people who screen by a protocol, and the skill says so in its report.

For a quick question the agent takes a short route with one search, reading and a check.

## How it works

```mermaid
flowchart TD
    U[Your request] --> S["SKILL.md<br/>route and review steps"]
    S -.->|when needed| R["references/<br/>choice of sources, OpenAlex queries, claims"]
    S --> P["papers.py<br/>search, screen, read, check, cite, tidy"]
    S --> O["openalex.py<br/>counts, lists, snowballing"]
    P --> O
    P --> C["Cache of 24 hours<br/>and shared clock for rate limits"]
    O --> C
    C --> A[(Open scholarly services)]
    P --> F["Your folder<br/>CSV tables, texts, map, search log"]
    O --> F
```

`SKILL.md` holds the instructions, in under 9,500 bytes so that they cost the agent little context. It points to reference files that the agent opens only when a step needs them. The work itself is done by two scripts that use the Python standard library alone. Results go to files or stdout, and counts and warnings to stderr, so the agent sees what is missing without reading every row.

**Searching.** `translate()` rewrites your query for each source, and the sources are asked at the same time. `merge()` joins the records of one paper, and `details()` fills in missing abstracts and citation counts.

**Ranking.** `rank()` compares papers by the words of title and abstract and by the works they cite. The words are weighted with TF-IDF (Salton & Buckley, 1988). Included papers pull the query towards them and excluded ones push it away. Shared references are the idea behind bibliographic coupling (Kessler, 1963). Reciprocal rank fusion (Cormack et al., 2009) joins this order with the order of the search.

**Following citations.** `cocited()` scores a paper by how often it stands in the same reference list as your papers, known as co-citation (Small, 1973). Long lists count less. `expected()` gives the same score to the works that recent papers on your topic cite and your draft lacks. Without a draft it counts the papers that cite each work. The view `important` of `papers network` uses the PageRank (Brin & Page, 1998) that Inciteful computes.

**Reading.** `full_text()` takes the best copy first: XML from PubMed Central, then arXiv, then bioRxiv or medRxiv, then an open PDF. Texts in CORE and the copies that Semantic Scholar knows come after these. A text that belongs to another paper is skipped, because repositories sometimes file one under the wrong DOI.

**Checking.** `check()` looks up each DOI in the registry and compares title, first author, year, volume and first page. When volume or page differs, it names what the registry has. A reference without a DOI is searched by title in OpenAlex and then in Crossref, and what can be a book also in Open Library. When OpenAlex is silent, Semantic Scholar stands in. The verdict `unknown` means that a source did not answer. It is kept apart from `not found`, because a failed lookup does not show that a paper was invented.

**Tidying.** `tidy()` asks no service and changes your file only when `--out` names it. It takes two entries as one paper when they share the title and the DOI, the key, or all authors and the year, and when no field disagrees. The entry that stays gets the fields it lacks. All other repeated entries stay and are named.

**Staying within limits.** `turn()` keeps one clock for all running commands, so that two searches at the same time do not exceed the limit of a service. Answers are saved for 24 hours in `~/.cache/academic-research`.

| Part | File | Main functions |
|---|---|---|
| Instructions | `skills/academic-research/SKILL.md` | |
| Search and merging | `skills/academic-research/scripts/papers.py` | `search`, `translate`, `merge`, `details`, `from_…` for each source |
| Screening and networks | the same | `rank`, `similar`, `network`, `path`, `citation_map` |
| Full text and quotes | the same | `read`, `full_text`, `headings`, `quotes` |
| References | the same | `check`, `compare`, `find_reference`, `cite`, `tidy` |
| OpenAlex, cache, ranking | `skills/academic-research/scripts/openalex.py` | `call`, `snowball`, `expected`, `cocited`, `similar`, `fused`, `oql` |

## How well it works

The parts were tested against published reviews and labelled data. The main results:

- **Checking references.** All 25 real references passed, with and without a DOI. All 25 with a wrong year and all 25 with a wrong first author were flagged. Of 25 references with a half-invented title, 23 were flagged. The other two lines also held the right title. The check also named all 197 references with a forged volume, and 218 of 233 with a forged first page.
- **Books.** Of 20 well-known books without a DOI, 18 were confirmed. All 8 with a wrong first author were flagged, and none of 8 invented books passed.
- **Few wrong alarms.** 776 of 777 random Crossref records agreed with their own entry in BibTeX and in two plain lines. The exception was a correction notice whose title holds the DOI of another paper.
- **Retracted papers without a DOI.** 23 of 25 were named as retracted.
- **What reviewers expect.** From 24 articles, 10 references each were hidden. The first 20 rows of `oa expected` held 22% of them, so judge the list and do not take it as complete.
- **Screening order.** On 18 labelled reviews from the SYNERGY data (De Bruin et al., 2023), the first 10% of the ranked papers held 69% of the relevant ones. With words alone it was 63%.
- **Open full text.** Programs could read an open copy of 38 of 90 papers from nine reviews, and of 38 of 100 papers from economics.
- **One query is not enough.** In nine reviews on health and psychology, the first 100 rows of OpenAlex and of PubMed together held 24% of the papers that the reviews cite. This is why the skill uses several queries and follows citations.
- **Search by meaning.** In 40 reviews it added 6% to the references found. In the first 20 rows the gain was within chance.
- **Tidying.** In 118 different `.bib` files, 73 repeated entries were removed and no value was lost. A second run changed nothing.
- **Speed.** For ten papers, checking takes about 5 seconds, and reading or citing as BibTeX about 4. Checking 200 references with a DOI takes about 15 seconds. Without a DOI, 40 take about 20, and longer when OpenAlex does not have them, because Crossref answers one search at a time. As APA, 41 papers take 5 to 12 seconds. Other styles such as IEEE take longer, because doi.org writes each entry separately.

- **Agents with and without the skill.** Eleven tasks, such as a table of studies or a check of a bibliography, were each done once with the skill and once without. The results were close, and each side missed studies that the other found. With the skill the agents used 3% fewer tokens and 18% more time, most of it in one task, the search for reviewers. The skill had no OpenAlex budget in these runs, and it was changed after them where it was slow or missed something. One run of each task cannot show which way is better.

[references/measurements.md](skills/academic-research/references/measurements.md) has all tests, including the methods that were tried and dropped. Whole reviews with and without the skill have not been compared yet.

## Settings

All settings are optional.

| Environment variable | Effect |
|---|---|
| `OPENALEX_API_KEY` | Raises the free daily budget at OpenAlex from $0.10 for your whole network to $1. [Free key](https://openalex.org/settings/api) |
| `S2_API_KEY` | Semantic Scholar often refuses requests without a key. [Free key](https://www.semanticscholar.org/product/api) |
| `CORE_API_KEY` | Turns on CORE. [Free key](https://core.ac.uk/services/api); read their terms of use first |
| `LIBRARY_LINK` | Address of your library's proxy or link resolver, with `{doi}` in it. The skill prints the ready link, and you open it and sign in |
| `RESEARCH_EMAIL` | Turns on Unpaywall, which asks for an address |

You can also write the keys as `NAME=value` lines in `~/.config/environment.d/academic-research.conf`. The OpenAlex key goes into `openalex.conf` in the same folder.

When the free OpenAlex budget of the day is used up, the skill goes on with the other sources. It still looks up as many as 300 known papers at a time in OpenAlex, one by one, because these requests are free.

## Privacy

The scripts send your queries, and the identifiers, titles and reference lines you ask about, to the services listed above. They send an email address only to Unpaywall, and only if you set one. Each key goes only to the service that issued it. FLoRA gets the first three characters of a hash of each DOI. Your own PDF files, notes and tables are not uploaded by the scripts. What your agent sends to its language model is up to that agent.

## Limits

- It reads open copies only, and publishers often refuse programs even for open papers.
- No search finds everything. Many books are missing from all of these indexes.
- `ok` means that a paper exists as cited. Whether it supports your sentence is a second question. The agent can compare the two and show you the quote, but the judgement stays yours.
- An empty column for retractions, replications or data means "none found", which is weaker than "none".
- An AI makes mistakes when it judges papers. Check what matters.
- It was tested on Linux only.

For a critical review of one manuscript or for managing a reference library, use another tool.

## Development

```bash
cd skills/academic-research
python3 -m unittest discover -s test
```

The tests use a local stand-in for the services. `PAPERS_LIVE=1` and `OPENALEX_LIVE=1` also ask the real ones. GitHub runs the tests on Python 3.9 and on the newest version after each push.

```text
plugin.json            manifest for Codex, Antigravity and Qwen Code (Agent Plugins format)
.claude-plugin/        manifest for Claude Code, and the marketplace that Codex and Qwen Code also read
skills/academic-research/
  SKILL.md             what the agent reads first
  references/          sources, OpenAlex, claims, measurements
  scripts/             papers.py and openalex.py
  test/
```

pi finds the `skills/` folder by itself. Bug reports are welcome as [issues](https://github.com/davdittrich/academic-research-skill/issues). For a wrong verdict, please add the reference line.

## References

`papers check` confirmed every DOI in this list.

Ammar, W., Groeneveld, D., Bhagavatula, C., Beltagy, I., Crawford, M., Downey, D., et al. (2018). Construction of the literature graph in Semantic Scholar. *Proceedings of NAACL-HLT 2018, Volume 3 (Industry Papers)*, 84–91. https://doi.org/10.18653/v1/n18-3011

Brin, S., & Page, L. (1998). The anatomy of a large-scale hypertextual Web search engine. *Computer Networks and ISDN Systems, 30*(1–7), 107–117. https://doi.org/10.1016/S0169-7552(98)00110-X

Cormack, G. V., Clarke, C. L. A., & Buettcher, S. (2009). Reciprocal rank fusion outperforms Condorcet and individual rank learning methods. *Proceedings of the 32nd International ACM SIGIR Conference on Research and Development in Information Retrieval*, 758–759. https://doi.org/10.1145/1571941.1572114

De Bruin, J., et al. (2023). *SYNERGY: Open machine learning dataset on study selection in systematic reviews* [Data set]. https://doi.org/10.34894/HE6NAQ

Gusenbauer, M., & Haddaway, N. R. (2020). Which academic search systems are suitable for systematic reviews or meta-analyses? Evaluating retrieval qualities of Google Scholar, PubMed, and 26 other resources. *Research Synthesis Methods, 11*(2), 181–217. https://doi.org/10.1002/jrsm.1378

Hendricks, G., Tkaczyk, D., Lin, J., & Feeney, P. (2020). Crossref: The sustainable source of community-owned scholarly metadata. *Quantitative Science Studies, 1*(1), 414–427. https://doi.org/10.1162/qss_a_00022

Hirt, J., Nordhausen, T., Appenzeller-Herzog, C., & Ewald, H. (2023). Citation tracking for systematic literature searching: A scoping review. *Research Synthesis Methods, 14*(3), 563–579. https://doi.org/10.1002/jrsm.1635

Jergas, H., & Baethge, C. (2015). Quotation accuracy in medical journal articles: A systematic review and meta-analysis. *PeerJ, 3*, e1364. https://doi.org/10.7717/peerj.1364

Kessler, M. M. (1963). Bibliographic coupling between scientific papers. *American Documentation, 14*(1), 10–25. https://doi.org/10.1002/asi.5090140103

Knoth, P., Herrmannova, D., Cancellieri, M., Anastasiou, L., Pontika, N., Pearce, S., Gyawali, B., & Pride, D. (2023). CORE: A global aggregation service for open access papers. *Scientific Data, 10*(1). https://doi.org/10.1038/s41597-023-02208-w

Page, M. J., McKenzie, J. E., Bossuyt, P. M., Boutron, I., Hoffmann, T. C., Mulrow, C. D., et al. (2021). The PRISMA 2020 statement: An updated guideline for reporting systematic reviews. *BMJ*, n71. https://doi.org/10.1136/bmj.n71

Piwowar, H., Priem, J., Larivière, V., Alperin, J. P., Matthias, L., Norlander, B., Farley, A., West, J., & Haustein, S. (2018). The state of OA: A large-scale analysis of the prevalence and impact of open access articles. *PeerJ, 6*, e4375. https://doi.org/10.7717/peerj.4375

Priem, J., Piwowar, H., & Orr, R. (2022). *OpenAlex: A fully-open index of scholarly works, authors, venues, institutions, and concepts*. arXiv. https://doi.org/10.48550/arXiv.2205.01833

Rethlefsen, M. L., Kirtley, S., Waffenschmidt, S., Ayala, A. P., Moher, D., Page, M. J., Koffel, J. B., et al. (2021). PRISMA-S: An extension to the PRISMA statement for reporting literature searches in systematic reviews. *Systematic Reviews, 10*(1). https://doi.org/10.1186/s13643-020-01542-z

Salton, G., & Buckley, C. (1988). Term-weighting approaches in automatic text retrieval. *Information Processing & Management, 24*(5), 513–523. https://doi.org/10.1016/0306-4573(88)90021-0

Small, H. (1973). Co-citation in the scientific literature: A new measure of the relationship between two documents. *Journal of the American Society for Information Science, 24*(4), 265–269. https://doi.org/10.1002/asi.4630240406

van de Schoot, R., de Bruin, J., Schram, R., Zahedi, P., de Boer, J., Weijdema, F., et al. (2021). An open source machine learning framework for efficient and transparent systematic reviews. *Nature Machine Intelligence, 3*(2), 125–133. https://doi.org/10.1038/s42256-020-00287-7

Walters, W. H., & Wilder, E. I. (2023). Fabrication and errors in the bibliographic citations generated by ChatGPT. *Scientific Reports, 13*(1). https://doi.org/10.1038/s41598-023-41032-5

Wohlin, C. (2014). Guidelines for snowballing in systematic literature studies and a replication in software engineering. *Proceedings of the 18th International Conference on Evaluation and Assessment in Software Engineering*, 1–10. https://doi.org/10.1145/2601248.2601268

## License

MIT, see [LICENSE](LICENSE). The OpenAlex part began as a rewrite of the openalex-database skill by [K-Dense Inc.](https://github.com/K-Dense-AI/scientific-agent-skills), also MIT.
