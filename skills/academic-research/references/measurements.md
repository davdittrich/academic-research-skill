# What was measured

Evidence for the choices in this skill, for people who want to check or change them. Tests ran from 2026-12-27 to 2027-01-01.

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

**Search by meaning as well.** The 40 reviews of the second and third sample, 7,567 references. To the four default sources with 100 rows each came the 50 rows of OpenAlex closest to one question in plain words. Rows that are references of the review:

| Order | First 20 rows of each review | First 50 | First 100 | All |
|---|---|---|---|---|
| Words, merged by rank (`papers search`) | 218 | 414 | 639 | 985 |
| Meaning only | 143 | 166 | | 166 |
| Words and `--own meaning=`, merged by rank | 225 | 428 | 652 | 1,045 |
| Two files, joined by `papers rank` | 199 | 372 | 549 | 1,045 |
| Words and meaning, with match to the question and citations | 235 | 430 | 669 | 1,045 |

Meaning finds 6% more. So it is one source among the others, not a file of its own. In the first 20 rows all differences are within chance (95% intervals: one source -6 to 20, two files -48 to 10, match and citations -3 to 38), except that meaning alone is worse. So the script keeps its order. Citations favour the last line, because the lists of reviews favour cited papers.

**Before the first marks, keep the order of the search.** In 39 reviews, without OpenAlex, 62,171 rows held 1,877 references. The first 50 rows of each review held 347 in the order of the search. Ordered by likeness to the title of the review they held 157, to the words of the query 154. Both orders joined gave 316 and 351, within chance of 347. So `papers rank` does not ask for the question.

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

- Numbers in `papers quotes`, in 77 English papers and 119 others, most with decimal commas: all 11,904 decimals such as `8,5` pass as 8.5. Of 440 pairs of numbers such as `[3,5]` and `F(1,24)`, 61 still pass as one decimal; all 440 did before `figures` kept them apart. A rule that reads the notation of each paper lost 320 correct decimals.
- In 19 papers with both, the parts on methods and results held 38% of the words (median).
- Three or more sections were listed for 45 of 53 texts from PDF files or CORE, and for 17 of 22 that were not used to write the rules.
- NEP: of 24 papers from five reports, 8 were in neither EconBiz nor Crossref. Of 12 papers, `papers read` read 11.

## What reviewers expect

60 articles of 2023 to 2025 from 16 leading journals in economics, social science and machine learning. The published list of each article stands for what its authors knew that reviewers expect. The article itself, and papers later than its year, were left out. Share of the first 20 named works that the article cites, or share of its list found in 20 rows:

| Order | Author knows | Named works that fit | Share of the list |
|---|---|---|---|
| Citations in all literature | 5 references | | 0.5% |
| Impact of the journal, works cited twice here | 5 references | | 1.5% |
| Count over the 50 papers closest to the title | the topic only | 27% | |
| Score of shared references | 5 references | 33% | 11.6% |
| The same, more weight for papers in journals with high impact | 5 references | 34% | 11.8% |

- Without papers that share more than half of the list, which can be other versions of the article, 33% becomes 30%. The 27% for the topic alone does not change.
- Impact is the mean of citations in two years from OpenAlex. Its gain as a weight is within chance, so the script leaves it out.
- Full drafts: with 10 references hidden in 24 articles, one sample of citing papers for each reference found 22% of them in 20 rows, one sample for 50 references together 14%. In this test, papers that share more than 30% of the draft were left out of the first number.
- Letters of reviewers: 166 works that reviewers named by DOI in the first decision letter of 60 PLOS articles. The score had 3.6% in 20 rows and 6.0% in 50, citations in all literature 0%.

## `papers check`

Measured on 25 real references of published reviews and on forgeries made from them.

| Reference | Verdict |
|---|---|
| Real, with or without a DOI | 25 of 25 `ok` in both cases |
| Wrong year, with a DOI | 25 of 25 `differs` |
| Second half of the title invented, with a DOI | 23 of 25 `differs`; the other two lines also hold the right title |
| First author of another paper, without a DOI | 25 of 25 `differs` |
| Second half of the title invented, without a DOI | 21 of 25 `not found`, 2 `differs`, the same two lines `ok` |

Volume and first page, on references that publishers deposited for 40 reviews, against Crossref. A forged one has the volume or page of another paper.

