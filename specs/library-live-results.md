# Live Library acceptance, January 2027

Three consecutive runs passed all seven cases each. The first used
Gemini Flash Lite models (25.48 s for the suite) and the second used Groq
GPT-OSS models (38.06 s). After clarifying missing counts, the final mixed-provider run passed in 20.68 s. The free pool chose the provider for each call.
These are spot checks. Model wording, availability and latency vary.

| Case | What the test verified |
| --- | --- |
| Invented name | The model checked the vocabulary or required terms, reported no match and returned no book cards. |
| Missing coverage | With one of two Calibre records unindexed the answer acknowledged the Calibre gap. |
| Known spelling | The imported book had exactly two occurrences and the answer reported two. |
| Similar to The Black Arrow | One imported and one Calibre-only recommendation had citations, cards and full-text similarity evidence. |
| Disconnected Calibre | The answer described the disconnection and cited the imported result. |
| No imports | The answer cited the Calibre result alone. |
| Both empty | Search returned zero records and the answer explained the empty scope. |

An earlier run claimed an invented name occurred after a similarity-only retry.
Other runs missed coverage or citation requirements. The tool now includes
the request, explicit no-match evidence and missing coverage counts. The
prompt distinguishes similarity from verified mentions and asks for a citation
beside each book. These changes reduce the risk of a misleading answer.
The server still cannot guarantee the factual accuracy of generated prose.

Run `LEXIFLUX_LIBRARY_LIVE=1 python -m pytest -qs tests/test_library_live.py`
with local E5 and a configured free model pool. The test uses disposable
synthetic books, an isolated broker journal and real streaming requests.
It checks the returned tool evidence, citations, source actions, unchanged
Calibre metadata and unchanged import count. Routine test runs skip external
calls. Browser and desktop handoff checks are separate.

## Cross-language follow-up, January 2027

An eighth case asks in English for a plot like *The Black Arrow* with an English
import and a Russian Calibre book. The live model supplied a Cyrillic Russian
description in the discovery call and cited both results. This case passed
in three runs. Earlier runs also exposed inconsistent coverage reporting,
citation formatting and a model confusing vocabulary document totals with
occurrence counts. The updated guidance emphasizes source gaps and directs
the model to required-term searches for occurrence counts. The final run
passed all eight cases in 25.30 s. Model behavior can still vary.
