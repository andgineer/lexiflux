# Judged Library discovery, January 2027

**INT8 matched float16 on all four judged metrics.** It used half the passage
space. Six bits saved another quarter of the INT8 payload but was slower to
search. Four bits lost a relevant translated result. The prior
[full catalog comparison](book-chat.md#storage-benchmark-december-2026)
also favored INT8 over the packed codecs.

| Passages | Payload bytes | SQLite bytes | Recall@10 | Precision@10 | nDCG@10 | Hit@1 | Overlap | Mean ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| float16 | 1,228,800 | 15,886,336 | .5242 | .0581 | .4196 | .3387 | 100% | 16.30 | 36.62 |
| INT8 | 617,600 | 15,271,936 | .5242 | .0581 | .4196 | .3387 | 99.84% | 16.27 | 32.58 |
| signed 6 | 464,000 | 15,110,144 | .5242 | .0581 | .4196 | .3387 | 99.52% | 19.02 | 33.54 |
| signed 4 | 310,400 | 15,040,512 | .5188 | .0565 | .4179 | .3387 | 98.55% | 22.73 | 81.20 |

## Where search struggled

| Request | Queries | Float16 and INT8 recall@10 | Float16 and INT8 nDCG@10 |
| --- | ---: | ---: | ---: |
| Plot | 28 | .3036 | .2235 |
| Translated names and titles | 12 | .3750 | .2515 |
| Rare terms | 10 | .9500 | .7845 |
| Plot with required forms | 12 | .8333 | .7411 |

The main weakness was finding plots across languages. English descriptions
often retrieved English distractors before relevant translations. Two mixed
queries returned no results because a required spelling was absent in the
indexed text. The judgments still count these as misses. A model can try
other languages and attested forms in conversation. This test scores the
first request only.

A separate check used the same 50 candidates and all 31,992 of their deployed
INT8 passages in a copy of the full catalog. With the original reciprocal
rank constant of 60, recall was .4960 and nDCG was .4069. Reducing it to 3
gave .5282 and .4320, respectively. Translated recall rose from .2292 to
.3958. Plot recall stayed at .3036. A high single-list rank now carries more
weight against a pair of incidental matches. This is a tuning set, so the
improvement needs independent confirmation before generalizing it.

## Reproduce the four-way comparison

Run `python -m scripts.benchmark_library_relevance /path/to/new-private-directory`
with the reference Calibre collection and local E5 installed. The output includes
disposable indexes and FTS content. Delete the directory after use. The script
does not modify the connected library or active cache. The script checks hashes of the edition metadata, extracted text digests and
descriptions. Other collections need their own hashes, ID pool and [judgments](../scripts/library_judgments.json).

- The fixed 50-book pool contains English, Russian and South Slavic editions,
  related volumes and unrelated distractors. The 62 questions have binary
  target IDs chosen by story, character or title before scoring. They measure
  retrieval of specific works, not every acceptable recommendation.
- Extract each book once, count words over its full text, and embed 32 evenly
  spaced passages per book with multilingual E5. This gives 1,600 fresh
  float16 passages. Each lower precision comes directly from that baseline.
  Metadata and book and section summaries stay identical at float16. Payloads
  include a two-byte scale per quantized passage. The SQLite sizes include
  the compacted full vocabulary. These are sample sizes only.
- Run production discovery with an empty imported source, a fixed Calibre
  snapshot, lexical filters, BM25, semantic shortlist, passage reranking,
  reciprocal rank fusion and edition merging. Rotate codec order per query.
  Each timing covers discovery once, excluding the shared query embedding
  (29.53 ms mean), catalog enumeration and model startup. Concurrent machine
  activity makes these timings approximate.
- Average scores per query. Recall divides relevant hits by target count,
  precision by ten even for short lists. nDCG discounts lower ranks by
  log₂(rank + 1) and normalizes against ideal placement. Hit@1 checks the
  first book. Overlap divides common IDs by the larger list length, with two
  empty lists counted as identical.

## Lexical update check

Extraction took 48.69 s and tokenization 12.24 s. Vocabulary reached 168,836,
247,654, 343,480 and 351,103 distinct forms at 16, 32, 48 and 50 books.
The same eight lookup terms and last document were used for both indexes.

| Index | Bytes after vacuum | Books/s | Lookup ms | Replace ms | Delete ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Compact postings | 13,885,440 | 3.26 | .022 | 40.80 | .164 |
| FTS5 with content | 39,604,224 | 3.66 | .027 | 8.36 | 2.043 |

Throughput includes tokenization. Deletion times cover a single statement
inside a savepoint, excluding commit and physical reclamation. Postings drop
the document reference immediately and reclaim obsolete data during compaction
(1.69 s here). FTS5 stored normalized content with detail disabled. Compact
postings use less disk and preserve exact original forms and counts at the
cost of slower replacements.

## Translating plot searches, January 2027

A follow-up compared the same 62 requests on INT8. It supplied English, Croatian
and Russian versions of each of the 28 plot descriptions in one discovery call.
The 34 requests for titles, names, rare words or required forms kept the same
rankings. The benchmark uses [fixed translations](../scripts/library_plot_translations.json)
so translation variability cannot change the comparison. Run the same command
above to reproduce the sampled comparison. Translation generation and model
response times are excluded.

| Passage set | Requests | Recall@10 before → after | nDCG@10 before → after | Hit@1 before → after |
| --- | --- | ---: | ---: | ---: |
| 32 per book | All 62 | .5242 → .7903 | .4196 → .6337 | .3387 → .5000 |
| 32 per book | 28 plots | .3036 → .8929 | .2235 → .6976 | .1786 → .5357 |
| All 31,992 | All 62 | .5282 → .7782 | .4320 → .6144 | .3548 → .4839 |
| All 31,992 | 28 plots | .3036 → .8571 | .2249 → .6288 | .1786 → .4643 |

With all passages in the same 50-book pool, the English white whale description
moved the Croatian *Moby Dick* from outside the top ten to first. The Russian
tea party description moved the English *Alice* from outside the top ten to
fifth. Three plots lost their top-ten hit, including the school tournament
and the animal uprising. Interleaving gives each language a chance near the
top but can push a correct lower-ranked match out. On this set breaking ties
by BM25 gave higher nDCG than breaking ties by E5 similarity. These numbers
describe the tuning set, not a prediction for another library.

On the same machine mean plot search time with warm E5 rose from 22 to 40 ms
for sampled passages and from 69 to 107 ms with all passages. The latter run
used a disposable copy of the deployed catalog with the candidates restricted
to the same pool. Both reuse the original index and embed all queries in one
batch. No additional passage vectors or translations are stored in the index.