| Compared | References | Wrong alarms | Forged ones named |
|---|---|---|---|
| Volume, in fields | 197 | 0 | 197 |
| First page, in fields | 233 | 1 | 218 |
| First page, in a plain line | 239, 115 with a page range that the script sees | 1 | 110 of 115 |

Both alarms are mistakes in the published lists. Names of journals are not compared: 1 of 44 was a short form. The volume in a plain line gave 5 wrong alarms in 80.

- Article of a working paper: found for 8 of 15 NBER papers, 2 of 15 SSRN papers, 1 of 15 other reports, 4 of 25 arXiv papers without a link, with Crossref. All 15 were right.
- Working paper of an article, or article of a working paper, for 40 papers of economics: OpenAlex found 21 in 2 seconds, Crossref 17 in 250.
- 25 real references without a DOI: OpenAlex had 19 under the title, 16 of them without a difference, in 1.5 seconds. Crossref takes 5 to 10 seconds for each.
- 40 references without a DOI, mostly in the style `Author (year). Title.`: 32 seconds and $0.0110 before, 18 to 23 seconds and $0.0091 now. The script searches the title and not the name of the journal, leaves out phrases that are in too many titles, and gets the registry records of the papers it found in one request. 39 verdicts stayed the same; one `not found` became `differs`.
- 10 arXiv papers: 100 seconds before, 7 to 9 now, with the same rows. One request to arXiv answers for all, and the records come from DataCite itself instead of through doi.org.
- Data sets for 200 DOIs: one question to OpenAIRE holds five titles, so 49 requests replace 192. Run one after the other, the whole check took 22 seconds before and 14 now; the service itself can be three times slower at other hours. For 40 articles of the American Economic Review the answers are the same, 23 with data.
- 24 retracted papers, a random sample of OpenAlex, and one famous case, as references without a DOI: 23 of 25 are named as retracted, 19 before the script knew marks such as `RETRACTED ARTICLE:` in titles.
- 777 random Crossref records (articles, proceedings, chapters, books, preprints), each compared with its own BibTeX entry from `papers cite` and with two plain lines: no wrong alarm, except for the two lines of one correction notice whose title holds the DOI of the corrected paper. The script takes the first DOI of a line. Of 1,548 lines with the first author of another record, 1 passed; 38 passed when a short name such as Li could stand inside another word.
- Replications: 14 of the references of 40 reviews had an entry, in 10 of the reviews.
- Data: a title search found one for 28 of 40 articles in AER, ReStud, AJPS, APSR and REStat.
- Books, 2027-01-01: 20 well-known books as plain lines. 10 were `ok` before the script asked Open Library, 18 now; the others matched a review or another edition, or nothing. With a wrong first author 8 of 8 are still flagged, and 7 of 8 invented books are `not found`, 1 `differs`, as before.
- Of 240 much cited papers in six journals of economics, psychology and sociology, Semantic Scholar did not know 55 by their DOI. `papers similar` now looks for a lost seed by title and first author, which found 7 of 16.
- Letter salad from bad scans: in two NBER papers 19% and 37% of the words hold a capital behind a small letter, in 188 other PDF files at most 4%. `papers read` refuses a text above 10%.
- `papers check` and `search --add` read 10,684 entries in 137 BibTeX files. The reader lost no entry. In 42 files it now reads values that it cut or left as a short name before: text joined with `#`, and names that `@string` defines.

## Seconds for ten papers of a review

| Command | Before | Now |
|---|---|---|
| `papers check` | 28 | 5 |
| `papers read` | 33 | 4 |
| `papers map`, 41 papers | 17 | 3 |
| `papers cite` | 20 | 4 |
| Three searches with 1,000 rows, at the same time instead of one after another | 22 | 12 |

In the first four, "before" asked Crossref for lists and titles, "now" asks OpenAlex first. All answers were fresh.

## One question with and without the skill

On 2027-01-01 two agents of the same model answered "Do financial education programmes change financial behaviour, and why do the main studies disagree?" in a page, one with the skill and one with web search. The OpenAlex budget was used up. All 12 references of each answer exist as cited.

| | With | Without |
|---|---|---|
| Tokens | 119,000 | 143,000 |
| Seconds | 218 | 240 |
| Calls of tools | 17 | 30 |

Without the skill the answer had two newer articles, of 2023 and 2025. With it, one of these stood as its working paper of 2022, and `papers read` gave a wrong text, which the agent noticed. The quick way now has a search for the last three years, `papers check` knows the working papers of the World Bank, the IMF and the Fed, and `papers read` notes a text that holds neither title nor author at its start. Of 35 right-looking texts it noted one, the contents of another book. This is one question, so it shows weak places and not which way is better.

