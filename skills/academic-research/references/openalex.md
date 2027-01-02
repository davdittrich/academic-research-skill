# OpenAlex: search, count, compare

`oa` stands for `python3 <skill directory>/scripts/openalex.py`.

The count, cost, remaining budget, exact query and warnings go to stderr. A `WARNING` means rows are missing. `--fresh` ignores the answers saved in the last 24 hours. `--log search-log.md` appends date, query and hits to the table that `papers search --log` writes.

## Choose the route

| Need | Route |
|---|---|
| Counts, shares, means, rankings, comparisons | `oa oql "get the count …"`: one call, no rows to add up |
| A list of papers or a file of rows | `oa list works …` or `oa oql "get works …"` |
| More papers like some known ones | `oa snowball …` |
| The references that an article on a topic is expected to cite | `oa expected …` |
| Known identifiers | `oa get …` |
| An ID for a name | `oa list authors --search "…"` (or institutions, sources, topics, funders) |
| PDFs or full text in bulk | the official CLI, see [Other tools](#other-tools) |
| Citation contexts, authoritative DOI metadata | Semantic Scholar or Crossref, see [Other tools](#other-tools) |

If the official OpenAlex MCP tools are connected, use them for a quick interactive question. Use the script for files, large lists, samples and repeatable runs.

## Steps

1. **Resolve names to IDs.** Filters take IDs, not names. Pick the candidate by its hint and work count. For a person, confirm one known paper: profiles can be split or mixed.
2. **Size the query.** `oa oql "…" --check` is free: it validates the sentence and, for a table, gives the price and time. `--limit 1` gives the exact count of a list.
3. **Run it** with the filters that the question needs, and no client-side filter after a cut list.
4. **Report** the count, the date, and the `# query:` line, so that others can repeat the search.

## Recipes

```bash
# IDs for a name
oa list authors --search "Jennifer Doudna" --limit 5
oa list institutions --search "MIT" --limit 5

# Papers on a topic in title, abstract or keywords, best match first: words, "phrases", AND OR NOT
oa list works --search '"trust game" AND culture' --filter publication_year:2015-2024 --limit 50
# Papers close in meaning to a sentence or an abstract (50 to 70 results at most)
oa list works --semantic "paying donors reduces blood donation" --limit 20 --abstract

# Works of an author or institution. Repeat --filter for AND, a|b for OR, !a for NOT
oa list works --filter authorships.author.id:A5067184382 --filter 'type:article|review' --sort publication_date:desc
oa list works --filter authorships.institutions.lineage:I63966007 --filter authorships.institutions.lineage:I136199984 --limit 50

# Citations and references of a paper
oa list works --filter cites:W2741809807 --sort cited_by_count:desc
oa list works --filter cited_by:W2741809807 --limit 100

# Papers close to known papers, by shared citations and by text
oa snowball W2741809807 10.1371/journal.pone.0011273 --about "effect of open access on citations" --limit 100 --out round1.csv
# Next round: add the papers that fit as seeds, leave out what was read
oa snowball W2741809807 10.1371/journal.pone.0011273 W2023783748 --about "effect of open access on citations" --exclude round1.csv --out round2.csv

# What recent papers on a topic cite, before you have a reference
oa expected --about "employment effects of the minimum wage" --limit 30
# What the draft lacks: one DOI or ID in each line
oa expected - --about "employment effects of the minimum wage" --out missing.csv < dois.txt

# Identifiers in bulk: DOI, PMID, PMCID, arXiv or OpenAlex ID. Exit code 1 names each missing one
oa get 10.7717/peerj.4375 pmid:29456894
oa get - --out papers.csv < dois.txt

# Random sample. The seed makes it repeatable
oa list works --filter primary_topic.id:T10878 --sample 500 --seed 42 --out sample.csv

# Tables
# The span of years stands right behind "year" or before "by": ... by year since 2015 and type
oa oql "get the count, mean FWCI and percent open access of [MIT](I63966007)'s works by year since 2020"
oa list works --filter authorships.institutions.lineage:I63966007 --filter publication_year:2024 --group-by primary_topic.field.id
```

## Rules that change the result

- **Search or filter.** A person's name in `--search` on works finds papers that mention the name. Use `authorships.author.id` for papers the person wrote.
- **Search scope.** `--search` on works covers title, abstract and keywords. `--full-text` adds the full text and many passing mentions: "trust game" AND culture gives 4,003 works in place of 75. Use it to find who uses a method or a dataset.
- **Two counts of one topic.** `oa oql` and `oa list` search different fields, so their counts differ (871 and 987 in one test). Use one of them for all numbers of a comparison and name it. Both count theses, data sets and book reviews: for papers add `type:article|review`. The newest year is always incomplete.
- **Long texts.** A search by meaning takes the first 1,500 characters. Put the question first.
- **Order.** Without `--sort`, the best 100 matches come first, judged by relevance. With `--sort cited_by_count:desc`, loosely related famous papers come first.
- **Institution.** `authorships.institutions.lineage` includes hospitals, labs and other sub-units. `authorships.institutions.id` is the exact unit only.
- **Topic.** `primary_topic.id` gives each work one topic. `topics.id` matches up to three. Say which one you used.
- **Journal.** `primary_location.source.id` is where the work was published. `locations.source.id` also counts repository copies.
- **Shares.** A work can be in several groups, so groups can add up to more than the total. Divide by the `from N records` count on stderr.
- **Ranking by a mean or a percentage** needs a minimum count, or groups of one work win.
- **Citations** depend on age and field. Compare with `fwci` or the citation percentile, not raw counts.
- **The current year** is incomplete.
- **Absolute counts per institution** are lower than in Scopus because affiliations are missing, while rankings agree closely ([Lovakov and Sterligov 2026](https://arxiv.org/abs/2605.01337)). Prefer comparisons.
- **The default set** leaves out retracted works and the expansion corpus. Add `--param include_pulled=true` or `--param corpus=all` to include them.

## Snowball

`--about` ranks by the question too and adds papers close to it in meaning. To screen cheaply, write the rows to a file, then repeat the command with `--columns id,title,year` in place of `--out`: the answers are saved, so it is free, and it is a third of the text.

The order joins two rankings: how often a work stands in the same reference lists as the seeds (`links`, `score`), and how close its title and abstract are to the seeds and the question (`similarity`).

A new round finds more than a longer list. In a test on 40 published reviews with 5 seeds each, 200 rows of one round held 26% of the hidden references. 100 rows, then 100 rows of a second round, held 32%. With 500 rows it was 35% against 44%. The second round used up to 15 papers that fit from the first 100 rows. Snowballing adds to a search and does not replace it. When the budget is used up, `papers.py similar` does the same work with Semantic Scholar and Crossref, without the ranking by text.

## What reviewers expect

Authors look for the references that reviewers will expect before they submit. `oa expected` names them from what recent papers do. It reads the 50 papers of the last five years that are closest in meaning to the topic. For each reference of the draft it also reads up to 100 recent papers that cite it. `links` is the number of these papers that cite the work. A close paper can itself be a row with `links` 0, because it shares references with the draft. The references of the draft are left out. `--out FILE` also keeps DOI, citations and topic.

1. Start with the topic only: the title and abstract, or one exact sentence. Run it once for each strand: the question, the method, the data.
2. Keep the rows that fit, and run it again with their IDs. Papers that share references with the draft then set the order, not only the words of the topic.
3. Read a work before you cite it. A high count shows that others cite it, not that it supports your statement.

To take the DOIs out of a BibTeX file: `grep -oE '10\.[0-9]{4,}/[^ ,}"]+' references.bib | oa expected - --about "…"`.

An article in a leading journal cites about 27% of the first 20 rows for its topic. With five known references it is about 30%. So name these rows to the user as candidates with their counts, not as gaps. New works and small strands have few links: search for them too. Letters of reviewers ask for what is left after this step, often recent or special work. No order found more than 4% of those requests in 20 rows.

Do not rank by citations in all literature or by impact of the journal. Both were tested and name famous works from beside the topic, see [measurements.md](measurements.md).

## Access and budget

The API works without a key, but all users of one network address share $0.10 a day, and lists stop at 10,000 rows. A free key from <https://openalex.org/settings/api> gives $1 a day and removes the row limit. The script reads `OPENALEX_API_KEY` from the environment, or else from the line `OPENALEX_API_KEY=…` in `~/.config/environment.d/openalex.conf`. The user creates the key and stores it. Never print it.

| Call | Price |
|---|---|
| Single lookup, `--check` | free, also when the budget of the day is used up: `oa get`, `papers check` and `papers search` then ask for up to 300 works one by one |
| List page (100 rows), table, or 100 identifiers | $0.0001 |
| Search or semantic page, or a table on a search | $0.001 |
| Relevance order, once for each search | $0.001 |
| Expected | $0.001, and $0.0001 for each reference |
| Snowball | $0.0001 for each seed, about $0.002 for the texts, $0.001 for `--about` |

A text search with 10,000 rows costs $0.10. Filter by topic, year or type first. The script stops after the first page when the budget cannot pay for the rest.

## OQL, the OpenAlex Query Language

One sentence replaces filters, grouping and arithmetic. Write entities as `[label](ID)`; only the ID counts. Check a new sentence with `--check`: it is free, and the error names the part that is wrong.

```bash
oa oql "get works since 2020 about \"trust game\", most cited first" --limit 20
oa oql "get works citing (W2741809807), most cited first" --limit 20
oa oql "get the count of [MIT](I63966007)'s works by year since 2015 and open access"
oa oql "get the count and mean FWCI of [MIT](I63966007)'s works from 2024 by topic. Only topics with at least 50 works"
```

## Tables with --group-by

```bash
# Trend of a topic
oa list works --filter primary_topic.id:T10878 --group-by publication_year
# Who publishes on it, and where
oa list works --filter primary_topic.id:T10878 --group-by authorships.institutions.id
oa list works --filter primary_topic.id:T10878 --group-by primary_location.source.id
# Two fields at once
oa list works --filter primary_topic.id:T10878 --filter publication_year:2020-2024 --group-by publication_year,open_access.oa_status
```

A table has at most 200 groups for each field. The script warns when it is full. Then narrow the filter, or split it by year.

## People

Reviewers for a manuscript, or anyone with work on a topic:

```bash
# Who writes around 3 to 10 papers that the manuscript builds on; no budget needed
papers network DOI DOI DOI --show authors --since 2022 --limit 50
# Where they work now, and in which country; free
oa get A5067184382 A5023888391 --select id,display_name,last_known_institutions
# With whom they wrote since 2021: run it for the author of the manuscript, then for each candidate
oa list works --filter authorships.author.id:A5067184382 --filter 'publication_year:>2020' --group-by authorships.author.id
```

Drop candidates who are in the list of an author of the manuscript, who work at the same place, or who are in the list of another candidate. Read a recent paper of each one that you name. OpenAlex can split one person into several or join two of one name, and its place of work can be old: look at the person's own page. An empty list is no proof that there are no ties.

## Lists

```bash
# Highly cited within field and year
oa list works --filter primary_topic.id:T10878 --filter citation_normalized_percentile.is_in_top_1_percent:true --sort fwci:desc
# Open access only, with a link in the oa_url column
oa list works --filter primary_topic.id:T10878 --filter is_oa:true --filter publication_year:2024
# One journal
oa list sources --search "Nature" --limit 3
oa list works --filter primary_location.source.id:S137773608 --filter publication_year:2024 --limit 20
# One funder. NIH and each of its institutes are separate funders
oa list works --filter awards.funder_id:F4320332161 --filter publication_year:2024 --limit 20
# Randomized trials (also systematic-review)
oa list works --filter study_designs.id:randomized-controlled-trial --filter publication_year:2024 --limit 20
# Exact words without stemming, wildcards, and words near each other
oa list works --param 'search.exact=behavio*r nudge' --limit 10
oa list works --search '"trust reciprocity"~5' --limit 10
# Papers that use a method or dataset, found in the full text
oa list works --search '"oTree" AND experiment' --full-text --limit 10
# Keywords that name the topic in other words, then papers that carry one
oa list keywords --search "antimicrobial" --limit 20
oa list works --filter keywords.id:antimicrobial-resistance --filter publication_year:2024 --limit 20
# Raw fields as JSON lines
oa list works --filter cites:W2741809807 --select id,doi,referenced_works,counts_by_year --limit 5
```

- A large list must keep a stable order: sort on a stored field such as `publication_date:desc`. Relevance order can move between pages.
- To download a whole set above 10,000 works, use filters only, no `--search` and no `--sort`, and a `--limit` above the count. The script then reads it by year in parallel, about six times faster. The rows come in order of year.
- `--sample` cannot be combined with `--sort`. The filter value limit is 100 per `|` list. `oa get` splits longer ID lists itself.
- A filter for records created or updated since a date needs a paid plan.
- Concepts are retired. Use topics.

## Reference lists

`https://api.openalex.org/works/W2741809807/references` gives the printed reference list of a work, with the lines that OpenAlex could not match. `cited_by:` returns matched works only. The call needs the W-ID.

A search written for PubMed, Scopus, Web of Science, Ovid, Embase, Cochrane or EBSCO: the user pastes it into the search box on <https://openalex.org>. The site translates it into OQL by fixed rules and lists each difference for the methods section. Run the OQL here.

## Check a reference list

`POST https://api.openalex.org/references/check` with `{"references": ["…"]}` matches up to 100 reference strings to works. It needs a key and costs $0.001 for each string. Allow 90 seconds for one call. `not_found` does not prove that a reference is false. The script has no command for it.

## Other tools

| Tool | Use it for |
|---|---|
| Official MCP server, `https://mcp.openalex.org/mcp` | Interactive questions. The user connects it: `claude mcp add --transport http openalex https://mcp.openalex.org/mcp`, then `/mcp` to sign in |
| Official CLI, `openalex-official` on PyPI | PDF or XML in bulk ($0.01 a file): `openalex download --filter … --content pdf` |
| Quarterly snapshot (free) | Analysis of the whole database |
| `papers similar` | Papers cited together with known papers, from Semantic Scholar and Crossref, without a budget |
| Semantic Scholar API | Citation contexts, paper embeddings |
| Crossref API | Authoritative metadata for a DOI |

Documentation: <https://help.openalex.org/llms.txt> lists every page. Add `.md` to a page address for plain Markdown. Look there before you use a feature that this skill does not describe. Facts here were checked on 2026-12-28.
