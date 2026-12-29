# What was measured

Evidence for the choices in this skill, for people who want to check or change them. Tests ran from 2026-12-27 to 2026-12-29.

## What the sources find

Nine published reviews (medicine, psychology, health informatics), one query for each, share of the review's references found:

| Rows read | Share found |
|---|---|
| OpenAlex 100 | 16% |
| PubMed 100 | 17% |
| OpenAlex 100 + PubMed 100 | 24% |
| PubMed 200 | 27% |
| OpenAlex 100 + PubMed 200 | 30% |

In these fields a second source helps about as much as reading deeper in the first one. One query finds only a part, whatever the source. Other queries and citation links find the rest. arXiv (2%) and EconBiz (0.2%) add little outside their own fields. The sample has no review from economics or physics.

A second sample: 22 reviews from 13 fields outside medicine (humanities, law, social sciences, economics, computing, physics, astronomy, statistics, environment), 2,872 references, one query for each, 100 rows of each source.

| Source | References found | New after the sources above it |
|---|---|---|
| OpenAIRE | 349 (12%) | 349 |
| OpenAlex | 269 (9%) | 100 |
| Semantic Scholar | 290 (10%) | 28 |
| PubMed | 86 | 36 |
| Crossref | 97 | 21 |
| INSPIRE | 88, all in physics and astronomy | 13 |
| EconBiz | 34 | 17 |
| Europe PMC, arXiv, ERIC | 102, 19, 0 | under 15 each |

A third sample, for economics, econometrics, machine learning and the social sciences: 18 reviews, 4,695 references, one query for each, 100 rows of each source. References found:

| Source | Economics, finance (1,431) | Econometrics (867) | Machine learning (1,561) | Sociology, psychology (836) | All | New after the sources above it |
|---|---|---|---|---|---|---|
| OpenAIRE | 60 | 51 | 209 | 22 | 342 | 342 |
| OpenAlex | 25 | 34 | 171 | 18 | 248 | 80 |
| Semantic Scholar | 47 | 39 | 153 | 15 | 254 | 34 |
| Crossref | 7 | 10 | 32 | 5 | 54 | 25 |
| PubMed | 7 | 4 | 7 | 14 | 32 | 20 |
| EconBiz | 22 | 3 | 2 | 1 | 28 | 13 |
| arXiv | 0 | 2 | 65 | 0 | 67 | 14 |
| Europe PMC | 4 | 2 | 8 | 16 | 30 | 7 |

After OpenAIRE, OpenAlex adds the most in both samples. The default order of OpenAIRE finds about half as many as the order of citations, which the script asks for.

**Read deep, then rank.** For ten reviews of the third sample, 100 rows of OpenAIRE held 111 references and 1,000 rows 319, in about 10 seconds a query. The first 100 rows of Semantic Scholar hold 270 of these references, and 1,000 rows hold 668. Both take one request. `papers rank` makes the long list readable: with marks after every 50 papers, 300 of 1,000 rows held 85% of the references in the list, against 72% in order of citations. A stop after 150 papers in a row without an include kept 98% of them and read two thirds of the list. A stop after 100 kept 94% and read half. The marks in this test were always right; yours are not.

Of 90 references of these reviews, OpenAlex has the abstract of 59, and OpenAlex or Europe PMC of 84. `papers search` asks both. An open full text could be read for 38 of the 90, although OpenAlex marks 56 as open: publishers refuse programs. In a second sample, 100 references from economics papers, 38 could be read; 8 of these texts came from CORE and need its key.

**Follow citations without OpenAlex.** `papers similar` finds the papers that stand in the same reference lists as the seeds. In 13 of these reviews, with 5 references as seeds, 200 rows held 247 of the 706 hidden references. The 200 works that cite the most seeds held 40. Many publishers withhold their lists from Semantic Scholar, so the script takes the missing ones from Crossref; without them it was 202.

## Order for reading