Three more tasks on the same day, each by one agent with the skill, again without OpenAlex budget:

| Task | Tokens | Seconds | Result |
|---|---|---|---|
| Check a draft with six planted errors | 96,000 | 125 | Found all six: wrong numbers, a wrong claim, a retracted paper, an invented one |
| Large language models that screen abstracts, a page | 98,000 | 143 | 11 references from 2025 and 2026 |
| Decline of the Hanseatic League, a page | 124,000 | 191 | 10 references, 7 of them books |

In the draft, `papers check` could only say `unknown` for the invented paper. It now asks Semantic Scholar when OpenAlex is silent: of 20 references from Crossref, 2 stayed `unknown`, not 11.

## Four tasks with and without the skill

On 2027-01-01 eight agents of one model did four tasks, each once with the skill and once without any. The daily OpenAlex budget of the key was used up, so the skill worked without OpenAlex. The agents without it still had the small free budget of the network.

| Task | Tokens with / without | Seconds with / without | Result with / without |
|---|---|---|---|
| Check a bibliography of 12 with 6 planted errors, a retracted paper and a preprint | 79,000 / 96,000 | 77 / 65 | All found / all found |
| Table of studies: money for COVID-19 vaccination | 135,000 / 171,000 | 224 / 375 | 31 / 41 studies |
| Ten later papers that matter for a known one | 107,000 / 121,000 | 190 / 88 | 8 papers are the same |
| For and against smaller classes, with quotes | 104,000 / 124,000 | 269 / 166 | Same answer |

With the skill the agents used 17% fewer tokens in all and 10% more time. What the runs showed, and what changed:

- **Studies.** 9 of the 11 studies that the skill's agent lacked stood in its own search results. It had filtered 1,367 rows with a list of words. In the order of `papers rank`, with a mark for each row read, the first 100 rows hold 39 of the 47 rows with a study that either agent found. The quick way now says so.
- **Later papers.** `papers network --show citing` gave 99 works near the seed, none of the 12 papers that the two agents named. It now reads the list of citing works from Semantic Scholar: 8 of the 12 are in its first 265 of 1,831.
- **Bibliography.** `papers check` called an article right that stood under a wrong journal. It now names the journal of the registry when it is another one: for 16 of 1,108 entries in real BibTeX files, of which 9 have the DOI of a reprint in a book and 3 another name of the right journal. Of 3,027 names and short forms from PubMed it takes 42 for another journal, mostly after a change of name, so this is a notice and not a verdict.
- **Quotes.** One paper had "signi…cant" and "e¤ect" in 453 places, from an old word processor. `papers read` now writes the letters. 300 other PDF files stayed the same.

## Six more runs, and what they changed

On 2027-01-01, again without OpenAlex budget for the skill:

| Task | Tokens with / without | Seconds with / without | Result with / without |
|---|---|---|---|
| Table of studies, skill with the new quick way | 155,000 / 171,000 | 419 / 375 | 40 / 41 studies |
| Later papers, skill with the new list | 96,000 / 121,000 | 137 / 88 | not compared again |
| Check a draft with 4 planted errors | 108,000 / 114,000 | 142 / 150 | All found / all found |
| BibTeX and APA from 10 rough notes | 91,000 / 89,000 | 124 / 84 | APA with holes / complete |
| The same, skill after the changes below | 81,000 / 89,000 | 52 / 84 | Complete / complete |

- **Styled citations.** The APA text of doi.org lacked a group author, the 21st author, subtitles, article numbers and the publishers of books. The script now writes APA itself: 41 papers take 5 to 12 seconds, not 108.
- **Notes.** `papers check` gave only `not found` for most notes. For 13 notes it now gives the work itself or a reprint 4 times and the nearest one 8 times, of which 2 are a reply. For 2 invented references it gives none. Of equal records it takes the most cited one, not a reprint or a comment. The hint comes from 20 candidates of Crossref, which take no longer than 5; a match must be among the first 5, because with 20 an invented reference got a DOI. 36 references from a Crossref sample kept their verdict and DOI.
- **A dead host.** One address that did not answer held `papers read` for 82 seconds, because HTTP and HTTPS were tried twice each. It now costs 20 seconds once: nine papers took 26 seconds, and more than 85 before.
- **Order of citing works.** The mark "builds on the seed" came before all citations, so a work with 401 citations stood at place 160. Citations a year now count three times for marked works: of 11 works that the agents chose, 9 stand in the first 103, before 4.

