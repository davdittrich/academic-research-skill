# Sources: which, and how to ask

`papers` stands for `python3 <skill directory>/scripts/papers.py`. Facts here were checked on 2026-12-29. The tests behind them are in [measurements.md](measurements.md); no step of a review needs that file.

## Choose by field

| Field | `--sources` | Why |
|---|---|---|
| Any | `openalex,openaire,s2,pubmed` (default) | OpenAlex, OpenAIRE and Semantic Scholar cover all fields. PubMed adds papers also outside medicine |
| Medicine, health, biology | `openalex,openaire,s2,pubmed,europepmc` | Europe PMC adds preprints (bioRxiv, medRxiv, Research Square and others). `trials` is ClinicalTrials.gov: a review of treatments must name trials that ended without a paper |
| Psychology | `openalex,openaire,s2,pubmed,europepmc` | Add `eric` for schools and learning |
| Education | `openalex,openaire,s2,eric` | ERIC holds reports and theses that have no DOI |
| Economics, econometrics, business | `openalex,openaire,s2,crossref,econbiz,core` | EconBiz holds working papers and books, and has subject terms. CORE holds papers from repositories, also MPRA. For the newest working papers add [NEP](#economics-the-services-of-repec) |
| Physics, astronomy | `openalex,openaire,s2,inspire,arxiv` | INSPIRE knows this literature and its citations |
| Machine learning, computer science, statistics | `openalex,openaire,s2,arxiv,crossref` | arXiv has the preprint and often its full text |
| Sociology, political science | `openalex,openaire,s2,crossref,pubmed` | One query finds few papers here: use more queries and follow citations |
| Any, for a wider net | add `crossref` and `core` | Crossref has nearly every DOI, also chapters. CORE searches full texts of repositories too, so it finds more and less exact rows |
| Humanities, law | `openalex,openaire,s2,pubmed,crossref` | Crossref has chapters of books. Many books are missing everywhere: ask for the library catalogue too |

**Read deep, then rank.** The first 100 rows hold a third of what 1,000 rows hold, in one request too: use `--limit 1000`. `papers rank` makes the long list readable.

**Different queries beat more sources.** One query finds only a part of a literature, whatever the source.

## Write the query in the language of a source

`papers search` translates one query for every source. `--own SOURCE=QUERY` sends your own text unchanged, for what the translation cannot say.

```bash
# MeSH terms
papers search --sources pubmed --own 'pubmed="Asthma"[mh] AND epinephrine[tiab] AND randomized controlled trial[pt]'
# Preprints only
papers search --sources europepmc --own 'europepmc=SRC:PPR AND TITLE_ABS:"trust game"'
# One arXiv class
papers search --sources arxiv --own 'arxiv=cat:stat.ME AND abs:"publication bias"'
# Subject term of the EconBiz thesaurus
papers search --sources econbiz --own 'econbiz=subject:"Experimental economics" AND culture'
# By words, and by meaning too
papers search '(payment OR reward) AND "blood donation"' --own meaning="does paying donors reduce blood donation?"
```

- The translation looks in title and abstract. In OpenAlex it looks in keywords too, and in arXiv in all fields.
- AND beside OR needs brackets: `(a OR b) AND c`. Without them the sources read a query differently, so the script refuses it.
- A phrase needs a word: `"5:2 diet"` has 71 hits in PubMed, `"5:2"` has 187,242, because every ratio matches.
- A common word finds other topics: `fasting` also finds "fasting glucose". Write the phrase.
- OpenAIRE takes four operators (AND, OR, NOT) in a query. The script divides a longer one into parts that together find the same, and joins the rows. More than five parts joined with AND cannot be divided.
- arXiv and Semantic Scholar ignore a star in a phrase or in a word with a hyphen: both find nothing for `self-supervis*`. Write `(self-supervised OR self-supervision)`.
- PubMed reports phrases that it does not know; the script passes this on as `pubmed ignored`. The rest of the query still ran, so the result is broader or narrower than you meant. Change the phrase.
- OpenAlex finds word forms by itself (`trust` finds `trusting`). PubMed, Europe PMC and ERIC do not: write the forms with OR.
- For work in another language, run a query of its own in that language. EconBiz, CORE and OpenAIRE hold much German work.
- `trials` finds word forms by itself, and nothing for a part of a word: `incentive` also finds `incentives`, `incentiv*` finds none. `type` gives the state of the trial and whether it has results. `--since` and `--until` mean its start. Leave the NCT numbers out of `papers check`, `read` and `cite`: a trial is cited by the address in `oa_url`.
- Crossref has no AND, OR and NOT. It ranks by the words of the query, so the hits it reports are in the millions and only the first rows count. A part after NOT is left out.
- OpenAIRE, Europe PMC, INSPIRE and Semantic Scholar rows come in order of citations, so new papers come late. Use `--since` for them.
- `meaning` takes a sentence and gives the 50 closest works of OpenAlex, also those that use other words. It costs $0.001.
- Semantic Scholar has its own signs (`+`, `|`, `-`); the script writes them. In CORE do not write a phrase after a field name: `title:"trust game"` also finds each single word.

## Around known papers: `network`, `path`, `map`

`papers network --show citing` asks Semantic Scholar. The other views and `papers path` ask [Inciteful](https://incitefulmed.com/academic/mcp), a free server for the citation graph of OpenAlex. It needs no key and does not use up the OpenAlex budget. An answer takes seconds, with two requests; missing abstracts come from Europe PMC. The first use of much cited seeds can take a minute or more.

| `--show` | What it ranks | Use |
|---|---|---|
| `similar` | Works linked with the seeds by shared references and shared citations | A quick look, in seconds. `papers similar` finds more, in up to two minutes |
| `citing` | All works that cite the seeds: first those that cite most of them, then by citations a year, which count three times for works that Semantic Scholar marks as building on a seed. Up to 500 rows. Behind a WARNING, Inciteful gave works near the seeds, which need not cite them | Later work; with `--since` the new work, with `--title` one side of a much cited paper |
| `cited` | The references of the seeds, by all their citations | Earlier work |
| `important` | PageRank in the network two steps around the seeds: works cited by much cited works | What the field rests on. Old papers lead, some from beside the topic |
| `recent` | The same, only the last three years | |
| `reviews` | Works that cite many papers of this network | Reviews, but also theses and books |
| `authors`, `journals`, `institutions` | Their number of papers in the network; `weight` is the sum of PageRank over these | Who writes much on it. One famous paper gives a high `weight`. The `id` works in `oa list works --filter authorships.author.id:A…` |

Take 3 to 20 seeds from one topic: seeds from two topics give a network of both. A seed with more than 10,000 citations is not followed to the works that cite it; a warning says so. `--title` looks in titles only. At most 100 rows, 500 for `citing`. New papers without a Crossref DOI are missing. If the service does not answer, use `papers similar` or `oa snowball`.

`papers map` takes the reference lists of all papers from OpenAlex, or from Semantic Scholar and Crossref when OpenAlex refuses. It names the 20 works that most of them cite and that are not among them: about one in six fits, so judge them. Papers without any line are off the topic, new, or without a reference list; the script tells these apart.

Two more notes concern trust. `retracted, but cited by` names withdrawn works that your papers cite, as in one review out of four. A paper can cite one to criticise it, so read the place. `joined by shared authors` names groups of 3 or more papers in which each shares an author with another. Such papers can use the same data and the same assumptions: count them as one voice when you count studies, and say so. Links alone do not show whether a citation agrees, or whether a claim is true.

## Economics: the services of RePEc

RePEc collects working papers and articles in economics. It asks programs not to read its web pages in bulk, so the script uses only what is made for programs.

| Service | Use |
|---|---|
| NEP, new papers sorted by field | `papers search --sources nep --own nep=exp,lab` gives all papers in the current issue of each report, with abstract and address. It has no search: screen the rows. Codes: `exp` experiments, `lab` labour, `cbe` behavioural economics, `ecm` econometrics; the others are on <https://nep.repec.org> |
| Older RePEc papers | `econbiz` holds them up to 2015. For later ones use `openalex` and `core` |
| Biblio, lists of papers chosen by editors | Open the page of a topic from <https://biblio.repec.org/alltopics.html>. The papers there can serve as test papers in step 1 of a review. 218 topics, some of them old |
| IDEAS, the page of one paper | Shows other versions of the paper: use it to see whether a working paper became an article |

NEP matters for new work: a third of its papers are in neither EconBiz nor Crossref. Its address leads to the file, so `papers read` can read most of them.

Not used: the search of MPRA and of EconPapers (`robots.txt` closes both to programs; MPRA also closes its whole site to Claude), CitEc (asks for contact first; OpenAlex has citations too), the RePEc API (needs a personal code). EDIRC, LogEc, CollEc, Genealogy and EconAcademics describe people, institutions and downloads, not papers.

## What `papers read` writes

- Headings are marked with `##`, parts of a section with `###`. PMC and web pages name their headings. In a PDF or a text from CORE the script looks for the usual names and for numbers that run 1, 2, 3. The list can lack a section: search the file when methods or results are not in it.
- The column `data` lists the addresses of data and code in the text (OSF, GitHub, GitLab, Zenodo, Harvard Dataverse, openICPSR, Figshare, Dryad, Mendeley Data, Code Ocean). One of them can belong to another work: look at the place. `papers check` finds data sets that carry the title of the paper.
- A web page has the status `web page`, not `full text`: it can be a summary. An address that holds a DOI is itself read only when nothing else is found: no text, no abstract, no working paper.
- It replaces no PDF, and no text of another input: a new one gets the next number, such as `_2`. Take the name from the column `file`.
- `[page 7]` stands where page 7 of the PDF starts. Headers, footers and page numbers that repeat are left out, so a sentence that runs over the page stays whole. `papers quotes` gives the page of each quote, or the section where a text has no pages. It counts the pages of the file: the printed number can differ. The parts around an ellipsis must stand within one to two pages.

## What `papers check` catches

- A title may differ from the registry in up to a tenth of its letters. So one changed word in a long title can pass: compare the `title` column with your line where it matters.
- It reads BibTeX, RIS, PubMed exports, CSV files of this skill, Zotero or Scopus, and plain text with one reference in each line, in UTF-8 or the older Windows encoding. For a PDF or Word file, copy the list into a text file first.
- It compares title, year, first author, volume and first page with the registry. A title that is only similar, by others and in another year, counts as `not found`. `differs` gives the volume and pages that the registry has. `journal in the registry` in `notices` does not change the verdict: it is a wrong journal, a reprint in a book, or another name of the right one. In a plain line it compares no journal and no volume, and the first page only when the line gives a range (`67-81`). It does not compare the other authors or the last page. When a DOI leads to another paper, `notices` gives the right one if it finds it. When both year and first author differ, it found another work with this title, or the reference is invented: search for the title and the author. `notices` says when the match is a working paper in place of the cited article, or perhaps a review of the cited book.
- A reference without volume, pages or journal can be a book. When OpenAlex and Crossref have none that fits, the script asks [Open Library](https://openlibrary.org) for the title and the first author, and accepts the year of any edition. Such a row has no `doi`. Where Open Library has no subtitle, `notices` says so: look for it yourself.
- `same paper as` in `notices` names entries that lead to one DOI, or to a working paper and its article. Two chapters that carry the DOI of their book are named too.
- `ok` says that the paper exists as cited. It does not say that the paper supports your statement: see [claims.md](claims.md).
- DOIs from before about 2002 can hold angle brackets, such as `10.1002/(SICI)1096-987X(199803)19:4<377::AID-JCC1>3.0.CO;2-P`. All commands read them.
- An R package is found by its CRAN address. For programs and data sets a year after the first release is right, because a citation names the version. Packages that CRAN has archived have no DOI and come out as `not found`.
- 30 DOIs take about 4 seconds, 200 about 15, 10 arXiv papers 7 to 9, and 40 references without a DOI about 20. A reference that OpenAlex does not have takes 1.5 seconds more, because Crossref answers one search at a time. When a command is stopped, run it again: it goes on from the saved answers.
- A reference line is compared by its DOI, PMID or PMCID when it has one, else by its title. The arXiv number in a longer line is not compared: a wrong one passes.
- A line that holds only a title leads to the most cited paper with exactly this title. Compare year and author in the row with what the user means. `papers cite` takes the year of the volume, not that of the first online version, in APA, BibTeX, RIS and CSL.
- Without a DOI, a title of fewer than 15 letters (`Bowling alone`) is matched only when the line starts with the authors and holds the right first author and year, or the volume, first page and year of the record.
- For a note in place of a reference (`Akerlof market for lemons QJE 1970`) the verdict is `not found`, and `notices` gives the nearest work that names the same first author. Look whether it is the one you mean: it can be a working paper, a reply or a review.
- A retracted paper is also known by the mark in its title (`RETRACTED ARTICLE:`), which does not count as a difference.

## What `papers cite` writes

BibTeX styles write titles in small letters. The script puts braces around words that need their capitals: `{DNA}`, `{AlphaFold}`, and names in a title written like a sentence. It cannot tell a name from other words when a title has a capital on each word (`Trust in Germany`, `Hepatitis A Vaccination`): add those braces yourself. Mathematics and TeX commands in a title stay as they are (`$$\Lambda $$CDM` becomes `{$\Lambda$}{CDM}`), and a dollar sign that means money is escaped.

APA 7 is written from the registry record too, as plain text: set the journal and the volume in italics yourself. Titles keep the capitals of the registry, where APA wants them like a sentence. Every other style comes from doi.org, which takes 2 to 3 seconds for each paper, needs a DOI and leaves out groups of authors; a WARNING names most of these papers.

The registry has only the first page of many JSTOR papers. The script then takes the range from Semantic Scholar, and a WARNING names the papers without one.

## What `papers tidy` changes

`papers tidy references.bib --out tidied.bib` asks no service. It repairs three things and leaves every other character as it is, with your own fields, remarks and `@string` lines:

- pages: `pp. 1123-30` becomes `1123--1130`. `045101-1` and `10-1` stay, because they can be an article number or a page of a chapter.
- DOIs: the address in front goes.
- names: `;` and ` & ` between them become `and`. Braces keep the name of an organisation together: `{Smith & Co}`.

On stderr it names missing fields, years and DOIs that cannot be right, and repeated entries. Exit 1 means that an entry needs a look; the file is written all the same. The last line counts entries, removals and repairs. Nothing is written when an entry is not closed, or when the file has no entry or is no text. The file keeps its encoding and its line ends.

| Option | Effect |
|---|---|
| `--dedupe` | Removes the later of two entries with the same title that share the DOI, the key, or all authors and the year, when no field says something else in both. The first entry gets the fields it lacks. Otherwise both stay, and stderr says so. `Card, D.` and `Card, David` are the same author then, and the full name stays. When each entry has a fuller name than the other, both stay. Entries with a title of fewer than 15 letters go only when they are the same in every field |
| `--rekey` | Gives keys such as `piwowar2018state`. The text that cites the old keys must change too: stderr lists `old -> new`, also for removed entries |
| `--sort key`, `year`, `author` or `title` | `--descending` turns the order round. An entry that others name in `crossref` comes after them, because BibTeX needs that |
| `--protect` | Braces around `{DNA}` and names in titles, by the rules of `papers cite` above. Titles that already hold braces or TeX stay |
| `--layout` | One field on each line, in one order. An entry with a `%` remark inside stays as it is |
| `--no-fix` | No repairs |

Several files become one with `cat a.bib b.bib | papers tidy - --dedupe --out all.bib`.

It does not ask whether a reference is right: that is `papers check`.

## What became of a paper

`papers check` adds three columns to each reference. None of them changes the verdict.

| Column | Where it comes from |
|---|---|
| `published_version` | The registries link few working papers to their article. For the rest (NBER, SSRN, OSF, arXiv, reports) the script looks in OpenAlex for an article with the same title and first author. An article with a new title is not found |
| `replications` | [FLoRA](https://forrt.org), the FORRT Library of Reproduction and Replication Attempts (CC BY 4.0): kind, year, result and DOI of each known study. It covers mostly psychology and economics, 2,792 papers. Only the first three characters of a hash of each DOI are sent |
| `data` | The public data set or program in OpenAIRE that carries the title of the paper and shares an author |

- An empty column proves nothing: the paper can still have an article, a replication or data.
- The result in FLoRA is a short label, and can concern one of several studies in the paper. Read the replication before you write that a finding failed. FLoRA lacks many, such as those of the Social Science Reproduction Platform: also search for the title of the paper, and for the works that cite it with `--title 'replic OR reprod'`.
- Cite the article, not the working paper, only after you have read the article: the results can differ.
- For an article without an open copy, `papers read` names a working paper with the same title and first author in `note`. Read it with the command given there. SSRN refuses programs: the user opens that one. Cite the version that you read.

## Limits

- Semantic Scholar refuses many requests in a row, also with a key and below its limit. The script tries for about a minute. After a failure repeat the command: the answers it already has are saved.
- Crossref answers one request at a time, and a search takes it 5 to 10 seconds. The script asks OpenAlex for titles first ($0.001 for up to 25). When the OpenAlex budget is used up, `papers check`, `papers read` and `papers map` still work, but slowly. For up to 300 papers the script then looks up each one alone, which is free.
- PubMed: 3 requests a second. arXiv: one request in 3 seconds, which answers for 50 papers. Crossref and Semantic Scholar: one request a second, for all your programs together. CORE: 10 a minute. Crossref records of single DOIs: four a second. The script waits by itself, also when several commands run at the same time.
- CORE holds the text of many papers, but `core.ac.uk` lets only people open the files. `papers read` takes the text, and names the address when there is none.
- Who publishes results that come from Semantic Scholar, OpenAIRE or FLoRA must name them as sources; their licences ask for that. The search log shows which source gave what.
- OpenAIRE: its answers allow 7,200 requests an hour without a key; its documentation says 60. A query of 1,000 rows takes 10 to 20.
- OpenAlex: a daily budget, see [openalex.md](openalex.md). When it is used up, the other sources still work.
- `papers search` reads at most 1,000 rows of each source.

## Left out, and what to do instead

| Source | Reason | Instead |
|---|---|---|
| Google Scholar | No interface for programs | The user searches by hand |
| Scopus, Web of Science, PsycINFO, Embase | Need a subscription | The user runs the query there and exports RIS or BibTeX. `papers search --add export.ris` merges it, with or without a query |
| SSRN, BASE, dblp search | Refuse programs or need permission | OpenAlex has most of SSRN |
| HAL, DOAJ, K10plus | Each added under 1% of the references of the second sample | OpenAIRE and Crossref |
| OpenReview, World Bank | 6 and 0 new references of the 4,695 in the third sample | OpenAIRE and arXiv |
| Semantic Scholar's search in passages of texts | 10 of 1,431 references, 18 seconds a query | `oa list works --semantic` |
| OSF Preprints | Its interface searches titles only | OpenAIRE and Crossref |
| NBER's own lists | `robots.txt` closes them to programs | OpenAIRE and Crossref have NBER papers |
| Shadow libraries | Not lawful | `LIBRARY_LINK`, interlibrary loan, or an email to the author |

A connector that the user already has (PubMed, OpenAlex, Zotero) is fine for a quick question. Use the script for searches that must be logged, merged or repeated.