`papers rank` compares the title, the abstract and the reference list of each paper with those of the included and excluded ones. The lists come from OpenAlex, 100 papers in a request. Without them it ranks by the words alone and says so. The test used 25 labelled screening sets ([SYNERGY](https://github.com/asreview/synergy-dataset)) with 5 known includes and 50 marks at a time. The 18 sets that played no part in the choice of the method gave:

| | Words | Words and cited works | Better / worse |
|---|---|---|---|
| Included papers found after 10% read | 63% | 69% | 14 / 0 |
| Reading saved, against chance, at 95% found | 57% | 63% | 16 / 2 |

The gain comes early. With a stop after 150 papers in a row without an include, on 19 sets of 400 papers or more, the reader read 49% instead of 48% and found 97.6% instead of 96.4%.

**Titles, short abstracts, full abstracts.** Two language models (GPT-6 Luna, Claude Haiku 5.5) screened 160 papers of four labelled reviews, 48 of them included, once with each kind of text. An include or unsure counts as kept.

| Text | Size | Included papers kept, Luna / Haiku | Excluded papers kept, of 112 |
|---|---|---|---|
| Title | 21 KB | 30 / 39 | 26 / 42 |
| Title and 300 to 600 characters of the abstract | 77 KB | not complete / 43 | not complete / 48 |
| Title and full abstract | 310 KB | 39 / 45 | 28 / 46 |

So the agent reads full abstracts. The labels come from reading full texts, so many of the kept papers were right at this stage.

## Around known papers

- `papers map`: with 30 references of a review as included papers, in 8 reviews, 25 of 160 named works were other references of that review. Lists from OpenAlex gave 203 links and 205 lists for 240 papers in 0.8 seconds a review; Semantic Scholar with Crossref gave 182 and 189 in up to 17 seconds, and nothing that OpenAlex lacked except one link.
- `papers network --show similar`: in 30 reviews with 5 seeds each, 100 rows held 253 of 3,121 hidden references, those of `papers similar` 404.
- Retracted works were cited by included papers in 7 of 26 reviews.
- The largest group of papers joined by shared authors held 16% of the included papers in the middle review, and 34 of 64 in the extreme one.

**Tested for `papers similar`, and left out.** A random walk from the seeds over the same reference lists (PageRank with restart), joined with the present order, looked good on 22 reviews because of one of them. On 8 others it found 113 references in 200 rows, the present order 115. A quarter of the rows from Inciteful gave 626 instead of 587 in 200 rows, but 784 instead of 805 in 300: to find more, raise `--limit`. The references of the seeds held 21 of 326 hidden references, other works of their authors 17.

**Tested or read about, and left out.** Main paths, bursts and the disruption index have no test against what experts know, and the index fails on incomplete reference lists. Stop rules from the overlap of citation searches stopped at 45% found in simulations. Clusters of citations found papers unevenly. Networks of this size need no graph library: PageRank for 10,000 papers takes 0.2 seconds in plain Python, and loading the lists takes longer.

## Reading

- In 19 papers with both, the parts on methods and results held 38% of the words (median).
- Three or more sections were listed for 45 of 53 texts from PDF files or CORE, and for 17 of 22 that were not used to write the rules.
- NEP: of 24 papers from five reports, 8 were in neither EconBiz nor Crossref. Of 12 papers, `papers read` read 11.

## `papers check`

Measured on 25 real references of published reviews and on forgeries made from them.

| Reference | Verdict |
|---|---|
| Real, with or without a DOI | 25 of 25 `ok` in both cases |
| Wrong year, with a DOI | 25 of 25 `differs` |
| Second half of the title invented, with a DOI | 23 of 25 `differs`; the other two lines also hold the right title |
| First author of another paper, without a DOI | 25 of 25 `differs` |
| Second half of the title invented, without a DOI | 21 of 25 `not found`, 2 `differs`, the same two lines `ok` |

- Article of a working paper: found for 8 of 15 NBER papers, 2 of 15 SSRN papers, 1 of 15 other reports, 4 of 25 arXiv papers without a link, with Crossref. All 15 were right.
- Working paper of an article, or article of a working paper, for 40 papers of economics: OpenAlex found 21 in 2 seconds, Crossref 17 in 250.
- 25 real references without a DOI: OpenAlex had 19 under the title, 16 of them without a difference, in 1.5 seconds. Crossref takes 5 to 10 seconds for each.
- Replications: 14 of the references of 40 reviews had an entry, in 10 of the reviews.
- Data: a title search found one for 28 of 40 articles in AER, ReStud, AJPS, APSR and REStat.

## Seconds for ten papers of a review

| Command | Before | Now |
|---|---|---|
| `papers check` | 28 | 5 |
| `papers read` | 33 | 4 |
| `papers map`, 41 papers | 17 | 3 |
| `papers cite` | 20 | 4 |
| Three searches with 1,000 rows, at the same time instead of one after another | 22 | 12 |

In the first four, "before" asked Crossref for lists and titles, "now" asks OpenAlex first. All answers were fresh.