## Three more tasks with and without the skill

On 2027-01-02 six agents of one model did three tasks, each once with the skill and once without any. The skill had no OpenAlex budget.

| Task | Tokens with / without | Seconds with / without | Calls with / without | Result with / without |
|---|---|---|---|---|
| Find the sources for a paragraph with 8 gaps and some wrong statements | 105,000 / 109,000 | 153 / 204 | 14 / 25 | All corrected / all corrected |
| Facts from six known papers | 103,000 / 134,000 | 83 / 129 | 16 / 21 | One paper as abstract only / all six read |
| Table of human studies: GLP-1 drugs and alcohol since 2024 | 143,000 / 155,000 | 157 / 210 | 16 / 30 | 54 studies, many as conference abstracts / 49 studies and 17 reviews |

With the skill the agents used 12% fewer tokens and 28% less time. What the runs showed, and what changed:

- **The sixth paper.** A web search found it as a PDF on the page of a course. Step 5 now says to search the web before asking the user.
- **Studies.** The two tables share 36 DOIs. Nearly all studies that the skill's agent lacked stood in its own search results, at places 11 to 437. The quick way now says to read 300 titles, and `papers rank --only` prints the abstracts of the chosen ones.
- **Trials.** Without the skill, a finished trial was found only through a press release. `--sources trials` gives it and 41 others in less than a second.
- **Replications.** Three agents took the failed replication of one study for a failure of a whole paper with many studies. The text of the column now says "of a study in it".
- **Headings.** In a text without empty lines `sections` named no methods or results. In 120 PDFs, with their empty lines taken out for the test, 1,015 headings are now marked, and about 94% of these are right.

## Four new kinds of task with and without the skill

On 2027-01-02 eight agents of one model did four tasks of a new kind, each once with the skill and once without any. Again the skill had no OpenAlex budget. The runs were before the changes below.

| Task | Tokens with / without | Seconds with / without | Calls with / without | Result with / without |
|---|---|---|---|---|
| Eight reviewers for a manuscript, without ties, and four journals | 213,000 / 148,000 | 844 / 378 | 64 / 36 | Both complete |
| Where two textbook claims come from | 146,000 / 161,000 | 270 / 243 | 33 / 31 | Both right; one read Dale's book of 1946, the other a review of 256 papers from 2024 |
| Data, code and replications of six papers, two with a false DOI | 188,000 / 160,000 | 465 / 379 | 47 / 43 | Both found the same data and the false DOIs |
| German and English studies on works councils | 204,000 / 203,000 | 469 / 476 | 36 / 47 | 30 studies / 23 studies |

With the skill the agents used 12% more tokens and 39% more time, most of it for the reviewers, a task for which the skill had no way. What the runs showed, and what changed:

- **The budget of OpenAlex.** When it was used up, `oa get`, `papers search`, `papers rank` and `papers map` went without OpenAlex, because they ask for 100 works in one request, which has a price. A lookup of a single work has none. They now look up to 300 works one by one: 60 took 1.8 seconds.
- **Reviewers.** [openalex.md](openalex.md#people) has the commands now.
- **Web pages.** `papers read` gave `nothing`, without a reason, for an address that is no PDF. It now takes the text of the page.
- **Data.** Of 76 open articles from five fields, 21 hold an address of data or code. `papers read` lists them. `papers check` had found one of the three in the task.
- **Replications.** `papers network --show citing --title` now takes `a OR b`. It finds a reproduction that FLoRA lacks.
- **A false DOI.** `papers check` said `not found` and no more. It now says that the DOI does not exist.
- **Cookies.** One repository sends each visitor without its cookie back to the same address. With cookies, one more of 220 open copies can be read, and none less.
- **Proceedings.** Crossref has no date for most papers of the ASEE. The year now comes from the meeting.

The two tasks that the skill lost, run once more after the changes:

| Task | Tokens before / after / without | Seconds before / after / without |
|---|---|---|
| Data, code and replications | 188,000 / 162,000 / 160,000 | 465 / 316 / 379 |
| Reviewers and journals | 213,000 / 222,000 / 148,000 | 844 / 567 / 378 |

With the first one the agent now found three reproductions, not one. For the reviewers the skill is still behind: its check of who writes with whom needs OpenAlex budget, which was used up, so the agent wrote own programs again. This task was not measured with budget.
