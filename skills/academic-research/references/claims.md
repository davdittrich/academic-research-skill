# Claims and their sources

## Do cited papers support a text?

For a text by anyone. Run `papers check` on the bibliography first: it shows whether the papers exist and are right, not what they say. Read a correction that it names: the numbers can differ from those in the article. When `papers read` has no text of it, say so.

1. Write `claims.csv`, one row for each sentence and each paper that it cites: `id,claim,quote,file,verdict,reason`. Copy into `claim` the part of the sentence that this paper is cited for, without the year or number of the citation.
2. Run `papers read`. Look for the passage in the results and tables, not only in the abstract, and copy it into `quote`, also when it says something else. Join two passages with `...`. For each number, find what it is a share or a mean of: two right numbers can have different bases.
3. Choose the verdict:

| Verdict | When |
|---|---|
| `supports` | Same number and base, population and certainty |
| `partly` | The sentence goes further: a wider population, a cause where the paper has an association, two numbers joined that do not belong together |
| `contradicts` | The paper says something else |
| `second hand` | The paper reports it from another work. That work is the one to cite |
| `not there` | The full text does not speak about it. Leave `quote` empty |
| `not checked` | No full text. An abstract can support a sentence, but not show that the paper lacks it |

4. Run `papers quotes claims.csv`. Rows without a quote or a file fail; that is right for the last two verdicts. For a `missing` quote, `nearest` shows the passage that is most like it: correct a slip of the pen, but read on when it says something else. The command also names `one` or a number above 99 written as a word, or `191.000`: compare those yourself. If it names another number, look in the paper: copy a longer quote if the number is there, else the verdict cannot be `supports`. Do not delete the row or change the number in `claim` to make it pass. `found` can be wrong where two numbers stand together: `table 3 500` passes for 3,500, and a citation `(3,5)` for 3.5. Check such quotes yourself in every table.
5. Report the problems first: the sentence, the quote, and words that the paper supports. Then the other sentences with their limits. Change the text only when the user asks for it.

## What speaks for and against a claim?

Write the claim as one sentence. Search for it by words and by meaning, and for the opposite, then judge the abstracts in order:

```bash
papers search '(payment OR incentive OR reward) AND "blood donation"' --own meaning="paying donors reduces blood donation" --out for.csv
papers search '(payment OR incentive OR reward) AND "blood donation" AND ("no effect" OR null OR replication OR increase)' --out against.csv
papers rank for.csv against.csv --limit 20 --columns id,title,year,abstract
```

Then steps 5, 6 and 9 of the [review](../SKILL.md#review-the-literature) for the papers that test the claim, and the balance below. Lead with the answer in two sentences. Keep a quick answer under 500 words, and say that it is no review.

## Where does a claim come from?

For a number or a rule that everybody repeats. Search for `CLAIM AND (myth OR origin OR misquoted)`, and read how later papers trace it. Follow the citations back to the first source, and open that one: `papers read ADDRESS` also takes a web page, such as an old book on the site of a library. Quote what it says and what it measured, on whom. Then look for papers that repeated it (`papers network ID --show citing --title 'replic OR reprod'`), and for a newer summary of them. Say which sources you saw only through another one. Write the corrected sentence last.

## Show the balance

All rows of one balance have the same sentence in `tested`. `claim` holds what each paper found, not that sentence.

- One line for each finding: the studies, their methods and sample sizes, the sources.
- Count studies, not papers. A review and the studies in it do not both count.
- The larger number does not decide. Say which studies are strongest, and why. A small study without an effect does not show that there is none: give the size of the effect and its interval.
- Where findings differ, compare population, method, sample, measure and time. The likely reason is your reading, unless a paper tested it.
